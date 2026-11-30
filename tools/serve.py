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
import http.server
import ipaddress
import json
import os
import posixpath
import select
import signal
import socket
import socketserver
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser

# Sibling modules in tools/: `python tools/serve.py` (from any cwd) puts the script's own
# directory first on sys.path, and the tests put tools/ there themselves. Top-level on purpose —
# main() chdirs into src/ later.
import song_index
import pack
import library_api
import playcounts
import relay
import yt_search

# The blocks that used to live here. Each reads the shared settings (DATA_DIR, the file paths below)
# through this module at call time, so a value set on serve — by a test, or the app — is seen there.
for _sibling in (library_api, playcounts, relay, yt_search):
    _sibling.bind(sys.modules[__name__])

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

# The header the phone's Host tab sends its admin token in (see relay.py): never a URL, since
# request lines are logged and headers are not.
ADMIN_HEADER = "X-Karaeoke-Admin"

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


# An app that embeds this server can name the address guests should use (the Android app,
# android/): on a phone that is itself the Wi-Fi hotspot, the route lookup in _lan_ip() picks the
# MOBILE DATA interface, which no guest can reach. None = no provider (the route decides).
_lan_ip_provider = None


def set_lan_ip_provider(provider) -> None:
    """Lets an app that embeds this server supply the LAN address guests should use.

    `provider()` returns an IPv4 string, or a falsy value to let the route lookup decide; an
    exception counts as no answer. None removes it. The QR code's /api/remote/info and the start
    banner both ask _lan_ip(), so both follow it. Used by android/app/src/main/python/karaeoke_boot.py
    (test/test_serve_android_hooks.py, test/test_android_contract.py)."""
    global _lan_ip_provider
    if provider is not None and not callable(provider):
        raise TypeError("set_lan_ip_provider needs a callable or None")
    _lan_ip_provider = provider


def _lan_ip() -> str:
    """Best-effort primary LAN IPv4 of this host: the embedding app's answer when it gives one
    (set_lan_ip_provider), else the route lookup. The UDP 'connect' only selects a route (no
    packets are sent). Falls back to 127.0.0.1 when offline."""
    provider = _lan_ip_provider
    if provider is not None:
        try:
            ip = provider()
        except Exception:  # noqa: BLE001 — an app's lookup failing must never stop the server
            ip = None
        if ip:
            return str(ip)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _flush_playcounts() -> bool:
    """Write the play counts now if a play changed them (shutdown, the app being hidden).
    The table and its debounce timer live in playcounts.py. False when the write failed."""
    return playcounts._flush_playcounts()


def flush_playcounts() -> bool:
    """Public: write the play counts now if a play changed them. For an app that embeds this
    server and can be stopped without warning (android/: called when the app is hidden).
    False when the write failed."""
    return _flush_playcounts()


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
                return self._send_json(playcounts._unplayable_doc())   # the song files that did not play (§5.60)
            if path == "/api/playcounts":
                return self._send_json(playcounts._playcounts_doc())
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
            index = library_api._song_index()
            entry, body = self._song_resolve(index, name)
        except (OSError, ValueError) as exc:  # a cap or CRC refusal, an unreadable pack
            self.log_message("song %r: %s", name, exc)
            return self._song_status(500, head)
        if entry is None:
            return self._song_status(404, head)

        etag = f'"{entry.rev}"'
        if relay._etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.end_headers()
            return
        ext = os.path.splitext(entry.filename)[1].lower()
        ctype = library_api.SONG_TYPES.get(ext) or self.extensions_map.get(ext) or "application/octet-stream"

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
        span = library_api._song_range(self.headers.get("Range"), size)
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
            n = min(library_api.SONG_CHUNK, left)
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
                if os.path.splitext(entry.filename)[1].lower() in library_api._SONG_RAW_EXTS:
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
            streams, rooms = relay._sse_counts()   # for soak tests: open event streams, live rooms
            self._send_json({"ok": True, "lanUrl": f"http://{_lan_ip()}:{port}", "port": port,
                             "streams": streams, "rooms": rooms})
            return
        # GET /api/remote/state?room=<code>[&since=<rev>] → that room's snapshot (short-circuits
        # to {unchanged:true} when the caller's rev is current; {error:'no-room'} for a dead code).
        if path == "/api/remote/state":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._send_json(relay._room_state(qs.get("room", [""])[0], qs.get("since", [None])[0]))
            return
        # GET /api/remote/events?room=&role=guest|host&cid= → a Server-Sent Events stream.
        if path == "/api/remote/events":
            self._handle_events()
            return
        # GET /api/remote/song?room=<code> → the lyric document the host published.
        if path == "/api/remote/song":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._send_json(relay._room_get_song(qs.get("room", [""])[0]))
            return
        # GET /api/remote/admin/doc?room=<code> + the X-Karaeoke-Admin header → the host's
        # settings document, for the phone's Host tab (§5.59). 401 without a token for that room.
        if path == "/api/remote/admin/doc":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            room = qs.get("room", [""])[0]
            if not relay._admin_token_ok(self.headers.get(ADMIN_HEADER), room):
                self._send_json({"ok": False, "error": "admin"}, 401)
                return
            res = relay._room_get_admin(room)
            self._send_json(res, 200 if res.get("ok") else 403)
            return
        self.send_error(404)

    def _handle_events(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        cid = qs.get("cid", [""])[0]
        role = qs.get("role", [""])[0]
        if not relay._CID_RE.match(cid):
            self._send_json({"ok": False, "error": "cid"}, 400)
            return
        if role not in relay._SSE_ROLES:
            self._send_json({"ok": False, "error": "role"}, 400)
            return
        code = relay._norm_room(qs.get("room", [""])[0])
        live = False
        if code:
            with relay._remote_lock:
                relay._gc_rooms_locked()
                live = relay._room_live_locked(code) is not None
        if not live:
            self._send_json({"ok": False, "error": "no-room"}, 404)
            return
        slot = relay._sse_slot_acquire(code, role, cid)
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
            relay._sse_serve(slot, code, role, self._sse_write, self._sse_peer_closed)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            relay._sse_slot_release(slot)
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
            identity, gz, etag = relay._compact_catalog()
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        if relay._etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gzip = relay._accepts_gzip(self.headers.get("Accept-Encoding"))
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
            found = library_api._song_catalog_body()
        except OSError as exc:
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        if found is None:
            self._send_json({"ok": False, "error": "no song catalog yet"}, 404)
            return
        gz, etag = found
        if relay._etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)          # bodiless by definition, so no Content-Length
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gzip = relay._accepts_gzip(self.headers.get("Accept-Encoding"))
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
                body = library_api._library_status(_is_local_request(self.client_address[0], self.headers))
            else:
                body = library_api._library_notices()
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        self._send_json(body)

    def _handle_backgrounds_get(self):
        # GET /api/backgrounds → the stage background media, rescanned on every call (a
        # folder dropped in while the app runs shows up on the next fetch; no cache to go
        # stale). The files themselves are served by the /bgv/ and /bgphoto/ data routes.
        try:
            listing = library_api._list_backgrounds(DATA_DIR)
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
        span = library_api._song_range(self.headers.get("Range"), size)   # the /song/ parse (audit A11)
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
        if path == "/api/remote/admin/doc" and len(raw) > relay.ADMIN_DOC_MAX:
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
            res, code = relay._admin_hello(body.get("room"), body.get("name"), client)
        elif path == "/api/remote/admin/login":
            res, code = relay._admin_login(body.get("room"), body.get("name"), body.get("password"), client)
        elif path == "/api/remote/admin/logout":
            relay._admin_logout(self.headers.get(ADMIN_HEADER))
            res, code = {"ok": True}, 200
        elif path == "/api/remote/admin/doc":
            res = relay._room_put_admin(body.get("room"), body.get("doc"))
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
                self._send_json(relay._room_host_sync(json.loads(raw or b"{}")))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, 400)
            return
        if path == "/api/remote/song":
            # The host publishes the prepared lyric lines of its current song. Body:
            # {room, songRev, id, doc} → {ok, songRev}. Same drained-body + origin gates as
            # every POST, plus a tighter cap than MAX_POST_BYTES (a song is 10–40 KB).
            if len(raw) > relay.SONG_DOC_MAX:
                self._send_json({"ok": False, "error": "request too large"}, 413)
                return
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
                res = relay._room_put_song(body.get("room"), body.get("songRev"),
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
                if relay._command_too_large(cmd):
                    self._send_json({"ok": False, "error": "command too large"}, 413)
                    return
                room = cmd.get("room") if isinstance(cmd, dict) else None
                admin_ok = False
                if isinstance(cmd, dict) and cmd.get("type") == "admin":
                    admin_ok = relay._admin_token_ok(self.headers.get(ADMIN_HEADER), room)
                    if not admin_ok:
                        self._send_json({"ok": False, "error": "admin"}, 401)
                        return
                seq = relay._room_add_command(room, cmd, admin_ok=admin_ok)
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
                items = yt_search._youtube_search(query, n) if query else []
                self._send_json({"ok": True, "items": items})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "items": [], "error": str(exc)[:200]})
            return
        if path == "/api/youtube-block":
            # Client reports videoIds that can't be embedded → shared blocklist (filtered for all).
            # Body: {"videoIds":[...]} or {"videoId":"..."} → {"ok", "count": total}.
            try:
                if not yt_search._yt_block_allowed(self.client_address[0]):
                    self._send_json({"ok": False, "error": "rate limited"}, 429)
                    return
                payload = json.loads(raw or b"{}")
                ids = payload.get("videoIds")
                if not isinstance(ids, list):
                    ids = [payload.get("videoId")] if payload.get("videoId") else []
                ids = ids[:500]  # bounded, but roomy enough for a client's boot-time seed
                self._send_json({"ok": True, "count": yt_search._add_yt_blocked(ids)})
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
            res, code = playcounts._record_unplayable(body.get("filename"), body.get("kind"), body.get("reason"),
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
            if not playcounts._valid_song_id(song_id):
                self._send_json({"ok": False, "error": "bad id"}, 400)
                return
            count = playcounts._record_play(song_id)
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
            if not library_api._start_library_build():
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
            started = library_api._start_pack_my_songs()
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
        if library_api._library_build_lock.locked():
            self._send_json({"ok": False, "error": "a rebuild or a pack is running; check again after it"}, 409)
            return
        if not library_api._library_check_lock.acquire(blocking=False):
            self._send_json({"ok": False, "error": "a check is already running"}, 409)
            return
        try:
            report = pack.check(given, DATA_DIR, max_files=library_api.LIBRARY_CHECK_MAX_FILES)
        except pack.InputError as exc:
            self._send_json({"ok": False, "error": str(exc)[:300]}, 400)
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)[:200]}, 500)
            return
        finally:
            library_api._library_check_lock.release()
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
        index = library_api._song_index()
    except OSError as exc:
        print(f"  ! song index: {exc} (retried on the first /song/ request)", file=sys.stderr)
    else:
        problems = sum(1 for n in index.notices if n["level"] == "problem")
        print(f"  song index: {len(index.entries())} files, {len(index.sources)} sources, "
              f"{problems} problems ({time.monotonic() - t0:.1f} s)")
    # No song catalog yet (a first start): build it in the background, as Settings → Library does.
    if not os.path.exists(library_api._song_catalog_path()) and library_api._start_library_build():
        print("  song catalog: none yet; building it in the background (Settings → Library)")

    yt_search._load_yt_blocklist()  # shared YouTube embed blocklist (filtered from search results)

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
