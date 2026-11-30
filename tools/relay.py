"""
relay.py — the remote-control relay: in-memory rooms, the SSE push, the published song document,
the phone's Host-tab admin unlock, and the compact song catalogue the phones download.

Split out of serve.py with the code unchanged. The HTTP routes stay in serve.py's Handler; this
module is the state and the logic behind them. DATA_DIR and the catalog path come from serve at
call time. Stdlib plus the sibling remote_admin module.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import itertools
import json
import library_api
import os
import re
import remote_admin
import secrets
import threading
import time

_host = None   # the serve module, bound by serve.py at import: the shared settings are read from it
               # at call time, so anything set on serve (DATA_DIR, in the tests) is seen here too.


def bind(host) -> None:
    global _host
    _host = host


# ---------------------------------------------------------------------------
# Remote-control relay — in-memory, ephemeral, thread-safe, MULTI-ROOM.
# ---------------------------------------------------------------------------
# Lets phones queue/search/control the player from /remote (src/remote.html +
# src/js/remote.js). Each HOST browser OWNS a ROOM CODE (generated + stored in that
# browser's localStorage) and is the AUTHORITATIVE player for its room: it POSTs its
# snapshot to /api/remote/host (tagged with its room) and drains THAT room's guest
# COMMANDS in the same call. Guests reach a specific room by its code — POST intents to
# /api/remote/command and read /api/remote/state, both scoped by the room code. The
# server is a keyed relay: the code is the routing key AND a soft gate (a wrong code
# hits no live room → rejected). In-memory only; a room vanishes when its host stops
# pushing (ROOM_TTL). Multiple hosts on one server each get their own room.
_remote_lock = threading.Lock()
# The push channel's wake-up. It wraps _remote_lock itself, so `with _remote_lock:` and
# `with _remote_cond:` are the same critical section; every write to a room (host sync,
# command add, song put) calls notify_all() while still holding it.
_remote_cond = threading.Condition(_remote_lock)
_rooms: dict = {}             # roomCode(upper) -> {rev, ts, mts, now, queue, settings, songRev,
                              #                     notice, song, admin, adminRev, commands:[], seq, epoch}
REMOTE_CMD_TYPES = frozenset((
    "enqueue", "remove", "reorder", "play", "pause", "next", "seek", "volume", "setting",
    "react",   # an emoji (+ applause) sent to the host screen; the host allowlists the emoji
    # relay v2: the host decides whether each is allowed; the server only routes them
    "playnow", "priority", "restart", "bg",
    # The phone's Host tab (§5.59): accepted ONLY with a valid admin token for that room — see
    # POST /api/remote/command and _room_add_command(admin_ok=…).
    "admin",
))
REMOTE_CMD_MAX = 200          # per-room inbox cap (host-less safety)
# Bytes one guest command may take, measured as json.dumps writes it: the form it is kept in and
# re-sent in, on every host POST and SSE frame until the host acks it (audit A4: one phone sent
# 900 KB commands, and 200 of them would make every host sync ~180 MB). The largest command a
# phone sends names a song: type, ref {i, code}, source, name, artist, kind, by (24 characters),
# room. Its name and artist come from one filename (255 bytes on disk), or from a YouTube title
# and channel, so even all-escaped text stays under ~2.5 KB; 8 KB is the headroom.
REMOTE_CMD_MAX_BYTES = 8192
ROOM_TTL = 90                 # secs; a room whose host hasn't pushed in this long is dropped
ROOM_MAX = 200                # sanity cap on concurrent rooms
_ROOM_RE = re.compile(r"^[A-Z0-9]{4,12}$")
NOTICE_MAX = 200              # chars of the host's one-line notice kept per room

# Server-Sent Events (GET /api/remote/events). One thread per open stream — the server's
# model already — so streams are capped, and each one ends after SSE_MAX_AGE (the browser's
# EventSource reconnects after the `retry:` delay). All SSE timing reads time.monotonic():
# the tests replace time.time with a fake clock to drive the room TTL.
SSE_HEARTBEAT = 15            # secs of silence before a named `hb` event
SSE_MAX_AGE = 300             # secs; the handler ends the stream, the client reconnects
SSE_PEER_CHECK = 1.0          # secs; a parked stream wakes this often to see if its client left
SSE_MAX_PER_ROOM = 40         # open streams per room (guests + host)
SSE_MAX_TOTAL = 200           # open streams on this server
SONG_DOC_MAX = 400_000        # bytes of a POST /api/remote/song body
_CID_RE = re.compile(r"^[A-Za-z0-9_-]{8,32}$")
_SSE_ROLES = ("guest", "host")
_sse_slots: dict = {}         # (room, role, cid) -> _SseSlot, guarded by _remote_lock
_room_epochs = itertools.count(1)   # tells a re-created room apart from its predecessor


def _norm_room(code) -> str:
    """Normalize + validate a room code → uppercase, or '' if malformed."""
    code = str(code or "").strip().upper()
    return code if _ROOM_RE.match(code) else ""


def _gc_rooms_locked() -> None:
    """Drop rooms whose host has gone silent. Call while holding _remote_lock."""
    cutoff = int(time.time()) - ROOM_TTL
    for k in [k for k, r in _rooms.items() if r["ts"] < cutoff]:
        del _rooms[k]


def _command_too_large(cmd) -> bool:
    """Is this guest command over REMOTE_CMD_MAX_BYTES? (Only a dict is ever stored.)"""
    return isinstance(cmd, dict) and len(json.dumps(cmd)) > REMOTE_CMD_MAX_BYTES


def _room_add_command(room, cmd, admin_ok=False) -> int:
    """Append a guest command to a LIVE room's inbox. Returns its seq, or 0 if the
    command is malformed, over REMOTE_CMD_MAX_BYTES, or no live host owns that room code
    (the soft gate). POST /api/remote/command tells "too large" apart (413) before this.
    An `admin` command needs admin_ok — the caller checked the room's admin token (§5.59);
    without it the command is refused here too, so no other path can relay one."""
    if not isinstance(cmd, dict) or cmd.get("type") not in REMOTE_CMD_TYPES:
        return 0
    if cmd.get("type") == "admin" and admin_ok is not True:
        return 0
    cmd.pop("token", None)    # a token never rides a command to the host or the event stream
    if _command_too_large(cmd):
        return 0
    room = _norm_room(room)
    if not room:
        return 0
    with _remote_lock:
        _gc_rooms_locked()    # reclaim dead rooms even when no host is pushing anymore
        r = _rooms.get(room)
        if not r or r["ts"] < int(time.time()) - ROOM_TTL:
            return 0          # no live host for this code → reject
        r["seq"] += 1
        cmd["seq"] = r["seq"]
        r["commands"].append(cmd)
        if len(r["commands"]) > REMOTE_CMD_MAX:
            del r["commands"][:-REMOTE_CMD_MAX]
        _remote_cond.notify_all()   # wake the host's event stream
        return r["seq"]


def _room_host_sync(snapshot) -> dict:
    """Host upserts its room's snapshot (creating the room on first push) and drains that
    room's commands. `ackSeq` = the highest command seq the host applied; we drop those and
    return everything newer (re-delivered until acked, so the host dedups by seq)."""
    room = _norm_room(snapshot.get("room"))
    if not room:
        return {"ok": False, "error": "room"}
    try:
        ack = int(snapshot.get("ackSeq") or 0)
    except (TypeError, ValueError):
        ack = 0
    # Relay v2 additions, both optional: the revision of the song document the host has
    # published (POST /api/remote/song), and a one-line message for the guests.
    try:
        song_rev = max(0, int(snapshot.get("songRev") or 0))
    except (TypeError, ValueError):
        song_rev = 0
    notice = snapshot.get("notice")
    notice = notice[:NOTICE_MAX] if isinstance(notice, str) else ""
    now = int(time.time())
    with _remote_lock:
        _gc_rooms_locked()
        r = _rooms.get(room)
        if r is None:
            if len(_rooms) >= ROOM_MAX:
                return {"ok": False, "error": "full"}
            r = _rooms[room] = {"rev": 0, "ts": now, "commands": [], "seq": 0,
                                "epoch": next(_room_epochs)}
        r["rev"] += 1
        r["ts"] = now
        # Sub-second twin of ts: guests subtract it to learn how STALE the snapshot they
        # just polled is (their own poll phase is up to a full second). Lyric sync on the
        # phone rides this — see src/js/sync-clock.js. `ts` stays int for the TTL checks.
        r["mts"] = time.time()
        r["now"] = snapshot.get("now")
        r["queue"] = snapshot.get("queue") or []
        r["settings"] = snapshot.get("settings") or {}
        r["songRev"] = song_rev
        r["notice"] = notice
        r["commands"] = [c for c in r["commands"] if c["seq"] > ack]
        _remote_cond.notify_all()   # wake the guests' event streams
        return {"ok": True, "rev": r["rev"], "commands": list(r["commands"])}


def _ascii_int(text, max_digits=18):
    """int(text) when text is 1 to max_digits ASCII digits, else None. str.isdigit() is not that
    test: it accepts "²", which int() refuses (audit A12), and Python 3.11+ refuses int() of more
    than 4,300 digits."""
    if not isinstance(text, str) or not 0 < len(text) <= max_digits:
        return None
    return int(text) if text.isascii() and text.isdigit() else None


def _room_state(code, since) -> dict:
    """The snapshot a guest reads (/api/remote/state). Returns {error:'no-room'} when the
    code names no live room (wrong code / host gone) — the gate's signal to the phone."""
    room = _norm_room(code)
    if not room:
        return {"ok": False, "error": "no-room"}
    with _remote_lock:
        _gc_rooms_locked()    # guests poll this ~1/s → reclaims rooms after all hosts go silent
        r = _rooms.get(room)
        if not r or r["ts"] < int(time.time()) - ROOM_TTL:
            return {"ok": False, "error": "no-room"}
        rev = r["rev"]
        if _ascii_int(str(since)) == rev:    # str(): a caller may pass the int itself
            return {"ok": True, "rev": rev, "unchanged": True}
        return _room_view_locked(r)


def _room_age_locked(r) -> float:
    """Seconds since the host's push landed here — lets a guest correct for its own poll
    phase before extrapolating the playback position (lyric sync, CLAUDE.md §5.21)."""
    return round(max(0.0, time.time() - r.get("mts", r["ts"])), 3)


def _room_view_locked(r) -> dict:
    """The full snapshot a guest reads: the body of GET /api/remote/state and of the SSE
    `state` event. Call while holding _remote_lock."""
    return {"ok": True, "rev": r["rev"], "ts": r["ts"], "now": r.get("now"),
            "age": _room_age_locked(r),
            "queue": r.get("queue", []), "settings": r.get("settings", {}),
            "songRev": r.get("songRev", 0), "notice": r.get("notice", ""),
            "adminRev": r.get("adminRev", 0)}


# ---------------------------------------------------------------------------
# Relay v2 — server push (SSE), the published song document, the compact catalogue.
# ---------------------------------------------------------------------------
# The polling endpoints above stay exactly as they were; everything here is additive.
# A guest stream gets `state` when the HEAVY part of the snapshot changed (what is playing,
# the queue, the mirrored settings, songRev, notice) and a small `tick` when only the clock
# moved, so a phone is not re-sent the whole queue every second.
_TICK_ONLY = ("position", "duration", "score")   # the parts of `now` that change every push


def _heavy_key(room_record) -> str:
    """Stable JSON of the heavy part of a room: `now` without position/duration/score, plus
    queue, settings, songRev and notice. Two pushes with the same key differ only in clock."""
    now = room_record.get("now")
    if isinstance(now, dict):
        now = {k: v for k, v in now.items() if k not in _TICK_ONLY}
    return json.dumps({"now": now, "queue": room_record.get("queue", []),
                       "settings": room_record.get("settings", {}),
                       "songRev": room_record.get("songRev", 0),
                       "notice": room_record.get("notice", ""),
                       "adminRev": room_record.get("adminRev", 0)},
                      sort_keys=True, separators=(",", ":"), default=str)


def _heavy_key_cached_locked(r) -> str:
    # Every guest stream of a room asks after each push; the key only changes when rev does.
    if r.get("_heavy_rev") != r["rev"]:
        r["_heavy"], r["_heavy_rev"] = _heavy_key(r), r["rev"]
    return r["_heavy"]


def _room_live_locked(room):
    """The live record for an already-normalized code, or None. Call while holding the lock."""
    r = _rooms.get(room)
    if not r or r["ts"] < int(time.time()) - ROOM_TTL:
        return None
    return r


def _room_poll(code, role, cursor):
    """Events newer than `cursor` for one stream, and the cursor to pass next time.

    Pure given _remote_lock (the caller holds it; nothing here blocks or mutates a room).
    cursor = {"rev": int, "heavy": str, "seq": int} (+ "epoch", added here). Returns None when
    the room is dead. A guest gets ("state", full view) on its first poll and whenever the
    heavy key moved, else ("tick", clock) once per host push; a host gets ("command", cmd) for
    every command with a seq above the cursor, in seq order. Commands are not consumed —
    POST /api/remote/host still drains them until acked, so the two paths cannot disagree.
    """
    r = _room_live_locked(_norm_room(code))
    if r is None:
        return None
    if cursor.get("epoch") != r.get("epoch"):
        # First poll, or the code expired and a host re-created it: every rev/seq restarted.
        cursor = {"rev": -1, "heavy": "", "seq": 0, "epoch": r.get("epoch")}
    if role == "host":
        cmds = [dict(c) for c in r["commands"] if c["seq"] > cursor["seq"]]
        if not cmds:
            return [], cursor
        return [("command", c) for c in cmds], {**cursor, "rev": r["rev"], "seq": cmds[-1]["seq"]}
    if r["rev"] == cursor["rev"]:
        return [], cursor
    heavy = _heavy_key_cached_locked(r)
    if heavy != cursor["heavy"]:
        event = ("state", _room_view_locked(r))
    else:
        now = r.get("now") if isinstance(r.get("now"), dict) else {}
        event = ("tick", {"rev": r["rev"], "age": _room_age_locked(r),
                          "position": now.get("position"), "duration": now.get("duration"),
                          "paused": bool(now.get("paused", False)), "score": now.get("score")})
    return [event], {**cursor, "rev": r["rev"], "heavy": heavy}


def _room_put_song(room, song_rev, song_id, doc) -> dict:
    """The host publishes the prepared lyric document for the song it is playing (P9).
    One document per room, last write wins; it dies with the room."""
    code = _norm_room(room)
    if not code:
        return {"ok": False, "error": "no-room"}
    try:
        rev = int(song_rev)
    except (TypeError, ValueError):
        return {"ok": False, "error": "songRev"}
    if rev < 0 or isinstance(song_rev, bool):
        return {"ok": False, "error": "songRev"}
    if doc is not None and not isinstance(doc, dict):
        return {"ok": False, "error": "doc"}
    with _remote_cond:
        _gc_rooms_locked()
        r = _room_live_locked(code)
        if r is None:
            return {"ok": False, "error": "no-room"}
        r["song"] = {"songRev": rev, "id": str(song_id or "")[:512], "doc": doc}
        _remote_cond.notify_all()
        return {"ok": True, "songRev": rev}


def _room_get_song(code) -> dict:
    """GET /api/remote/song: the room's published document, or an empty one (songRev 0)."""
    room = _norm_room(code)
    if not room:
        return {"ok": False, "error": "no-room"}
    with _remote_lock:
        _gc_rooms_locked()
        r = _room_live_locked(room)
        if r is None:
            return {"ok": False, "error": "no-room"}
        song = r.get("song")
        if not song:
            return {"ok": True, "songRev": 0, "id": "", "doc": None}
        return {"ok": True, "songRev": song["songRev"], "id": song["id"], "doc": song["doc"]}


# ---------------------------------------------------------------------------
# The phone's Host tab — admin unlock (Rae, 2026-11-30; CLAUDE.md §5.59).
# ---------------------------------------------------------------------------
# A phone that types the secret NAME is asked for the PASSWORD; with both right it gets a token
# bound to that one room, and with the token it may (a) read the room's settings document — the
# TV's ⚙ panel as data, published by the host — and (b) send `admin` commands, which the host
# applies through its own panel controls (settings-ui.js remoteApply, the second gate).
# Neither secret is stored anywhere: DATA_DIR/remote-admin.json holds two PBKDF2 hashes
# (tools/remote_admin.py writes it; no file → admin is off and nobody is ever asked).
# Tokens live in memory only (a restart locks every phone) and travel in the X-Karaeoke-Admin
# header, never in a URL: request lines are logged, headers are not.
ADMIN_TOKEN_IDLE = 12 * 3600      # secs a token lives after its last use
ADMIN_TOKENS_MAX = 64             # the oldest is dropped past this
ADMIN_FAIL_MAX = 5                # wrong logins per client per window, then 429
ADMIN_FAIL_WINDOW = 600.0         # secs
ADMIN_HELLO_MAX = 30              # name checks per client per window (each costs one hash)
ADMIN_HELLO_WINDOW = 60.0
ADMIN_DOC_MAX = 256_000           # bytes of a POST /api/remote/admin/doc body
_ADMIN_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
_admin_lock = threading.Lock()
_admin_tokens: dict = {}          # token -> {"room": code, "seen": time.time()}
_admin_fails: dict = {}           # client -> [window start, wrong logins]
_admin_hello_rate: dict = {}      # client -> [window start, name checks]
_admin_file_cache: list = [None, None]   # [(path, mtime_ns, size), record-or-None]
# PBKDF2 at 600k rounds is ~0.3 s of one core: two at a time at most, whoever is asking.
_admin_hash_gate = threading.BoundedSemaphore(2)


def _admin_record():
    """The stored hashes, or None (no file / not a valid one). Re-read when the file changes,
    so `remote_admin.py set` takes effect without a restart."""
    path = remote_admin.secrets_path(_host.DATA_DIR)
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    with _admin_lock:
        if _admin_file_cache[0] == key:
            return _admin_file_cache[1]
    record = remote_admin.load(path) if key[1] is not None else None
    with _admin_lock:
        _admin_file_cache[0], _admin_file_cache[1] = key, record
    return record


def _admin_window_take(table, client, limit, window) -> bool:
    """One use of a per-client budget; False when it is spent. Call holding the lock that guards
    `table` (_admin_lock for the admin tables, _unplayable_lock for the unplayable reports)."""
    now = time.time()
    start, count = table.get(client, [now, 0])
    if now - start >= window:
        start, count = now, 0
    if count >= limit:
        table[client] = [start, count]
        return False
    table[client] = [start, count + 1]
    if len(table) > 512:   # bound the table; stale windows are worthless anyway
        for k in [k for k, v in table.items() if now - v[0] >= window]:
            table.pop(k, None)
    return True


def _admin_locked_for(client) -> int:
    """Seconds until this client may try a login again; 0 when it may now."""
    with _admin_lock:
        start, count = _admin_fails.get(client, [0.0, 0])
        left = ADMIN_FAIL_WINDOW - (time.time() - start)
        return int(left) + 1 if count >= ADMIN_FAIL_MAX and left > 0 else 0


def _admin_room_live(room) -> bool:
    with _remote_lock:
        _gc_rooms_locked()
        return _room_live_locked(room) is not None


def _admin_hash_check(secret, encoded) -> bool:
    with _admin_hash_gate:
        return remote_admin.verify_secret(secret, encoded)


def _admin_hello(room, name, client) -> tuple:
    """(body, status) for POST /api/remote/admin/hello: is `name` the secret name?

    Not counted as a failure (every guest's name passes through here), but rate-limited, because
    each check costs one slow hash. With no admin file it answers at once and hashes nothing."""
    code = _norm_room(room)
    if not code or not _admin_room_live(code):
        return {"ok": False, "error": "no-room"}, 403
    record = _admin_record()
    if record is None or not isinstance(name, str):
        return {"ok": True, "admin": False}, 200
    with _admin_lock:
        if not _admin_window_take(_admin_hello_rate, client, ADMIN_HELLO_MAX, ADMIN_HELLO_WINDOW):
            return {"ok": False, "error": "busy"}, 429
    norm = remote_admin.norm_name(name)
    ok = bool(norm) and _admin_hash_check(norm, record["name"])
    return {"ok": True, "admin": ok}, 200


def _admin_login(room, name, password, client) -> tuple:
    """(body, status) for POST /api/remote/admin/login: both secrets → a token for `room`."""
    code = _norm_room(room)
    if not code or not _admin_room_live(code):
        return {"ok": False, "error": "no-room"}, 403
    record = _admin_record()
    if record is None:
        return {"ok": False, "error": "off"}, 404
    wait = _admin_locked_for(client)
    if wait:
        return {"ok": False, "error": "locked", "retryIn": wait}, 429
    name_n = remote_admin.norm_name(name) if isinstance(name, str) else ""
    pw = password if isinstance(password, str) else ""
    # Both hashes always run: how long a refusal takes must not say which secret was wrong.
    name_ok = _admin_hash_check(name_n or "-", record["name"]) and bool(name_n)
    pw_ok = _admin_hash_check(pw or "-", record["password"]) and bool(pw)
    if not (name_ok and pw_ok):
        with _admin_lock:
            now = time.time()
            start, count = _admin_fails.get(client, [now, 0])
            if now - start >= ADMIN_FAIL_WINDOW:
                start, count = now, 0
            _admin_fails[client] = [start, count + 1]
            left = max(0, ADMIN_FAIL_MAX - count - 1)
        return {"ok": False, "error": "denied", "left": left}, 401
    token = secrets.token_urlsafe(32)
    with _admin_lock:
        _admin_fails.pop(client, None)
        _admin_tokens[token] = {"room": code, "seen": time.time()}
        if len(_admin_tokens) > ADMIN_TOKENS_MAX:
            for old in sorted(_admin_tokens, key=lambda t: _admin_tokens[t]["seen"])[:-ADMIN_TOKENS_MAX]:
                del _admin_tokens[old]
    return {"ok": True, "token": token, "idle": ADMIN_TOKEN_IDLE}, 200


def _admin_token_ok(token, room) -> bool:
    """Is `token` a live admin token for `room`? A use keeps it alive (idle expiry)."""
    code = _norm_room(room)
    if not code or not isinstance(token, str) or not _ADMIN_TOKEN_RE.match(token):
        return False
    with _admin_lock:
        t = _admin_tokens.get(token)
        now = time.time()
        if not t or now - t["seen"] > ADMIN_TOKEN_IDLE:
            _admin_tokens.pop(token, None)
            return False
        if not hmac.compare_digest(t["room"], code):
            return False
        t["seen"] = now
        return True


def _admin_logout(token) -> None:
    if isinstance(token, str):
        with _admin_lock:
            _admin_tokens.pop(token, None)


def _room_put_admin(room, doc) -> dict:
    """The host publishes its settings document (settings-ui.js remoteDescribe). One per room,
    last write wins; `adminRev` in the room view tells a Host tab to fetch it again."""
    code = _norm_room(room)
    if not code:
        return {"ok": False, "error": "no-room"}
    if not isinstance(doc, dict):
        return {"ok": False, "error": "doc"}
    with _remote_cond:
        _gc_rooms_locked()
        r = _room_live_locked(code)
        if r is None:
            return {"ok": False, "error": "no-room"}
        r["adminRev"] = int(r.get("adminRev", 0)) + 1
        r["admin"] = doc
        r["rev"] += 1                # the guests' views carry adminRev: wake their streams
        _remote_cond.notify_all()
        return {"ok": True, "adminRev": r["adminRev"]}


def _room_get_admin(code) -> dict:
    """GET /api/remote/admin/doc: the room's settings document (the caller checked the token)."""
    room = _norm_room(code)
    with _remote_lock:
        _gc_rooms_locked()
        r = _room_live_locked(room) if room else None
        if r is None:
            return {"ok": False, "error": "no-room"}
        return {"ok": True, "adminRev": r.get("adminRev", 0), "doc": r.get("admin")}


class _SseSlot:
    """One open event stream. `closed` flips when a newer stream with the same (room, role,
    cid) replaces it — the old loop notices on its next wake and ends."""
    __slots__ = ("room", "role", "cid", "closed")

    def __init__(self, room, role, cid):
        self.room, self.role, self.cid, self.closed = room, role, cid, False


def _sse_slot_acquire(room, role, cid):
    """A slot for a new stream, or None when a cap is reached. A tab reconnecting with its own
    cid replaces its old slot (never refused, even at the cap): a half-open socket from a
    phone that dropped off Wi-Fi must not lock that same phone out."""
    key = (room, role, cid)
    with _remote_cond:
        old = _sse_slots.get(key)
        if old is None:
            in_room = sum(1 for k in _sse_slots if k[0] == room)
            if in_room >= SSE_MAX_PER_ROOM or len(_sse_slots) >= SSE_MAX_TOTAL:
                return None
        slot = _sse_slots[key] = _SseSlot(room, role, cid)
        if old is not None:
            old.closed = True
            _remote_cond.notify_all()   # the old loop may be parked in wait()
        return slot


def _sse_slot_release(slot) -> None:
    """Free a stream's slot. Idempotent; a replaced slot never frees its successor."""
    with _remote_cond:
        key = (slot.room, slot.role, slot.cid)
        if _sse_slots.get(key) is slot:
            del _sse_slots[key]
        slot.closed = True


def _sse_counts() -> tuple:
    """(open event streams, live rooms) — for /api/remote/info."""
    with _remote_lock:
        cutoff = int(time.time()) - ROOM_TTL
        return len(_sse_slots), sum(1 for r in _rooms.values() if r["ts"] >= cutoff)


def _sse_frame(name, data) -> str:
    # json.dumps never emits a raw newline, so one `data:` line always holds the payload.
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


_SSE_HB = "event: hb\ndata: {}\n\n"       # a NAMED event: EventSource never surfaces comments
_SSE_GONE = 'event: gone\ndata: {"error":"no-room"}\n\n'


def _sse_serve(slot, code, role, write, peer_closed=lambda: False) -> None:
    """Run one event stream until the room dies, the slot is replaced, the stream reaches
    SSE_MAX_AGE, or the client goes away. `write(str)` sends bytes; it raises OSError on a
    dead socket. `peer_closed()` answers, without blocking, whether the client hung up.
    Always releases the slot.

    The poll and the wait share ONE hold of the lock, so a notify_all() that fires while this
    thread is writing (lock released) is never lost: the next poll sees the change before the
    thread would wait. No I/O happens under the lock.

    A closed tab must free its slot at once, not when a later write fails: the first write
    after the client's FIN usually lands in the kernel buffer, so that takes one or two whole
    heartbeats, and a party reloading phones would fill SSE_MAX_PER_ROOM with dead streams.
    So the wait is capped at SSE_PEER_CHECK and `peer_closed()` is asked on every pass,
    before anything is written. A HALF-OPEN socket (a phone that left Wi-Fi without a FIN)
    cannot be seen this way: writes keep succeeding into the buffer, and SSE_MAX_AGE is what
    ends that stream.
    """
    try:
        write("retry: 2000\n\n")
        cursor = {"rev": -1, "heavy": "", "seq": 0}
        last_write = time.monotonic()
        deadline = last_write + SSE_MAX_AGE
        while not slot.closed:
            with _remote_cond:
                res = _room_poll(code, role, cursor)
                if res is not None and not res[0] and not slot.closed:
                    now = time.monotonic()
                    # Wake for the next heartbeat, the deadline or the next peer check,
                    # whichever is first, so a spurious wake never pushes the heartbeat out
                    # by a whole period and a closed client is noticed within a second.
                    _remote_cond.wait(timeout=max(0.0, min(SSE_HEARTBEAT - (now - last_write),
                                                           deadline - now, SSE_PEER_CHECK)))
                    res = _room_poll(code, role, cursor)
            if slot.closed:
                break                                   # replaced by the same tab
            if peer_closed():
                break                                   # the client hung up: free the slot now
            if res is None:                             # the room died
                write(_SSE_GONE)
                break
            events, cursor = res
            if events:
                write("".join(_sse_frame(name, data) for name, data in events))
                last_write = time.monotonic()
            elif time.monotonic() - last_write >= SSE_HEARTBEAT:
                write(_SSE_HB)
                last_write = time.monotonic()
            if time.monotonic() >= deadline:
                break                                   # the client reconnects via retry
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass                                            # the client went away
    finally:
        _sse_slot_release(slot)


# The compact phone catalogue: one row per song in the host's catalog.songs order, the
# repeated strings (source tag, kind, language) as dictionary indices, gzip on the wire.
# Made from DATA_DIR/song-catalog.json (_compact_song_rows, song packs M5). Since M7 a grouped
# (phase 2) catalogue also carries its songs — the copies of one song, as row indices — and
# its artists, so the phone lists songs as the TV does ("songs", "song_cols", "artists").
# The library's songbooks (the catalog's "songbooks" entry, its "books" list) ride along as
# "songbooks": the screen names and number digits of every tag the dictionary meets.
_COMPACT_SOURCES = ("",)           # every other tag is appended as it is met
_COMPACT_KINDS = ("midi", "video", "audio")
_COMPACT_COLS = ("code", "name", "artist", "source", "kind", "lang")
_COMPACT_SONG_COLS = ("title", "artist", "version", "show", "family", "artists", "featured",
                      "keywords", "copies")
_COMPACT_SONG_TEXT = ("title", "artist", "version", "show", "family")
_compact_lock = threading.Lock()   # one build at a time: two phones must not both parse 24 MB
_compact_cache = None              # (file key, identity body, gzip body, etag)


def _compact_song_file(f) -> bool:
    """Is this song-catalog.json "files" entry a song the host lists? catalog.js fileRecord() skips
    exactly the same entries (not an object, a kind it does not play, no filename), so row i
    stays the host's catalog.songs[i]."""
    return (isinstance(f, dict) and f.get("kind") in _COMPACT_KINDS
            and isinstance(f.get("filename"), str) and f["filename"] != "")


def _compact_song_rows(doc) -> dict:
    """Pure: the compact body without "rev", from a song-catalog.json document (song packs M5).
    Rows in doc["files"] order, one per entry catalog.js load() makes a record of, each
    [code ("" for none), name, artistName, sourceIdx, kindIdx, langIdx] with the dictionaries of
    format v1, so compact-catalog.js decodes it unchanged. A document that is not one (None when
    the file is missing or unreadable) gives the body of an empty library.

    M7: when doc["songs"] is a list (phase 2) the body also has "song_cols", "songs" and
    "artists" (_compact_songs); otherwise none of the three, so a phase-1 body is exactly the
    body of before. "v" stays 1: a phone from before M7 ignores the keys it does not know."""
    sources = list(_COMPACT_SOURCES)
    src_ix = {s: i for i, s in enumerate(sources)}
    langs = [""]
    lang_ix = {"": 0}
    rows = []
    row_of = {}                       # index in doc["files"] -> its row (the songs' copies)
    files = doc.get("files") if isinstance(doc, dict) else None
    for fi, f in enumerate(files if isinstance(files, list) else ()):
        if not _compact_song_file(f):
            continue
        row_of[fi] = len(rows)
        src = f.get("source")
        src = src if isinstance(src, str) else ""
        si = src_ix.get(src)
        if si is None:                # a tag not met yet: append it
            si = src_ix[src] = len(sources)
            sources.append(src)
        lang = f.get("langName")
        lang = lang if isinstance(lang, str) else ""
        li = lang_ix.get(lang)
        if li is None:
            li = lang_ix[lang] = len(langs)
            langs.append(lang)
        code = f.get("code")
        name = f.get("name")
        artist = f.get("artistName")
        rows.append(["" if code is None else code,
                     "" if name is None else str(name),
                     "" if artist is None else str(artist),
                     si, _COMPACT_KINDS.index(f["kind"]), li])
    body = {"v": 1, "sources": sources, "kinds": list(_COMPACT_KINDS), "langs": langs,
            "cols": list(_COMPACT_COLS), "rows": rows}
    entry = doc.get("songbooks") if isinstance(doc, dict) else None
    if isinstance(entry, dict) and isinstance(entry.get("books"), list):
        body["songbooks"] = entry["books"]
    if isinstance(doc, dict) and isinstance(doc.get("songs"), list):
        body.update(_compact_songs(doc["songs"], doc.get("artists"), row_of))
    return body


def _compact_int_refs(refs, limit=None) -> list:
    """The ints >= 0 of refs (and < limit when given), in order; anything else is skipped (a
    bool is not an int here: JSON true is no index)."""
    if not isinstance(refs, list):
        return []
    return [r for r in refs if type(r) is int and r >= 0 and (limit is None or r < limit)]


def _compact_text(v) -> str:
    """A song's text field as song-groups.js reads it: a string as is, none as "", else str()."""
    return v if isinstance(v, str) else "" if v is None else str(v)


def _compact_songs(songs: list, artists, row_of: dict) -> dict:
    """Pure: the songs part of the compact body (M7) — {"song_cols", "songs", "artists"}.
    One row per song, in the document's order, of the columns _COMPACT_SONG_COLS:
      title, artist, version, show, family   text ("" when missing; not a string -> str())
      artists, featured   indexes into "artists" (= the document's, same order): ints in range
      keywords            the song's keywords (strings; empty or other values skipped)
      copies              ROW indexes: each copy (a "files" index) mapped to its row, in the
                          document's ranked order (copies[0] plays first); a copy that is no row
                          (an entry the host does not list, a bad ref) is dropped
    A song that is not an object, or is left with no copy, is OMITTED: the host's
    song-groups.js buildGroups() drops the same songs (it keeps only songs with a record), so
    the phone's songs are the host's, in the same order. "artists" keeps every position of the
    document's list as [key, name] (a malformed entry -> ["", ""]) so the indexes stay valid;
    the spellings are left out (the phone matches artist names only)."""
    artist_rows = []
    for a in artists if isinstance(artists, list) else ():
        if isinstance(a, dict):
            artist_rows.append([_compact_text(a.get("key")), _compact_text(a.get("name"))])
        else:
            artist_rows.append(["", ""])
    n_artists = len(artist_rows)
    out = []
    for s in songs:
        if not isinstance(s, dict):
            continue
        copies = [row_of[c] for c in _compact_int_refs(s.get("copies")) if c in row_of]
        if not copies:
            continue
        keywords = s.get("keywords")
        out.append([_compact_text(s.get(k)) for k in _COMPACT_SONG_TEXT]
                   + [_compact_int_refs(s.get("artists"), n_artists),
                      _compact_int_refs(s.get("featured"), n_artists),
                      [k for k in keywords if isinstance(k, str) and k] if isinstance(keywords, list) else [],
                      copies])
    return {"song_cols": list(_COMPACT_SONG_COLS), "songs": out, "artists": artist_rows}


def _load_song_catalog_doc(path):
    """song-catalog.json parsed, or None when it is missing or cannot be read."""
    try:
        with open(path, "rb") as fh:
            return json.loads(fh.read())
    except (OSError, ValueError, RecursionError):
        return None


def _compact_file_key(path):
    try:
        st = os.stat(path)
    except OSError:
        return (path, None, None)
    return (path, st.st_mtime_ns, st.st_size)


def _compact_catalog() -> tuple:
    """(identity_body, gzip_body, etag) for GET /api/catalog/compact, cached until
    DATA_DIR/song-catalog.json changes (size + mtime_ns). The ETag hashes the body, so an
    unchanged library keeps its ETag across restarts and a phone's cached copy stays valid.
    The catalog's phase 1 -> 2 rewrite changes no row but adds the songs (M7), so the body and
    its ETag change then: a phone that loaded phase 1 downloads the list once more and gets
    the songs; phase 2 rewrites of an unchanged library keep the ETag."""
    global _compact_cache
    path = library_api._song_catalog_path()
    key = _compact_file_key(path)
    cached = _compact_cache
    if cached is not None and cached[0] == key:
        return cached[1:]
    with _compact_lock:
        key = _compact_file_key(path)                       # another thread may have built it
        cached = _compact_cache
        if cached is not None and cached[0] == key:
            return cached[1:]
        body = _compact_song_rows(_load_song_catalog_doc(path))
        version = body.pop("v")
        try:
            rest = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except UnicodeEncodeError:   # a lone surrogate in a name: fall back to \u escapes
            rest = json.dumps(body, separators=(",", ":")).encode("ascii")
        rev = hashlib.sha1(b"%d\n" % version + rest).hexdigest()[:16]
        # Splice "v" and "rev" in front rather than serialising a multi-MB body twice.
        identity = b'{"v":%d,"rev":"%s",' % (version, rev.encode("ascii")) + rest[1:]
        gz = gzip.compress(identity, compresslevel=6, mtime=0)
        _compact_cache = (key, identity, gz, f'"{rev}"')
        return _compact_cache[1:]


def _accepts_gzip(header) -> bool:
    """True when Accept-Encoding allows gzip (an explicit q=0 refuses it)."""
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() not in ("gzip", "*"):
            continue
        q = 1.0
        for p in params.split(";"):
            k, _, v = p.strip().partition("=")
            if k.strip().lower() == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if q > 0:
            return True
    return False


def _etag_matches(header, etag) -> bool:
    """If-None-Match comparison (weak, as RFC 9110 requires for this header)."""
    for tag in (header or "").split(","):
        tag = tag.strip()
        if tag == "*" or (tag[2:] if tag.startswith("W/") else tag) == etag:
            return True
    return False
