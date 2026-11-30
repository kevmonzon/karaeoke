#!/usr/bin/env python3
"""
test_serve_hardening.py — how serve.py answers hostile or odd requests (the 2026-11-29 audit).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

  * A1   an encoded ".." under a data route (/bgv/%2e%2e/…, /bgv/..%2f…) is a 404, never a file of
         the data folder; no folder is listed anywhere; the background routes, symlinks included,
         still serve.
  * A4   a guest command over REMOTE_CMD_MAX_BYTES is refused (413) and never stored; the largest
         command a phone sends fits with room to spare.
  * A6   --host 0.0.0.0 (or ::) prints and opens http://127.0.0.1:<port>/ and prints the LAN URL.
  * A11  a Range number of thousands of digits gets the answer an unbounded int() gives (206 / 416).
  * A12  ?since=² (or any non-ASCII digit, or a huge number) is simply "not current".
  * A13  a YouTube id with a trailing newline is not a YouTube id.
  * D8   the QR-encoder message no longer says the remote is off by default.
  * I3   an uncaught error in a handler is a JSON 500 with a Content-Length, not an empty reply,
         and only when nothing of a response is out yet (never on the event stream).

A real serve.ThreadingServer on an ephemeral 127.0.0.1 port (loopback only), as in the other
test_serve_*.py files. serve.DATA_DIR points at a temporary folder; nothing reads or writes the real
data/ folder, and nothing reaches the network: main() runs with a fake server, a fake browser and a
fake LAN-address lookup, and setup() with a fake download.

Every number-parsing test passes the same on Python 3.8 (no int() digit limit) and on 3.11+.
"""

import contextlib
import functools
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import serve  # noqa: E402
import library_api  # noqa: E402
import playcounts  # noqa: E402
import relay  # noqa: E402
import yt_search  # noqa: E402
import song_index  # noqa: E402

ROOM = "ROOM01"
HUGE = "9" * 5000                     # past Python 3.11+'s 4,300-digit int() limit
SECRETS = {                           # data-folder files no URL may reach
    "song_packs/p.zip": b"PK\x03\x04 pack secret",
    ".local-note": b"dotfile secret",
    "review-answers.csv": b"answers secret",
    "playcounts.json": b'{"playcounts": "secret"}',
    "song-catalog.json": b'{"catalog": "secret"}',
    ".trash/2026-11-29/songs/a.kar": b"trash secret",
}
# Names a folder listing of the data folder (or of song_packs/, .trash/) would show.
LISTING_NAMES = (b"song_packs", b"p.zip", b".local-note", b"review-answers", b".trash", b"a.kar")


def inside(path, root):
    path, root = os.path.normpath(path), os.path.normpath(root)
    return os.path.commonpath([path, root]) == root


class ServerCase(unittest.TestCase):
    """A temporary root: data/ (serve.DATA_DIR) and app/ (the static root) with a server on it."""

    def setUp(self):
        cm = contextlib.redirect_stderr(io.StringIO())     # non-200s and tracebacks are logged
        self.stderr = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.data = os.path.join(self.root, "data")
        self.app = os.path.join(self.root, "app")
        os.makedirs(self.data)
        os.makedirs(self.app)
        self.put_app("index.html", b"<!doctype html><title>stage</title>")
        self.put_app("app.js", b"export const app = 1;\n")
        self.put_app("js/a.js", b"// a module\n")
        for target, name, patch in ((serve, "DATA_DIR", self.data), (library_api, "SONG_INDEX", None)):
            p = mock.patch.object(target, name, patch)
            p.start()
            self.addCleanup(p.stop)
        relay._rooms.clear()
        relay._sse_slots.clear()
        self.addCleanup(relay._rooms.clear)
        self.addCleanup(relay._sse_slots.clear)
        handler = functools.partial(serve.Handler, directory=self.app)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever,
                                  kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(self.conn.close)

    def put(self, rel, data=b""):
        path = os.path.join(self.data, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def put_app(self, rel, data):
        path = os.path.join(self.app, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)

    def symlink(self, target, rel):
        link = os.path.join(self.data, *rel.split("/"))
        os.makedirs(os.path.dirname(link), exist_ok=True)
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:   # Windows without the privilege
            self.skipTest(f"symlinks unavailable: {exc}")

    def call(self, path, method="GET", headers=None, body=None):
        """(status, {lower-case header: value}, body) on the test's one keep-alive connection."""
        self.conn.request(method, path, body=body, headers=headers or {})
        r = self.conn.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data

    def post(self, path, obj):
        body = json.dumps(obj).encode("utf-8")
        return self.call(path, "POST", {"Content-Type": "application/json"}, body)

    def raw(self, request):
        """Send one raw request on a new socket; everything the server sends before it closes."""
        c = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            c.sendall(request.encode("latin-1") if isinstance(request, str) else request)
            out = b""
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    return out
                out += chunk
        finally:
            c.close()

    def raw_get(self, path):
        return self.raw(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\n\r\n")

    def host_push(self):
        return relay._room_host_sync({"room": ROOM, "now": None, "queue": [], "settings": {}})

    def assert_framed(self, headers, body, method="GET"):
        """An exact Content-Length, and the socket kept for the next request."""
        self.assertIn("content-length", headers)
        if method != "HEAD":
            self.assertEqual(int(headers["content-length"]), len(body))
        self.assertNotEqual(headers.get("connection", "").lower(), "close")


# ---------------------------------------------------------------------------------------
# A1: the data routes are decided on the decoded, normalised path
# ---------------------------------------------------------------------------------------
class TestDataRouteDecision(ServerCase):
    DATA = ("/bgv/a.mp4", "/bgphoto/beach/b.jpg", "/soundfont.sf2", "/soundfont.sf2?rev=1",
            "/bgv/./a.mp4", "/bgv/x/../a.mp4", "/%62gv/a.mp4", "/bgv/caf%C3%A9.mp4",
            "/bgv/../bgphoto/b.jpg")
    REFUSE = ("/bgv/%2e%2e/song_packs/p.zip", "/bgv/..%2fsong_packs/p.zip",
              "/bgv/%2e%2e%2fsong_packs%2fp.zip", "/bgv/.%2e/", "/bgv/%2E%2E/", "/bgv/%2e./x",
              "/bgphoto/x/%2e%2e/%2e%2e/review-answers.csv", "/bgv/", "/bgv/x/..", "/bgv/%2e%2e",
              "/bgv/../../secret.txt", "/bgv/../bgphoto", "/%62gv/%2e%2e/p.zip")
    APP = ("/", "/index.html", "/bgv", "/bgvx/a.mp4", "/bgphotos/a.jpg", "/song-catalog.json",
           "/x/../index.html", "/soundfont.sf2/../p.zip", "//bgv/../p.zip")

    def test_each_path_takes_the_route_its_normalised_form_names(self):
        for url in self.DATA:
            self.assertEqual(serve._data_route(url)[0], "data", url)
        for url in self.REFUSE:
            self.assertEqual(serve._data_route(url)[0], "refuse", url)
        for url in self.APP:
            self.assertEqual(serve._data_route(url)[0], "app", url)

    def test_a_refused_path_never_translates_outside_its_own_folder(self):
        h = serve.Handler.__new__(serve.Handler)
        h.directory = self.app
        for url in self.REFUSE:
            folder = os.path.join(self.data, serve._data_route(url)[1].strip("/"))
            got = h.translate_path(url)
            self.assertTrue(inside(got, folder), (url, got))
        self.assertEqual(h.translate_path("/bgv/a.mp4"), os.path.join(self.data, "bgv", "a.mp4"))
        self.assertEqual(h.translate_path("/%62gv/a.mp4"), os.path.join(self.data, "bgv", "a.mp4"))
        self.assertTrue(inside(h.translate_path("/x/../index.html"), self.app))


class TestDataFolderStaysPrivate(ServerCase):
    UPS = ("%2e%2e/", "..%2f", "%2e%2e%2f", ".%2e/", "%2E%2E/", "%2e./", "x/%2e%2e/%2e%2e/",
           "x/..%2f..%2f", "../")
    TARGETS = tuple(SECRETS) + ("", "song_packs/", ".trash/", "song_packs%2fp.zip")

    def setUp(self):
        super().setUp()
        for rel, data in SECRETS.items():
            self.put(rel, data)
        self.put("bgv/clip.mp4", b"clip")
        self.put("bgphoto/p.jpg", b"\xff\xd8photo")

    def test_an_encoded_dot_dot_never_reaches_the_data_folder(self):
        checked = 0
        for prefix in serve.DATA_URL_PREFIXES:
            for up in self.UPS:
                for target in self.TARGETS:
                    url = prefix + up + target
                    for method, headers in (("GET", None), ("GET", {"Range": "bytes=0-3"}),
                                            ("HEAD", None)):
                        status, got, body = self.call(url, method, headers)
                        self.assertEqual(status, 404, (method, url, headers))
                        for secret in SECRETS.values():
                            self.assertNotIn(secret, body, (method, url))
                            self.assertNotIn(secret[:4], body, (method, url))
                        for name in LISTING_NAMES:
                            self.assertNotIn(name, body, (method, url))
                        self.assert_framed(got, body, method)
                        checked += 1
        self.assertGreater(checked, 500)
        # Every refusal carried its length: the same socket still serves the real routes.
        self.assertEqual(self.call("/bgv/clip.mp4")[::2], (200, b"clip"))

    def test_the_raw_repro_is_a_plain_404(self):
        # The audit's own requests, byte for byte on fresh sockets.
        for path in ("/bgv/%2e%2e/song_packs/p.zip", "/bgv/..%2fsong_packs/p.zip",
                     "/bgv/%2e%2e/", "/bgv/%2e%2e/.local-note"):
            reply = self.raw_get(path)
            self.assertTrue(reply.startswith(b"HTTP/1.1 404 "), (path, reply[:40]))
            self.assertNotIn(b"PK\x03\x04", reply)
            self.assertNotIn(b"dotfile secret", reply)
            self.assertNotIn(b"song_packs", reply.split(b"\r\n\r\n", 1)[1])

    def test_no_folder_is_ever_listed(self):
        self.put("bgv/party/one.mp4", b"1")
        status, _, body = self.call("/")
        self.assertEqual((status, body), (200, b"<!doctype html><title>stage</title>"))  # index.html
        for url in ("/js/", "/bgv/", "/bgphoto/", "/bgv/party/", "/bgv/party/?x=1"):
            for method in ("GET", "HEAD"):
                status, got, body = self.call(url, method)
                self.assertEqual(status, 404, (method, url))
                self.assertNotIn(b"a.js", body)
                self.assertNotIn(b"one.mp4", body)
                self.assertNotIn(b"clip.mp4", body)
                self.assert_framed(got, body, method)
        self.assertEqual(self.call("/js/a.js")[::2], (200, b"// a module\n"))


class TestBackgroundRoutesStillServe(ServerCase):
    def test_clips_photos_and_the_soundfont(self):
        self.put("bgv/clip.mp4", b"0123456789")
        self.put("bgv/café #1.mp4", b"accent")
        self.put("bgphoto/beach/p.jpg", b"\xff\xd8photo")
        self.put("soundfont.sf2", b"RIFF\x00\x00\x00\x00sfbk")
        self.assertEqual(self.call("/bgv/clip.mp4")[::2], (200, b"0123456789"))
        status, headers, body = self.call("/bgv/clip.mp4", headers={"Range": "bytes=2-5"})
        self.assertEqual((status, body, headers["content-range"]), (206, b"2345", "bytes 2-5/10"))
        self.assertEqual(self.call("/bgv/caf%C3%A9%20%231.mp4")[::2], (200, b"accent"))
        self.assertEqual(self.call("/%62gv/clip.mp4")[::2], (200, b"0123456789"))
        self.assertEqual(self.call("/bgv/x/../clip.mp4")[::2], (200, b"0123456789"))
        self.assertEqual(self.call("/bgphoto/beach/p.jpg")[::2], (200, b"\xff\xd8photo"))
        self.assertEqual(self.call("/soundfont.sf2?rev=2")[::2], (200, b"RIFF\x00\x00\x00\x00sfbk"))
        status, headers, _ = self.call("/bgv/clip.mp4", "HEAD")
        self.assertEqual((status, headers["content-length"]), (200, "10"))

    def test_symlinked_folders_and_clips_are_still_followed(self):
        # No realpath rule: a kind folder or a clip that is a symlink inside the data dir serves.
        self.put("pics/p.jpg", b"\xff\xd8linked photo")
        self.put("clips/song.mp4", b"linked clip")
        self.symlink(os.path.join(self.data, "pics"), "bgphoto")
        self.symlink(os.path.join(self.data, "clips", "song.mp4"), "bgv/in.mp4")
        self.assertEqual(self.call("/bgphoto/p.jpg")[::2], (200, b"\xff\xd8linked photo"))
        self.assertEqual(self.call("/bgv/in.mp4")[::2], (200, b"linked clip"))
        status, _, body = self.call("/bgv/in.mp4", headers={"Range": "bytes=0-5"})
        self.assertEqual((status, body), (206, b"linked"))


# ---------------------------------------------------------------------------------------
# A4: a guest command has a size cap
# ---------------------------------------------------------------------------------------
def biggest_song_command():
    """The largest command remote.js builds (songCommand + cmd): a library copy whose name and
    artist fill one 255-byte filename with 3-byte characters, a 24-character nickname."""
    return {"type": "priority", "ref": {"i": 1234567, "code": "123456"}, "source": "SBA",
            "name": "歌" * 85, "artist": "歌" * 85, "kind": "audio", "by": "W" * 24, "room": ROOM}


def biggest_youtube_command():
    """A YouTube result: 100-character title and channel, all four-byte characters."""
    return {"type": "enqueue", "kind": "youtube", "videoId": "abcdefghijk",
            "name": "\U0001f3a4" * 100, "artist": "\U0001f3b5" * 100, "by": "W" * 24, "room": ROOM}


def padded(size):
    """A command whose json.dumps is exactly `size` bytes."""
    cmd = {"type": "react", "emoji": "x", "room": ROOM, "pad": ""}
    cmd["pad"] = "p" * (size - len(json.dumps(cmd)))
    assert len(json.dumps(cmd)) == size
    return cmd


class TestCommandSizeCap(ServerCase):
    def test_the_largest_phone_commands_fit_with_room_to_spare(self):
        self.host_push()
        for cmd in (biggest_song_command(), biggest_youtube_command()):
            self.assertLess(2 * len(json.dumps(cmd)), relay.REMOTE_CMD_MAX_BYTES, cmd["type"])
            status, headers, body = self.post("/api/remote/command", cmd)
            self.assertEqual(status, 200, body)
            self.assertTrue(json.loads(body)["ok"])
        got = relay._room_host_sync({"room": ROOM, "ackSeq": 0})["commands"]
        self.assertEqual([c["name"] for c in got], ["歌" * 85, "\U0001f3a4" * 100])

    def test_an_oversized_command_is_refused_whole_and_never_stored(self):
        self.host_push()
        for junk in ("x" * 9000, "x" * 900_000):
            status, headers, body = self.post("/api/remote/command",
                                              {"room": ROOM, "type": "enqueue", "junk": junk})
            self.assertEqual(status, 413)
            self.assertEqual(json.loads(body), {"ok": False, "error": "command too large"})
            self.assert_framed(headers, body)
        self.assertEqual(relay._room_host_sync({"room": ROOM, "ackSeq": 0})["commands"], [])
        # The same socket goes on: a normal command right after is accepted, as seq 1.
        status, _, body = self.post("/api/remote/command", {"room": ROOM, "type": "play"})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True, "seq": 1}))

    def test_the_cap_is_on_the_size_it_is_kept_and_resent_in(self):
        self.host_push()
        cap = relay.REMOTE_CMD_MAX_BYTES
        self.assertEqual(relay._room_add_command(ROOM, padded(cap)), 1)
        self.assertEqual(relay._room_add_command(ROOM, padded(cap + 1)), 0)
        # 1,400 "é" are 2,800 bytes of UTF-8 in the POST but 8,400 bytes escaped in every reply.
        accented = {"type": "enqueue", "room": ROOM, "name": "é" * 1400}
        self.assertLess(len(json.dumps(accented, ensure_ascii=False).encode("utf-8")), cap)
        self.assertEqual(relay._room_add_command(ROOM, accented), 0)
        stored = relay._room_host_sync({"room": ROOM, "ackSeq": 0})["commands"]
        self.assertEqual([c["seq"] for c in stored], [1])
        self.assertEqual(self.post("/api/remote/command", accented)[0], 413)


# ---------------------------------------------------------------------------------------
# A6: a wildcard bind opens and prints an address a browser can use
# ---------------------------------------------------------------------------------------
class FakeServer:
    def __init__(self, addr, handler):
        self.addr = addr

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


class FakeTimer:
    def __init__(self, delay, fn):
        self.fn = fn

    def start(self):
        self.fn()


class TestStartUrls(unittest.TestCase):
    def test_a_wildcard_host_opens_loopback_and_names_the_lan_address(self):
        with mock.patch.object(serve, "_lan_ip", return_value="192.168.1.20"):
            for host in ("0.0.0.0", "::", ""):
                self.assertEqual(serve._browser_urls(host, 52723),
                                 ("http://127.0.0.1:52723/", "http://192.168.1.20:52723/"), host)
            for host, url in (("127.0.0.1", "http://127.0.0.1:52723/"),
                              ("localhost", "http://localhost:52723/"),
                              ("192.168.1.5", "http://192.168.1.5:52723/"),
                              ("::1", "http://[::1]:52723/")):
                self.assertEqual(serve._browser_urls(host, 52723), (url, None), host)
        with mock.patch.object(serve, "_lan_ip", return_value="127.0.0.1"):   # offline
            self.assertEqual(serve._browser_urls("0.0.0.0", 9000), ("http://127.0.0.1:9000/", ""))

    def run_main(self, *argv):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        opened, servers, out = [], [], io.StringIO()

        def fake_server(addr, handler):
            servers.append(FakeServer(addr, handler))
            return servers[-1]
        patches = (
            mock.patch.object(sys, "argv", ["serve.py", "--no-setup", *argv]),
            mock.patch.object(serve, "DATA_DIR", tmp.name),
            mock.patch.object(library_api, "SONG_INDEX", None),
            mock.patch.object(serve, "ThreadingServer", side_effect=fake_server),
            mock.patch.object(serve.threading, "Timer", FakeTimer),
            mock.patch.object(serve.webbrowser, "open", side_effect=opened.append),
            mock.patch.object(serve.os, "chdir"),
            mock.patch.object(serve.signal, "signal"),
            mock.patch.object(yt_search, "_load_yt_blocklist"),
            mock.patch.object(library_api, "_start_library_build", return_value=False),
            mock.patch.object(serve, "_flush_playcounts"),
            mock.patch.object(serve, "_lan_ip", return_value="192.168.1.20"),
        )
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            self.assertEqual(serve.main(), 0)
        return opened, [s.addr for s in servers], out.getvalue()

    def test_main_with_host_0000_opens_loopback_and_prints_both(self):
        opened, binds, out = self.run_main("--host", "0.0.0.0")
        self.assertEqual(binds, [("0.0.0.0", 52723)])               # still every interface
        self.assertEqual(opened, ["http://127.0.0.1:52723/"])
        self.assertIn("→  http://127.0.0.1:52723/", out)
        self.assertIn("on the network: http://192.168.1.20:52723/", out)
        self.assertNotIn("0.0.0.0", out)

    def test_main_on_the_default_host_is_unchanged(self):
        opened, binds, out = self.run_main()
        self.assertEqual(binds, [("127.0.0.1", 52723)])
        self.assertEqual(opened, ["http://127.0.0.1:52723/"])
        self.assertIn("→  http://127.0.0.1:52723/", out)
        self.assertNotIn("on the network", out)


# ---------------------------------------------------------------------------------------
# A11: Range numbers of any length
# ---------------------------------------------------------------------------------------
class TestRangeNumbers(ServerCase):
    def test_the_parse_answers_as_an_unbounded_int_would(self):
        r = library_api._song_range
        self.assertEqual(r("bytes=-" + HUGE, 100), (0, 99))              # suffix past the start
        self.assertEqual(r("bytes=" + HUGE + "-", 100), "unsatisfiable")  # start past the end
        self.assertEqual(r("bytes=0-" + HUGE, 100), (0, 99))
        self.assertEqual(r("bytes=" + HUGE + "-" + HUGE, 100), "unsatisfiable")
        self.assertEqual(r("bytes=" + "0" * 5000 + "5-", 100), (5, 99))   # leading zeros are exact
        self.assertEqual(r("bytes=-" + "0" * 4999 + "7", 100), (93, 99))
        self.assertEqual(r("bytes=" + "9" * 18 + "-", 10 ** 18), (10 ** 18 - 1, 10 ** 18 - 1))
        self.assertEqual(r("bytes=" + "9" * 19 + "-", 10 ** 18), "unsatisfiable")
        self.assertEqual(r("bytes=¹-", 100), None)                          # not an ASCII digit
        self.assertEqual(library_api._range_number("0" * 30 + "42"), 42)
        self.assertEqual(library_api._range_number(HUGE), 10 ** 18)

    def check_file(self, url, size):
        """The huge-number answers, then the verified edge cases, for one file on one socket."""
        status, headers, body = self.call(url, headers={"Range": "bytes=-" + HUGE})
        self.assertEqual((status, headers["content-range"], len(body)),
                         (206, f"bytes 0-{size - 1}/{size}", size))
        self.assert_framed(headers, body)
        for value in (HUGE + "-", HUGE + "-" + HUGE):
            status, headers, body = self.call(url, headers={"Range": "bytes=" + value})
            self.assertEqual((status, headers["content-range"], body), (416, f"bytes */{size}", b""))
            self.assert_framed(headers, body)
        status, headers, body = self.call(url, headers={"Range": "bytes=0-" + HUGE})
        self.assertEqual((status, len(body)), (206, size))
        # Unchanged: suffix 0, reversed, past the end, multi-range, a long suffix, bare "-".
        for value, want in (("-0", 416), ("5-2", 416), (f"{size}-", 416), ("0-1,5-6", 200),
                            ("-99999", 206), ("-", 200), ("10-", 206), ("2-5", 206)):
            status, headers, body = self.call(url, headers={"Range": "bytes=" + value})
            self.assertEqual(status, want, value)
            self.assert_framed(headers, body)

    def test_a_static_file_and_a_background_clip(self):
        self.put_app("big.bin", bytes(range(256)) * 4)
        self.check_file("/big.bin", 1024)
        self.put("bgv/clip.mp4", b"c" * 300)
        self.check_file("/bgv/clip.mp4", 300)

    def test_a_song_file(self):
        self.put("songs/1 - A Song - An Artist - SBA.mp3", bytes(range(256)) * 2)
        library_api.SONG_INDEX = song_index.SongIndex(self.data).scan()      # undone by the patch
        self.check_file("/song/1%20-%20A%20Song%20-%20An%20Artist%20-%20SBA.mp3", 512)

    def test_the_raw_repro_gets_a_reply(self):
        reply = self.raw(f"GET /app.js HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                         f"Range: bytes=-{HUGE}\r\nConnection: close\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 206 "), reply[:40])


# ---------------------------------------------------------------------------------------
# A12: ?since= is ASCII digits, of a sane length
# ---------------------------------------------------------------------------------------
class TestSinceParameter(ServerCase):
    def test_ascii_int(self):
        self.assertEqual(relay._ascii_int("12"), 12)
        self.assertEqual(relay._ascii_int("0"), 0)
        self.assertEqual(relay._ascii_int("9" * 18), 10 ** 18 - 1)
        for bad in ("²", "٣", "１２", "", " 1", "1 ", "-1", "+1", "1.0", "9" * 19, HUGE, None, 12):
            self.assertIsNone(relay._ascii_int(bad), repr(bad)[:20])

    def test_an_odd_since_is_just_not_current(self):
        self.host_push()
        rev = self.host_push()["rev"]
        for since in ("²", "٣", "１", HUGE, "-1", "abc"):
            view = relay._room_state(ROOM, since)
            self.assertIn("queue", view, repr(since)[:20])
        self.assertTrue(relay._room_state(ROOM, str(rev))["unchanged"])
        self.assertTrue(relay._room_state(ROOM, rev)["unchanged"])     # an int, as before
        self.assertNotIn("unchanged", relay._room_state(ROOM, None))

    def test_over_http(self):
        self.host_push()
        for since in ("%C2%B2", "%D9%A3", HUGE):
            status, headers, body = self.call(f"/api/remote/state?room={ROOM}&since={since}")
            self.assertEqual(status, 200, since[:20])
            self.assertIn("queue", json.loads(body))
            self.assert_framed(headers, body)


# ---------------------------------------------------------------------------------------
# A13: a YouTube id is exactly 11 characters
# ---------------------------------------------------------------------------------------
class TestYoutubeIds(ServerCase):
    def setUp(self):
        super().setUp()
        for target, name, value in ((yt_search, "_yt_blocklist", set()),
                                    (serve, "YOUTUBE_BLOCKLIST_PATH", os.path.join(self.data, "yt.json"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        yt_search._yt_block_rate.clear()
        self.addCleanup(yt_search._yt_block_rate.clear)

    def test_a_trailing_newline_is_not_an_id(self):
        with mock.patch.object(yt_search, "_save_yt_blocklist"):
            self.assertEqual(yt_search._add_yt_blocked(["abcdefghijk\n", "abcdefghij\n", "abcdefghijk"]), 1)
        self.assertEqual(yt_search._yt_blocklist, {"abcdefghijk"})

    def test_the_saved_file_is_read_the_same_way(self):
        with open(serve.YOUTUBE_BLOCKLIST_PATH, "w", encoding="utf-8") as fh:
            json.dump(["abcdefghijk\n", "zzzzzzzzzzz", "a-b_cdefghi\n"], fh)
        yt_search._load_yt_blocklist()
        self.assertEqual(yt_search._yt_blocklist, {"zzzzzzzzzzz"})

    def test_over_http(self):
        status, _, body = self.post("/api/youtube-block", {"videoIds": ["abcdefghijk\n"]})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True, "count": 0}))
        self.assertEqual(yt_search._yt_blocklist, set())


# ---------------------------------------------------------------------------------------
# D8: the setup message about the QR encoder
# ---------------------------------------------------------------------------------------
class TestQrEncoderMessage(unittest.TestCase):
    def test_a_missing_qr_encoder_does_not_claim_the_remote_is_off(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        downloads, out = [], io.StringIO()

        def fake_download(url, dest, label):
            downloads.append(url)
            return False                                     # no network: a failed download
        with mock.patch.object(serve, "VENDOR", os.path.join(tmp.name, "vendor")), \
                mock.patch.object(serve, "QRCODE_PATH", os.path.join(tmp.name, "vendor", "qr.js")), \
                mock.patch.object(serve, "DATA_DIR", os.path.join(tmp.name, "data")), \
                mock.patch.object(serve, "_valid_soundfont", return_value=True), \
                mock.patch.object(serve, "_download", side_effect=fake_download), \
                contextlib.redirect_stdout(out):
            serve.setup()
        self.assertEqual(downloads, [serve.QRCODE_URL])
        text = out.getvalue()
        self.assertIn("QR encoder unavailable", text)
        self.assertIn("the remote still works", text)
        self.assertNotIn("off by default", text)


# ---------------------------------------------------------------------------------------
# I3: an uncaught error is answered, when it safely can be
# ---------------------------------------------------------------------------------------
class TestCrashAnswer(ServerCase):
    def test_a_get_that_raises_gets_a_json_500_with_a_length(self):
        with mock.patch.object(playcounts, "_playcounts_doc", side_effect=ValueError("boom")):
            status, headers, body = self.call("/api/playcounts")
        self.assertEqual((status, json.loads(body)), (500, {"ok": False, "error": "internal error"}))
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertEqual(headers.get("connection", "").lower(), "close")
        self.assertIn("ValueError: boom", self.stderr.getvalue())        # still loud in the log
        self.assertEqual(self.call("/api/playcounts")[0], 200)            # a new socket works

    def test_a_post_that_raises_gets_a_json_500_with_a_length(self):
        with mock.patch.object(playcounts, "_record_play", side_effect=ValueError("boom")):
            status, headers, body = self.post("/api/played", {"id": "midi:a song"})
        self.assertEqual((status, json.loads(body)), (500, {"ok": False, "error": "internal error"}))
        self.assertEqual(int(headers["content-length"]), len(body))

    def test_a_nul_in_a_static_path_is_answered(self):
        # The stdlib's own open() raises ValueError on it: an empty reply before.
        reply = self.raw_get("/%00")
        self.assertTrue(reply.startswith(b"HTTP/1.1 500 "), reply[:40])
        self.assertIn(b'{"ok": false, "error": "internal error"}', reply)

    def test_nothing_is_answered_once_a_status_line_is_out(self):
        def half_answer(handler, path):
            handler.send_response(200)
            raise ValueError("after the status line")
        with mock.patch.object(serve.Handler, "_handle_library_get", half_answer):
            reply = self.raw_get("/api/library/status")
        self.assertNotIn(b" 500 ", reply)
        self.assertLessEqual(reply.count(b"HTTP/1.1 "), 1)

    def test_a_client_that_went_away_or_stalled_is_not_answered(self):
        for exc in (ConnectionAbortedError("gone"), socket.timeout("stalled")):
            with mock.patch.object(playcounts, "_playcounts_doc", side_effect=exc):
                reply = self.raw_get("/api/playcounts")
            self.assertEqual(reply, b"", type(exc).__name__)

    def test_never_on_the_event_stream(self):
        self.host_push()
        with mock.patch.object(relay, "_sse_slot_acquire", side_effect=ValueError("boom")):
            reply = self.raw_get(f"/api/remote/events?room={ROOM}&role=guest&cid=abcdefgh1234")
        self.assertNotIn(b" 500 ", reply)
        self.assertEqual(reply, b"")


if __name__ == "__main__":
    unittest.main()
