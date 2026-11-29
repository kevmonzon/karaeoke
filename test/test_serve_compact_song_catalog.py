#!/usr/bin/env python3
"""
test_serve_compact_song_catalog.py — GET /api/catalog/compact from DATA_DIR/song-catalog.json
(song packs M5): the phone's list, where row i must be the host's catalog.songs[i].

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

On a sample_library.build_data_dir() library in a temporary DATA_DIR, its catalog built by
song_catalog.build() with test_song_catalog.fake_group() as the grouping (as test_serve_library.py
does), served by a real serve.ThreadingServer on an ephemeral 127.0.0.1 port (loopback only):

  * the rows follow the document's "files", in order, in phase 1 and phase 2 (same ETag in both);
  * row i decodes to catalog record i: the field mapping in Python, and — when node is installed —
    the real thing, src/js/catalog.js load() and src/js/compact-catalog.js decodeCompact() run in
    node over the same file (offline: the script reads the files it is given, nothing else);
  * ETag, If-None-Match → 304, gzip or not, one build per version of the file (size + mtime_ns);
  * a missing or unreadable catalog → the body the route gave with no old catalogues at all; the
    old catalogue files are never read.
"""

import contextlib
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import sample_library as sl  # noqa: E402
import serve  # noqa: E402
import song_catalog as sc  # noqa: E402
from test_serve_library import LibraryServer  # noqa: E402
from test_song_catalog import fake_group  # noqa: E402

KINDS = ["midi", "video", "audio"]
COMPACT = "/api/catalog/compact"

# Loads the song catalog with catalog.js (fetch answered from the file named on the command line)
# and decodes the compact body (the other file) with compact-catalog.js; prints both, as JSON.
NODE_SCRIPT = r"""
const [catalogPath, compactPath, srcDir] = process.argv.slice(2);
const { readFileSync } = await import("node:fs");
const { pathToFileURL } = await import("node:url");
const { Catalog } = await import(pathToFileURL(srcDir + "/catalog.js").href);
const { decodeCompact } = await import(pathToFileURL(srcDir + "/compact-catalog.js").href);
globalThis.fetch = async (url) => {
  if (url !== "/song-catalog.json") return { ok: false, status: 404, json: async () => null };
  return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(catalogPath, "utf8")) };
};
const catalog = new Catalog();
await catalog.load();
const pick = (s) => [s.code, s.name, s.artistName, s.source, s.kind, s.langName, s._search];
const phone = decodeCompact(JSON.parse(readFileSync(compactPath, "utf8")));
process.stdout.write(JSON.stringify({ host: catalog.songs.map(pick), ids: catalog.songs.map((s) => s.id),
                                      phone: phone.map(pick) }));
"""


def js_record_fields(f):
    """(code, name, artistName, source, kind, langName) of the record catalog.js fileRecord() makes
    of one "files" entry — the fields the compact row carries."""
    return ("" if f.get("code") is None else f["code"],
            "" if f.get("name") is None else str(f["name"]),
            "" if f.get("artistName") is None else str(f["artistName"]),
            f["source"] if isinstance(f.get("source"), str) else "",
            f["kind"],
            f["langName"] if isinstance(f.get("langName"), str) else "")


def decode_row(body, row):
    """One compact row as compact-catalog.js decodeCompact() reads it (same six fields)."""
    return (row[0], row[1], row[2], body["sources"][row[3]], body["kinds"][row[4]], body["langs"][row[5]])


class CompactTest(unittest.TestCase):
    def setUp(self):
        for redirect in (contextlib.redirect_stderr, contextlib.redirect_stdout):
            cm = redirect(io.StringIO())             # 304 lines are logged (non-200 policy)
            cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = tmp.name
        sl.build_data_dir(self.data_dir)
        self.catalog_path = os.path.join(self.data_dir, sc.CATALOG_NAME)
        p = mock.patch.object(sc.song_groups, "group", side_effect=fake_group)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(serve, "_compact_cache", None)
        p.start()
        self.addCleanup(p.stop)
        self.server = LibraryServer(self, self.data_dir)

    def compact(self, **headers):
        """(status, headers, parsed body or b"") of GET /api/catalog/compact."""
        status, h, raw = self.server.call("GET", COMPACT, headers=headers, raw=True)
        if status != 200:
            return status, h, raw
        if h.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        return status, h, json.loads(raw)

    def build(self, phase2=True):
        return sc.build(self.data_dir, phase2=phase2)

    def bump_mtime(self):
        st = os.stat(self.catalog_path)
        os.utime(self.catalog_path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))


class TestRows(CompactTest):
    def test_rows_follow_the_files_in_order(self):
        doc = self.build(phase2=False)
        self.assertGreater(len(doc["files"]), 10)
        status, _h, body = self.compact()
        self.assertEqual(status, 200)
        self.assertEqual(body["v"], 1)
        self.assertEqual(list(body)[:2], ["v", "rev"])
        self.assertEqual(body["kinds"], KINDS)
        self.assertEqual(body["cols"], ["code", "name", "artist", "source", "kind", "lang"])
        self.assertEqual(body["sources"][:5], ["", "SBA", "SBB", "SBC", "MIDI"])
        self.assertEqual(body["langs"][0], "")
        self.assertEqual(len(body["rows"]), len(doc["files"]))
        self.assertEqual([r[1] for r in body["rows"]], [f["name"] for f in doc["files"]])
        for values in (body["sources"], body["langs"]):
            self.assertEqual(len(values), len(set(values)), "each value once")

    def test_row_i_decodes_to_record_i(self):
        doc = self.build()
        _s, _h, body = self.compact()
        rows = [decode_row(body, r) for r in body["rows"]]
        self.assertEqual(rows, [js_record_fields(f) for f in doc["files"]])
        kinds = {f["kind"] for f in doc["files"]}
        self.assertEqual(kinds, {"midi", "audio", "video"}, "the sample has every kind")
        self.assertIn("MY", body["sources"], "untagged data/songs/ files")
        self.assertIn("", [r[0] for r in rows], "a file with no number")

    def test_phase_1_and_phase_2_give_the_same_rows_and_etag(self):
        self.build(phase2=False)
        _s, h1, body1 = self.compact()
        self.build()                                 # rewrites the file: songs and artists added
        self.bump_mtime()                            # a new mtime even on a coarse clock
        _s, h2, body2 = self.compact()
        self.assertEqual(body1, body2)
        self.assertEqual(h1["etag"], h2["etag"], "a phone keeps its copy across phase 2")

    def test_entries_the_host_does_not_list_are_not_rows(self):
        doc = self.build()
        files = doc["files"]
        doc["files"] = [None, "x", {"kind": "karaoke", "filename": "a.kar"}, {"kind": "midi"},
                        {"kind": "midi", "filename": ""}] + files[:2] + [["midi", "b.kar"]] + files[2:]
        with open(self.catalog_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        _s, _h, body = self.compact()
        self.assertEqual([decode_row(body, r) for r in body["rows"]], [js_record_fields(f) for f in files])

    def test_compact_song_rows_reads_fields_as_catalog_js_does(self):
        body = serve._compact_song_rows({"files": [
            {"kind": "audio", "filename": "a.mp3", "code": None, "name": None, "artistName": 7,
             "source": 5, "langName": None},
            {"kind": "midi", "filename": "0 - b.kar", "code": 0, "name": "B", "artistName": "",
             "source": "NEWTAG", "langName": "OPM"},
        ]})
        self.assertEqual(body["rows"][0], ["", "", "7", 0, 2, 0])
        self.assertEqual(body["rows"][1][0], 0, "dial number 0 is a number, not a blank")
        self.assertEqual(body["sources"][body["rows"][1][3]], "NEWTAG")
        self.assertEqual(body["langs"][body["rows"][1][5]], "OPM")
        for junk in (None, [], "x", {"files": None}, {"files": {}}, {"nofiles": []}):
            self.assertEqual(serve._compact_song_rows(junk)["rows"], [], repr(junk))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_row_i_is_catalog_songs_i_in_the_real_client(self):
        self.build()
        _s, _h, body = self.compact()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        compact_path = os.path.join(tmp.name, "compact.json")
        with open(compact_path, "w", encoding="utf-8") as fh:
            json.dump(body, fh)
        script = os.path.join(tmp.name, "check.mjs")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(NODE_SCRIPT)
        out = subprocess.run(["node", script, self.catalog_path, compact_path,
                              os.path.join(ROOT, "src", "js")],
                             capture_output=True, text=True, timeout=60, check=True)
        got = json.loads(out.stdout)
        self.assertEqual(len(got["host"]), len(body["rows"]))
        self.assertEqual(got["phone"], got["host"], "row i is catalog.songs[i], haystack included")
        self.assertEqual(len(set(got["ids"])), len(got["ids"]), "ids are unique")
        # the sample's NFD and control-character names get the ids norm_name gives them
        with open(self.catalog_path, encoding="utf-8") as fh:
            files = json.load(fh)["files"]
        self.assertEqual(got["ids"], ["%s:%s" % (f["kind"], sc.norm_name(f["filename"])) for f in files])
        self.assertTrue(any(f["filename"] != sc.norm_name(f["filename"]) for f in files),
                        "the sample has names that normalise, so this bites")


class TestHttp(CompactTest):
    def test_etag_304_and_gzip(self):
        self.build()
        status, h, body = self.compact(**{"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual(status, 200)
        self.assertEqual(h["content-encoding"], "gzip")
        self.assertEqual(h["content-type"], "application/json")
        self.assertEqual(h["vary"], "Accept-Encoding")
        etag = h["etag"]
        self.assertEqual(etag, '"%s"' % body["rev"])
        for ae in ({}, {"Accept-Encoding": "identity"}, {"Accept-Encoding": "gzip;q=0, br"}):
            status, h2, plain = self.compact(**ae)
            self.assertEqual(status, 200, ae)
            self.assertNotIn("content-encoding", h2, ae)
            self.assertEqual(plain, body, ae)
            self.assertEqual(h2["etag"], etag)
        status, h3, empty = self.compact(**{"If-None-Match": etag, "Accept-Encoding": "gzip"})
        self.assertEqual((status, empty, h3["etag"]), (304, b"", etag))
        self.assertEqual(self.compact(**{"If-None-Match": '"other", W/' + etag})[0], 304)
        self.assertEqual(self.compact(**{"If-None-Match": '"nope"'})[0], 200)

    def test_one_build_per_version_of_the_file(self):
        self.build()
        with mock.patch.object(serve, "_compact_song_rows", wraps=serve._compact_song_rows) as rows:
            _s, h1, body1 = self.compact()
            self.compact(**{"Accept-Encoding": "gzip"})
            self.assertEqual(rows.call_count, 1, "cached by size + mtime_ns")
            doc = json.loads(open(self.catalog_path, encoding="utf-8").read())
            doc["files"] = doc["files"][:-1]
            with open(self.catalog_path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            self.bump_mtime()
            _s, h2, body2 = self.compact()
            self.assertEqual(rows.call_count, 2)
            self.assertEqual(len(body2["rows"]), len(body1["rows"]) - 1)
            self.assertNotEqual(h2["etag"], h1["etag"])
            self.bump_mtime()                        # same bytes, new mtime: built again, same ETag
            _s, h3, _b = self.compact()
            self.assertEqual(rows.call_count, 3)
            self.assertEqual(h3["etag"], h2["etag"])

    def test_a_missing_or_unreadable_catalog_is_the_empty_body_of_before(self):
        # Today's answer with no old catalogues at all: 200 and no rows (catalog.js then shows the
        # host's own state; the phone an empty list).
        empty = serve._compact_rows([], [], [])
        status, h, body = self.compact()
        self.assertEqual(status, 200)
        rev = body.pop("rev")
        self.assertEqual(body, empty)
        self.assertEqual(h["etag"], '"%s"' % rev)
        for junk in (b"{not json", b"[1, 2, 3]", b'{"format": 1, "files": "nope"}', b"\xff\xfe"):
            with open(self.catalog_path, "wb") as fh:
                fh.write(junk)
            self.bump_mtime()
            status, h2, body2 = self.compact()
            self.assertEqual(status, 200, junk)
            self.assertEqual(body2["rows"], [], junk)
            self.assertEqual(h2["etag"], h["etag"], "the same empty body")

    def test_the_old_catalogue_files_are_not_read(self):
        old = [{"code": 5, "name": "Old Song", "artistName": "A", "langName": "", "type": "MIDI",
                "file": "kar_raw/5.mid"}]
        for name in ("catalog.json", "catalog-video.json", "catalog-audio.json"):
            with open(os.path.join(self.data_dir, name), "w", encoding="utf-8") as fh:
                json.dump(old, fh)
        with mock.patch.object(serve, "CATALOG_PATH", os.path.join(self.data_dir, "catalog.json")), \
                mock.patch.object(serve, "VIDEO_CATALOG_PATH", os.path.join(self.data_dir, "catalog-video.json")), \
                mock.patch.object(serve, "AUDIO_CATALOG_PATH", os.path.join(self.data_dir, "catalog-audio.json")):
            self.assertEqual(self.compact()[2]["rows"], [])
            doc = self.build()
            self.bump_mtime()
            self.assertEqual(len(self.compact()[2]["rows"]), len(doc["files"]))


if __name__ == "__main__":
    unittest.main()
