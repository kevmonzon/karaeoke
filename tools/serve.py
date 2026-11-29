#!/usr/bin/env python3
"""
serve.py — run the offline Ka-Rae-oke karaoke player locally.

What it does
------------
1. First-run setup (only downloads what's missing):
     - vendors the SpessaSynth engine (ENGINE_FILES) into src/vendor/
     - fetches a free General MIDI SoundFont into data/soundfont.sf2
     - creates data/song_packs/ and data/songs/ (where the songs go) if they are missing
   and, setup or not, builds data/song-catalog.json in the background when there is none yet
   (tools/song_catalog.py; Settings → Library rebuilds it later).
2. Serves the app (src/) at the site root "/" over HTTP with:
     - Cross-Origin-Isolation headers (COOP/COEP) so SpessaSynth's
       AudioWorklet + SharedArrayBuffer path works
     - correct MIME types for .mid / .sf2 / .js (ES modules) / .wasm
3. Opens the player in your browser.

Usage
-----
    python tools/serve.py                 # setup (if needed) + serve on :52723
    python tools/serve.py --port 9000
    python tools/serve.py --no-setup      # skip the download/setup step
    python tools/serve.py --no-open       # don't auto-open the browser
    python tools/serve.py --kiosk         # kiosk host: this machine's page may POST /api/quit

Stdlib only. Python 3.8+.

Author : Elaina, the Ashen Engineer
Created: 2026-07-12
"""

from __future__ import annotations

import argparse
import functools
import gzip
import hashlib
import hmac
import http.server
import io
import ipaddress
import itertools
import json
import os
import posixpath
import re
import secrets
import select
import signal
import socket
import socketserver
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser

# Sibling modules in tools/: `python tools/serve.py` (from any cwd) puts the script's own
# directory first on sys.path, and the tests put tools/ there themselves. Top-level on purpose —
# main() chdirs into src/ later.
from song_files import IGNORE_NAMES
import song_index
import song_catalog
import songbooks
import pack
import remote_admin

HERE = os.path.dirname(os.path.abspath(__file__))   # …/tools (this script lives in tools/)
# The static app (code). Override with KARAEOKE_APP_DIR; defaults to the project root.
APP_DIR = os.path.abspath(os.environ.get("KARAEOKE_APP_DIR") or os.path.dirname(HERE))
SRC = os.path.join(APP_DIR, "src")
VENDOR = os.path.join(SRC, "vendor")

# All mutable/user data lives under DATA_DIR — mount this as a volume in Docker.
# Defaults to <project>/data; override with KARAEOKE_DATA_DIR (e.g. /data in a container).
DATA_DIR = os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(APP_DIR, "data"))
# Shared blocklist of YouTube videoIds that can't be embedded (owner-disabled / removed). Clients
# report them via POST /api/youtube-block; /api/youtube-search filters them out for EVERY user.
YOUTUBE_BLOCKLIST_PATH = os.path.join(DATA_DIR, "youtube-blocklist.json")
# How many times each song was played: POST /api/played records one, GET /api/playcounts reads all.
PLAYCOUNTS_PATH = os.path.join(DATA_DIR, "playcounts.json")

# Largest request body any endpoint here accepts. The biggest legitimate POST is a host
# snapshot carrying the queue (a few KB); the cap exists because this is one thread per
# connection, so an unbounded Content-Length is a cheap way to pin memory and threads.
MAX_POST_BYTES = 1_000_000

# Origins allowed to POST, for deployments behind a Host-rewriting reverse proxy. Empty (the
# default) means "compare Origin against the request's own Host", which is correct for direct
# LAN use and for cloudflared. Comma-separated, e.g. "https://karaoke.example.com".
ALLOWED_ORIGINS = {
    o.strip().rstrip("/") for o in (os.environ.get("KARAEOKE_ALLOWED_ORIGINS") or "").split(",") if o.strip()
}

# The default port (Rae, 2026-11-25). docker-compose publishes the same number, so every way of
# running the app answers at :52723. Changing it changes the page's ORIGIN, and the browser keeps
# localStorage (settings, queue, rankings) per origin — a new port starts those from defaults.
DEFAULT_PORT = 52723

# Kiosk quit (Rae, 2026-11-25: "the browser that will open should be closable without alt-f4 or
# ctrl-c (i only have a controller in steam deck)"). serve-lan.sh's kiosk mode starts serve.py
# with --kiosk; the page then shows an Exit button whose POST /api/quit stops this server, and the
# launcher closes the fullscreen browser once the server has exited. Only the kiosk machine's own
# page may do that: a guest on the hotspot (or through a tunnel) must not be able to end the party.
LOOPBACK_HOSTNAMES = ("localhost", "127.0.0.1", "::1")
# Headers a reverse proxy / tunnel (cloudflared, nginx) adds. Their presence means the TCP peer
# is the proxy, so a loopback peer address says nothing about who is really asking.
FORWARDING_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-IP", "Cf-Connecting-IP")


def _is_loopback_addr(host) -> bool:
    """True for 127.0.0.0/8, ::1 and ::ffff:127.x — the peer is this machine."""
    try:
        ip = ipaddress.ip_address(str(host or "").split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _host_header_name(host_header) -> str:
    """The hostname part of a Host header, lower-cased: "localhost:52723" → "localhost",
    "[::1]:52723" → "::1". Empty when there is none."""
    h = str(host_header or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end > 0 else ""
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def _is_local_request(peer, headers) -> bool:
    """Did this request come from a page on THIS machine, addressed to it as localhost?

    All three must hold: the TCP peer is loopback; the Host header names loopback (a tunnel
    forwards the public hostname, and a DNS-rebinding page carries its own name); and no proxy
    forwarding header is present (cloudflared connects from 127.0.0.1 on behalf of anyone).
    """
    if not _is_loopback_addr(peer):
        return False
    name = _host_header_name(headers.get("Host"))
    if not (name in LOOPBACK_HOSTNAMES or _is_loopback_addr(name)):
        return False
    return not any(headers.get(h) for h in FORWARDING_HEADERS)

# URL paths the server maps to DATA_DIR instead of the app tree (see Handler.translate_path).
# /bgv/ and /bgphoto/ are the stage backgrounds (M11): looping clips and a photo slideshow.
# Songs are not here: GET /song/<filename> serves them from the song index, by name.
DATA_URL_PREFIXES = ("/bgv/", "/bgphoto/")
DATA_URL_FILES = ("/soundfont.sf2",)


def _decode_url_path(url_path) -> str:
    """A request path as the stdlib's translate_path decodes it: the query and the fragment
    dropped, percent-escapes decoded (bytes that are not UTF-8 kept as surrogates)."""
    clean = url_path.split("?", 1)[0].split("#", 1)[0]
    try:
        return urllib.parse.unquote(clean, errors="surrogatepass")
    except UnicodeDecodeError:
        return urllib.parse.unquote(clean)


def _data_route(url_path):
    """Which tree a request path is served from: (route, prefix).

    Decided on the DECODED, normalised path, the one the stdlib will actually resolve, never on
    the raw URL. (Audit A1: "/bgv/%2e%2e/song_packs/p.zip" passed a raw "/bgv/" test, was then
    decoded, and its ".." resolved against DATA_DIR: the whole data folder, listings included.)

      "data"   the normalised path is inside /bgv/ or /bgphoto/, or is exactly a DATA_URL_FILES
               entry: served from DATA_DIR (prefix is "");
      "refuse" it names a data route (prefix) but its normalised path leaves it, or is the
               route's folder itself: a 404;
      "app"    anything else: the app tree, as before.

    Lexical only, on purpose: a background folder or clip that is a symlink is still followed.
    """
    decoded = _decode_url_path(url_path)
    norm = posixpath.normpath(decoded)
    if norm in DATA_URL_FILES or norm.startswith(DATA_URL_PREFIXES):
        return "data", ""
    for prefix in DATA_URL_PREFIXES:
        if decoded.startswith(prefix):
            return "refuse", prefix
    return "app", ""

# Stage background media, listed by GET /api/backgrounds (see _list_backgrounds): the files
# directly in DATA_DIR/bgv and DATA_DIR/bgphoto, plus one level of sub-folders (= categories).
BG_VIDEO_EXTS = (".mp4", ".webm", ".m4v", ".mov")
BG_PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")
BG_MAX_ITEMS = 2000           # per kind; the scan runs on every request, so it stays bounded

# --- SpessaSynth engine ---
# These 4 files are VENDORED into the repo under src/vendor/ (see src/vendor/README.md
# for provenance + licenses). They are committed to the repo and are the canonical
# runtime source; the app never depends on any remote host at runtime.
ENGINE_FILES = [
    "spessasynth_lib.js",
    "spessasynth_core.js",
    "spessasynth_processor.min.js",
    "pako.min.js",  # zlib/deflate — the compressed-MIDI payloads are raw-deflate
]

# --- Free, redistributable General MIDI SoundFont (GeneralUser GS) ---
#     Verified: raw.githubusercontent serves a valid RIFF/sfbk, ~31 MB, with CORS.
SOUNDFONT_URL = (
    "https://raw.githubusercontent.com/mrbumpy409/GeneralUser-GS/main/GeneralUser-GS.sf2"
)
SOUNDFONT_PATH = os.path.join(DATA_DIR, "soundfont.sf2")

# --- QR encoder (qrcode-generator 1.4.4, MIT) — vendored; fallback-fetched if missing ---
#     UMD (~57 KB) exposing window.qrcode; renders the phone-remote QR on the queue panel.
#     Committed alongside the engine; this download only restores it if it's absent.
QRCODE_URL = "https://cdn.jsdelivr.net/npm/qrcode-generator@1.4.4/qrcode.js"
QRCODE_PATH = os.path.join(VENDOR, "qrcode.min.js")

USER_AGENT = "karaeoke-offline-setup/1.0"

# A browser-like UA for the /api/youtube-search scrape. YouTube serves stripped-down /
# consent-wall HTML to non-browser agents (our setup UA gets degraded markup that lacks
# ytInitialData), so the search endpoint impersonates a desktop Chrome.
YT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
def _download(url: str, dest: str, label: str) -> bool:
    tmp = dest + ".part"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=120) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            with open(tmp, "wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
                    if total:
                        pct = got * 100 // total
                        print(f"\r    {label}: {pct:3d}%  ({got:,}/{total:,} bytes)", end="")
                    else:
                        print(f"\r    {label}: {got:,} bytes", end="")
        print()
        os.replace(tmp, dest)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"\n    ! failed: {exc}", file=sys.stderr)
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def _valid_soundfont(path: str) -> bool:
    try:
        if os.path.getsize(path) < 1_000_000:  # a real GM sf2 is many MB
            return False
        with open(path, "rb") as fh:
            head = fh.read(12)
        return head[0:4] == b"RIFF" and head[8:12] == b"sfbk"
    except OSError:
        return False


def setup() -> None:
    os.makedirs(VENDOR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    # Where the songs go: song packs (read in place) and your own files. A missing folder reads
    # as an empty one (song_index), so this only shows where to put them.
    os.makedirs(os.path.join(DATA_DIR, song_index.PACK_DIR), exist_ok=True)    # song_packs/
    os.makedirs(os.path.join(DATA_DIR, song_index.SONGS_DIR), exist_ok=True)   # songs/

    # 1) engine files (vendored + committed; warn if a checkout is somehow missing them)
    missing = [f for f in ENGINE_FILES if not os.path.exists(os.path.join(VENDOR, f))]
    if missing:
        print("SpessaSynth engine missing from src/vendor/:")
        for f in missing:
            print(f"    !! {f} — restore it from src/vendor/ (see src/vendor/README.md).")
        print("    The player needs these files to synthesize audio.")
    else:
        print("SpessaSynth engine: vendored ✓")

    # 1b) QR encoder (fetched if missing — draws the phone-remote QR; the remote is on by default)
    if os.path.exists(QRCODE_PATH) and os.path.getsize(QRCODE_PATH) > 1000:
        print("QR encoder: vendored ✓")
    else:
        print("Fetching the QR encoder (qrcode-generator, MIT, ~57 KB):")
        if _download(QRCODE_URL, QRCODE_PATH, "qrcode.min.js"):
            print("    QR encoder ready ✓")
        else:
            print("    !! QR encoder unavailable — the phone-remote QR won't render "
                  "(the remote still works: phones type the address Settings shows).")

    # 2) soundfont
    if _valid_soundfont(SOUNDFONT_PATH):
        print("SoundFont: present ✓")
    else:
        print("Fetching a free General MIDI SoundFont (GeneralUser GS, ~31 MB):")
        ok = _download(SOUNDFONT_URL, SOUNDFONT_PATH, "GeneralUser-GS.sf2")
        if ok and _valid_soundfont(SOUNDFONT_PATH):
            print("    SoundFont ready ✓")
        else:
            print(
                "    !! SoundFont unavailable. Drop any General MIDI .sf2 at:\n"
                f"       {SOUNDFONT_PATH}\n"
                "    (playback will be silent until a soundfont is present)."
            )
    print()


# ---------------------------------------------------------------------------
# Shared YouTube embed blocklist — reported by clients, filtered for everyone
# ---------------------------------------------------------------------------
_yt_blocklist: set[str] = set()
_yt_blocklist_lock = threading.Lock()
# A YouTube video id. Always test it with fullmatch: with match, "$" also matches before a
# trailing newline, so "abcdefghijk\n" passed (audit A13).
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_BLOCKLIST_MAX = 100_000                       # sanity cap so the file can't grow unbounded


def _load_yt_blocklist() -> None:
    global _yt_blocklist
    try:
        with open(YOUTUBE_BLOCKLIST_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            _yt_blocklist = {x for x in data if isinstance(x, str) and _YT_ID_RE.fullmatch(x)}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        _yt_blocklist = set()


def _save_yt_blocklist() -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = YOUTUBE_BLOCKLIST_PATH + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sorted(_yt_blocklist), fh)
        os.replace(tmp, YOUTUBE_BLOCKLIST_PATH)
    except OSError as exc:  # noqa: BLE001
        print(f"  ! could not write youtube-blocklist.json: {exc}", file=sys.stderr)


# Per-IP rate limit on block reports. The endpoint is unauthenticated by design (self-hosted
# trust model), but a blocked id is PERSISTENT and shared with every user of the deployment,
# with no un-block UI — so an unthrottled reporter can quietly censor real karaoke videos for
# the whole house. A generous bucket still stops a script; a real client reports one id at a
# time when a video actually fails to embed.
_yt_block_rate: dict[str, list] = {}
YT_BLOCK_RATE_MAX = 30      # reports per window, per client
YT_BLOCK_RATE_WINDOW = 60.0  # seconds


def _yt_block_allowed(client: str) -> bool:
    """Token-bucket check for one block reporter. Call under no lock; takes its own."""
    now = time.time()
    with _yt_blocklist_lock:
        start, count = _yt_block_rate.get(client, [now, 0])
        if now - start >= YT_BLOCK_RATE_WINDOW:
            start, count = now, 0
        if count >= YT_BLOCK_RATE_MAX:
            _yt_block_rate[client] = [start, count]
            return False
        _yt_block_rate[client] = [start, count + 1]
        if len(_yt_block_rate) > 512:  # bound the table; stale windows are worthless anyway
            for key in [k for k, v in _yt_block_rate.items() if now - v[0] >= YT_BLOCK_RATE_WINDOW]:
                _yt_block_rate.pop(key, None)
        return True


def _add_yt_blocked(ids) -> int:
    """Add valid videoIds to the shared blocklist (persisting on change). Returns the new total."""
    with _yt_blocklist_lock:
        changed = False
        for vid in ids or []:
            if len(_yt_blocklist) >= YT_BLOCKLIST_MAX:
                break
            if isinstance(vid, str) and _YT_ID_RE.fullmatch(vid) and vid not in _yt_blocklist:
                _yt_blocklist.add(vid)
                changed = True
        if changed:
            _save_yt_blocklist()
        return len(_yt_blocklist)


# ---------------------------------------------------------------------------
# Keyless YouTube search (server-side scrape) — powers /api/youtube-search
# ---------------------------------------------------------------------------
def _runs_text(obj) -> str:
    """Text from a YouTube {runs:[{text}]} or {simpleText} node."""
    if not isinstance(obj, dict):
        return ""
    if "simpleText" in obj:
        return obj["simpleText"] or ""
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
    return ""


def _iter_video_renderers(node):
    """Yield every videoRenderer dict anywhere in the parsed JSON, in document order.
    Walking the whole tree is robust to YouTube reshuffling the container structure."""
    if isinstance(node, dict):
        vr = node.get("videoRenderer")
        if isinstance(vr, dict):
            yield vr
        for v in node.values():
            yield from _iter_video_renderers(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_video_renderers(v)


def _youtube_search(query: str, max_results: int = 20):
    """Keyless server-side YouTube search: fetch the public results page and parse the
    embedded ytInitialData JSON → [{videoId, title, channelTitle}]. Best-effort — any
    failure raises and the caller returns an empty set. No API key, no quota. BYOC-clean:
    live metadata only, nothing stored or redistributed (playback is the official embed)."""
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode(
        {"search_query": query, "hl": "en", "gl": "US"}
    )
    req = urllib.request.Request(url, headers={
        "User-Agent": YT_USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": "CONSENT=YES+1",  # skip the EU consent interstitial so ytInitialData is present
    })
    with urllib.request.urlopen(req, timeout=12) as resp:
        html = resp.read().decode("utf-8", "replace")

    m = (re.search(r"ytInitialData\s*=\s*(\{.*?\})\s*;\s*</script>", html, re.DOTALL)
         or re.search(r'ytInitialData"\]\s*=\s*(\{.*?\})\s*;\s*</script>', html, re.DOTALL))
    if not m:
        return []
    data = json.loads(m.group(1))

    with _yt_blocklist_lock:
        blocked = frozenset(_yt_blocklist)  # snapshot: exclude videos already known un-embeddable

    out, seen = [], set()
    for vr in _iter_video_renderers(data):
        vid = vr.get("videoId")
        if not vid or vid in seen or vid in blocked:
            continue
        title = _runs_text(vr.get("title"))
        if not title:
            continue
        channel = _runs_text(vr.get("ownerText")) or _runs_text(vr.get("longBylineText"))
        seen.add(vid)
        out.append({"videoId": vid, "title": title, "channelTitle": channel})
        if len(out) >= max_results:
            break
    return out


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
    "playnow", "priority", "digit", "digit_delete", "digit_clear", "digit_commit",
    "restart", "bg",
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


def _lan_ip() -> str:
    """Best-effort primary LAN IPv4 of this host. The UDP 'connect' only selects a
    route (no packets are sent). Falls back to 127.0.0.1 when offline."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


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
ADMIN_HEADER = "X-Karaeoke-Admin"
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
    path = remote_admin.secrets_path(DATA_DIR)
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
    path = _song_catalog_path()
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


# ---------------------------------------------------------------------------
# Stage backgrounds (M11) — GET /api/backgrounds lists DATA_DIR/bgv and DATA_DIR/bgphoto
# ---------------------------------------------------------------------------
def _bg_name_ok(name: str) -> bool:
    """A listable directory entry: not hidden, not OS litter, and representable in a URL."""
    if not name or name.startswith(".") or name.lower() in IGNORE_NAMES:
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:   # an undecodable byte name (Linux surrogate escape)
        return False
    return True


def _bg_inside(path: str, real_root: str) -> bool:
    """True when path, with every symlink resolved, is real_root or lies under it."""
    try:
        return os.path.commonpath([os.path.realpath(path), real_root]) == real_root
    except ValueError:           # different drives (Windows)
        return False


def _bg_scan_dir(path: str, real_root: str) -> tuple:
    """(file names, sub-folder names) directly in path, each sorted; ([], []) if unreadable.

    A symlink is followed only when its target stays inside real_root (the data dir): the
    listing must not advertise files from elsewhere on the machine. A dangling one is neither.
    """
    try:
        with os.scandir(path) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return [], []
    files, dirs = [], []
    for entry in entries:
        if not _bg_name_ok(entry.name):
            continue
        try:
            if entry.is_symlink() and not _bg_inside(entry.path, real_root):
                continue
            if entry.is_file():
                files.append(entry.name)
            elif entry.is_dir():
                dirs.append(entry.name)
        except OSError:
            continue
    return files, dirs


def _bg_url(folder: str, *segments: str) -> str:
    """'/bgv/<seg>/<seg>' with every segment percent-encoded on its own (UTF-8, nothing safe)."""
    return "/" + folder + "/" + "/".join(urllib.parse.quote(s, safe="") for s in segments)


def _bg_list_kind(base: str, folder: str, exts, real_root: str, cap: int) -> list:
    """The media under base: its own files (category ""), then each sub-folder's files
    (category = the folder name), all in name order, stopping at cap."""
    if cap <= 0 or not os.path.isdir(base) or not _bg_inside(base, real_root):
        return []
    items: list = []

    def take(category, names):
        for name in names:
            if len(items) >= cap:
                return
            if os.path.splitext(name)[1].lower() in exts:
                segments = (category, name) if category else (name,)
                items.append({"url": _bg_url(folder, *segments), "category": category})

    files, dirs = _bg_scan_dir(base, real_root)
    take("", files)
    for sub in dirs:
        if len(items) >= cap:
            break
        take(sub, _bg_scan_dir(os.path.join(base, sub), real_root)[0])   # one level only
    return items


def _bg_categories(items) -> list:
    return sorted({item["category"] for item in items if item["category"]})


def _list_backgrounds(data_dir: str) -> dict:
    """Pure given the directory: the GET /api/backgrounds body without "ok".

    {"videos": [{"url", "category"}], "photos": [...],
     "categories": {"videos": [...], "photos": [...]}}  — a missing folder is an empty list.
    The categories are those of the listed items (an empty sub-folder is not one), sorted.
    """
    real_root = os.path.realpath(data_dir)
    videos = _bg_list_kind(os.path.join(data_dir, "bgv"), "bgv", BG_VIDEO_EXTS, real_root,
                           BG_MAX_ITEMS)
    photos = _bg_list_kind(os.path.join(data_dir, "bgphoto"), "bgphoto", BG_PHOTO_EXTS,
                           real_root, BG_MAX_ITEMS)
    return {"videos": videos, "photos": photos,
            "categories": {"videos": _bg_categories(videos), "photos": _bg_categories(photos)}}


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
        with open(PLAYCOUNTS_PATH, encoding="utf-8") as fh:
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
    return os.path.join(DATA_DIR, UNPLAYABLE_FILE)   # at call time: the tests move DATA_DIR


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
    entry = _song_index().lookup(filename)
    if entry is None:
        return {"ok": False, "error": "not in the library"}, 404
    name = entry.filename                      # the library's own spelling of the name
    with _unplayable_lock:
        if not _admin_window_take(_unplayable_rate, client, UNPLAYABLE_RATE_MAX, UNPLAYABLE_RATE_WINDOW):
            return {"ok": False, "error": "too many reports"}, 429
        files = _unplayable_load_locked()
        old = files.get(name)
        if old is None and len(files) >= UNPLAYABLE_MAX:
            return {"ok": False, "error": "list full"}, 507
        now = _utc_now_iso()
        n = old.get("n") if isinstance(old, dict) else 0
        n = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
        files[name] = {"kind": kind, "reason": reason, "first": (old or {}).get("first") or now, "last": now, "n": n + 1}
        os.makedirs(DATA_DIR, exist_ok=True)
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
            os.makedirs(os.path.dirname(PLAYCOUNTS_PATH), exist_ok=True)
            if set_aside:
                try:
                    os.replace(PLAYCOUNTS_PATH, PLAYCOUNTS_PATH + ".corrupt")
                except FileNotFoundError:
                    pass
                with _pc_lock:
                    _pc_set_aside = False
            write_json_atomic(PLAYCOUNTS_PATH, {"v": PLAYCOUNTS_VERSION, "songs": snapshot},
                              prefix=".playcounts-")
        except Exception as exc:  # noqa: BLE001 — the timer thread has no caller to raise to
            with _pc_lock:
                _pc_dirty = True
            print(f"  ! could not write playcounts.json: {exc}", file=sys.stderr)
            return False
        return True


# ---------------------------------------------------------------------------
# Song files (M3) — GET/HEAD /song/<filename>: only what song_index.SongIndex found, by name.
# Never a zip, never a folder listing, never a path: the name is looked up, not joined.
# ---------------------------------------------------------------------------
SONG_INDEX = None                 # a song_index.SongIndex; built on first use (tests set it directly)
_SONG_INDEX_LOCK = threading.Lock()
SONG_CHUNK = 64 * 1024            # stored files stream in chunks of this size
SONG_TYPES = {                    # /song/-only types; everything else comes from Handler.extensions_map
    ".lrc": "text/plain; charset=utf-8",
    ".vtt": "text/vtt; charset=utf-8",
    ".srt": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    # song_files reads .ogg as AUDIO (an Ogg video song is .ogv); the static map's video/ogg
    # stays for /bgv/ clips.
    ".ogg": "audio/ogg",
}
_SONG_RAW_EXTS = (".mid", ".midi", ".kar")   # deflated MIDI goes out raw: the browser inflates it


def _song_index():
    """The SongIndex of DATA_DIR, scanned once on first use (thread-safe)."""
    global SONG_INDEX
    index = SONG_INDEX
    if index is None:
        with _SONG_INDEX_LOCK:
            if SONG_INDEX is None:
                SONG_INDEX = song_index.SongIndex(DATA_DIR).scan()
            index = SONG_INDEX
    return index


_RANGE_RE = re.compile(r"bytes=([0-9]*)-([0-9]*)\s*$")
_RANGE_HUGE = 10 ** 18   # past the end of any file


def _range_number(digits) -> int:
    """One number of a Range header: exact below 10**18, else 10**18. Every file is smaller, so
    each answer is the one an unbounded int() gives, and no int() of thousands of digits is tried
    (Python 3.11+ refuses one of over 4,300 digits with a ValueError: audit A11)."""
    digits = digits.lstrip("0") or "0"
    return int(digits) if len(digits) <= 18 else _RANGE_HUGE


def _song_range(header, size):
    """The Range parsing of /song/ and of _serve_range, for a file of `size` bytes: (start, end)
    inclusive for a satisfiable range, "unsatisfiable" for a 416, or None to send the whole file
    (no header, a form this does not read, or a bare "bytes=-")."""
    m = _RANGE_RE.match((header or "").strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if start_s == "":  # suffix range: last N bytes
        if end_s == "":
            return None
        length = min(_range_number(end_s), size)
        start, end = size - length, size - 1
    else:
        start = _range_number(start_s)
        end = min(_range_number(end_s), size - 1) if end_s else size - 1
    if start > end or start >= size:
        return "unsatisfiable"
    return start, end


# ---------------------------------------------------------------------------
# The song catalog (M4) — DATA_DIR/song-catalog.json, written by song_catalog.build() in a daemon
# thread: at start when it is missing, and from Settings → Library → Rebuild (this computer only,
# the kiosk Exit's check). GET /song-catalog.json serves it gzipped with an ETag; GET
# /api/library/status and /api/library/notices describe it. One build at a time; a build that
# fails keeps what is on disk and reports its error in the status.
# M8, this computer only as Rebuild is: POST /api/library/check runs the add-songs check
# (tools/pack.py add) on a folder or .zip path, synchronously, reading only; POST
# /api/library/pack-my-songs runs pack.my_songs then a rebuild in the background under the same
# lock as a build. The status gains "my_songs" (files the catalog lists from data/songs/) and
# "pack" (the last Pack my songs result).
# ---------------------------------------------------------------------------
LIBRARY_CHANGED_TTL = 15.0        # secs one "your songs changed" answer (a fresh scan) is reused
LIBRARY_NOTICES_MAX = 500         # notices one GET /api/library/notices returns
LIBRARY_CHECK_MAX_FILES = 20_000  # files one POST /api/library/check may look at (it reads them all)
PACK_PROGRESS = {"phase": None, "done": 0, "total": 0, "text": "Packing your songs…"}
_library_build_lock = threading.Lock()   # held while a build or a pack runs: a second POST gets a 409
_library_check_lock = threading.Lock()   # held while an add-songs check runs (one at a time)
_library_state_lock = threading.Lock()   # guards _library_state (the build thread writes it)
# "pack": the last Pack my songs result (pack.my_songs), None until one ran.
_library_state = {"building": False, "progress": None, "error": None, "pack": None}
_catalog_body_lock = threading.Lock()    # one gzip of the catalog at a time
_catalog_body_cache = None               # ((path, size, mtime_ns), gzip body, etag)
_catalog_info_lock = threading.Lock()    # one parse of the catalog at a time
_catalog_info_cache = None               # ((path, size, mtime_ns), summary, notices, sources, songbooks)
_library_changed_lock = threading.Lock() # one fresh scan at a time
_library_changed_cache = None            # (monotonic secs, catalog key, changed?)


def _song_catalog_path() -> str:
    return os.path.join(DATA_DIR, song_catalog.CATALOG_NAME)


def _file_key(path):
    """(path, size, mtime_ns) of a file, or None when there is none."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_size, st.st_mtime_ns)


def _song_catalog_body():
    """(gzip body, etag) of DATA_DIR/song-catalog.json, or None when there is none. Cached until
    the file's size or mtime changes; the ETag hashes the bytes, so it survives a restart (each
    build stamps a new "built", so a rebuild always gives a new one). Only the gzip body is kept:
    a client without gzip (rare) gets it inflated."""
    global _catalog_body_cache
    path = _song_catalog_path()
    key = _file_key(path)
    cached = _catalog_body_cache
    if key is not None and cached is not None and cached[0] == key:
        return cached[1:]
    with _catalog_body_lock:
        key = _file_key(path)              # another thread may have read it meanwhile
        cached = _catalog_body_cache
        if key is not None and cached is not None and cached[0] == key:
            return cached[1:]
        try:
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())  # the key of what is read, not of what was stat-ed
                raw = fh.read()
        except FileNotFoundError:
            return None
        etag = f'"{hashlib.sha1(raw).hexdigest()[:16]}"'
        gz = gzip.compress(raw, compresslevel=6, mtime=0)
        _catalog_body_cache = ((path, st.st_size, st.st_mtime_ns), gz, etag)
        return gz, etag


def _catalog_summary(doc) -> tuple:
    """(summary, notices, sources, songbooks) of a parsed catalog: the counts GET /api/library/status
    shows, the notices with problems first (each level in the catalog's order), the sources list
    and the catalog's "songbooks" entry (None when it has none)."""
    if not isinstance(doc, dict):
        return None, [], None, None

    def count(name):
        value = doc.get(name)
        return len(value) if isinstance(value, list) else None

    listed = doc.get("notices")
    listed = [n for n in listed if isinstance(n, dict)] if isinstance(listed, list) else []
    problems = [n for n in listed if n.get("level") == "problem"]
    notes = [n for n in listed if n.get("level") != "problem"]
    sources = doc.get("sources") if isinstance(doc.get("sources"), list) else []
    # my_songs: the files the catalog lists from data/songs/ (its source "songs"), for Pack my songs
    own = [i for i, s in enumerate(sources) if isinstance(s, dict) and s.get("path") == song_index.SONGS_DIR]
    files = doc.get("files") if isinstance(doc.get("files"), list) else []
    my_songs = sum(1 for f in files if isinstance(f, dict) and f.get("from") in own) if own else 0
    summary = {"phase": doc.get("phase"), "built": doc.get("built"), "files": count("files") or 0,
               "songs": count("songs"), "artists": count("artists"), "sources": len(sources),
               "problems": len(problems), "notes": len(notes), "my_songs": my_songs}
    return summary, problems + notes, sources, doc.get("songbooks")


def _catalog_info() -> tuple:
    """(key, summary, notices, sources, songbooks) of the catalog on disk, cached by size + mtime.
    summary is None (and sources None) when there is no catalog or it cannot be read."""
    global _catalog_info_cache
    path = _song_catalog_path()
    key = _file_key(path)
    if key is None:
        return None, None, [], None, None
    cached = _catalog_info_cache
    if cached is not None and cached[0] == key:
        return cached
    with _catalog_info_lock:
        key = _file_key(path)
        cached = _catalog_info_cache
        if key is None:
            return None, None, [], None, None
        if cached is not None and cached[0] == key:
            return cached
        try:
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())
                key = (path, st.st_size, st.st_mtime_ns)
                doc = json.loads(fh.read())
        except FileNotFoundError:
            return None, None, [], None, None
        except (OSError, ValueError, RecursionError):
            doc = None                        # unreadable: shown as "no song list", cached
        _catalog_info_cache = (key,) + _catalog_summary(doc)
        return _catalog_info_cache


def _library_changed(key, sources, books=None) -> bool:
    """Do the songs on disk differ from what the catalog was built from? A fresh SongIndex scan
    and a fresh read of DATA_DIR/songbooks.json compared by song_catalog.changed() with the
    catalog's sources and "songbooks" entry (`books`), reused for LIBRARY_CHANGED_TTL seconds
    while the catalog file stays the same (an edited songbooks.json shows within that time).
    False without a catalog, and never scanned while a build runs (the build is about to answer
    it)."""
    global _library_changed_cache
    if sources is None:
        return False
    cached = _library_changed_cache
    if cached is not None and cached[1] == key and time.monotonic() - cached[0] < LIBRARY_CHANGED_TTL:
        return cached[2]
    with _library_changed_lock:
        cached = _library_changed_cache
        if cached is not None and cached[1] == key and time.monotonic() - cached[0] < LIBRARY_CHANGED_TTL:
            return cached[2]
        if _library_build_lock.locked():
            return False
        try:
            value = song_catalog.changed({"sources": sources, "songbooks": books},
                                         song_index.SongIndex(DATA_DIR).scan(),
                                         songbooks=songbooks.load(DATA_DIR)[0])
        except OSError:
            value = False                     # data/songs/ unreadable: no hint rather than a wrong one
        _library_changed_cache = (time.monotonic(), key, value)
        return value


def _library_status(local: bool) -> dict:
    """GET /api/library/status. local: this request may rebuild (see _is_local_request)."""
    with _library_state_lock:
        building = _library_state["building"]
        progress = dict(_library_state["progress"]) if building and _library_state["progress"] else None
        error = _library_state["error"]
        last_pack = _library_state.get("pack")
        last_pack = json.loads(json.dumps(last_pack)) if last_pack is not None else None
    key, summary, _notices, sources, books = _catalog_info()
    changed = False if building else _library_changed(key, sources, books)
    s = summary or {}
    return {"ok": True, "exists": summary is not None, "phase": s.get("phase"),
            "built": s.get("built"), "files": s.get("files"), "songs": s.get("songs"),
            "artists": s.get("artists"), "sources": s.get("sources"), "building": building,
            "progress": progress, "changed": changed, "problems": s.get("problems", 0),
            "notes": s.get("notes", 0), "error": error, "canRebuild": local,
            "my_songs": s.get("my_songs", 0), "pack": last_pack}


def _library_notices() -> dict:
    """GET /api/library/notices: the first LIBRARY_NOTICES_MAX, problems first."""
    _key, _summary, notices, _sources, _books = _catalog_info()
    return {"ok": True, "total": len(notices), "notices": notices[:LIBRARY_NOTICES_MAX]}


def _library_progress(state) -> None:
    """song_catalog.build()'s progress hook: keep the latest state for the status."""
    snap = {k: state.get(k) for k in ("phase", "done", "total", "text")}
    with _library_state_lock:
        if _library_state["building"]:
            _library_state["progress"] = snap


def _start_library_build() -> bool:
    """Start song_catalog.build() of DATA_DIR in a daemon thread. False when one is running."""
    if not _library_build_lock.acquire(blocking=False):
        return False
    with _library_state_lock:
        _library_state.update(building=True, error=None,
                              progress={"phase": 1, "done": 0, "total": 0, "text": "Reading files…"})
    try:
        threading.Thread(target=_run_library_build, args=(DATA_DIR,), name="song-catalog",
                         daemon=True).start()
    except Exception:
        with _library_state_lock:
            _library_state.update(building=False, progress=None)
        _library_build_lock.release()
        raise
    return True


def _build_catalog(data_dir, serve_first=False) -> tuple:
    """A fresh scan, then both phases of the catalog: (the scanned index or None, the error text
    or None). serve_first: SONG_INDEX becomes the scan before the catalog is built (after Pack my
    songs the old index points at files that moved; the pack serves them by the same names)."""
    global SONG_INDEX
    t0 = time.monotonic()
    index = None
    error = None
    try:
        index = song_index.SongIndex(data_dir).scan()
        if serve_first:
            with _SONG_INDEX_LOCK:
                SONG_INDEX = index
        doc = song_catalog.build(data_dir, index=index, progress=_library_progress)
    except Exception as exc:  # noqa: BLE001  — reported in the status; the file on disk stays
        error = (str(exc) or exc.__class__.__name__)[:300]
        sys.stderr.write(f"  ! song catalog: the build failed: {error}\n")
    else:
        songs = doc.get("songs")
        print(f"  song catalog: {len(doc['files'])} files, "
              f"{len(songs) if isinstance(songs, list) else 'no'} songs, "
              f"{sum(1 for n in doc['notices'] if n['level'] == 'problem')} problems "
              f"({time.monotonic() - t0:.1f} s)")
    return index, error


def _finish_library_job(index, error) -> None:
    """The end of a build or a pack thread: SONG_INDEX becomes the fresh scan so /song/ serves
    what the catalog lists, the status is updated, the lock is released (last)."""
    global SONG_INDEX, _library_changed_cache
    if index is not None:
        with _SONG_INDEX_LOCK:
            SONG_INDEX = index
    _library_changed_cache = None
    with _library_state_lock:
        _library_state.update(building=False, progress=None, error=error)
    _library_build_lock.release()


def _run_library_build(data_dir) -> None:
    """The build thread: a fresh scan, both phases, then SONG_INDEX becomes that scan so /song/
    serves what the catalog lists (new packs, new files in data/songs/)."""
    index = error = None
    try:
        index, error = _build_catalog(data_dir)
    finally:
        _finish_library_job(index, error)
    if error is None:
        try:
            _song_catalog_body()              # gzip it now, not on the first GET
        except OSError:
            pass


def _start_pack_my_songs():
    """Start Pack my songs (pack.my_songs, then a rebuild) of DATA_DIR in a daemon thread, under
    the build lock. None when a build or a pack is running, False when data/songs/ holds no
    song (nothing is started), True when it started."""
    if not _library_build_lock.acquire(blocking=False):
        return None
    try:
        if pack.songs_to_pack(DATA_DIR) == 0:
            _library_build_lock.release()
            return False
        with _library_state_lock:
            _library_state.update(building=True, error=None, progress=dict(PACK_PROGRESS))
        threading.Thread(target=_run_pack_my_songs, args=(DATA_DIR,), name="pack-my-songs",
                         daemon=True).start()
    except Exception:
        with _library_state_lock:
            _library_state.update(building=False, progress=None)
        _library_build_lock.release()
        raise
    return True


def _run_pack_my_songs(data_dir) -> None:
    """The pack thread: pack.my_songs (its result becomes status "pack"), then — when anything
    changed — a rebuild of the catalog, all under the build lock."""
    index = error = None
    rebuild = True
    try:
        try:
            _code, result = pack.my_songs(data_dir, out_stream=io.StringIO())
            rebuild = bool(result.get("ok"))   # a refusal wrote and moved nothing
        except Exception as exc:  # noqa: BLE001  — said in the status; whatever happened, rebuild
            text = (str(exc) or exc.__class__.__name__)[:300]
            result = {"ok": False, "pack": None, "songs": 0, "trash": None, "error": text,
                      "reasons": []}
        with _library_state_lock:
            _library_state["pack"] = result
        if result.get("ok"):
            print(f"  Pack my songs: {result['songs']} songs → song_packs/{result['pack']}; "
                  f"the originals are in {result['trash']}")
        else:
            sys.stderr.write(f"  ! Pack my songs: {result.get('error')}\n")
        if rebuild:
            with _library_state_lock:
                _library_state["progress"] = {"phase": 1, "done": 0, "total": 0, "text": "Reading files…"}
            index, error = _build_catalog(data_dir, serve_first=True)
    finally:
        _finish_library_job(index, error)
    if rebuild and error is None:
        try:
            _song_catalog_body()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# HTTP server with cross-origin isolation + correct MIME types
# ---------------------------------------------------------------------------
class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".json": "application/json",
        ".mid": "audio/midi",
        ".midi": "audio/midi",
        ".kar": "audio/midi",
        ".sf2": "application/octet-stream",
        ".sf3": "application/octet-stream",
        ".wasm": "application/wasm",
        ".css": "text/css",
        # video songs (/song/) and background clips (/bgv/)
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".ogg": "video/ogg",
        ".ogv": "video/ogg",
        # audio songs (/song/; an .ogg song is sent as audio/ogg, see SONG_TYPES)
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".mp4a": "audio/mp4",
        ".aac": "audio/aac",
        ".opus": "audio/ogg",
        ".oga": "audio/ogg",
        ".weba": "audio/webm",
        # background photos (served from bgphoto/). Pinned here so the type never depends on
        # the Python version's built-in table or on the host's mime.types (absent in slim images).
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }

    # Speak HTTP/1.1 so a reverse proxy / cloudflared can keep the origin connection
    # alive instead of racing on a pooled socket we already closed — the classic cause
    # of intermittent 502s behind a tunnel. Safe here because every response path sends
    # an accurate Content-Length (static via send_head, 206/416 in _serve_range, JSON in
    # _send_json), which HTTP/1.1 keep-alive requires.
    protocol_version = "HTTP/1.1"
    # Free a thread whose socket stalls (client/tunnel vanished mid-request). This is a
    # PER-OPERATION timeout, so a healthy slow transfer is fine; only a truly stuck
    # recv/send trips it. Kept ABOVE cloudflared's ~90 s origin keep-alive so the tunnel
    # recycles idle connections first and we never close one it's about to reuse.
    timeout = 120

    def send_response(self, code, message=None):
        # A status line is now in the header buffer: from here on a crash cannot be answered
        # with a fresh response (_answer_crash). do_GET / do_POST clear the mark per request.
        self._status_sent = True
        super().send_response(code, message)

    def _answer_crash(self, path) -> bool:
        """An uncaught error in a do_GET / do_POST branch (audit I3): answer it with a JSON 500
        that carries a Content-Length, then close the connection (where the request stream stands
        is unknown). Only when nothing of a response is out yet, and never on the event stream.
        Returns False when it must not answer: the caller re-raises, and the stdlib logs the
        traceback and drops the connection, as it always did. Never for a client that went away
        or stalled (a ConnectionError, a socket timeout): the callers re-raise those first."""
        if getattr(self, "_status_sent", True) or path == "/api/remote/events":
            return False
        sys.stderr.write(f"  ! {self.command} {path}: internal error\n")
        traceback.print_exc(file=sys.stderr)
        body = json.dumps({"ok": False, "error": "internal error"}).encode("utf-8")
        try:
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")    # also sets self.close_connection
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass   # the client is gone too: nothing left to tell it
        self.close_connection = True
        return True

    def do_GET(self):
        self._status_sent = False
        path = self.path.split("?", 1)[0]
        # Pretty route: /remote → the mobile control page (served from APP_DIR/src).
        if path in ("/remote", "/remote/"):
            self.path = "/remote.html"
        # The whole body is under the BrokenPipe guard: a phone dropping mid-poll (frequent
        # on the /api/remote/state loop) or a client aborting a 32 MB soundfont is the client's
        # doing, not ours — drop the connection quietly instead of logging a traceback per drop.
        try:
            # A song file by name, from the index only (song packs and data/songs/).
            if path.startswith("/song/"):
                return self._handle_song(head=False)
            # Remote-relay read endpoints (before static/range handling).
            if path.startswith("/api/remote/"):
                return self._handle_remote_get(path)
            if path == "/api/catalog/compact":
                return self._handle_compact_get()
            if path == "/api/backgrounds":
                return self._handle_backgrounds_get()
            if path == "/api/unplayable":
                return self._send_json(_unplayable_doc())   # the song files that did not play (§5.60)
            if path == "/api/playcounts":
                return self._send_json(_playcounts_doc())
            if path == "/api/kiosk":
                # {canQuit}: show the Exit button? Only on a --kiosk server, only to its own screen.
                return self._send_json({"ok": True, "kiosk": self._kiosk(),
                                        "canQuit": self._kiosk() and _is_local_request(self.client_address[0], self.headers)})
            # The song catalog (M4): the file itself, and Settings → Library's two reads.
            if path == "/song-catalog.json":
                return self._handle_song_catalog_get()
            if path in ("/api/library/status", "/api/library/notices"):
                return self._handle_library_get(path)
            # A data URL whose decoded path leaves its route (audit A1): 404, no file looked at.
            if _data_route(path)[0] == "refuse":
                return self._song_status(404, head=False)
            # Honour HTTP Range so <video> seeking works (SimpleHTTPRequestHandler only
            # serves full 200s). Falls back to a normal 200 for non-range / unsatisfiable.
            if self.headers.get("Range") and self._serve_range():
                return
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (ConnectionError, socket.timeout):
            raise           # the client went away or stalled: the stdlib's handling, as before
        except Exception:  # noqa: BLE001
            if not self._answer_crash(path):
                raise

    def do_HEAD(self):
        # /song/ answers HEAD with the headers its GET would send; everything else is unchanged.
        path = self.path.split("?", 1)[0]
        if path.startswith("/song/"):
            try:
                return self._handle_song(head=True)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return
        if _data_route(path)[0] == "refuse":     # audit A1, as in do_GET
            return self._song_status(404, head=True)
        super().do_HEAD()

    def _handle_song(self, head):
        # GET/HEAD /song/<percent-encoded filename>[?rev=…] → that file from the song index, by
        # name. rev only busts caches; the ETag is the index's rev. Stored files (data/songs/ and
        # stored zip entries) honour Range; deflated MIDI goes out raw, other deflated files
        # inflated. A name with a folder separator, an unknown name or a vanished file is a 404.
        raw = self.path.split("?", 1)[0][len("/song/"):]
        try:
            name = urllib.parse.unquote(raw, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            return self._song_status(404, head)
        if not name or "/" in name or "\\" in name:
            return self._song_status(404, head)
        try:
            index = _song_index()
            entry, body = self._song_resolve(index, name)
        except (OSError, ValueError) as exc:  # a cap or CRC refusal, an unreadable pack
            self.log_message("song %r: %s", name, exc)
            return self._song_status(500, head)
        if entry is None:
            return self._song_status(404, head)

        etag = f'"{entry.rev}"'
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.end_headers()
            return
        ext = os.path.splitext(entry.filename)[1].lower()
        ctype = SONG_TYPES.get(ext) or self.extensions_map.get(ext) or "application/octet-stream"

        if body is not None:                 # deflated: one whole body, no ranges
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "none")
            self.send_header("ETag", etag)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head:
                self.wfile.write(body)
            return

        size = entry.size
        span = _song_range(self.headers.get("Range"), size)
        if span == "unsatisfiable":
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")  # HTTP/1.1 keep-alive needs a length
            self.end_headers()
            return
        start, end = span if span is not None else (0, size - 1)
        length = end - start + 1
        self.send_response(206 if span is not None else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if span is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(length))
        self.end_headers()
        if head:
            return
        pos, left = start, length
        while left > 0:
            n = min(SONG_CHUNK, left)
            try:
                chunk = index.read_range(entry, pos, n)
            except (OSError, ValueError) as exc:
                # The headers are out: the only honest signal left is a short body + a close.
                self.log_message("song %r: %s after %d of %d bytes", name, exc, pos - start, length)
                self.close_connection = True
                return
            self.wfile.write(chunk)
            pos += n
            left -= n

    def _song_resolve(self, index, name):
        """(entry, body) for a name, or (None, None). The file is re-stat-ed (and its source
        re-scanned when it changed) BEFORE any header goes out: a stored file by a zero-length
        read, a deflated one by reading it whole (body is then its bytes; None for stored). A
        file that changed under its old entry is looked up once more in the fresh tables."""
        for _ in range(2):
            entry = index.lookup(name)
            if entry is None:
                return None, None
            try:
                if entry.stored:
                    index.read_range(entry, 0, 0)
                    return entry, None
                if os.path.splitext(entry.filename)[1].lower() in _SONG_RAW_EXTS:
                    return entry, index.read_raw(entry)
                return entry, index.inflate(entry)
            except FileNotFoundError:
                continue
        return None, None

    def _song_status(self, code, head):
        """A small text/plain error with an accurate length, so the connection stays usable."""
        body = b"not found\n" if code == 404 else b"could not read this song file\n"
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _handle_remote_get(self, path):
        # GET /api/remote/info → the phone-reachable base URL (LAN IP + port), so the host's
        # QR works even when the host opened http://127.0.0.1. (The room code is host-owned.)
        if path == "/api/remote/info":
            port = self.server.server_address[1]
            streams, rooms = _sse_counts()   # for soak tests: open event streams, live rooms
            self._send_json({"ok": True, "lanUrl": f"http://{_lan_ip()}:{port}", "port": port,
                             "streams": streams, "rooms": rooms})
            return
        # GET /api/remote/state?room=<code>[&since=<rev>] → that room's snapshot (short-circuits
        # to {unchanged:true} when the caller's rev is current; {error:'no-room'} for a dead code).
        if path == "/api/remote/state":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._send_json(_room_state(qs.get("room", [""])[0], qs.get("since", [None])[0]))
            return
        # GET /api/remote/events?room=&role=guest|host&cid= → a Server-Sent Events stream.
        if path == "/api/remote/events":
            self._handle_events()
            return
        # GET /api/remote/song?room=<code> → the lyric document the host published.
        if path == "/api/remote/song":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._send_json(_room_get_song(qs.get("room", [""])[0]))
            return
        # GET /api/remote/admin/doc?room=<code> + the X-Karaeoke-Admin header → the host's
        # settings document, for the phone's Host tab (§5.59). 401 without a token for that room.
        if path == "/api/remote/admin/doc":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            room = qs.get("room", [""])[0]
            if not _admin_token_ok(self.headers.get(ADMIN_HEADER), room):
                self._send_json({"ok": False, "error": "admin"}, 401)
                return
            res = _room_get_admin(room)
            self._send_json(res, 200 if res.get("ok") else 403)
            return
        self.send_error(404)

    def _handle_events(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        cid = qs.get("cid", [""])[0]
        role = qs.get("role", [""])[0]
        if not _CID_RE.match(cid):
            self._send_json({"ok": False, "error": "cid"}, 400)
            return
        if role not in _SSE_ROLES:
            self._send_json({"ok": False, "error": "role"}, 400)
            return
        code = _norm_room(qs.get("room", [""])[0])
        live = False
        if code:
            with _remote_lock:
                _gc_rooms_locked()
                live = _room_live_locked(code) is not None
        if not live:
            self._send_json({"ok": False, "error": "no-room"}, 404)
            return
        slot = _sse_slot_acquire(code, role, cid)
        if slot is None:
            self._send_json({"ok": False, "error": "busy"}, 503)
            return
        # From here the slot is ours; _sse_serve releases it, and so does this finally if the
        # headers never made it out.
        try:
            # A stream has no length, so it cannot share a keep-alive socket: Connection:
            # close + close_connection, and no Content-Length. X-Accel-Buffering stops an
            # nginx in front from holding events back; end_headers() adds Cache-Control.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
            _sse_serve(slot, code, role, self._sse_write, self._sse_peer_closed)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            _sse_slot_release(slot)
            self.close_connection = True

    def _sse_write(self, text):
        self.wfile.write(text.encode("utf-8"))
        self.wfile.flush()

    def _sse_peer_closed(self) -> bool:
        """True once the event-stream client has closed its end. Never blocks.

        An EventSource sends nothing after its request, so a readable socket means EOF (the
        client's FIN) or stray bytes. MSG_PEEK looks without consuming: b"" is EOF; stray
        bytes are left alone and do not count as closed. A reset or a closed fd is closed.
        """
        sock = self.connection
        try:
            if not select.select([sock], [], [], 0)[0]:
                return False
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _handle_compact_get(self):
        # GET /api/catalog/compact → every song as an array row, for the phone remote. ETag +
        # If-None-Match → 304, so a returning phone revalidates instead of re-downloading.
        try:
            identity, gz, etag = _compact_catalog()
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gzip = _accepts_gzip(self.headers.get("Accept-Encoding"))
        body = gz if use_gzip else identity
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_song_catalog_get(self):
        # GET /song-catalog.json → DATA_DIR/song-catalog.json, gzip when accepted; ETag +
        # If-None-Match → 304, as /api/catalog/compact. 404 until the first build has written it.
        try:
            found = _song_catalog_body()
        except OSError as exc:
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        if found is None:
            self._send_json({"ok": False, "error": "no song catalog yet"}, 404)
            return
        gz, etag = found
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gzip = _accepts_gzip(self.headers.get("Accept-Encoding"))
        body = gz if use_gzip else gzip.decompress(gz)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_library_get(self, path):
        # GET /api/library/status → the catalog's counts, a build's progress, whether the songs
        # changed since the last build, and canRebuild (this computer only, as canQuit).
        # GET /api/library/notices → {total, notices: the first LIBRARY_NOTICES_MAX, problems first}.
        try:
            if path == "/api/library/status":
                body = _library_status(_is_local_request(self.client_address[0], self.headers))
            else:
                body = _library_notices()
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        self._send_json(body)

    def _handle_backgrounds_get(self):
        # GET /api/backgrounds → the stage background media, rescanned on every call (a
        # folder dropped in while the app runs shows up on the next fetch; no cache to go
        # stale). The files themselves are served by the /bgv/ and /bgphoto/ data routes.
        try:
            listing = _list_backgrounds(DATA_DIR)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        self._send_json({"ok": True, **listing})

    def translate_path(self, path):
        # Route data URLs (the stage backgrounds, the soundfont) to DATA_DIR; every
        # other URL falls through to the app tree (APP_DIR). _serve_range() calls this too,
        # so a background clip's Range/206 seeking inherits the routing. The route is decided on
        # the decoded, normalised path (_data_route, audit A1). Reuses the stdlib path sanitizer
        # (which blocks '..' escapes) by temporarily swapping the base directory.
        route, prefix = _data_route(path)
        if route == "app":
            return super().translate_path(path)
        if route == "data":
            saved, self.directory = self.directory, DATA_DIR
            try:
                return super().translate_path(path)
            finally:
                self.directory = saved
        # "refuse": do_GET and do_HEAD answer 404 before any file is looked at. Any other caller
        # gets a path inside the route's OWN folder: its '..' stops there, as the stdlib's stops at
        # its root. The rest is re-quoted so the stdlib decodes it once, not twice.
        rest = _decode_url_path(path)[len(prefix) - 1:]
        saved, self.directory = self.directory, os.path.join(DATA_DIR, prefix.strip("/"))
        try:
            return super().translate_path(urllib.parse.quote(rest, errors="surrogatepass"))
        finally:
            self.directory = saved

    def list_directory(self, path):
        # Never a folder listing, anywhere (audit A1): not of src/, a background folder or the data
        # folder. A folder with an index.html still serves it ("/" does): send_head looks for that
        # before it calls this. A 404 with a length keeps the keep-alive socket usable; None tells
        # send_head's caller there is no body left to copy.
        self._song_status(404, self.command == "HEAD")
        return None

    def _serve_range(self) -> bool:
        """Serve a 206 partial response for a satisfiable byte range of a real file.
        Returns True if it fully handled the response, else False (caller sends 200)."""
        path = self.translate_path(self.path.split("?")[0])
        if not os.path.isfile(path):
            return False
        try:
            size = os.path.getsize(path)
        except OSError:
            return False
        span = _song_range(self.headers.get("Range"), size)   # the /song/ parse (audit A11)
        if span is None:
            return False
        if span == "unsatisfiable":
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")  # HTTP/1.1 keep-alive needs a length
            self.end_headers()
            return True
        start, end = span
        length = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(chunk)
        return True

    def end_headers(self):
        # Enable SharedArrayBuffer (SpessaSynth worklet path)
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        # "credentialless" (not "require-corp") keeps crossOriginIsolated === true (so
        # SpessaSynth's SharedArrayBuffer still works) WHILE letting the page embed the
        # YouTube karaoke player in an <iframe credentialless> — YouTube ships no CORP/COEP,
        # which require-corp would block outright. See src/js/youtube.js.
        self.send_header("Cross-Origin-Embedder-Policy", "credentialless")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-cache")
        # let the service worker (served from /src/) claim the whole-origin scope
        if self.path.split("?")[0].endswith("/sw.js"):
            self.send_header("Service-Worker-Allowed", "/")
        super().end_headers()

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_admin_post(self, path, raw):
        """The Host tab's POSTs (§5.59). The body is drained and the origin checked already.
          /api/remote/admin/hello  {room, name}            → {ok, admin}      (429 busy)
          /api/remote/admin/login  {room, name, password}  → {ok, token}      (401 denied · 429 locked)
          /api/remote/admin/logout {} + X-Karaeoke-Admin   → {ok}
          /api/remote/admin/doc    {room, doc}             → {ok, adminRev}   (the host publishes)
        Nothing here logs a body: the secrets reach only remote_admin.verify_secret."""
        client = str(self.client_address[0])
        if path == "/api/remote/admin/doc" and len(raw) > ADMIN_DOC_MAX:
            self._send_json({"ok": False, "error": "request too large"}, 413)
            return
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._send_json({"ok": False, "error": "body must be a JSON object"}, 400)
            return
        if path == "/api/remote/admin/hello":
            res, code = _admin_hello(body.get("room"), body.get("name"), client)
        elif path == "/api/remote/admin/login":
            res, code = _admin_login(body.get("room"), body.get("name"), body.get("password"), client)
        elif path == "/api/remote/admin/logout":
            _admin_logout(self.headers.get(ADMIN_HEADER))
            res, code = {"ok": True}, 200
        elif path == "/api/remote/admin/doc":
            res = _room_put_admin(body.get("room"), body.get("doc"))
            code = 200 if res.get("ok") else (403 if res.get("error") == "no-room" else 400)
        else:
            res, code = {"ok": False, "error": "not found"}, 404
        self._send_json(res, code)

    def _origin_ok(self) -> bool:
        """Reject cross-site POSTs — drive-by CSRF from any other tab open on the LAN.

        Every mutating endpoint here is unauthenticated, and the README recommends exposing
        this server on a LAN or through a tunnel, so a page on any other site could otherwise
        POST to /api/library/rebuild or /api/remote/command using the victim's browser as a
        confused deputy. Browsers always attach Origin to a fetch POST and Sec-Fetch-Site to
        every request; non-browser clients (curl, a scripted host) send neither, and those are
        still allowed — this closes the browser vector, not the same-LAN trust model.
        """
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "same-site", "none"):
            self._log_origin_refusal(f"Sec-Fetch-Site: {site}")
            return False
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            netloc = urllib.parse.urlparse(origin).netloc
        except ValueError:
            return False
        # A reverse proxy that rewrites Host (nginx's default proxy_pass does) would make the
        # comparison below fail for a perfectly legitimate request, so ALLOWED_ORIGINS is the
        # escape hatch: set KARAEOKE_ALLOWED_ORIGINS to the public origin(s) in that setup.
        if ALLOWED_ORIGINS:
            if origin.rstrip("/") in ALLOWED_ORIGINS:
                return True
            self._log_origin_refusal(f"Origin {origin} not in KARAEOKE_ALLOWED_ORIGINS")
            return False
        if netloc == (self.headers.get("Host") or ""):
            return True
        self._log_origin_refusal(f"Origin {origin} != Host {self.headers.get('Host')}")
        return False

    def _log_origin_refusal(self, why: str) -> None:
        # Loud on purpose: behind a Host-rewriting proxy this is the difference between
        # "the remote mysteriously stopped working" and a one-line fix.
        sys.stderr.write(
            f"  ! refused cross-origin POST {self.path} ({why}).\n"
            f"    If this is your own reverse proxy, set KARAEOKE_ALLOWED_ORIGINS=<your public origin>.\n"
        )

    def do_POST(self):
        # The catch-all of audit I3, as in do_GET; the branches themselves are in _do_post.
        self._status_sent = False
        path = self.path.split("?", 1)[0]
        try:
            self._do_post(path)
        except (ConnectionError, socket.timeout):
            raise           # the client went away or stalled: the stdlib's handling, as before
        except Exception:  # noqa: BLE001
            if not self._answer_crash(path):
                raise

    def _do_post(self, path):
        # Read (and thus CONSUME) the whole request body once, up front. Under HTTP/1.1
        # keep-alive an un-drained body would desync the next request on the socket, so
        # every branch below — including the 404 — works from this drained buffer.
        # The length is CAPPED first: this is one thread per connection, so a client claiming
        # a multi-gigabyte body could otherwise pin memory and a thread. Every real body here
        # is a few KB (the largest is a host snapshot carrying the queue).
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_POST_BYTES:
            self._send_json({"ok": False, "error": "request too large"}, 413)
            self.close_connection = True  # body was never drained → this socket can't be reused
            return
        raw = self.rfile.read(length) if length else b""

        if not self._origin_ok():
            self._send_json({"ok": False, "error": "cross-origin request refused"}, 403)
            return

        if path == "/api/remote/host":
            # Host pushes its room's snapshot + drains that room's commands. Body:
            # {room, now, queue, settings, ackSeq} → {ok, rev, commands:[…]}.
            try:
                self._send_json(_room_host_sync(json.loads(raw or b"{}")))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, 400)
            return
        if path == "/api/remote/song":
            # The host publishes the prepared lyric lines of its current song. Body:
            # {room, songRev, id, doc} → {ok, songRev}. Same drained-body + origin gates as
            # every POST, plus a tighter cap than MAX_POST_BYTES (a song is 10–40 KB).
            if len(raw) > SONG_DOC_MAX:
                self._send_json({"ok": False, "error": "request too large"}, 413)
                return
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
                res = _room_put_song(body.get("room"), body.get("songRev"),
                                     body.get("id"), body.get("doc"))
                if res.get("ok"):
                    self._send_json(res)
                else:
                    self._send_json(res, 403 if res.get("error") == "no-room" else 400)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, 400)
            return
        if path.startswith("/api/remote/admin/"):
            self._handle_admin_post(path, raw)
            return
        if path == "/api/remote/command":
            # A guest posts an intent to a room. Body: {room, type, …, by} → {ok, seq}.
            # The room code gates control: an unknown/dead room is rejected (403 no-room).
            # A command over REMOTE_CMD_MAX_BYTES is refused whole (413, audit A4).
            # An `admin` command also needs the room's admin token in X-Karaeoke-Admin (401).
            try:
                cmd = json.loads(raw or b"{}")
                if _command_too_large(cmd):
                    self._send_json({"ok": False, "error": "command too large"}, 413)
                    return
                room = cmd.get("room") if isinstance(cmd, dict) else None
                admin_ok = False
                if isinstance(cmd, dict) and cmd.get("type") == "admin":
                    admin_ok = _admin_token_ok(self.headers.get(ADMIN_HEADER), room)
                    if not admin_ok:
                        self._send_json({"ok": False, "error": "admin"}, 401)
                        return
                seq = _room_add_command(room, cmd, admin_ok=admin_ok)
                if seq:
                    self._send_json({"ok": True, "seq": seq})
                else:
                    self._send_json({"ok": False, "error": "no-room"}, 403)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, 400)
            return
        if path == "/api/youtube-search":
            # Keyless YouTube search proxy. Body: {"q": "<query>"} → {"ok", "items":[…]}.
            # Errors are non-fatal (200 with empty items) so the UI just shows nothing.
            try:
                body = json.loads(raw or b"{}")
                query = (body.get("q") or "").strip()
                try:
                    n = int(body.get("maxResults") or 20)
                except (TypeError, ValueError):
                    n = 20
                n = max(1, min(50, n))  # clamp so a caller can't request an unbounded scrape
                items = _youtube_search(query, n) if query else []
                self._send_json({"ok": True, "items": items})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "items": [], "error": str(exc)[:200]})
            return
        if path == "/api/youtube-block":
            # Client reports videoIds that can't be embedded → shared blocklist (filtered for all).
            # Body: {"videoIds":[...]} or {"videoId":"..."} → {"ok", "count": total}.
            try:
                if not _yt_block_allowed(self.client_address[0]):
                    self._send_json({"ok": False, "error": "rate limited"}, 429)
                    return
                payload = json.loads(raw or b"{}")
                ids = payload.get("videoIds")
                if not isinstance(ids, list):
                    ids = [payload.get("videoId")] if payload.get("videoId") else []
                ids = ids[:500]  # bounded, but roomy enough for a client's boot-time seed
                self._send_json({"ok": True, "count": _add_yt_blocked(ids)})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]})
            return
        if path == "/api/unplayable":
            # A song file that did not play in the app (§5.60). Body: {filename, kind, reason} →
            # {ok, n}; 404 for a name the library does not have, 429 past 30 a minute per client.
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, RecursionError):
                self._send_json({"ok": False, "error": "bad json"}, 400)
                return
            if not isinstance(body, dict):
                self._send_json({"ok": False, "error": "body must be a JSON object"}, 400)
                return
            res, code = _record_unplayable(body.get("filename"), body.get("kind"), body.get("reason"),
                                           str(self.client_address[0]))
            self._send_json(res, code)
            return
        if path == "/api/played":
            # One play of one song, counted. Body: {"id": "<song id>"} → {"ok", "count"}.
            # The client decides WHEN a play counts (src/js/play-counts.js); this only counts.
            # 507 when the table is full and the id is new: retrying cannot help, so not a 429.
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, RecursionError):   # RecursionError: "[[[[…" nested past the limit
                self._send_json({"ok": False, "error": "bad json"}, 400)
                return
            song_id = body.get("id") if isinstance(body, dict) else None
            if not _valid_song_id(song_id):
                self._send_json({"ok": False, "error": "bad id"}, 400)
                return
            count = _record_play(song_id)
            if count is None:
                self._send_json({"ok": False, "error": "playcounts full"}, 507)
            else:
                self._send_json({"ok": True, "count": count})
            return
        if path == "/api/library/rebuild":
            # Settings → Library → Rebuild. This computer only, the kiosk Exit's check (the Origin
            # check above has run too); 202 and the build runs in the background, 409 while one
            # already does. GET /api/library/status shows its progress.
            if not _is_local_request(self.client_address[0], self.headers):
                self._send_json({"ok": False, "error": "only this computer can rebuild the song list"}, 403)
                return
            if not _start_library_build():
                self._send_json({"ok": False, "error": "a rebuild is already running"}, 409)
                return
            self._send_json({"ok": True, "building": True}, 202)
            return
        if path == "/api/library/check":
            # Settings → Library → Add songs → Check files first (M8). Body {"path": "<absolute
            # path of a folder or .zip on this computer>"} → 200 the add-songs REPORT
            # (tools/pack.py add). This computer only, like Rebuild; it reads a path, never an
            # upload, writes nothing, and lists nothing beyond the REPORT of that path.
            if not _is_local_request(self.client_address[0], self.headers):
                self._send_json({"ok": False, "error": "only this computer can check files"}, 403)
                return
            self._handle_library_check(raw)
            return
        if path == "/api/library/pack-my-songs":
            # Settings → Library → Pack my songs (M8). 202 and it runs in the background under the
            # rebuild's lock: pack.my_songs, then a rebuild; GET /api/library/status shows the
            # progress and then "pack", the result.
            if not _is_local_request(self.client_address[0], self.headers):
                self._send_json({"ok": False, "error": "only this computer can pack your songs"}, 403)
                return
            started = _start_pack_my_songs()
            if started is None:
                self._send_json({"ok": False, "error": "a rebuild or a pack is already running"}, 409)
            elif not started:
                self._send_json({"ok": False, "error": pack.NOTHING_TO_PACK}, 400)
            else:
                self._send_json({"ok": True, "packing": True}, 202)
            return
        if path == "/api/quit" and self._kiosk():
            # The kiosk's Exit button. Reply first, then stop serve_forever from another thread
            # (shutdown() blocks until the loop exits, so it must not run on a handler that the
            # loop is waiting on). main()'s finally then flushes the play counts as Ctrl+C does.
            if not _is_local_request(self.client_address[0], self.headers):
                self._send_json({"ok": False, "error": "only the kiosk screen can quit"}, 403)
                return
            self._send_json({"ok": True})
            sys.stderr.write("  Exit pressed on the kiosk screen — stopping.\n")
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self.send_error(404)

    def _handle_library_check(self, raw) -> None:
        """POST /api/library/check after the this-computer check: 400 for a body without an
        absolute path of a folder or a .zip, 409 while a build, a pack or another check runs."""
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            self._send_json({"ok": False, "error": "bad json"}, 400)
            return
        given = body.get("path") if isinstance(body, dict) else None
        if not isinstance(given, str) or not given.strip() or "\x00" in given:
            self._send_json({"ok": False, "error": "give the path of a folder or a .zip on this computer"}, 400)
            return
        if not os.path.isabs(given):
            self._send_json({"ok": False, "error": "the path must be absolute"}, 400)
            return
        if not (os.path.isdir(given)
                or (os.path.isfile(given) and os.path.splitext(given)[1].lower() == ".zip")):
            self._send_json({"ok": False, "error": "not a folder or a .zip on this computer"}, 400)
            return
        if _library_build_lock.locked():
            self._send_json({"ok": False, "error": "a rebuild or a pack is running; check again after it"}, 409)
            return
        if not _library_check_lock.acquire(blocking=False):
            self._send_json({"ok": False, "error": "a check is already running"}, 409)
            return
        try:
            report = pack.check(given, DATA_DIR, max_files=LIBRARY_CHECK_MAX_FILES)
        except pack.InputError as exc:
            self._send_json({"ok": False, "error": str(exc)[:300]}, 400)
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        finally:
            _library_check_lock.release()
        self._send_json(report)

    def _kiosk(self) -> bool:
        """Was this server started with --kiosk? (main() sets httpd.kiosk; tests set it too.)"""
        return bool(getattr(self.server, "kiosk", False))

    def log_message(self, fmt, *args):
        # quieter: only log non-200s and the initial page
        msg = fmt % args
        # The event stream is quiet too: a 200 that lives for minutes, and the 400/404 of a
        # phone whose host left, are routine. Only "busy" (a cap was hit) is worth a line.
        if getattr(self, "path", "").startswith("/api/remote/events") and " 503 " not in msg:
            return
        if " 200 " not in msg or self.path in ("/", "/index.html"):
            sys.stderr.write(f"  {self.address_string()} — {msg}\n")


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _browser_urls(host, port):
    """(this machine's URL, the network URL) that main() prints, and opens the first of.

    A wildcard bind (0.0.0.0, ::, or "") is no address to open: http://0.0.0.0/ is not a secure
    page (no MIDI songs, no microphone) and does not load at all on Windows (audit A6). So this
    machine gets http://127.0.0.1:<port>/, the origin a default run opens (its settings and queue
    carry over), and the network URL is the LAN address /api/remote/info reports ("" when none
    was found). Any other host is opened as given, and the network URL is None."""
    def url(h):
        return f"http://[{h}]:{port}/" if ":" in h else f"http://{h}:{port}/"
    try:
        wildcard = host == "" or ipaddress.ip_address(host).is_unspecified
    except ValueError:      # a host name, e.g. localhost
        wildcard = False
    if not wildcard:
        return url(host), None
    lan = _lan_ip()
    return url("127.0.0.1"), ("" if _is_loopback_addr(lan) else url(lan))


def main() -> int:
    ap = argparse.ArgumentParser(description="Serve the offline Ka-Rae-oke player.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-setup", action="store_true", help="skip first-run downloads")
    ap.add_argument("--no-open", action="store_true", help="don't open a browser")
    ap.add_argument("--kiosk", action="store_true",
                    help="kiosk host (serve-lan.sh on a Steam Deck): this machine's page gets an Exit "
                         "button that stops the server (POST /api/quit, loopback only)")
    args = ap.parse_args()

    # Windows consoles default to cp1252 and choke on ✓/→/♪ — force UTF-8.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    if not args.no_setup:
        setup()

    # The song index (data/songs/ + data/song_packs/) behind /song/<filename>: built once here,
    # so the first song request does not wait for it.
    t0 = time.monotonic()
    try:
        index = _song_index()
    except OSError as exc:
        print(f"  ! song index: {exc} (retried on the first /song/ request)", file=sys.stderr)
    else:
        problems = sum(1 for n in index.notices if n["level"] == "problem")
        print(f"  song index: {len(index.entries())} files, {len(index.sources)} sources, "
              f"{problems} problems ({time.monotonic() - t0:.1f} s)")
    # No song catalog yet (a first start): build it in the background, as Settings → Library does.
    if not os.path.exists(_song_catalog_path()) and _start_library_build():
        print("  song catalog: none yet; building it in the background (Settings → Library)")

    _load_yt_blocklist()  # shared YouTube embed blocklist (filtered from search results)

    os.chdir(SRC)  # the app (src/) IS the web root — served at "/"; data URLs route to DATA_DIR
    handler = functools.partial(Handler, directory=SRC)

    try:
        httpd = ThreadingServer((args.host, args.port), handler)
    except OSError as exc:
        print(f"Could not bind {args.host}:{args.port} — {exc}\nTry --port <other>.", file=sys.stderr)
        return 1
    httpd.kiosk = args.kiosk
    url, lan_url = _browser_urls(args.host, args.port)

    print("=" * 58)
    print("  Ka-Rae-oke is running")
    print(f"  →  {url}")
    if lan_url:
        print(f"  on the network: {lan_url}")
    elif lan_url is not None:
        print("  on the network: no address found (is this machine on a network?)")
    print(f"  data: {DATA_DIR}")
    if args.kiosk:
        print("  kiosk: Exit on this machine's screen stops the server")
    print("  Ctrl+C to stop")
    print("=" * 58)

    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    # SIGTERM (serve-lan.sh's kiosk cleanup, `docker stop`) is a clean stop, like Ctrl+C: the
    # same KeyboardInterrupt path, so a play still inside its debounce window is written. It
    # matters for the kiosk: a background job of a non-interactive shell starts with SIGINT
    # IGNORED, so Ctrl+C in serve-lan.sh never reaches this process — the script's TERM does.
    def _on_sigterm(signum, frame):  # noqa: ARG001
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError, AttributeError):  # not the main thread / no SIGTERM here
        pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
        _flush_playcounts()  # a play still inside its debounce window must outlive a Ctrl+C
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
