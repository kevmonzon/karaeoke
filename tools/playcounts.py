"""
playcounts.py — play counts, and the song files that did not play in the app (unplayable.json).

Split out of serve.py with the code unchanged. PLAYCOUNTS_PATH and DATA_DIR are read from serve
at call time. serve._flush_playcounts delegates to _flush_playcounts here. Stdlib plus the
sibling relay (its rate-window helper) and library_api (the song index) modules.
"""

from __future__ import annotations

import json
import library_api
import os
import re
import relay
import sys
import tempfile
import threading
import time

_host = None   # the serve module, bound by serve.py at import: the shared settings are read from it
               # at call time, so anything set on serve (DATA_DIR, in the tests) is seen here too.


def bind(host) -> None:
    global _host
    _host = host


# ---------------------------------------------------------------------------
# Play counts — how many times each song was played (recorded only; nothing shows them yet)
# ---------------------------------------------------------------------------
# The client (src/js/play-counts.js) decides WHEN a play counts (30 s of real playback or a
# natural end, once per song start) and POSTs the song id once. The server only counts.
#
# The file and GET /api/playcounts share one shape:
#     {"v": 1, "songs": {"<song id>": {"n": <plays>, "last": "<ISO-8601 UTC of the last play>"}}}
# Loaded lazily on the first read or play, then kept in memory. Writes are DEBOUNCED: a play
# marks the table dirty and one timer writes it PLAYCOUNTS_FLUSH_SEC later, so a burst of POSTs
# costs one write — not one rewrite of a growing file per request, which is quadratic, and this
# endpoint is as unauthenticated as every other one here. main() flushes on a normal shutdown;
# under Docker, `docker stop` grants a 10 s SIGTERM grace, longer than the delay.
PLAYCOUNTS_VERSION = 1
PLAYCOUNTS_MAX_IDS = 500_000      # distinct ids kept (the library is ~124k); a new id past it → 507
PLAYCOUNTS_ID_MAX = 300           # characters in one song id
PLAYCOUNTS_FLUSH_SEC = 2.0        # debounce between a play and the write that keeps it
# "<kind>:<rest>": midi:<filename>, video:<filename>, audio:<filename> (the kind and the song
# file's normalised name, src/js/catalog.js), youtube:<videoId> — and any id saved before song
# packs, kept as it was. The kind is checked for SHAPE, not against a list, so a new kind of song
# needs no server change.
_SONG_ID_RE = re.compile(r"[a-z][a-z0-9_-]{0,23}:.+", re.DOTALL)
# Control characters (C0, DEL, C1) and lone surrogates. json.loads happily returns "\ud800", and
# one such id kept in the table would make EVERY later write fail to encode as UTF-8.
_SONG_ID_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")

_pc_lock = threading.Lock()        # guards the table and the flags below
_pc_write_lock = threading.Lock()  # one writer at a time; always taken BEFORE _pc_lock
# id → {"n", "last"}. An entry is REPLACED on every play, never mutated, so a shallow copy of the
# dict is a consistent snapshot that can be serialised after _pc_lock is released.
_pc_songs: dict = {}
_pc_loaded = False
_pc_dirty = False
_pc_set_aside = False              # the file on disk was unreadable: keep a copy before overwriting
_pc_timer = None


def _valid_song_id(value) -> bool:
    """A song id as the client builds it: a string of 1–PLAYCOUNTS_ID_MAX characters shaped
    "<kind>:<rest>" with a non-empty rest, and no control characters (§5.22: untrusted input)."""
    return (isinstance(value, str) and 0 < len(value) <= PLAYCOUNTS_ID_MAX
            and _SONG_ID_RE.fullmatch(value) is not None
            and _SONG_ID_BAD_CHARS.search(value) is None)


def _utc_now_iso() -> str:
    # gmtime(time.time()), not a bare gmtime(): a test's patched clock then shows up here too.
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))


def _pc_load_locked() -> None:
    """Read playcounts.json once; the caller holds _pc_lock.

    A missing file is an empty table. An unreadable or malformed one reads as empty too (the
    app must keep working), but a read never touches it: the first write after a play renames
    it to playcounts.json.corrupt (one copy kept) so a hand repair stays possible. Inside a
    well-formed file, an entry without a valid id and a positive count is dropped on its own.
    """
    global _pc_songs, _pc_loaded, _pc_set_aside
    if _pc_loaded:
        return
    _pc_loaded = True
    _pc_songs = {}
    try:
        with open(_host.PLAYCOUNTS_PATH, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError) as exc:   # ValueError: bad JSON or bad UTF-8
        _pc_set_aside = True
        print(f"  ! playcounts.json is unreadable ({exc}); counting from zero", file=sys.stderr)
        return
    songs = doc.get("songs") if isinstance(doc, dict) and doc.get("v") == PLAYCOUNTS_VERSION else None
    if not isinstance(songs, dict):
        _pc_set_aside = True
        print("  ! playcounts.json is not a v1 play-count file; counting from zero", file=sys.stderr)
        return
    for sid, entry in songs.items():
        if not (_valid_song_id(sid) and isinstance(entry, dict)):
            continue
        n = entry.get("n")
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            continue
        last = entry.get("last")
        _pc_songs[sid] = {"n": n, "last": last if isinstance(last, str) else ""}


def _pc_schedule_locked() -> None:
    global _pc_timer
    if _pc_timer is None:
        _pc_timer = threading.Timer(PLAYCOUNTS_FLUSH_SEC, _flush_playcounts)
        _pc_timer.daemon = True    # never holds the process open; main() flushes on the way out
        _pc_timer.start()


def _record_play(song_id: str):
    """Count one play of an id that passed _valid_song_id. Returns the new count, or None when
    the table is full and the id is new — ids already in it keep counting."""
    global _pc_dirty
    with _pc_lock:
        _pc_load_locked()
        entry = _pc_songs.get(song_id)
        if entry is None and len(_pc_songs) >= PLAYCOUNTS_MAX_IDS:
            return None
        n = (entry["n"] if entry else 0) + 1
        _pc_songs[song_id] = {"n": n, "last": _utc_now_iso()}
        _pc_dirty = True
        _pc_schedule_locked()
        return n


def _playcounts_doc() -> dict:
    """The GET /api/playcounts body: the same document as the file."""
    with _pc_lock:
        _pc_load_locked()
        songs = dict(_pc_songs)
    return {"v": PLAYCOUNTS_VERSION, "songs": songs}


# ---------------------------------------------------------------------------
# Song files that did not play in the app (Rae, 2026-11-30 — CLAUDE.md §5.60).
# ---------------------------------------------------------------------------
# When a copy fails, the host plays the song's next copy and — when the FILE is at fault (the synth
# refused it, it would not decode, it is gone) — reports it: POST /api/unplayable {filename, kind,
# reason}. The list lives in DATA_DIR/unplayable.json for Rae to review and remove later; nothing
# in the app reads it back. Only names the song index knows are kept (no junk from the network).
UNPLAYABLE_FILE = "unplayable.json"
UNPLAYABLE_VERSION = 1
UNPLAYABLE_MAX = 5000             # files kept; a new one past it → 507
UNPLAYABLE_REASON_MAX = 200       # characters of the reason (src/js/unplayable.js sends no more)
UNPLAYABLE_RATE_MAX = 30          # reports per client per window
UNPLAYABLE_RATE_WINDOW = 60.0
UNPLAYABLE_KINDS = ("midi", "audio", "video")
_unplayable_lock = threading.Lock()
_unplayable_rate: dict = {}       # client -> [window start, reports]
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def _unplayable_path() -> str:
    return os.path.join(_host.DATA_DIR, UNPLAYABLE_FILE)   # at call time: the tests move DATA_DIR


def _unplayable_load_locked() -> dict:
    """The list as stored, or an empty one. A file that is not a v1 list is set aside once
    (unplayable.json.corrupt), so a hand-edit never loses the reports that follow."""
    path = _unplayable_path()
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        doc = None
    files = doc.get("files") if isinstance(doc, dict) and doc.get("v") == UNPLAYABLE_VERSION else None
    if not isinstance(files, dict):
        try:
            os.replace(path, path + ".corrupt")
            print(f"  ! {UNPLAYABLE_FILE} was not a v1 list; set aside as {UNPLAYABLE_FILE}.corrupt", file=sys.stderr)
        except OSError:
            pass
        return {}
    return {k: v for k, v in files.items() if isinstance(k, str) and isinstance(v, dict)}


def _record_unplayable(filename, kind, reason, client) -> tuple:
    """(body, status) for POST /api/unplayable."""
    if not isinstance(filename, str) or not filename or len(filename) > 512 or _CONTROL_CHARS_RE.search(filename):
        return {"ok": False, "error": "bad filename"}, 400
    if kind not in UNPLAYABLE_KINDS:
        return {"ok": False, "error": "bad kind"}, 400
    reason = _CONTROL_CHARS_RE.sub(" ", reason if isinstance(reason, str) else "").strip()[:UNPLAYABLE_REASON_MAX]
    entry = library_api._song_index().lookup(filename)
    if entry is None:
        return {"ok": False, "error": "not in the library"}, 404
    name = entry.filename                      # the library's own spelling of the name
    with _unplayable_lock:
        if not relay._admin_window_take(_unplayable_rate, client, UNPLAYABLE_RATE_MAX, UNPLAYABLE_RATE_WINDOW):
            return {"ok": False, "error": "too many reports"}, 429
        files = _unplayable_load_locked()
        old = files.get(name)
        if old is None and len(files) >= UNPLAYABLE_MAX:
            return {"ok": False, "error": "list full"}, 507
        now = _utc_now_iso()
        n = old.get("n") if isinstance(old, dict) else 0
        n = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
        files[name] = {"kind": kind, "reason": reason, "first": (old or {}).get("first") or now, "last": now, "n": n + 1}
        os.makedirs(_host.DATA_DIR, exist_ok=True)
        write_json_atomic(_unplayable_path(), {"v": UNPLAYABLE_VERSION, "files": files}, prefix=".unplayable-")
        return {"ok": True, "n": n + 1}, 200


def _unplayable_doc() -> dict:
    """GET /api/unplayable: the list as stored."""
    with _unplayable_lock:
        return {"v": UNPLAYABLE_VERSION, "files": _unplayable_load_locked()}


def write_json_atomic(path: str, data, *, prefix: str = ".catalog-") -> None:
    """Write `data` as JSON to `path` atomically (temp file in the same dir + os.replace),
    so a reader never sees a half-written catalog."""
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _flush_playcounts() -> bool:
    """Write the table now if a play changed it (the debounce timer, shutdown, tests).

    Returns False when the write failed: the table stays dirty and the next play retries.
    """
    global _pc_dirty, _pc_timer, _pc_set_aside
    with _pc_write_lock:
        with _pc_lock:
            if _pc_timer is not None:
                _pc_timer.cancel()     # a direct call supersedes the pending timer
                _pc_timer = None
            if not _pc_dirty:
                return True
            snapshot = dict(_pc_songs)
            _pc_dirty = False
            set_aside = _pc_set_aside
        # Serialise and write OUTSIDE _pc_lock: at the cap that is about a second, and plays and
        # reads must not queue behind the disk. _pc_write_lock keeps two writers apart.
        try:
            os.makedirs(os.path.dirname(_host.PLAYCOUNTS_PATH), exist_ok=True)
            if set_aside:
                try:
                    os.replace(_host.PLAYCOUNTS_PATH, _host.PLAYCOUNTS_PATH + ".corrupt")
                except FileNotFoundError:
                    pass
                with _pc_lock:
                    _pc_set_aside = False
            write_json_atomic(_host.PLAYCOUNTS_PATH, {"v": PLAYCOUNTS_VERSION, "songs": snapshot},
                              prefix=".playcounts-")
        except Exception as exc:  # noqa: BLE001 — the timer thread has no caller to raise to
            with _pc_lock:
                _pc_dirty = True
            print(f"  ! could not write playcounts.json: {exc}", file=sys.stderr)
            return False
        return True
