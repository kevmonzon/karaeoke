#!/usr/bin/env python3
"""
test_serve_song.py — GET/HEAD /song/<filename> in serve.py (step M3 of song packs).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

A real serve.ThreadingServer on an ephemeral 127.0.0.1 port (loopback only, like
test_serve_kiosk.py), with library_api.SONG_INDEX pointed at sample_library.build_data_dir() in a
temporary DATA_DIR (serve.DATA_DIR is pointed there too, so the data routes are live and the
404s below prove something):

  * 200 for every kind (stored audio/video/lyrics, deflated MIDI raw, deflated lyrics inflated),
    with an accurate Content-Length, ETag, Accept-Ranges and type;
  * 206 for start, middle, end, open-ended and suffix ranges of the stored MP4, and 416;
  * ETag → 304, HEAD (same headers, no body), several requests on one keep-alive connection;
  * percent-encoded unicode (NFD for an NFC name and the reverse) and a control character;
  * the 404s: a pack by its zip path, a data/songs/ file by its path, /song/ (no listing),
    "..%2F", folder separators, unknown names, crafted zip entries; a file gone after a re-stat;
  * 500 for a CRC or INFLATE_CAP refusal, logged in one line;
  * the routes that existed before (/api/kiosk, a static file, a data file, HEAD) unchanged.
"""

import contextlib
import functools
import http.client
import io
import json
import os
import struct
import sys
import tempfile
import threading
import unicodedata
import unittest
import urllib.parse
import zipfile
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import sample_library as sl  # noqa: E402
import serve  # noqa: E402
import library_api  # noqa: E402
import song_index as si  # noqa: E402
from test_song_index import member, raw_zip  # noqa: E402

TYPES = {
    ".mp3": "audio/mpeg", ".mp4": "video/mp4", ".kar": "audio/midi", ".mid": "audio/midi",
    ".lrc": "text/plain; charset=utf-8", ".vtt": "text/vtt; charset=utf-8",
    ".srt": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
}
APP_JS = b"export const app = 1;\n"
SOUNDFONT = b"RIFF\x00\x00\x00\x00sfbk"   # not a real one: only its bytes are compared


def q(name):
    """The /song/ URL path of a filename, every reserved byte percent-encoded."""
    return "/song/" + urllib.parse.quote(name, safe="")


class SongServer:
    """One serve.Handler server on an ephemeral loopback port, serving `index` at /song/."""

    def __init__(self, test, data_dir, index):
        self._static = tempfile.TemporaryDirectory()            # the app tree: one file
        test.addCleanup(self._static.cleanup)
        with open(os.path.join(self._static.name, "app.js"), "wb") as fh:
            fh.write(APP_JS)
        patcher_index = mock.patch.object(library_api, "SONG_INDEX", index)
        patcher_data = mock.patch.object(serve, "DATA_DIR", data_dir)
        patcher_index.start()
        patcher_data.start()
        test.addCleanup(patcher_index.stop)
        test.addCleanup(patcher_data.stop)
        handler = functools.partial(serve.Handler, directory=self._static.name)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        test.addCleanup(self.close)

    def connection(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)

    def call(self, path, method="GET", headers=None, conn=None):
        """(status, {lower-case header: value}, body). Reuses `conn` when given (keep-alive)."""
        own = conn is None
        c = self.connection() if own else conn
        try:
            c.request(method, path, headers=headers or {})
            r = c.getresponse()
            body = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, body
        finally:
            if own:
                c.close()

    def close(self):
        if self.thread.is_alive():
            self.httpd.shutdown()
        self.httpd.server_close()


class SongServerTest(unittest.TestCase):
    def setUp(self):
        # Non-200s (206, 304, 404, 416, 500) are logged to stderr by the existing policy.
        cm = contextlib.redirect_stderr(io.StringIO())
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = self._tmp.name
        self.expected = sl.build_data_dir(self.data_dir)
        with open(os.path.join(self.data_dir, "soundfont.sf2"), "wb") as fh:
            fh.write(SOUNDFONT)                                  # a real data route, for contrast
        self.extra_setup()
        self.index = si.SongIndex(self.data_dir).scan()
        self.server = SongServer(self, self.data_dir, self.index)

    def extra_setup(self):
        """Hook: write more files into the data dir before the scan."""

    def get(self, path, **kw):
        status, headers, body = self.server.call(path, **kw)
        if status != 304:
            self.assertIn("content-length", headers, path)
            if kw.get("method", "GET") == "GET":
                self.assertEqual(int(headers["content-length"]), len(body), path)
        return status, headers, body

    def original(self, filename):
        return self.expected["files"][self.expected["winners"][filename]]


# ---------------------------------------------------------------- every kind

class TestSongKinds(SongServerTest):
    def test_every_file_in_the_index_is_served(self):
        for filename, key in self.expected["winners"].items():
            status, headers, body = self.get(q(filename))
            self.assertEqual(status, 200, filename)
            entry = self.index.lookup(filename)
            ext = os.path.splitext(filename)[1].lower()
            self.assertEqual(headers["content-type"],
                             TYPES.get(ext) or serve.Handler.extensions_map.get(ext) or "application/octet-stream",
                             filename)
            self.assertEqual(headers["etag"], '"%s"' % entry.rev, filename)
            self.assertNotIn("content-encoding", headers, filename)
            original = self.expected["files"][key]
            if key in self.expected["deflated"] and ext in (".mid", ".midi", ".kar"):
                self.assertEqual(headers["accept-ranges"], "none", filename)
                self.assertEqual(zlib.decompress(body, -15), original, filename)
            elif key in self.expected["deflated"]:
                self.assertEqual(headers["accept-ranges"], "none", filename)
                self.assertEqual(body, original, filename)
            else:
                self.assertEqual(headers["accept-ranges"], "bytes", filename)
                self.assertEqual(body, original, filename)
            # the headers end_headers() adds to every response
            self.assertEqual(headers["cross-origin-embedder-policy"], "credentialless")
            self.assertEqual(headers["cache-control"], "no-cache")

    def test_the_rev_query_only_busts_caches(self):
        name = self.expected["names"]["big_mp4"]
        status, headers, body = self.get(q(name) + "?rev=whatever")
        self.assertEqual((status, body), (200, self.original(name)))
        self.assertEqual(headers["content-type"], "video/mp4")

    def test_deflated_midi_goes_out_raw(self):
        name = self.expected["names"]["midi"]
        status, headers, body = self.get(q(name))
        self.assertEqual(status, 200)
        # the raw stream, read independently of song_index: local header → data
        pack = os.path.join(self.data_dir, "song_packs", sl.MIDI_PACK)
        with zipfile.ZipFile(pack) as zf:
            info = zf.getinfo(name)
        with open(pack, "rb") as fh:
            fh.seek(info.header_offset)
            head = fh.read(30)
            n, m = struct.unpack("<HH", head[26:30])
            fh.seek(info.header_offset + 30 + n + m)
            raw = fh.read(info.compress_size)
        self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
        self.assertEqual(body, raw)
        self.assertNotEqual(body[:4], b"MThd")                    # the browser's toMidiBytes() inflates it
        self.assertEqual(zlib.decompress(body, -15), self.original(name))
        self.assertEqual(headers["content-type"], "audio/midi")

    def test_inflated_lyrics_are_text(self):
        name = self.expected["names"]["lyrics"]
        status, headers, body = self.get(q(name))
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(body, self.original(name))
        self.assertIn("café", body.decode("utf-8"))
        status, headers, body = self.get(q("Vtt Artist - Song.vtt"))
        self.assertEqual((status, headers["content-type"]), (200, "text/vtt; charset=utf-8"))
        self.assertTrue(body.startswith(b"WEBVTT"))

    def test_a_range_on_a_deflated_file_sends_it_whole(self):
        name = self.expected["names"]["lyrics"]
        status, headers, body = self.get(q(name), headers={"Range": "bytes=0-9"})
        self.assertEqual((status, body), (200, self.original(name)))
        self.assertNotIn("content-range", headers)


# ---------------------------------------------------------------- ranges

class TestSongRanges(SongServerTest):
    def setUp(self):
        super().setUp()
        self.name = self.expected["names"]["big_mp4"]
        self.data = self.original(self.name)
        self.size = len(self.data)

    def ranged(self, spec, name=None, data=None):
        name, data = name or self.name, self.data if data is None else data
        return self.get(q(name), headers={"Range": spec})

    def test_satisfiable_ranges(self):
        size = self.size
        cases = [
            ("bytes=0-99", 0, 99),                          # start
            ("bytes=100000-299999", 100000, 299999),        # middle, across several 64 KB chunks
            ("bytes=65535-65536", 65535, 65536),            # straddling one chunk edge
            ("bytes=%d-" % (size - 1000), size - 1000, size - 1),   # end, open-ended
            ("bytes=%d-%d" % (size - 10, size + 5000), size - 10, size - 1),   # end past the file
            ("bytes=-5000", size - 5000, size - 1),         # suffix
            ("bytes=-%d" % (size * 2), 0, size - 1),        # suffix longer than the file
            ("bytes=0-", 0, size - 1),
        ]
        for spec, start, end in cases:
            status, headers, body = self.ranged(spec)
            self.assertEqual(status, 206, spec)
            self.assertEqual(headers["content-range"], "bytes %d-%d/%d" % (start, end, size), spec)
            self.assertEqual(int(headers["content-length"]), end - start + 1, spec)
            self.assertEqual(body, self.data[start:end + 1], spec)
            self.assertEqual(headers["accept-ranges"], "bytes", spec)
            self.assertEqual(headers["content-type"], "video/mp4", spec)

    def test_unsatisfiable_ranges(self):
        for spec in ("bytes=%d-" % self.size, "bytes=%d-%d" % (self.size + 5, self.size + 9),
                     "bytes=500-100", "bytes=-0"):
            status, headers, body = self.ranged(spec)
            self.assertEqual(status, 416, spec)
            self.assertEqual(headers["content-range"], "bytes */%d" % self.size, spec)
            self.assertEqual((headers["content-length"], body), ("0", b""), spec)

    def test_ranges_this_server_does_not_read_send_everything(self):
        for spec in ("bytes=0-1,5-6", "items=0-5", "bytes=-", "bytes=x-y"):
            status, headers, body = self.ranged(spec)
            self.assertEqual((status, body), (200, self.data), spec)
            self.assertNotIn("content-range", headers)

    def test_a_range_on_a_data_songs_file(self):
        name = "Dup - Song.mp3"
        data = self.original(name)
        status, headers, body = self.ranged("bytes=3-9", name)
        self.assertEqual((status, headers["content-range"], body),
                         (206, "bytes 3-9/%d" % len(data), data[3:10]))

    def test_a_file_changing_mid_stream_ends_the_connection(self):
        real = self.index.read_range

        def failing(entry, start, length):
            if start > 0:
                raise FileNotFoundError("replaced mid-stream")
            return real(entry, start, length)

        with mock.patch.object(self.index, "read_range", failing), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            c = self.server.connection()
            try:
                c.request("GET", q(self.name))
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                with self.assertRaises(http.client.IncompleteRead):
                    r.read()
            finally:
                c.close()
        self.assertIn("replaced mid-stream", err.getvalue())


# ---------------------------------------------------------------- caching, HEAD, keep-alive

class TestSongHttp(SongServerTest):
    def test_etag_and_304(self):
        for name in (self.expected["names"]["big_mp4"], self.expected["names"]["midi"],
                     self.expected["names"]["lyrics"], "Ben&Ben - Leaves.mp3"):
            status, headers, _ = self.get(q(name))
            etag = headers["etag"]
            self.assertEqual(etag, '"%s"' % self.index.lookup(name).rev)
            for match in (etag, "W/" + etag, '"nope", ' + etag, "*"):
                status, headers, body = self.get(q(name), headers={"If-None-Match": match})
                self.assertEqual((status, body, headers["etag"]), (304, b"", etag), (name, match))
            status, _, body = self.get(q(name), headers={"If-None-Match": '"stale"'})
            self.assertEqual(status, 200, name)
            self.assertTrue(body)

    def test_head_sends_the_get_headers_and_no_body(self):
        for name, extra in ((self.expected["names"]["big_mp4"], {}),
                            (self.expected["names"]["big_mp4"], {"Range": "bytes=10-19"}),
                            (self.expected["names"]["midi"], {}),
                            (self.expected["names"]["lyrics"], {}),
                            ("no such song.mid", {})):
            g_status, g_headers, g_body = self.get(q(name), headers=extra)
            h_status, h_headers, h_body = self.get(q(name), method="HEAD", headers=extra)
            self.assertEqual(h_status, g_status, name)
            self.assertEqual(h_body, b"", name)
            for key in ("content-length", "content-type", "etag", "accept-ranges", "content-range"):
                self.assertEqual(h_headers.get(key), g_headers.get(key), (name, key))

    def test_one_keep_alive_connection_carries_every_kind_of_answer(self):
        c = self.server.connection()
        self.addCleanup(c.close)
        mp4 = self.expected["names"]["big_mp4"]
        sequence = [
            (q("unknown.mid"), "GET", {}, 404),
            (q(mp4), "GET", {}, 200),
            (q(mp4), "GET", {"Range": "bytes=1000-1999"}, 206),
            (q(mp4), "GET", {"Range": "bytes=999999999-"}, 416),
            (q(mp4), "GET", {"If-None-Match": '"%s"' % self.index.lookup(mp4).rev}, 304),
            (q(self.expected["names"]["midi"]), "GET", {}, 200),
            (q(self.expected["names"]["lyrics"]), "HEAD", {}, 200),
            (q(self.expected["names"]["lyrics"]), "GET", {}, 200),
            ("/song/", "GET", {}, 404),
            ("/app.js", "GET", {}, 200),
            (q(mp4), "GET", {"Range": "bytes=-10"}, 206),
        ]
        for path, method, headers, want in sequence:
            status, got_headers, _ = self.server.call(path, method=method, headers=headers, conn=c)
            self.assertEqual(status, want, (path, method, headers))
            self.assertNotEqual(got_headers.get("connection", "").lower(), "close", path)


# ---------------------------------------------------------------- names

class TestSongNames(SongServerTest):
    def test_nfd_request_for_an_nfc_name_and_the_reverse(self):
        nfc, nfd = self.expected["names"]["nfc"], self.expected["names"]["nfd"]
        self.assertNotEqual(unicodedata.normalize("NFD", nfc), nfc)
        self.assertNotEqual(unicodedata.normalize("NFC", nfd), nfd)
        for stored, asked in ((nfc, unicodedata.normalize("NFD", nfc)), (nfc, nfc),
                              (nfd, unicodedata.normalize("NFC", nfd)), (nfd, nfd)):
            status, _, body = self.get(q(asked))
            self.assertEqual(status, 200, ascii(asked))
            want = self.original(stored)
            if stored.endswith(".kar"):
                body = zlib.decompress(body, -15)
            self.assertEqual(body, want, ascii(asked))

    def test_a_control_character_name(self):
        ctrl = self.expected["names"]["ctrl"]
        self.assertIn("%C2%81", q(ctrl))
        for asked in (ctrl, ctrl.replace("\x81", "")):            # ids drop Cc, so lookups do too
            status, _, body = self.get(q(asked))
            self.assertEqual((status, body), (200, self.original(ctrl)), ascii(asked))

    def test_plus_and_ampersand_are_literal(self):
        status, _, body = self.get(q("Ben&Ben - Leaves.lrc"))
        self.assertEqual((status, body), (200, self.original("Ben&Ben - Leaves.lrc")))
        status, _, _ = self.get("/song/Ben%26Ben+-+Leaves.lrc")   # "+" is not a space in a path
        self.assertEqual(status, 404)


# ---------------------------------------------------------------- what is never served

class TestSongRefusals(SongServerTest):
    CRAFTED = ["../evil.mid", "/abs.mid", "a\\b.mid", "C:x.mid"]

    def extra_setup(self):
        crafted = raw_zip([member(n, sl.midi_with_text("evil")) for n in self.CRAFTED])
        with open(os.path.join(self.data_dir, "song_packs", "crafted.zip"), "wb") as fh:
            fh.write(crafted)

    def assert_404(self, path, method="GET"):
        status, headers, body = self.get(path, method=method)
        self.assertEqual(status, 404, path)
        if method == "GET":
            # no listing, no names: never a page of links
            self.assertNotIn(b"<a ", body.lower(), path)
            self.assertNotIn(b".mid", body, path)
            self.assertNotIn(b".mp3", body, path)
        return headers, body

    def test_packs_and_data_songs_are_not_reachable_by_path(self):
        for pack in (sl.MIDI_PACK, sl.AUDIO_PACK, "crafted.zip"):
            self.assertTrue(os.path.isfile(os.path.join(self.data_dir, "song_packs", pack)))
            self.assert_404("/song_packs/" + pack)
            self.assert_404(q(pack))
        self.assertTrue(os.path.isfile(os.path.join(self.data_dir, "songs", "sub1", "Dup - Song.mp3")))
        self.assert_404("/songs/sub1/" + urllib.parse.quote("Dup - Song.mp3"))
        self.assert_404("/songs/" + urllib.parse.quote("Ben&Ben - Leaves.mp3"))
        for listing in ("/song_packs/", "/songs/", "/songs/sub1/", "/song/", "/song"):
            self.assert_404(listing)
        # the data dir itself is live (so the 404s above are the routes, not a dead DATA_DIR)
        self.assertEqual(self.get("/soundfont.sf2")[0], 200)

    def test_paths_and_separators_in_the_name(self):
        for path in ("/song/..%2Fsoundfont.sf2", "/song/../soundfont.sf2", "/song/%2E%2E%2Fsoundfont.sf2",
                     "/song/..%5Csoundfont.sf2", "/song/sub1%2FDup%20-%20Song.mp3",
                     "/song/sub1/Dup%20-%20Song.mp3", "/song/video/" + urllib.parse.quote(sl.BIG_MP4),
                     "/song/%2Fetc%2Fpasswd", "/song/%5Cwindows%5Cwin.ini", "/song/%FF%FE.mid",
                     q(si.PACK_MANIFEST), q(".DS_Store"), q("Thumbs.db"), q("no such song.mid")):
            self.assert_404(path)
            self.assert_404(path, method="HEAD")

    def test_crafted_zip_entries_are_never_served(self):
        self.assertEqual(sorted(n["path"] for n in self.index.notices if n["text"] == si.NOTICE_UNSAFE_NAME),
                         sorted("song_packs/crafted.zip/" + n for n in self.CRAFTED))
        for name in self.CRAFTED + ["evil.mid", "abs.mid", "b.mid", "x.mid"]:
            self.assert_404(q(name))
        self.assertFalse(any(e.path.endswith("crafted.zip") for e in self.index.entries()))

    def test_a_file_gone_after_a_restat_is_404(self):
        os.remove(os.path.join(self.data_dir, "songs", "sub2", "deeper", "Deep Artist - Deep Song.mp3"))
        self.assert_404(q("Deep Artist - Deep Song.mp3"))
        self.assertIsNone(self.index.lookup("Deep Artist - Deep Song.mp3"))

    def test_a_vanished_data_songs_file_falls_back_to_its_pack_copy(self):
        os.remove(os.path.join(self.data_dir, "songs", "Ben&Ben - Leaves.lrc"))
        status, _, body = self.get(q("Ben&Ben - Leaves.lrc"))
        self.assertEqual(status, 200)
        self.assertEqual(body, self.expected["files"]["song_packs/" + sl.AUDIO_PACK + "/Ben&Ben - Leaves.lrc"])

    def test_a_pack_replaced_after_the_scan_serves_its_new_bytes(self):
        pack = os.path.join(self.data_dir, "song_packs", sl.MIDI_PACK)
        name = self.expected["names"]["midi"]
        old_etag = self.get(q(name))[1]["etag"]
        tmp = os.path.join(self.data_dir, "song_packs", ".tmp")
        sl.write_pack(tmp, [(name, sl.midi_with_text("a new Roxanne"), True)], sl.PACK_MTIMES[sl.MIDI_PACK] + 60)
        os.replace(tmp, pack)
        status, headers, body = self.get(q(name), headers={"If-None-Match": old_etag})
        self.assertEqual(status, 200, "the old ETag no longer matches")
        self.assertNotEqual(headers["etag"], old_etag)
        self.assertEqual(zlib.decompress(body, -15), sl.midi_with_text("a new Roxanne"))


class TestSongErrors(SongServerTest):
    def extra_setup(self):
        bad = raw_zip([member("Bad Crc - Song.lrc", b"[00:01.00]la\n", crc=0x1234),
                       member("Fine - Song.lrc", b"[00:01.00]la la la la la la la la\n")])
        with open(os.path.join(self.data_dir, "song_packs", "bad.zip"), "wb") as fh:
            fh.write(bad)

    def capture(self, path, method="GET"):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            result = self.get(path, method=method)
        return result, err.getvalue()

    def test_a_crc_mismatch_is_500_in_one_log_line(self):
        (status, headers, body), log = self.capture(q("Bad Crc - Song.lrc"))
        self.assertEqual(status, 500)
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(len([line for line in log.splitlines() if "CRC" in line and "Bad Crc" in line]), 1, log)
        self.assertNotIn("Traceback", log)
        self.assertEqual(self.get(q("Fine - Song.lrc"))[0], 200)

    def test_the_inflate_cap_is_500(self):
        with mock.patch.object(si, "INFLATE_CAP", 10):
            (status, _, _), log = self.capture(q("Fine - Song.lrc"))
            (h_status, _, h_body), _ = self.capture(q("Fine - Song.lrc"), method="HEAD")
        self.assertEqual((status, h_status, h_body), (500, 500, b""))
        self.assertIn("INFLATE_CAP", log)
        self.assertNotIn("Traceback", log)


# ---------------------------------------------------------------- what existed before

class TestExistingRoutes(SongServerTest):
    def test_kiosk_static_and_data_routes_answer_as_before(self):
        status, headers, body = self.get("/api/kiosk")
        self.assertEqual((status, json.loads(body)), (200, {"ok": True, "kiosk": False, "canQuit": False}))
        status, headers, body = self.get("/app.js")
        self.assertEqual((status, headers["content-type"], body), (200, "text/javascript", APP_JS))
        status, headers, body = self.get("/app.js", method="HEAD")
        self.assertEqual((status, int(headers["content-length"]), body), (200, len(APP_JS), b""))
        status, headers, body = self.get("/soundfont.sf2")
        self.assertEqual((status, headers["content-type"], body), (200, "application/octet-stream", SOUNDFONT))
        status, headers, body = self.get("/soundfont.sf2", headers={"Range": "bytes=0-1"})
        self.assertEqual((status, headers["content-range"], body), (206, "bytes 0-1/%d" % len(SOUNDFONT), b"RI"))
        self.assertEqual(self.get("/no-such-file.js")[0], 404)

    def test_data_url_lists_did_not_grow(self):
        # Songs are /song/ only; the stage backgrounds and the soundfont are the data routes left
        # (song packs M6 retired the old song folders' and catalogues' routes).
        self.assertEqual(serve.DATA_URL_PREFIXES, ("/bgv/", "/bgphoto/"))
        self.assertEqual(serve.DATA_URL_FILES, ("/soundfont.sf2",))

    def test_a_leftover_old_library_in_the_data_dir_is_not_served(self):
        # A copy of the folders and catalogues from before song packs, still on disk: never served
        # (the URLs fall through to the app tree, which has no such files).
        for rel in ("kar_raw/1 - A - B - SBA.kar", "videos/clip.mp4", "audio_lyrics/a.mp3",
                    "catalog.json", "catalog-video.json", "catalog-audio.json"):
            path = os.path.join(self.data_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"[]")
            url = "/" + urllib.parse.quote(rel)
            self.assertEqual(self.get(url)[0], 404, rel)
            self.assertEqual(self.get(url, headers={"Range": "bytes=0-1"})[0], 404, rel)

    def test_extensions_map_unchanged_for_song_types(self):
        # /song/ has its own text types; the static map keeps exactly what the stdlib gives it
        for ext in library_api.SONG_TYPES:
            if ext == ".ogg":
                continue                    # the static map's own video/ogg (for /bgv/ clips) stays
            self.assertEqual(serve.Handler.extensions_map.get(ext),
                             serve.http.server.SimpleHTTPRequestHandler.extensions_map.get(ext), ext)
        self.assertEqual(serve.Handler.extensions_map[".ogg"], "video/ogg")


class TestSongOgg(SongServerTest):
    OGG = "Ogg Artist - Ogg Song.ogg"

    def extra_setup(self):
        with open(os.path.join(self.data_dir, si.SONGS_DIR, self.OGG), "wb") as fh:
            fh.write(b"OggS" + bytes(60))

    def test_an_ogg_song_is_sent_as_audio(self):
        # song_files pairs .ogg as audio; a video type would mislabel an audio song
        status, headers, body = self.get(q(self.OGG))
        self.assertEqual((status, headers["content-type"]), (200, "audio/ogg"))
        self.assertEqual(body, b"OggS" + bytes(60))


# ---------------------------------------------------------------- the index on first use

class TestSongIndexOnFirstUse(unittest.TestCase):
    def test_built_once_from_data_dir_even_when_raced(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        expected = sl.build_data_dir(tmp.name)
        scans = []
        real_scan = si.SongIndex.scan

        def counting_scan(self_):
            scans.append(1)
            return real_scan(self_)

        got = []
        with mock.patch.object(library_api, "SONG_INDEX", None), mock.patch.object(serve, "DATA_DIR", tmp.name), \
                mock.patch.object(si.SongIndex, "scan", counting_scan):
            threads = [threading.Thread(target=lambda: got.append(library_api._song_index())) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            self.assertIs(library_api.SONG_INDEX, got[0])
        self.assertEqual(len(scans), 1)
        self.assertEqual(len(got), 8)
        self.assertTrue(all(g is got[0] for g in got))
        self.assertEqual([s["path"] for s in got[0].sources], [s["path"] for s in expected["sources"]])

    def test_song_range_parsing(self):
        r = library_api._song_range
        self.assertEqual(r(None, 100), None)
        self.assertEqual(r("bytes=0-9", 100), (0, 9))
        self.assertEqual(r(" bytes=90- ", 100), (90, 99))
        self.assertEqual(r("bytes=-10", 100), (90, 99))
        self.assertEqual(r("bytes=-1000", 100), (0, 99))
        self.assertEqual(r("bytes=50-5000", 100), (50, 99))
        self.assertEqual(r("bytes=100-", 100), "unsatisfiable")
        self.assertEqual(r("bytes=-0", 100), "unsatisfiable")
        self.assertEqual(r("bytes=0-", 0), "unsatisfiable")
        self.assertEqual(r("bytes=-", 100), None)
        self.assertEqual(r("bytes=1-2,4-5", 100), None)


if __name__ == "__main__":
    unittest.main()
