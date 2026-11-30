#!/usr/bin/env python3
"""
test_serve_compact_song_catalog.py — GET /api/catalog/compact from DATA_DIR/song-catalog.json
(song packs M5): the phone's list, where row i must be the host's catalog.songs[i].

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

On a sample_library.build_data_dir() library in a temporary DATA_DIR, its catalog built by
song_catalog.build() with test_song_catalog.fake_group() as the grouping (as test_serve_library.py
does), served by a real serve.ThreadingServer on an ephemeral 127.0.0.1 port (loopback only):

  * the rows follow the document's "files", in order, in phase 1 and phase 2 (the same rows; the
    body and ETag change at phase 2, which adds the songs);
  * row i decodes to catalog record i: the field mapping in Python, and — when node is installed —
    the real thing, src/js/catalog.js load() and src/js/compact-catalog.js decodeCompact() run in
    node over the same file (offline: the script reads the files it is given, nothing else);
  * M7: a grouped (phase 2) catalogue's body also carries its songs, their copies as ROW indexes in
    the document's ranked order, and its artists (_compact_songs); phase 1 has none of the three
    keys; bad shapes never crash; and in node the phone's songs (decodeCompactSongs + song-groups.js
    buildGroups over the decoded rows) are the host's catalog.library, copy for copy;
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
import relay  # noqa: E402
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

# M7: the host's library (catalog.js load() → buildGroups over song-catalog.json) and the phone's
# (decodeCompact + decodeCompactSongs → adopt → buildGroups over the rows, as remote.js does), each
# song as its fields and its copies as indexes into catalog.songs (host) / the rows (phone).
NODE_GROUPS_SCRIPT = r"""
const [catalogPath, compactPath, srcDir] = process.argv.slice(2);
const { readFileSync } = await import("node:fs");
const { pathToFileURL } = await import("node:url");
const { Catalog } = await import(pathToFileURL(srcDir + "/catalog.js").href);
const { decodeCompact, decodeCompactSongs } = await import(pathToFileURL(srcDir + "/compact-catalog.js").href);
const { buildGroups } = await import(pathToFileURL(srcDir + "/song-groups.js").href);
globalThis.fetch = async (url) => {
  if (url !== "/song-catalog.json") return { ok: false, status: 404, json: async () => null };
  return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(catalogPath, "utf8")) };
};
const host = new Catalog();
await host.load();
const at = new Map(host.songs.map((s, i) => [s, i]));
const body = JSON.parse(readFileSync(compactPath, "utf8"));
const rows = decodeCompact(body);
const grouping = decodeCompactSongs(body);
const phone = new Catalog();
phone.adopt(rows, { deferCodeIndex: true });
phone.library = buildGroups({ songs: grouping.songs, artists: grouping.artists, recordOf: (i) => rows[i] });
const name = (lib, a) => lib.artists[a] ? lib.artists[a].name : null;
const view = (lib, idx) => lib.groups.map((g) => [g.title, g.version, g.show, g.artist, g.family,
  g.artists.map((a) => name(lib, a)), g.featured.map((a) => name(lib, a)), g.keywords, g.copies.map(idx)]);
process.stdout.write(JSON.stringify({ host: view(host.library, (r) => at.get(r)), phone: view(phone.library, (r) => r.i) }));
"""


def group_in_threes(files, answers, progress=None, *, songbooks=None):
    """fake_group() with every three songs merged into one (the sample has 16 files, nearly all by
    different artists), so the library has songs with several copies — song_catalog then ranks them
    by plays-first — plus a version, show, keywords and a featured artist on the first song, so
    every column carries something."""
    res = fake_group(files, answers, progress)
    merged = []
    for n, s in enumerate(res["songs"]):
        if n % 3:
            merged[-1]["copies"] += s["copies"]
        else:
            merged.append(dict(s, copies=list(s["copies"])))
    merged[0].update(version="Live", show="Frozen", keywords=["Frozen", "OPM"],
                     featured=[len(res["artists"]) - 1])
    res["songs"] = merged
    return res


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
        p = mock.patch.object(relay, "_compact_cache", None)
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

    def group_songs_in_threes(self):
        p = mock.patch.object(sc.song_groups, "group", side_effect=group_in_threes)
        p.start()
        self.addCleanup(p.stop)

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
        met = list(dict.fromkeys([""] + [f["source"] for f in doc["files"]]))
        self.assertEqual(body["sources"], met, "\"\" first, then every tag as the files meet it")
        self.assertEqual(body["songbooks"], doc["songbooks"]["books"], "the library's songbooks ride along")
        self.assertEqual(body["langs"][0], "")
        self.assertEqual(len(body["rows"]), len(doc["files"]))
        self.assertEqual([r[1] for r in body["rows"]], [f["name"] for f in doc["files"]])
        for values in (body["sources"], body["langs"]):
            self.assertEqual(len(values), len(set(values)), "each value once")
        self.assertEqual(sorted(body), sorted(["v", "rev", "sources", "kinds", "langs", "cols", "rows",
                                               "songbooks"]),
                         "phase 1: exactly the body of before M7, no songs keys")

    def test_row_i_decodes_to_record_i(self):
        doc = self.build()
        _s, _h, body = self.compact()
        rows = [decode_row(body, r) for r in body["rows"]]
        self.assertEqual(rows, [js_record_fields(f) for f in doc["files"]])
        kinds = {f["kind"] for f in doc["files"]}
        self.assertEqual(kinds, {"midi", "audio", "video"}, "the sample has every kind")
        self.assertIn("MY", body["sources"], "untagged data/songs/ files")
        self.assertIn("", [r[0] for r in rows], "a file with no number")

    def test_phase_2_keeps_the_rows_and_adds_the_songs(self):
        self.build(phase2=False)
        _s, h1, body1 = self.compact()
        doc = self.build()                           # rewrites the file: songs and artists added
        self.bump_mtime()                            # a new mtime even on a coarse clock
        _s, h2, body2 = self.compact()
        self.assertEqual(body2["v"], 1, "an old phone reads the rows and ignores the rest")
        songs_keys = ("song_cols", "songs", "artists")
        for k in songs_keys:
            self.assertNotIn(k, body1, "phase 1 has no songs")
            self.assertIn(k, body2, "phase 2 has the songs")
        rest = {k: v for k, v in body2.items() if k not in songs_keys + ("rev",)}
        self.assertEqual(rest, {k: v for k, v in body1.items() if k != "rev"}, "the same rows")
        self.assertNotEqual(h1["etag"], h2["etag"], "the body changed: a phone fetches the songs once")
        self.assertEqual(len(body2["songs"]), len(doc["songs"]))
        self.assertEqual(len(body2["artists"]), len(doc["artists"]))
        self.build()                                 # an unchanged library rebuilt: same body, same ETag
        self.bump_mtime()
        _s, h3, _b = self.compact()
        self.assertEqual(h3["etag"], h2["etag"])

    def test_the_songs_are_the_documents_with_copies_as_rows(self):
        self.group_songs_in_threes()
        doc = self.build()
        _s, _h, body = self.compact()
        self.assertEqual(body["song_cols"], ["title", "artist", "version", "show", "family", "artists",
                                             "featured", "keywords", "copies"])
        self.assertTrue(any(len(s["copies"]) > 1 for s in doc["songs"]), "the sample has songs with copies")
        self.assertTrue(any(s["copies"] != sorted(s["copies"]) for s in doc["songs"]),
                        "plays-first ranks some copies out of file order: that order is kept")
        for got, s in zip(body["songs"], doc["songs"]):
            self.assertEqual(got, [s["title"], s["artist"], s["version"], s["show"], s["family"],
                                   s["artists"], s["featured"], s["keywords"], s["copies"]],
                             "every file is a row here, so row i is file i")
        self.assertEqual(body["artists"], [[a["key"], a["name"]] for a in doc["artists"]])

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
        body = relay._compact_song_rows({"files": [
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
            self.assertEqual(relay._compact_song_rows(junk)["rows"], [], repr(junk))

    def test_compact_songs_map_copies_to_rows(self):
        f = lambda name, **kw: {"kind": "midi", "filename": name + ".kar", "name": name, **kw}
        files = [None, f("a"), {"kind": "karaoke", "filename": "x.kar"}, f("b"), {"kind": "midi"}, f("c")]
        # file -> row: 1 -> 0, 3 -> 1, 5 -> 2; files 0, 2 and 4 are no rows.
        songs = [
            {"title": "C or A", "copies": [5, 2, 1, 4]},                    # ranked order kept, non-rows dropped
            {"title": "Nothing listed", "copies": [0, 2, 4]},               # no row left: omitted
            "not a song", None,
            {"title": "B", "artist": "Bea", "version": "Live", "show": "Frozen", "family": "bea/b",
             "artists": [1, 0, 2, -1, True, 1.0, "0"], "featured": [7, 1], "keywords": ["Frozen", "", 3, None, "OPM"],
             "copies": [3, 3, True, -1, 99, "1", 1.5]},
            {"title": 7, "artist": None, "copies": [1]},                    # text: str() / ""
            {"title": "Odd lists", "artists": "0", "featured": None, "keywords": "Frozen", "copies": [1]},
        ]
        artists = [{"key": "ann", "name": "Ann", "spellings": ["Ann"]}, "junk", {"key": 5}]
        body = relay._compact_song_rows({"files": files, "songs": songs, "artists": artists})
        self.assertEqual([r[1] for r in body["rows"]], ["a", "b", "c"])
        self.assertEqual(body["songs"], [
            ["C or A", "", "", "", "", [], [], [], [2, 0]],
            ["B", "Bea", "Live", "Frozen", "bea/b", [1, 0, 2], [1], ["Frozen", "OPM"], [1, 1]],
            ["7", "", "", "", "", [], [], [], [0]],
            ["Odd lists", "", "", "", "", [], [], [], [0]],
        ], "the document's order; artists in range of the 3 artists; a repeated copy is left to buildGroups")
        self.assertEqual(body["artists"], [["ann", "Ann"], ["", ""], ["5", ""]],
                         "every position kept, so the indexes stay valid; no spellings")
        self.assertEqual(body["v"], 1)

    def test_compact_songs_bad_shapes_never_crash(self):
        files = [{"kind": "midi", "filename": "a.kar", "name": "a"}]
        plain = relay._compact_song_rows({"files": files})
        for songs in (None, {}, "x", 5, {"copies": [0]}):
            body = relay._compact_song_rows({"files": files, "songs": songs, "artists": []})
            self.assertEqual(body, plain, "no songs list: exactly the body of before, %r" % (songs,))
        body = relay._compact_song_rows({"files": files, "songs": [], "artists": None})
        self.assertEqual((body["songs"], body["artists"]), ([], []), "a list, even empty: the songs keys")
        body = relay._compact_song_rows({"files": files, "songs": [{"copies": [0], "artists": [0]}], "artists": {"0": 1}})
        self.assertEqual(body["artists"], [])
        self.assertEqual(body["songs"][0][5], [], "no artists list: no artist index is in range")
        body = relay._compact_song_rows({"files": "nope", "songs": [{"copies": [0]}], "artists": []})
        self.assertEqual((body["rows"], body["songs"]), ([], []), "no rows: no song has a copy")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_phones_songs_are_the_hosts_library_in_the_real_client(self):
        self.group_songs_in_threes()
        doc = self.build()
        # Entries the host does not list, in front of and among the files: the rows (and the host's
        # records) skip them, so file i is no longer row i and the copies must be mapped.
        junk = [None, {"kind": "karaoke", "filename": "a.kar"}, {"kind": "midi", "filename": ""}]
        files = junk + doc["files"][:3] + junk[:1] + doc["files"][3:]
        moved = {i: (i + len(junk) if i < 3 else i + len(junk) + 1) for i in range(len(doc["files"]))}
        for s in doc["songs"]:
            s["copies"] = [moved[c] for c in s["copies"]]
        doc["files"] = files
        with open(self.catalog_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.bump_mtime()
        _s, _h, body = self.compact()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        compact_path = os.path.join(tmp.name, "compact.json")
        with open(compact_path, "w", encoding="utf-8") as fh:
            json.dump(body, fh)
        script = os.path.join(tmp.name, "groups.mjs")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(NODE_GROUPS_SCRIPT)
        out = subprocess.run(["node", script, self.catalog_path, compact_path,
                              os.path.join(ROOT, "src", "js")],
                             capture_output=True, text=True, timeout=60, check=True)
        got = json.loads(out.stdout)
        self.assertEqual(len(got["host"]), len(doc["songs"]), "every song has a record")
        self.assertTrue(any(len(g[8]) > 1 for g in got["host"]), "songs with several copies")
        self.assertEqual(got["phone"], got["host"], "song i, its fields, artists and copies, as on the host")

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
        with mock.patch.object(relay, "_compact_song_rows", wraps=relay._compact_song_rows) as rows:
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
        # The answer the route gave before song packs with no catalogues at all: 200 and no rows
        # (catalog.js then shows the host's own state; the phone an empty list).
        # (No song-catalog.json: no songs either, so no songs keys — M7.)
        empty = {"v": 1, "sources": [""], "kinds": KINDS,
                 "langs": [""], "cols": ["code", "name", "artist", "source", "kind", "lang"], "rows": []}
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
        # Copies of the catalogues from before song packs, left in the data dir: never read.
        old = [{"code": 5, "name": "Old Song", "artistName": "A", "langName": "", "type": "MIDI",
                "file": "kar_raw/5.mid"}]
        for name in ("catalog.json", "catalog-video.json", "catalog-audio.json"):
            with open(os.path.join(self.data_dir, name), "w", encoding="utf-8") as fh:
                json.dump(old, fh)
        self.assertEqual(self.compact()[2]["rows"], [])
        doc = self.build()
        self.bump_mtime()
        self.assertEqual(len(self.compact()[2]["rows"]), len(doc["files"]))


if __name__ == "__main__":
    unittest.main()
