#!/usr/bin/env python3
"""
test_serve_unplayable.py — the list of song files that did not play in the app (CLAUDE.md §5.60).

POST /api/unplayable {filename, kind, reason} → DATA_DIR/unplayable.json; GET /api/unplayable reads it.
Only a name the song index knows is kept, in the library's own spelling; a count per file; the
first and last time; a rate limit; a cap; a hand-broken file set aside, never a crash.
"""

import contextlib
import functools
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import serve  # noqa: E402
import library_api  # noqa: E402
import playcounts  # noqa: E402
import song_index  # noqa: E402

SONG = "00007 - Some Artist - Some Song - MY.mid"


class FakeClock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class UnplayableCase(unittest.TestCase):
    def setUp(self):
        cm = contextlib.redirect_stderr(io.StringIO())
        self.stderr = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name
        os.makedirs(os.path.join(self.data, "songs"))
        with open(os.path.join(self.data, "songs", SONG), "wb") as fh:
            fh.write(b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60MTrk\x00\x00\x00\x04\x00\xff\x2f\x00")
        for target, name, value in ((serve, "DATA_DIR", self.data),
                                    (library_api, "SONG_INDEX", song_index.SongIndex(self.data).scan())):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        playcounts._unplayable_rate.clear()
        self.addCleanup(playcounts._unplayable_rate.clear)
        self.clock = FakeClock()
        real = serve.time.time
        serve.time.time = self.clock
        self.addCleanup(setattr, serve.time, "time", real)

    def stored(self):
        with open(os.path.join(self.data, playcounts.UNPLAYABLE_FILE), encoding="utf-8") as fh:
            return json.load(fh)

    def report(self, filename=SONG, kind="midi", reason="the synth refused it", client="10.0.0.2"):
        return playcounts._record_unplayable(filename, kind, reason, client)


class TestRecord(UnplayableCase):
    def test_a_report_is_kept_with_a_count_and_both_times(self):
        self.assertEqual(self.report(), ({"ok": True, "n": 1}, 200))
        self.clock.t += 3600
        self.assertEqual(self.report(reason="again")[0]["n"], 2)
        doc = self.stored()
        self.assertEqual(doc["v"], 1)
        e = doc["files"][SONG]
        self.assertEqual((e["kind"], e["reason"], e["n"]), ("midi", "again", 2))
        self.assertEqual(e["first"], "2027-01-15T08:00:00Z")
        self.assertEqual(e["last"], "2027-01-15T09:00:00Z")
        self.assertEqual(playcounts._unplayable_doc(), doc)

    def test_the_library_spelling_is_kept(self):
        import unicodedata
        nfc = "00009 - Caf\u00e9 Band - Song - MY.mid"
        with open(os.path.join(self.data, "songs", nfc), "wb") as fh:
            fh.write(b"MThd")
        with mock.patch.object(library_api, "SONG_INDEX", song_index.SongIndex(self.data).scan()):
            nfd = unicodedata.normalize("NFD", nfc)
            self.assertNotEqual(nfd, nfc)
            self.assertEqual(self.report(filename=nfd)[1], 200)   # the index compares names NFC
        self.assertEqual(list(self.stored()["files"]), [nfc])
        self.assertEqual(self.report(filename=SONG.upper())[1], 404, "names are case-sensitive, as /song/ is")

    def test_only_names_the_library_has(self):
        for bad in ("not here.mid", "../../etc/passwd", "songs/" + SONG):
            self.assertEqual(self.report(filename=bad)[1], 404, bad)
        self.assertFalse(os.path.exists(os.path.join(self.data, playcounts.UNPLAYABLE_FILE)))

    def test_bad_bodies(self):
        for fn, kind in ((None, "midi"), ("", "midi"), (5, "midi"), ("a\nb.mid", "midi"), ("x" * 600, "midi"),
                         (SONG, "youtube"), (SONG, None), (SONG, "MIDI")):
            self.assertEqual(self.report(filename=fn, kind=kind)[1], 400, (fn, kind))

    def test_the_reason_is_cleaned_and_cut(self):
        self.report(reason="a\x00b\nc" + "z" * 500)
        r = self.stored()["files"][SONG]["reason"]
        self.assertTrue(r.startswith("a b c"))
        self.assertEqual(len(r), playcounts.UNPLAYABLE_REASON_MAX)
        self.report(reason=None)
        self.assertEqual(self.stored()["files"][SONG]["reason"], "")

    def test_rate_limited_per_client(self):
        for _ in range(playcounts.UNPLAYABLE_RATE_MAX):
            self.assertEqual(self.report()[1], 200)
        self.assertEqual(self.report()[1], 429)
        self.assertEqual(self.report(client="10.0.0.3")[1], 200)
        self.clock.t += playcounts.UNPLAYABLE_RATE_WINDOW
        self.assertEqual(self.report()[1], 200)

    def test_full_list_refuses_a_new_file_but_counts_a_known_one(self):
        self.report()
        with mock.patch.object(playcounts, "UNPLAYABLE_MAX", 1):
            os.makedirs(os.path.join(self.data, "songs", "more"))
            other = "00008 - Other - Song - MY.mid"
            with open(os.path.join(self.data, "songs", "more", other), "wb") as fh:
                fh.write(b"MThd")
            with mock.patch.object(library_api, "SONG_INDEX", song_index.SongIndex(self.data).scan()):
                self.assertEqual(self.report(filename=other)[1], 507)
                self.assertEqual(self.report()[0]["n"], 2)

    def test_a_broken_file_is_set_aside_not_a_crash(self):
        path = os.path.join(self.data, playcounts.UNPLAYABLE_FILE)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(self.report()[1], 200)
        self.assertTrue(os.path.exists(path + ".corrupt"))
        self.assertEqual(self.stored()["files"][SONG]["n"], 1)

    def test_git_ignored(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".gitignore"), encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh]
        self.assertIn("/data/unplayable.json", lines)
        self.assertIn("/data/unplayable.json.corrupt", lines)


class TestHttp(UnplayableCase):
    def setUp(self):
        super().setUp()
        app = tempfile.TemporaryDirectory()
        self.addCleanup(app.cleanup)
        handler = functools.partial(serve.Handler, directory=app.name)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(self.conn.close)

    def call(self, method, path, body=None, headers=None):
        self.conn.request(method, path, body=body, headers={"Content-Type": "application/json", **(headers or {})})
        r = self.conn.getresponse()
        return r.status, json.loads(r.read() or b"null")

    def test_post_then_get(self):
        status, d = self.call("POST", "/api/unplayable", json.dumps({"filename": SONG, "kind": "midi", "reason": "x"}))
        self.assertEqual((status, d), (200, {"ok": True, "n": 1}))
        status, d = self.call("GET", "/api/unplayable")
        self.assertEqual(status, 200)
        self.assertEqual(d["files"][SONG]["n"], 1)

    def test_bad_json_and_cross_site(self):
        self.assertEqual(self.call("POST", "/api/unplayable", b"{oops")[0], 400)
        self.assertEqual(self.call("POST", "/api/unplayable", b"[1]")[0], 400)
        status, _ = self.call("POST", "/api/unplayable", json.dumps({"filename": SONG, "kind": "midi"}),
                              {"Origin": "http://elsewhere.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertFalse(os.path.exists(os.path.join(self.data, playcounts.UNPLAYABLE_FILE)))

    def test_the_list_is_never_a_data_route(self):
        self.report()
        for path in ("/unplayable.json", "/data/unplayable.json", "/bgv/%2e%2e/unplayable.json"):
            self.conn.request("GET", path)
            r = self.conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 404, path)
            self.assertNotIn(b"Some Song", body)


if __name__ == "__main__":
    unittest.main()
