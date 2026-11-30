#!/usr/bin/env python3
"""
test_serve_library.py — the song catalog in serve.py (step M4 of song packs): GET
/song-catalog.json, GET /api/library/status and /api/library/notices, POST /api/library/rebuild,
and main() building a missing catalog in the background.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

A real serve.ThreadingServer on an ephemeral 127.0.0.1 port (loopback only, like
test_serve_kiosk.py), with serve.DATA_DIR and library_api.SONG_INDEX pointed at a
sample_library.build_data_dir() library in a temporary directory. song_groups.group() (lane A) is
test_song_catalog.fake_group(), which honours its documented return shape.

  * /song-catalog.json: 404 before the first build; gzip, identity, ETag, 304, a new ETag for new
    bytes, one gzip per version of the file; not a DATA_URL_FILES route;
  * status: every field, with and without a catalog; canRebuild only for this computer; the
    "changed" answer from a fresh scan, cached, and never while a build runs;
  * notices: the first 500, problems first, each level in the catalog's order;
  * rebuild: 202, then building (with progress), then done; 409 while one runs; a failure keeps
    the file on disk and is reported; 403 for a forwarded request, a tunnel's Host, a bad Origin;
  * the swapped SONG_INDEX: a file added after the server's scan is served after a rebuild;
  * main(): a missing catalog is built in the background after the song index line;
  * M8: status "my_songs" and "pack"; POST /api/library/check (200 the add-songs REPORT, 400 a
    bad path, 403 not this computer, 409 while a build, a pack or another check runs, nothing
    written); POST /api/library/pack-my-songs (202, then "Packing your songs…", then the result
    in status "pack" and a rebuild; 400 nothing to pack; 403; 409; a refusal rebuilds nothing).
"""

import contextlib
import datetime
import functools
import gzip
import hashlib
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import sample_library as sl  # noqa: E402
import serve  # noqa: E402
import library_api  # noqa: E402
import yt_search  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_facts  # noqa: E402
import song_index as si  # noqa: E402
from test_song_catalog import fake_group  # noqa: E402

STATUS_KEYS = {"ok", "exists", "phase", "built", "files", "songs", "artists", "sources",
               "building", "progress", "changed", "problems", "notes", "error", "canRebuild",
               "my_songs", "pack"}
REPORT_KEYS = ["ok", "source", "phase", "summary", "files", "problems"]
REFUSED = [
    {"X-Forwarded-For": "10.42.0.5"},                                    # through a proxy
    {"Cf-Connecting-IP": "203.0.113.9"},                                 # cloudflared
    {"Host": "abc.trycloudflare.com"},                                   # a tunnel's Host
    {"Host": "192.168.1.20:52723"},                                      # this machine's LAN name
    {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},  # another site's page
    {"Origin": "http://evil.example"},                                   # Origin != Host
]
JSON_HEADERS = {"Content-Type": "application/json"}


def own_files(doc) -> int:
    """The catalog's files from data/songs/."""
    return sum(1 for f in doc["files"] if doc["sources"][f["from"]]["path"] == si.SONGS_DIR)


def fake_facts(read, size, kind, filename, **_lyrics):
    """song_facts.file_facts stand-in for these tests: the content hash, as pack.py computes it."""
    return {"health": "ok", "content_hash": pack.content_hash(read(0, size), kind)}


def snapshot(root) -> dict:
    out = {}
    for folder, dirs, files in os.walk(root):
        for d in dirs:
            out[os.path.relpath(os.path.join(folder, d), root)] = "dir"
        for f in files:
            path = os.path.join(folder, f)
            st = os.lstat(path)
            with open(path, "rb") as fh:
                out[os.path.relpath(path, root)] = (st.st_mtime_ns, hashlib.sha1(fh.read()).hexdigest())
    return out


def wait_for_build(timeout=10.0):
    """Until no build runs (the lock is released last, after the status is updated)."""
    end = time.monotonic() + timeout
    while library_api._library_build_lock.locked():
        if time.monotonic() > end:
            raise AssertionError("the build did not finish")
        time.sleep(0.01)


class LibraryServer:
    """One serve.Handler server on an ephemeral loopback port over `data_dir`."""

    def __init__(self, test, data_dir):
        self._static = tempfile.TemporaryDirectory()            # the app tree: nothing in it
        test.addCleanup(self._static.cleanup)
        for target, name, value in ((serve, "DATA_DIR", data_dir),
                                    (library_api, "SONG_INDEX", si.SongIndex(data_dir).scan()),
                                    (library_api, "_catalog_body_cache", None),
                                    (library_api, "_catalog_info_cache", None),
                                    (library_api, "_library_changed_cache", None)):
            p = mock.patch.object(target, name, value)
            p.start()
            test.addCleanup(p.stop)
        p = mock.patch.dict(library_api._library_state, {"building": False, "progress": None, "error": None,
                                                    "pack": None})
        p.start()
        test.addCleanup(p.stop)
        handler = functools.partial(serve.Handler, directory=self._static.name)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        test.addCleanup(self.close)
        test.addCleanup(wait_for_build)          # runs first: no build outlives the patches

    def call(self, method, path, headers=None, body=None, raw=False):
        """(status, {lower-case header: value}, body: parsed JSON (unless raw) or bytes)."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            data = r.read()
            headers = {k.lower(): v for k, v in r.getheaders()}
            if not raw and headers.get("content-type") == "application/json" \
                    and not headers.get("content-encoding"):
                return r.status, headers, json.loads(data)
            return r.status, headers, data
        finally:
            c.close()

    def status(self, **headers):
        code, _h, body = self.call("GET", "/api/library/status", headers=headers)
        assert code == 200, (code, body)
        return body

    def rebuild(self, **headers):
        code, _h, body = self.call("POST", "/api/library/rebuild", headers={**JSON_HEADERS, **headers},
                                   body=b"{}")
        return code, body

    def post(self, path, body=b"{}", **headers):
        """(status, parsed body) of a JSON POST; body: bytes as sent, or an object to encode."""
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        code, _h, parsed = self.call("POST", path, headers={**JSON_HEADERS, **headers}, body=body)
        return code, parsed

    def close(self):
        if self.thread.is_alive():
            self.httpd.shutdown()
        self.httpd.server_close()


class LibraryTest(unittest.TestCase):
    def setUp(self):
        for redirect in (contextlib.redirect_stderr, contextlib.redirect_stdout):
            cm = redirect(io.StringIO())             # non-200 lines, build lines, origin refusals
            cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = tmp.name
        self.expected = sl.build_data_dir(self.data_dir)
        self.catalog_path = os.path.join(self.data_dir, sc.CATALOG_NAME)
        p = mock.patch.object(sc.song_groups, "group", side_effect=self.group)
        self.group_mock = p.start()
        self.addCleanup(p.stop)
        self.server = LibraryServer(self, self.data_dir)

    def group(self, files, answers, progress=None, *, songbooks=None):
        """The grouping every build here uses; a test may swap it for a slower or failing one."""
        return fake_group(files, answers, progress)

    def catalog_bytes(self):
        with open(self.catalog_path, "rb") as fh:
            return fh.read()

    def write_catalog(self, doc):
        with open(self.catalog_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)


# ---------------------------------------------------------------- GET /song-catalog.json


class TestSongCatalogJson(LibraryTest):
    def get(self, **headers):
        return self.server.call("GET", "/song-catalog.json", headers=headers, raw=True)

    def test_404_before_the_first_build(self):
        status, headers, body = self.get()
        self.assertEqual((status, json.loads(body)), (404, {"ok": False, "error": "no song catalog yet"}))
        self.assertNotIn("/song-catalog.json", serve.DATA_URL_FILES)

    def test_gzip_identity_etag_and_304(self):
        sc.build(self.data_dir)
        raw = self.catalog_bytes()
        status, headers, body = self.get(**{"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-encoding"], "gzip")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["vary"], "Accept-Encoding")
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertEqual(gzip.decompress(body), raw)
        self.assertLess(len(body), len(raw))
        etag = headers["etag"]
        self.assertRegex(etag, r'^"[0-9a-f]{16}"$')

        for plain in ({}, {"Accept-Encoding": "gzip;q=0"}, {"Accept-Encoding": "br"}):
            status, headers, body = self.get(**plain)
            self.assertEqual(status, 200, plain)
            self.assertNotIn("content-encoding", headers, plain)
            self.assertEqual(json.loads(body), json.loads(raw))
            self.assertEqual(body, raw, plain)
            self.assertEqual(headers["etag"], etag, "one ETag for both encodings")

        for match in (etag, "W/" + etag, '"other", ' + etag, "*"):
            status, headers, body = self.get(**{"If-None-Match": match, "Accept-Encoding": "gzip"})
            self.assertEqual((status, body), (304, b""), match)
            self.assertEqual(headers["etag"], etag)
        self.assertEqual(self.get(**{"If-None-Match": '"other"'})[0], 200)

    def test_new_bytes_new_etag_and_one_gzip_per_version(self):
        sc.build(self.data_dir)
        with mock.patch.object(serve.gzip, "compress", wraps=gzip.compress) as compress:
            first = self.get(**{"Accept-Encoding": "gzip"})[1]["etag"]
            self.get(**{"Accept-Encoding": "gzip"})
            self.get()
            self.assertEqual(compress.call_count, 1, "cached by size + mtime")
            self.write_catalog({"format": 1, "files": []})
            status, headers, body = self.get(**{"If-None-Match": first, "Accept-Encoding": "gzip"})
            self.assertEqual(status, 200)
            self.assertNotEqual(headers["etag"], first)
            self.assertEqual(json.loads(gzip.decompress(body)), {"format": 1, "files": []})
            self.assertEqual(compress.call_count, 2)
        os.remove(self.catalog_path)
        self.assertEqual(self.get()[0], 404)


# ---------------------------------------------------------------- GET /api/library/status, /notices


class TestStatus(LibraryTest):
    def test_without_a_catalog(self):
        s = self.server.status()
        self.assertEqual(set(s), STATUS_KEYS)
        self.assertEqual(s, {"ok": True, "exists": False, "phase": None, "built": None,
                             "files": None, "songs": None, "artists": None, "sources": None,
                             "building": False, "progress": None, "changed": False,
                             "problems": 0, "notes": 0, "error": None, "canRebuild": True,
                             "my_songs": 0, "pack": None})

    def test_with_a_catalog(self):
        doc = sc.build(self.data_dir)
        s = self.server.status()
        self.assertEqual(set(s), STATUS_KEYS)
        problems = sum(1 for n in doc["notices"] if n["level"] == "problem")
        self.assertEqual(s, {"ok": True, "exists": True, "phase": 2, "built": doc["built"],
                             "files": len(doc["files"]), "songs": len(doc["songs"]),
                             "artists": len(doc["artists"]), "sources": len(doc["sources"]),
                             "building": False, "progress": None, "changed": False,
                             "problems": problems, "notes": len(doc["notices"]) - problems,
                             "error": None, "canRebuild": True, "my_songs": own_files(doc),
                             "pack": None})
        self.assertGreater(problems, 0)
        self.assertEqual(s["my_songs"], 6, "data/songs/ of the sample: six song files listed")

    def test_phase_1_and_an_unreadable_catalog(self):
        doc = sc.build(self.data_dir, phase2=False)
        s = self.server.status()
        self.assertEqual((s["exists"], s["phase"], s["files"], s["songs"], s["artists"]),
                         (True, 1, len(doc["files"]), None, None))
        with open(self.catalog_path, "wb") as fh:
            fh.write(b"{half a catalog")
        s = self.server.status()
        self.assertEqual((s["exists"], s["files"], s["changed"]), (False, None, False))

    def test_can_rebuild_only_on_this_computer(self):
        self.assertTrue(self.server.status(Host="localhost:%d" % self.server.port)["canRebuild"])
        self.assertFalse(self.server.status(**{"X-Forwarded-For": "10.42.0.5"})["canRebuild"])
        self.assertFalse(self.server.status(Host="abc.trycloudflare.com")["canRebuild"])
        self.assertFalse(self.server.status(**{"Cf-Connecting-IP": "203.0.113.9"})["canRebuild"])

    def test_changed_from_a_fresh_scan_cached(self):
        self.assertGreaterEqual(library_api.LIBRARY_CHANGED_TTL, 15)
        sc.build(self.data_dir)
        self.assertFalse(self.server.status()["changed"])
        with open(os.path.join(self.data_dir, si.SONGS_DIR, "New - Song.mp3"), "wb") as fh:
            fh.write(sl.MP3_BYTES)
        with mock.patch.object(si, "SongIndex", wraps=si.SongIndex) as scans:
            self.assertFalse(self.server.status()["changed"], "the answer is reused for a while")
            self.assertEqual(scans.call_count, 0)
            with mock.patch.object(library_api, "LIBRARY_CHANGED_TTL", 0):
                self.assertTrue(self.server.status()["changed"])
            self.assertEqual(scans.call_count, 1)
            self.assertTrue(self.server.status()["changed"])
            self.assertEqual(scans.call_count, 1)
        # a new catalog is a new question
        sc.build(self.data_dir)
        self.assertFalse(self.server.status()["changed"])

    def test_notices_problems_first_and_at_most_500(self):
        notices = []
        for i in range(300):
            notices.append({"level": "note", "path": "songs/n%03d.mp3" % i, "text": "a note"})
            notices.append({"level": "problem", "path": "songs/p%03d.wma" % i, "text": "a problem"})
        self.write_catalog({"format": 1, "built": "2026-11-29T14:02:00+08:00", "phase": 1,
                            "sources": [], "files": [], "songs": None, "artists": None,
                            "notices": notices})
        status, _h, body = self.server.call("GET", "/api/library/notices")
        self.assertEqual(status, 200)
        self.assertEqual((body["ok"], body["total"], len(body["notices"])), (True, 600, 500))
        self.assertEqual(body["notices"][:300], [n for n in notices if n["level"] == "problem"])
        self.assertEqual(body["notices"][300:], [n for n in notices if n["level"] == "note"][:200])
        s = self.server.status()
        self.assertEqual((s["problems"], s["notes"], s["files"], s["sources"]), (300, 300, 0, 0))

    def test_notices_without_a_catalog(self):
        self.assertEqual(self.server.call("GET", "/api/library/notices")[2],
                         {"ok": True, "total": 0, "notices": []})


# ---------------------------------------------------------------- POST /api/library/rebuild


class TestRebuild(LibraryTest):
    def setUp(self):
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.slow = False
        self.fail = None
        super().setUp()
        self.addCleanup(self.gate.set)           # never leave a build parked

    def group(self, files, answers, progress=None, *, songbooks=None):
        if self.fail:
            raise RuntimeError(self.fail)
        if self.slow:
            progress(1, 4, "grouping")
            self.entered.set()
            assert self.gate.wait(10)
        return fake_group(files, answers, progress)

    def test_202_then_building_then_done_and_409_meanwhile(self):
        sc.build(self.data_dir)
        with open(os.path.join(self.data_dir, si.SONGS_DIR, "New - Song.mp3"), "wb") as fh:
            fh.write(sl.MP3_BYTES)
        self.assertTrue(self.server.status()["changed"])
        self.slow = True
        code, body = self.server.rebuild()
        self.assertEqual((code, body), (202, {"ok": True, "building": True}))
        self.assertTrue(self.entered.wait(10))
        with mock.patch.object(sc, "changed", side_effect=AssertionError("scanned")):
            s = self.server.status()
        self.assertEqual((s["building"], s["changed"], s["error"]), (True, False, None),
                         "no hint while a build runs, even with a cached True")
        self.assertEqual(s["progress"], {"phase": 2, "done": 1, "total": 4, "text": "Grouping songs…"})
        self.assertEqual((s["exists"], s["phase"]), (True, 1), "phase 1 is already on disk")
        self.assertEqual(self.server.rebuild(), (409, {"ok": False, "error": "a rebuild is already running"}))
        self.gate.set()
        wait_for_build()
        s = self.server.status()
        self.assertEqual((s["building"], s["progress"], s["error"], s["exists"], s["phase"]),
                         (False, None, None, True, 2))
        doc = json.loads(self.catalog_bytes())
        self.assertEqual((s["files"], s["songs"], s["built"]), (len(doc["files"]), len(doc["songs"]), doc["built"]))
        self.assertEqual(self.group_mock.call_count, 2, "sc.build() above, then one rebuild: the 409 started nothing")
        key = library_api._file_key(self.catalog_path)
        self.assertEqual(library_api._catalog_body_cache[0], key, "gzipped once the build is done")

    def test_no_hint_while_a_build_runs_before_phase_1_is_written(self):
        sc.build(self.data_dir)
        with open(os.path.join(self.data_dir, si.SONGS_DIR, "New - Song.mp3"), "wb") as fh:
            fh.write(sl.MP3_BYTES)
        self.assertTrue(self.server.status()["changed"])      # cached for this catalog file
        real_build = sc.build

        def parked_build(*args, **kwargs):
            self.entered.set()
            assert self.gate.wait(10)
            return real_build(*args, **kwargs)

        with mock.patch.object(sc, "build", side_effect=parked_build):
            self.assertEqual(self.server.rebuild()[0], 202)
            self.assertTrue(self.entered.wait(10))
            s = self.server.status()
            self.assertEqual((s["building"], s["changed"], s["phase"]), (True, False, 2))
            self.gate.set()
            wait_for_build()
        self.assertFalse(self.server.status()["changed"])

    def test_a_failed_phase_2_keeps_phase_1_and_reports(self):
        self.fail = "grouping broke"
        self.assertEqual(self.server.rebuild()[0], 202)
        wait_for_build()
        s = self.server.status()
        self.assertEqual((s["building"], s["error"], s["exists"], s["phase"]),
                         (False, "grouping broke", True, 1))
        self.fail = None
        self.assertEqual(self.server.rebuild()[0], 202)
        wait_for_build()
        s = self.server.status()
        self.assertEqual((s["error"], s["phase"]), (None, 2), "the next build clears the error")

    def test_a_failure_before_phase_1_keeps_the_old_catalog(self):
        sc.build(self.data_dir)
        before = self.catalog_bytes()
        with mock.patch.object(sc, "build", side_effect=OSError("disk full")):
            self.assertEqual(self.server.rebuild()[0], 202)
            wait_for_build()
        self.assertEqual(self.catalog_bytes(), before)
        s = self.server.status()
        self.assertEqual((s["error"], s["exists"], s["phase"]), ("disk full", True, 2))
        self.assertEqual(sorted(n for n in os.listdir(self.data_dir) if n.endswith(".tmp")), [])

    def test_only_this_computer_and_same_origin(self):
        refused = [
            {"X-Forwarded-For": "10.42.0.5"},                                    # through a proxy
            {"Cf-Connecting-IP": "203.0.113.9"},                                 # cloudflared
            {"Host": "abc.trycloudflare.com"},                                   # a tunnel's Host
            {"Host": "192.168.1.20:52723"},                                      # this machine's LAN name
            {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},  # another site's page
            {"Origin": "http://evil.example"},                                   # Origin != Host
        ]
        for headers in refused:
            code, body = self.server.rebuild(**headers)
            self.assertEqual(code, 403, headers)
            self.assertFalse(body["ok"], headers)
        self.assertFalse(library_api._library_build_lock.locked())
        self.assertFalse(os.path.exists(self.catalog_path), "nothing was built")
        self.group_mock.assert_not_called()
        origin = "http://127.0.0.1:%d" % self.server.port
        code, _body = self.server.rebuild(Origin=origin, **{"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(code, 202)
        wait_for_build()
        self.assertTrue(os.path.exists(self.catalog_path))

    def test_the_new_index_serves_a_file_added_after_the_scan(self):
        old_index = library_api.SONG_INDEX
        name = "Fresh Artist - Fresh Song.mp3"
        data = sl.MP3_BYTES + b"fresh"
        with open(os.path.join(self.data_dir, si.SONGS_DIR, name), "wb") as fh:
            fh.write(data)
        sl.write_pack(os.path.join(self.data_dir, si.PACK_DIR, "2026-12-01-new.zip"),
                      [("New Pack - Song - SBA.kar", sl.MIDI_BYTES, False)])
        path = "/song/" + urllib.parse.quote(name, safe="")
        packed = "/song/" + urllib.parse.quote("New Pack - Song - SBA.kar", safe="")
        self.assertEqual(self.server.call("GET", path)[0], 404)
        self.assertEqual(self.server.call("GET", packed)[0], 404)
        self.assertEqual(self.server.rebuild()[0], 202)
        wait_for_build()
        self.assertIsNot(library_api.SONG_INDEX, old_index)
        status, _h, body = self.server.call("GET", path)
        self.assertEqual((status, body), (200, data))
        status, _h, body = self.server.call("GET", packed)
        self.assertEqual((status, body), (200, sl.MIDI_BYTES))
        self.assertIn(name, [f["filename"] for f in json.loads(self.catalog_bytes())["files"]])


# ---------------------------------------------------------------- POST /api/library/check (M8)


class TestCheck(LibraryTest):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = os.path.join(tmp.name, "new songs")
        os.makedirs(self.src)
        for name, data in (("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x")),
                           ("Brand New - Song.mp3", sl.MP3_BYTES + b"new"),
                           ("Lonely - Lyrics.lrc", sl.LRC_BYTES)):
            with open(os.path.join(self.src, name), "wb") as fh:
                fh.write(data)
        self.zip = os.path.join(tmp.name, "songs.zip")
        sl.write_pack(self.zip, [("Zip Artist - Zip Song.mp3", sl.MP3_BYTES + b"zip", False)])
        self.junk = os.path.join(tmp.name, "junk.zip")
        self.text = os.path.join(tmp.name, "notes.txt")
        for path in (self.junk, self.text):
            with open(path, "wb") as fh:
                fh.write(b"not a zip")

    def check(self, body, **headers):
        return self.server.post("/api/library/check", body, **headers)

    def test_200_the_report_of_a_folder_and_of_a_zip(self):
        sc.build(self.data_dir)
        code, body = self.check({"path": self.src})
        self.assertEqual(code, 200, body)
        self.assertEqual(list(body), REPORT_KEYS)
        self.assertEqual(body, json.loads(json.dumps(pack.check(self.src, self.data_dir))))
        self.assertEqual((body["source"], body["phase"], body["summary"]["files"],
                          body["summary"]["problems"]), (self.src, 2, 2, 1))
        code, body = self.check({"path": self.zip})
        self.assertEqual((code, [f["name"] for f in body["files"]]), (200, ["Zip Artist - Zip Song.mp3"]))
        code, body = self.check({"path": self.src + os.sep})
        self.assertEqual((code, body["source"]), (200, self.src + os.sep), "the path as given")

    def test_400_for_a_bad_path(self):
        for body in (b"", b"{}", b"[1]", b"not json", {"path": 5}, {"path": ""}, {"path": "   "},
                     {"path": "songs"}, {"path": "./new songs"}, {"path": self.src + "/missing"},
                     {"path": self.text}, {"path": self.src + "\x00"}, {"path": self.junk},
                     {"path": os.path.join(self.data_dir, sc.CATALOG_NAME)}):
            code, answer = self.check(body)
            self.assertEqual(code, 400, body)
            self.assertEqual((answer["ok"], set(answer)), (False, {"ok", "error"}), body)
        self.assertFalse(library_api._library_check_lock.locked())

    def test_403_only_this_computer(self):
        with mock.patch.object(serve.pack, "check") as check:
            for headers in REFUSED:
                code, body = self.check({"path": self.src}, **headers)
                self.assertEqual((code, body["ok"]), (403, False), headers)
            check.assert_not_called()

    def test_409_while_a_build_a_pack_or_another_check_runs(self):
        for lock in (library_api._library_build_lock, library_api._library_check_lock):
            with lock:
                code, body = self.check({"path": self.src})
                self.assertEqual((code, body["ok"]), (409, False))
        self.assertEqual(self.check({"path": self.src})[0], 200, "free again")

    def test_a_bounded_number_of_files(self):
        with mock.patch.object(library_api, "LIBRARY_CHECK_MAX_FILES", 2):
            code, body = self.check({"path": self.src})
        self.assertEqual((code, body["error"]), (400, "more than 2 files to check; check a smaller folder"))
        self.assertGreaterEqual(library_api.LIBRARY_CHECK_MAX_FILES, 10_000)

    def test_a_failure_is_a_500(self):
        with mock.patch.object(serve.pack, "check", side_effect=RuntimeError("broken")):
            code, body = self.check({"path": self.src})
        self.assertEqual((code, body), (500, {"ok": False, "error": "broken"}))
        self.assertFalse(library_api._library_check_lock.locked())

    def test_writes_nothing(self):
        sc.build(self.data_dir)
        before = (snapshot(self.data_dir), snapshot(os.path.dirname(self.src)))
        for path in (self.src, self.zip):
            self.assertEqual(self.check({"path": path})[0], 200)
        self.assertEqual((snapshot(self.data_dir), snapshot(os.path.dirname(self.src))), before)


# ---------------------------------------------------------------- POST /api/library/pack-my-songs (M8)


class TestPackMySongs(LibraryTest):
    def setUp(self):
        self.gate = threading.Event()
        self.entered = threading.Event()
        super().setUp()
        self.addCleanup(self.gate.set)
        p = mock.patch.object(song_facts, "file_facts", side_effect=fake_facts)
        p.start()
        self.addCleanup(p.stop)
        self.songs = os.path.join(self.data_dir, si.SONGS_DIR)
        self.date = datetime.date.today().isoformat()

    def clean_songs(self):
        """data/songs/ that packs as it is (the sample's own songs/ has a .wma and a name in two
        sub-folders: refused)."""
        shutil.rmtree(self.songs)
        return sl.pack_source(self.songs)

    def pack(self, **headers):
        return self.server.post("/api/library/pack-my-songs", b"{}", **headers)

    def parked(self, real):
        def run(*args, **kwargs):
            self.entered.set()
            assert self.gate.wait(10)
            return real(*args, **kwargs)
        return run

    def test_202_then_packing_then_the_result_and_a_rebuild(self):
        made = self.clean_songs()
        for name in os.listdir(os.path.join(self.data_dir, si.PACK_DIR)):   # older than the new pack:
            os.utime(os.path.join(self.data_dir, si.PACK_DIR, name), (1e9, 1e9))   # it wins every name
        doc = sc.build(self.data_dir)
        songs = len(pack._library([self.songs]).songs)
        self.assertEqual(self.server.status()["my_songs"], own_files(doc))
        self.assertEqual(own_files(doc), songs)
        calls = self.group_mock.call_count
        with mock.patch.object(serve.pack, "my_songs", side_effect=self.parked(pack.my_songs)):
            self.assertEqual(self.pack(), (202, {"ok": True, "packing": True}))
            self.assertTrue(self.entered.wait(10))
            s = self.server.status()
            self.assertEqual((s["building"], s["progress"], s["pack"], s["changed"]),
                             (True, library_api.PACK_PROGRESS, None, False))
            self.assertEqual(s["progress"]["text"], "Packing your songs…")
            self.assertEqual(self.pack()[0], 409)
            self.assertEqual(self.server.rebuild()[0], 409)
            self.assertEqual(self.server.post("/api/library/check", {"path": self.data_dir})[0], 409)
            self.gate.set()
            wait_for_build()
        s = self.server.status()
        self.assertEqual(s["pack"], {"ok": True, "pack": self.date + "-my-songs.zip", "songs": songs,
                                     "trash": os.path.join(".trash", self.date, "songs"),
                                     "error": None, "reasons": []})
        self.assertEqual((s["building"], s["error"], s["phase"], s["my_songs"], s["files"]),
                         (False, None, 2, 0, len(doc["files"])), "the same files, from the pack now")
        after = json.loads(self.catalog_bytes())
        packed = [i for i, src in enumerate(after["sources"])
                  if src["path"] == si.PACK_DIR + "/" + self.date + "-my-songs.zip"]
        self.assertEqual(sum(1 for f in after["files"] if f["from"] in packed), songs)
        self.assertEqual(self.group_mock.call_count, calls + 1, "one rebuild after the pack")
        self.assertEqual(os.listdir(self.songs), [])
        name = "Ben&Ben - Leaves.mp3"
        status, _h, body = self.server.call("GET", "/song/" + urllib.parse.quote(name, safe=""))
        self.assertEqual((status, body), (200, made["files"][name]), "served from the new pack")
        self.assertEqual(self.server.status()["pack"], s["pack"], "the last result stays")

    def test_the_pack_is_served_before_the_catalog_is_rebuilt(self):
        made = self.clean_songs()
        sc.build(self.data_dir)
        real_build = sc.build
        seen = {}

        def parked_build(*args, **kwargs):
            name = "Ben&Ben - Leaves.mp3"
            seen["status"], _h, seen["body"] = self.server.call(
                "GET", "/song/" + urllib.parse.quote(name, safe=""))
            seen["progress"] = self.server.status()["progress"]
            return real_build(*args, **kwargs)

        with mock.patch.object(sc, "build", side_effect=parked_build):
            self.assertEqual(self.pack()[0], 202)
            wait_for_build()
        self.assertEqual((seen["status"], seen["body"]), (200, made["files"]["Ben&Ben - Leaves.mp3"]))
        self.assertEqual(seen["progress"]["text"], "Reading files…", "then the rebuild's own texts")

    def test_400_nothing_to_pack(self):
        shutil.rmtree(self.songs)
        os.makedirs(self.songs)
        with mock.patch.object(serve.pack, "my_songs") as my_songs:
            self.assertEqual(self.pack(), (400, {"ok": False, "error": "no songs to pack"}))
            my_songs.assert_not_called()
        self.assertFalse(library_api._library_build_lock.locked())
        s = self.server.status()
        self.assertEqual((s["building"], s["pack"]), (False, None))

    def test_403_only_this_computer(self):
        self.clean_songs()
        with mock.patch.object(serve.pack, "my_songs") as my_songs:
            for headers in REFUSED:
                code, body = self.pack(**headers)
                self.assertEqual((code, body["ok"]), (403, False), headers)
            my_songs.assert_not_called()
        self.assertFalse(library_api._library_build_lock.locked())

    def test_409_while_a_build_runs(self):
        self.clean_songs()
        with library_api._library_build_lock:
            self.assertEqual(self.pack()[0], 409)

    def test_a_refusal_is_the_result_and_nothing_is_rebuilt(self):
        before = snapshot(self.songs)                  # the sample: a .wma, a name twice
        calls = self.group_mock.call_count
        self.assertEqual(self.pack()[0], 202)
        wait_for_build()
        s = self.server.status()
        self.assertEqual((s["pack"]["ok"], s["pack"]["pack"], s["pack"]["error"]),
                         (False, None, "refused (nothing written, nothing moved)"))
        self.assertIn("%s: songs/Old Song - Tape.wma: %s" % (pack.R_UNUSED, "format not supported"),
                      s["pack"]["reasons"])
        for line in s["pack"]["reasons"]:
            self.assertNotIn(self.data_dir, line, "no path of this computer in the status")
        self.assertEqual((s["building"], s["error"]), (False, None))
        self.assertEqual(self.group_mock.call_count, calls, "nothing changed: no rebuild")
        self.assertEqual(snapshot(self.songs), before)
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, ".trash")))

    def test_a_failure_inside_the_pack_is_reported_and_rebuilt(self):
        self.clean_songs()
        with mock.patch.object(serve.pack, "my_songs", side_effect=RuntimeError("boom")):
            self.assertEqual(self.pack()[0], 202)
            wait_for_build()
        s = self.server.status()
        self.assertEqual(s["pack"], {"ok": False, "pack": None, "songs": 0, "trash": None,
                                     "error": "boom", "reasons": []})
        self.assertEqual((s["exists"], s["phase"], s["error"]), (True, 2, None),
                         "whatever the pack left, the catalog is built again")


# ---------------------------------------------------------------- main()


class TestMain(LibraryTest):
    def run_main(self):
        """main() up to the bind, which fails: everything before serve_forever has run."""
        with mock.patch.object(sys, "argv", ["serve.py", "--no-setup", "--no-open"]), \
                mock.patch.object(serve.os, "chdir"), \
                mock.patch.object(yt_search, "_load_yt_blocklist"), \
                mock.patch.object(library_api, "SONG_INDEX", None), \
                mock.patch.object(serve, "ThreadingServer", side_effect=OSError("port taken")):
            self.assertEqual(serve.main(), 1)
            wait_for_build()

    def test_a_missing_catalog_is_built_in_the_background(self):
        self.run_main()
        doc = json.loads(self.catalog_bytes())
        self.assertEqual(doc["phase"], 2)
        self.assertEqual(self.group_mock.call_count, 1)

    def test_an_existing_catalog_is_left_alone(self):
        sc.build(self.data_dir)
        self.group_mock.reset_mock()
        before = self.catalog_bytes()
        self.run_main()
        self.assertEqual(self.catalog_bytes(), before)
        self.group_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
