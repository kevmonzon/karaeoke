#!/usr/bin/env python3
"""
test_song_index.py — the pack reader and index (tools/song_index.py, step M3 of song packs).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

Every rule of the module docstring, against sample_library.build_data_dir() and against zips
built by hand (raw_zip below writes the bytes itself, so zip64, odd local headers, encrypted
flags, unknown methods, unsafe names and bad CRCs can all be made on purpose):

  * the winning order (data/songs/ first, packs newest first, ties by pack filename descending,
    path order inside a source) and the NOTICE_SHADOWED note on every loser;
  * sources and digests (the exact formula; rename, edit, add and remove each change it);
  * rev for both kinds of source;
  * reading: offsets from the LOCAL header (zip64, extra lengths that differ from the central
    directory's, prepended bytes), never ZipFile.open(), never a file written;
  * the safety rules: unsafe names, encrypted entries, unsupported methods, non-zips, links;
  * re-stat before every read: a pack replaced or removed, a data/songs/ file edited or deleted;
  * INFLATE_CAP (declared and actual) and the CRC check;
  * concurrent lookups and reads while scan() and pack re-scans swap the tables;
  * karaeoke-answers.csv (M9): never an entry nor a notice, a digest line, and read_answers():
    the bytes as packed, None, IndexError and every refusal (read_manifest's checks).
"""

import hashlib
import io
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import zipfile
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import sample_library as sl  # noqa: E402
import song_files as sf  # noqa: E402
import song_index as si  # noqa: E402

BASE_MTIME = 1795867200.0          # 2026-11-28T12:00:00Z


# ---------------------------------------------------------------- hand-made zips

def deflate(data: bytes) -> bytes:
    """A raw DEFLATE stream (no zlib header), as a zip stores it."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def member(name, data, method=8, flags=None, crc=None, size=None, raw=None,
           local_extra=b"", central_extra=b""):
    """One entry for raw_zip. `name` str (UTF-8) or bytes; `data` the real contents; `raw` the bytes
    as stored (default: deflated or stored per `method`); crc/size override the declared values."""
    name_bytes = name if isinstance(name, bytes) else name.encode("utf-8")
    if flags is None:
        flags = 0x800 if any(b > 0x7F for b in name_bytes) else 0
    if raw is None:
        raw = deflate(data) if method == 8 else data
    return {"name": name_bytes, "raw": raw, "method": method, "flags": flags,
            "crc": (zlib.crc32(data) & 0xFFFFFFFF) if crc is None else crc,
            "size": len(data) if size is None else size,
            "local_extra": local_extra, "central_extra": central_extra}


def raw_zip(members, zip64=False, prefix=b"") -> bytes:
    """A zip written byte by byte. zip64: every size and offset field holds 0xFFFFFFFF and the
    real values sit in zip64 extra fields, with a zip64 end-of-central-directory record + locator.
    prefix: bytes before the archive (a self-extractor stub); offsets stay archive-relative."""
    out = bytearray(prefix)
    base = len(prefix)
    central = bytearray()
    version = 45 if zip64 else 20
    for m in members:
        offset = len(out) - base
        csize, usize = len(m["raw"]), m["size"]
        if zip64:
            local_extra = struct.pack("<HHQQ", 1, 16, usize, csize) + m["local_extra"]
            central_extra = struct.pack("<HHQQQ", 1, 24, usize, csize, offset) + m["central_extra"]
            l_csize = l_usize = c_csize = c_usize = c_offset = 0xFFFFFFFF
        else:
            local_extra, central_extra = m["local_extra"], m["central_extra"]
            l_csize, l_usize, c_csize, c_usize, c_offset = csize, usize, csize, usize, offset
        out += struct.pack("<4s2B4HL2L2H", b"PK\x03\x04", version, 0, m["flags"], m["method"],
                           0, 0x5B7C, m["crc"], l_csize, l_usize, len(m["name"]), len(local_extra))
        out += m["name"] + local_extra + m["raw"]
        central += struct.pack("<4s4B4HL2L5H2L", b"PK\x01\x02", version, 3, version, 0, m["flags"],
                               m["method"], 0, 0x5B7C, m["crc"], c_csize, c_usize, len(m["name"]),
                               len(central_extra), 0, 0, 0, 0o100644 << 16, c_offset)
        central += m["name"] + central_extra
    cd_offset = len(out) - base
    out += central
    count = len(members)
    if zip64:
        eocd64 = len(out) - base
        out += struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, version, version, 0, 0, count, count,
                           len(central), cd_offset)
        out += struct.pack("<4sLQL", b"PK\x06\x07", 0, eocd64, 1)
        out += struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    else:
        out += struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, count, count, len(central), cd_offset, 0)
    return bytes(out)


class Lib:
    """A temporary DATA_DIR: songs/ and song_packs/, written atomically like the pack tool will, and
    the made-up library's songbooks.json (sample_library.SAMPLE_SONGBOOKS)."""

    def __init__(self, test):
        self._tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.songs = os.path.join(self.root, si.SONGS_DIR)
        self.packs = os.path.join(self.root, si.PACK_DIR)
        os.makedirs(self.songs)
        os.makedirs(self.packs)
        sl.write_songbooks(self.root)

    def song(self, rel, data, mtime=None):
        path = os.path.join(self.songs, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def pack_bytes(self, name, data, mtime=None):
        """Write a pack under a hidden temporary name, then rename it into place."""
        tmp = os.path.join(self.packs, ".tmp-" + name)
        with open(tmp, "wb") as fh:
            fh.write(data)
        if mtime is not None:
            os.utime(tmp, (mtime, mtime))
        final = os.path.join(self.packs, name)
        os.replace(tmp, final)
        return final

    def pack(self, name, members, mtime=None):
        """members [(name, contents, deflated)] written with zipfile (sample_library.write_pack)."""
        tmp = os.path.join(self.packs, ".tmp-" + name)
        sl.write_pack(tmp, members, mtime)
        final = os.path.join(self.packs, name)
        os.replace(tmp, final)
        return final

    def index(self):
        return si.SongIndex(self.root).scan()


def label_of(index, entry):
    return index.sources[entry.source]["path"] + "/" + (entry.folder + "/" if entry.folder else "") \
        + entry.filename


# ---------------------------------------------------------------- the sample data directory

class TestSampleDataDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.expected = sl.build_data_dir(self._tmp.name)
        self.index = si.SongIndex(self._tmp.name).scan()

    def test_sources_in_winning_order(self):
        got = self.index.sources
        self.assertEqual([s["path"] for s in got], [s["path"] for s in self.expected["sources"]])
        for row, want in zip(got, self.expected["sources"]):
            self.assertEqual(row["files"], want["files"], row["path"])
            self.assertRegex(row["digest"], r"^[0-9a-f]{12}$")
            if row["path"] == "songs":
                self.assertEqual(set(row), {"path", "files", "digest"})
            else:
                self.assertEqual(list(row), ["path", "files", "size", "modified", "digest"])
                self.assertEqual(row["modified"], want["modified"])
                self.assertEqual(row["size"], os.path.getsize(os.path.join(self._tmp.name, row["path"])))

    def test_notices_are_exactly_the_shadowed_copies(self):
        self.assertEqual(self.index.notices, self.expected["notices"])

    def test_every_winner_reads_back(self):
        for filename, key in self.expected["winners"].items():
            entry = self.index.lookup(filename)
            self.assertIsNotNone(entry, filename)
            self.assertEqual(label_of(self.index, entry), key)
            original = self.expected["files"][key]
            self.assertEqual(entry.size, len(original), key)
            self.assertEqual(self.index.inflate(entry), original, key)
            raw = self.index.read_raw(entry)
            if key in self.expected["deflated"]:
                self.assertFalse(entry.stored)
                self.assertEqual(entry.method, 8)
                self.assertEqual(zlib.decompress(raw, -15), original, key)
                with self.assertRaises(ValueError):
                    self.index.read_range(entry, 0, 1)
            else:
                self.assertTrue(entry.stored)
                self.assertEqual(entry.method, 0)
                self.assertEqual(raw, original, key)
                self.assertEqual(self.index.read_range(entry, 0, entry.size), original, key)

    def test_entries_are_the_winners_sorted(self):
        entries = self.index.entries()
        self.assertEqual(sorted(label_of(self.index, e) for e in entries),
                         sorted(self.expected["winners"].values()))
        self.assertEqual(entries, sorted(entries, key=lambda e: (e.source, e.folder, e.filename)))

    def test_skipped_files_are_invisible(self):
        for key in self.expected["skipped"]:
            name = key.rpartition("/")[2]
            if not name:
                continue                                 # a directory entry
            self.assertIsNone(self.index.lookup(name), key)
            self.assertFalse(any(n["path"] == key for n in self.index.notices), key)
        self.assertIsNone(self.index.lookup(si.PACK_MANIFEST))

    def test_entry_fields(self):
        mp4 = self.index.lookup(self.expected["names"]["big_mp4"])
        self.assertEqual((mp4.folder, mp4.stored, mp4.method), ("video", True, 0))
        self.assertEqual(mp4.path, os.path.join(self._tmp.name, "song_packs", sl.AUDIO_PACK))
        dup = self.index.lookup("Dup - Song.mp3")
        self.assertEqual((dup.folder, dup.source), ("sub1", 0))
        self.assertEqual(dup.path, os.path.join(self._tmp.name, "songs", "sub1", "Dup - Song.mp3"))
        deep = self.index.lookup("Deep Artist - Deep Song.mp3")
        self.assertEqual(deep.folder, "sub2/deeper")

    def test_rev_for_both_kinds_of_source(self):
        for filename, key in self.expected["winners"].items():
            entry = self.index.lookup(filename)
            if key.startswith("songs/"):
                st = os.stat(entry.path)
                self.assertEqual(entry.rev, "%d-%d" % (st.st_size, st.st_mtime_ns // 10 ** 9), key)
            else:
                self.assertEqual(entry.rev, "%08x" % (zlib.crc32(self.expected["files"][key]) & 0xFFFFFFFF),
                                 key)
                self.assertRegex(entry.rev, r"^[0-9a-f]{8}$")

    def test_lookup_compares_by_norm_name(self):
        names = self.expected["names"]
        import unicodedata
        nfc = self.index.lookup(names["nfc"])
        self.assertIsNotNone(nfc)
        self.assertIs(self.index.lookup(unicodedata.normalize("NFD", names["nfc"])), nfc)
        nfd = self.index.lookup(names["nfd"])
        self.assertIsNotNone(nfd)
        self.assertEqual(nfd.filename, names["nfd"], "the name as stored, not normalised")
        self.assertIs(self.index.lookup(unicodedata.normalize("NFC", names["nfd"])), nfd)
        ctrl = self.index.lookup(names["ctrl"])
        self.assertIsNotNone(ctrl)
        self.assertIs(self.index.lookup(names["ctrl"].replace("\x81", "")), ctrl)
        self.assertIsNone(self.index.lookup("not a song.mid"))

    def test_rescan_with_nothing_changed_is_identical(self):
        before = (self.index.sources, self.index.notices,
                  [(label_of(self.index, e), e.rev) for e in self.index.entries()])
        self.index.scan()
        after = (self.index.sources, self.index.notices,
                 [(label_of(self.index, e), e.rev) for e in self.index.entries()])
        self.assertEqual(before, after)

    def test_reads_never_use_zipfile_open_or_write_files(self):
        def refuse(*_a, **_k):
            raise AssertionError("a zip member was opened or extracted")

        def tree():
            out = []
            for dirpath, _dirs, names in os.walk(self._tmp.name):
                out.extend(os.path.join(dirpath, n) for n in names)
            return sorted(out)

        before = tree()
        with mock.patch.object(zipfile.ZipFile, "open", refuse), \
                mock.patch.object(zipfile.ZipFile, "read", refuse), \
                mock.patch.object(zipfile.ZipFile, "extract", refuse), \
                mock.patch.object(zipfile.ZipFile, "extractall", refuse):
            for filename in self.expected["winners"]:
                entry = self.index.lookup(filename)
                self.index.inflate(entry)
                self.index.read_raw(entry)
                if entry.stored and entry.size:
                    self.index.read_range(entry, entry.size - 1, 1)
        self.assertEqual(tree(), before)

    def test_big_mp4_ranges(self):
        entry = self.index.lookup(self.expected["names"]["big_mp4"])
        original = self.expected["files"]["song_packs/" + sl.AUDIO_PACK + "/video/" + sl.BIG_MP4]
        self.assertGreater(entry.size, 4 * 65536)
        for start, length in ((0, 100), (65530, 20), (100000, 150000), (entry.size - 7, 7),
                              (entry.size, 0), (0, 0)):
            self.assertEqual(self.index.read_range(entry, start, length), original[start:start + length])
        for start, length in ((-1, 2), (0, entry.size + 1), (entry.size - 1, 2), (5, -1)):
            with self.assertRaises(ValueError, msg=(start, length)):
                self.index.read_range(entry, start, length)

    def test_data_offset_is_read_lazily_and_cached(self):
        entry = self.index.lookup(self.expected["names"]["big_mp4"])
        self.assertIsNone(entry._data)
        self.index.read_range(entry, 0, 4)
        self.assertIsInstance(entry._data, int)
        self.assertGreater(entry._data, entry._offset + 30)

    def test_hidden_sub_folders_of_songs_are_not_walked(self):
        lib = Lib(self)
        lib.song(".git/objects/x.mid", sl.midi_with_text("git"))
        lib.song(".Trashes/501/y.mp3", b"ID3 trash")
        lib.song("mine/z.mid", sl.midi_with_text("mine"))
        index = lib.index()
        self.assertEqual([e.filename for e in index.entries()], ["z.mid"])
        self.assertIsNone(index.lookup("x.mid"))
        self.assertEqual(index.notices, [])

    def test_hidden_skip_rule_matches_pair_files(self):
        for name in (".DS_Store", "._x.mp3", "desktop.ini", "Thumbs.db", "THUMBS.DB", "x.mp3", "a.lrc"):
            songs, notices = sf.pair_files([name])
            self.assertEqual(si._is_skipped(name), not songs and not notices, name)


# ---------------------------------------------------------------- the winning order

class TestWinningOrder(unittest.TestCase):
    def test_songs_beat_packs_and_newer_packs_beat_older(self):
        lib = Lib(self)
        lib.song("x.mid", sl.midi_with_text("songs"))
        lib.pack("old.zip", [("x.mid", sl.midi_with_text("old"), True), ("y.mid", sl.midi_with_text("old y"), True)],
                 BASE_MTIME)
        lib.pack("new.zip", [("y.mid", sl.midi_with_text("new y"), True)], BASE_MTIME + 60)
        index = lib.index()
        self.assertEqual([s["path"] for s in index.sources],
                         ["songs", "song_packs/new.zip", "song_packs/old.zip"])
        self.assertEqual(label_of(index, index.lookup("x.mid")), "songs/x.mid")
        self.assertEqual(label_of(index, index.lookup("y.mid")), "song_packs/new.zip/y.mid")
        self.assertEqual(index.notices, [
            {"level": "note", "path": "song_packs/old.zip/x.mid",
             "text": si.NOTICE_SHADOWED.format(other="songs")},
            {"level": "note", "path": "song_packs/old.zip/y.mid",
             "text": si.NOTICE_SHADOWED.format(other="song_packs/new.zip")},
        ])

    def test_equal_mtimes_break_by_pack_filename_descending(self):
        lib = Lib(self)
        for name in ("a-pack.zip", "c-pack.zip", "b-pack.zip"):     # (no case-only names: APFS)
            lib.pack(name, [("x.mid", sl.midi_with_text(name), True)], BASE_MTIME)
        index = lib.index()
        self.assertEqual([s["path"] for s in index.sources],
                         ["songs", "song_packs/c-pack.zip", "song_packs/b-pack.zip", "song_packs/a-pack.zip"])
        self.assertEqual(label_of(index, index.lookup("x.mid")), "song_packs/c-pack.zip/x.mid")
        self.assertEqual(index.inflate(index.lookup("x.mid")), sl.midi_with_text("c-pack.zip"))
        self.assertEqual(index.notices, [
            {"level": "note", "path": "song_packs/%s/x.mid" % n,
             "text": si.NOTICE_SHADOWED.format(other="song_packs/c-pack.zip")}
            for n in ("a-pack.zip", "b-pack.zip")])

    def test_a_pack_touched_newer_wins_after_a_rescan(self):
        lib = Lib(self)
        lib.pack("one.zip", [("x.mid", sl.midi_with_text("one"), True)], BASE_MTIME + 10)
        lib.pack("two.zip", [("x.mid", sl.midi_with_text("two"), True)], BASE_MTIME)
        index = lib.index()
        self.assertEqual(index.inflate(index.lookup("x.mid")), sl.midi_with_text("one"))
        os.utime(os.path.join(lib.packs, "two.zip"), (BASE_MTIME + 20, BASE_MTIME + 20))
        index.scan()
        self.assertEqual(index.inflate(index.lookup("x.mid")), sl.midi_with_text("two"))

    def test_sub_folders_of_data_songs_keep_the_first_in_path_order(self):
        lib = Lib(self)
        lib.song("b/x.mp3", sl.MP3_BYTES + b"b")
        lib.song("a/x.mp3", sl.MP3_BYTES + b"a")
        lib.song("a/deeper/x.mp3", sl.MP3_BYTES + b"deep")
        index = lib.index()
        self.assertEqual(label_of(index, index.lookup("x.mp3")), "songs/a/deeper/x.mp3")
        self.assertEqual([n["path"] for n in index.notices], ["songs/a/x.mp3", "songs/b/x.mp3"])
        self.assertTrue(all(n["text"] == si.NOTICE_SHADOWED.format(other="songs") for n in index.notices))
        self.assertEqual(index.sources[0]["files"], 3, "losers still count as files of their source")

    def test_one_name_twice_in_one_pack(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member("z/x.mid", b"MThd z"), member("a/x.mid", b"MThd a"),
                                         member("a/x.mid", b"MThd a again")]))
        index = lib.index()
        entry = index.lookup("x.mid")
        self.assertEqual((entry.folder, index.inflate(entry)), ("a", b"MThd a"))
        self.assertEqual([n["path"] for n in index.notices], ["song_packs/p.zip/a/x.mid", "song_packs/p.zip/z/x.mid"])

    def test_nfd_and_nfc_spellings_are_one_name(self):
        lib = Lib(self)
        lib.song("Café.mp3", sl.MP3_BYTES + b"songs")           # NFD on disk
        lib.pack_bytes("p.zip", raw_zip([member("Café.mp3", sl.MP3_BYTES, method=0)]), BASE_MTIME)
        index = lib.index()
        self.assertEqual(label_of(index, index.lookup("Café.mp3")), "songs/Café.mp3")
        self.assertEqual(index.notices, [{"level": "note", "path": "song_packs/p.zip/Café.mp3",
                                          "text": si.NOTICE_SHADOWED.format(other="songs")}])


# ---------------------------------------------------------------- digests

class TestDigest(unittest.TestCase):
    @staticmethod
    def sha(lines):
        h = hashlib.sha1()
        for line in sorted(lines):
            h.update(line.encode("utf-8"))
        return h.hexdigest()[:12]

    def digests(self, lib):
        return {s["path"]: s["digest"] for s in lib.index().sources}

    def test_the_formula(self):
        lib = Lib(self)
        p1 = lib.song("x.mp3", b"12345", BASE_MTIME)
        p2 = lib.song("sub/y.lrc", b"abc", BASE_MTIME + 1)
        lib.song(".DS_Store", b"hidden: not a line")
        data = b"MThd pack"
        lib.pack_bytes("p.zip", raw_zip([member("f/x.mid", data), member(si.PACK_MANIFEST, b"{}"),
                                         member("d/", b"", method=0)]))
        got = self.digests(lib)
        ns = [os.stat(p).st_mtime_ns for p in (p1, p2)]
        self.assertEqual(got["songs"], self.sha(["x.mp3\0005\000%d\n" % ns[0], "sub/y.lrc\0003\000%d\n" % ns[1]]))
        crc = "%08x" % (zlib.crc32(data) & 0xFFFFFFFF)
        manifest_crc = "%08x" % (zlib.crc32(b"{}") & 0xFFFFFFFF)
        self.assertEqual(got["song_packs/p.zip"],
                         self.sha(["f/x.mid\000%d\000%s\n" % (len(data), crc),
                                   "%s\0002\000%s\n" % (si.PACK_MANIFEST, manifest_crc)]))

    def test_empty_and_missing_sources(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        index = si.SongIndex(tmp.name).scan()                    # no songs/, no song_packs/
        self.assertEqual(index.sources, [{"path": "songs", "files": 0,
                                          "digest": hashlib.sha1(b"").hexdigest()[:12]}])
        self.assertEqual((index.notices, index.entries(), index.lookup("x.mid")), ([], [], None))

    def test_songs_digest_changes_on_rename_edit_add_remove(self):
        lib = Lib(self)
        path = lib.song("a/x.mp3", b"one", BASE_MTIME)
        seen = [self.digests(lib)["songs"]]
        os.rename(path, os.path.join(lib.songs, "a", "y.mp3"))                    # rename
        seen.append(self.digests(lib)["songs"])
        os.makedirs(os.path.join(lib.songs, "b"))
        os.rename(os.path.join(lib.songs, "a", "y.mp3"), os.path.join(lib.songs, "b", "y.mp3"))   # move
        seen.append(self.digests(lib)["songs"])
        lib.song("b/y.mp3", b"two", BASE_MTIME)                                     # edit, same size + mtime…
        same_size_same_time = self.digests(lib)["songs"]
        lib.song("b/y.mp3", b"two", BASE_MTIME + 1)                                 # …and with a new mtime
        seen.append(self.digests(lib)["songs"])
        lib.song("b/y.mp3", b"longer", BASE_MTIME + 1)                              # edit, new size
        seen.append(self.digests(lib)["songs"])
        lib.song("c.mp3", b"new")                                                   # add
        seen.append(self.digests(lib)["songs"])
        os.remove(os.path.join(lib.songs, "c.mp3"))                                 # remove
        seen.append(self.digests(lib)["songs"])
        self.assertEqual(seen[-1], seen[-3], "removing the added file restores the digest")
        self.assertEqual(len(set(seen[:-1])), len(seen) - 1, seen)
        # bytes alone (same size, same mtime) are not seen: the digest is names, sizes and times
        self.assertEqual(same_size_same_time, seen[2])
        lib.song(".DS_Store", b"\x00")                                              # hidden: no change
        self.assertEqual(self.digests(lib)["songs"], seen[-1])

    def test_pack_digest_changes_on_rename_edit_add_remove(self):
        lib = Lib(self)
        key = "song_packs/p.zip"

        def put(members):
            lib.pack_bytes("p.zip", raw_zip([member(n, d) for n, d in members]), BASE_MTIME)
            return self.digests(lib)[key]

        seen = [put([("x.mid", b"MThd 1"), ("y.mid", b"MThd 2")])]
        seen.append(put([("x2.mid", b"MThd 1"), ("y.mid", b"MThd 2")]))            # rename
        seen.append(put([("f/x2.mid", b"MThd 1"), ("y.mid", b"MThd 2")]))          # into a folder
        seen.append(put([("f/x2.mid", b"MThd 3"), ("y.mid", b"MThd 2")]))          # edit (new CRC)
        seen.append(put([("f/x2.mid", b"MThd 3"), ("y.mid", b"MThd 2"), ("z.mid", b"MThd")]))   # add
        seen.append(put([("f/x2.mid", b"MThd 3")]))                                 # remove
        self.assertEqual(len(set(seen)), len(seen), seen)
        # the pack's own mtime is not in the digest: re-zipping the same files changes nothing
        lib.pack_bytes("p.zip", raw_zip([member("f/x2.mid", b"MThd 3")]), BASE_MTIME + 99)
        self.assertEqual(self.digests(lib)[key], seen[-1])


# ---------------------------------------------------------------- zip formats

class TestZipFormats(unittest.TestCase):
    MIDI = sl.midi_with_text("zip64 " * 20)
    MP3 = sl.MP3_BYTES * 50

    def check_reads(self, index):
        midi = index.lookup("a.mid")
        self.assertFalse(midi.stored)
        self.assertEqual(index.inflate(midi), self.MIDI)
        self.assertEqual(zlib.decompress(index.read_raw(midi), -15), self.MIDI)
        mp3 = index.lookup("b.mp3")
        self.assertTrue(mp3.stored)
        self.assertEqual(index.read_range(mp3, 0, mp3.size), self.MP3)
        self.assertEqual(index.read_range(mp3, 10, 5), self.MP3[10:15])
        self.assertEqual(index.inflate(mp3), self.MP3)

    def test_zip64_pack(self):
        lib = Lib(self)
        data = raw_zip([member("a.mid", self.MIDI), member("dir/b.mp3", self.MP3, method=0)], zip64=True)
        lib.pack_bytes("big.zip", data)
        with zipfile.ZipFile(os.path.join(lib.packs, "big.zip")) as zf:       # it really is zip64
            self.assertEqual([i.file_size for i in zf.infolist()], [len(self.MIDI), len(self.MP3)])
        self.assertIn(b"PK\x06\x06", data)
        index = lib.index()
        self.assertEqual(index.notices, [])
        self.assertEqual(index.lookup("b.mp3").folder, "dir")
        self.check_reads(index)

    def test_zipfile_force_zip64_local_headers(self):
        lib = Lib(self)
        path = os.path.join(lib.packs, "forced.zip")
        with zipfile.ZipFile(path, "w") as zf:
            for name, data, method in (("a.mid", self.MIDI, zipfile.ZIP_DEFLATED),
                                       ("b.mp3", self.MP3, zipfile.ZIP_STORED)):
                info = zipfile.ZipInfo(name, date_time=sl.PACK_DATE)
                info.compress_type = method
                with zf.open(info, "w", force_zip64=True) as fh:
                    fh.write(data)
        # zipfile.open() above only WROTE the pack; force_zip64 gives the local headers a zip64
        # extra the central directory lacks.
        self.check_reads(lib.index())

    def test_local_extra_lengths_differ_from_the_central_ones(self):
        lib = Lib(self)
        lib.pack_bytes("odd.zip", raw_zip([
            member("a.mid", self.MIDI, local_extra=struct.pack("<HH", 0xCAFE, 37) + b"L" * 37),
            member("b.mp3", self.MP3, method=0, central_extra=struct.pack("<HH", 0xBEEF, 11) + b"C" * 11,
                   local_extra=struct.pack("<HH", 0x5455, 5) + b"\x01" + b"\x00" * 4),
        ]))
        index = lib.index()
        self.check_reads(index)
        midi = index.lookup("a.mid")
        self.assertEqual(midi._data, midi._offset + 30 + len("a.mid") + 4 + 37)

    def test_prepended_bytes_are_allowed(self):
        lib = Lib(self)
        lib.pack_bytes("sfx.zip", raw_zip([member("a.mid", self.MIDI), member("b.mp3", self.MP3, method=0)],
                                          prefix=b"#!/bin/sh\nexit 0\n" + b"\x00" * 100))
        self.check_reads(lib.index())

    def test_a_broken_local_header_is_a_value_error(self):
        lib = Lib(self)
        data = bytearray(raw_zip([member("b.mp3", self.MP3, method=0)]))
        data[0:4] = b"XXXX"                                    # the central directory is intact
        lib.pack_bytes("p.zip", bytes(data))
        index = lib.index()
        entry = index.lookup("b.mp3")
        with self.assertRaises(ValueError):
            index.read_range(entry, 0, 1)

    @staticmethod
    def with_central_csize(data, csize):
        """Patch the (first) central directory record's compressed size."""
        cd = data.find(b"PK\x01\x02")
        return data[:cd + 20] + struct.pack("<L", csize) + data[cd + 24:]

    def test_an_entry_running_past_the_end_is_a_value_error(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", self.with_central_csize(raw_zip([member("a.mid", self.MIDI)]), 10 ** 6))
        index = lib.index()
        for read in (index.read_raw, index.inflate):
            with self.assertRaises(ValueError) as caught:
                read(index.lookup("a.mid"))
            self.assertIn("past the end", str(caught.exception))

    def test_a_stored_entry_whose_sizes_disagree_is_a_value_error(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", self.with_central_csize(raw_zip([member("b.mp3", self.MP3, method=0),
                                                                 member("c.mp3", self.MP3, method=0)]), 10))
        index = lib.index()
        entry = index.lookup("b.mp3")
        with self.assertRaises(ValueError):
            index.read_range(entry, 0, entry.size)           # would run into the next entry's bytes
        self.assertEqual(index.read_range(index.lookup("c.mp3"), 0, 3), b"ID3")

    def test_names(self):
        lib = Lib(self)
        finder = "Beyoncé - Halo.mid".encode("utf-8")
        cp437 = "Café Old.mid".encode("cp437")                    # not valid UTF-8
        stored_name = b"Plain - Name.mid"
        unicode_extra = (struct.pack("<HHB", 0x7075, 5 + len("Ünï - Côdé.mid".encode("utf-8")), 1)
                         + struct.pack("<L", zlib.crc32(stored_name) & 0xFFFFFFFF)
                         + "Ünï - Côdé.mid".encode("utf-8"))
        lib.pack_bytes("p.zip", raw_zip([
            member(finder, b"MThd 1", flags=0),                  # UTF-8 without the flag (Finder)
            member(cp437, b"MThd 2", flags=0),                   # genuinely cp437
            member(stored_name, b"MThd 3", central_extra=unicode_extra),
            member("dir/", b"", method=0),                        # a directory entry
        ]))
        index = lib.index()
        self.assertEqual(index.inflate(index.lookup("Beyoncé - Halo.mid")), b"MThd 1")
        self.assertEqual(index.inflate(index.lookup(cp437.decode("cp437"))), b"MThd 2")
        self.assertEqual(index.inflate(index.lookup("Ünï - Côdé.mid")), b"MThd 3")
        self.assertIsNone(index.lookup("Plain - Name.mid"))
        self.assertEqual(index.notices, [])
        self.assertEqual(len(index.entries()), 3)


# ---------------------------------------------------------------- safety

class TestSafety(unittest.TestCase):
    def test_unsafe_entry_names_are_skipped_with_a_problem(self):
        lib = Lib(self)
        bad = ["../evil.mid", "/abs.mid", "a\\b.mid", "C:x.mid", "ok/../../up.mid", "nul\x00.mid", "..\\win.mid"]
        lib.pack_bytes("evil.zip", raw_zip([member(n, b"MThd evil") for n in bad]
                                           + [member("fine.mid", b"MThd fine"), member("../", b"", method=0)]))
        index = lib.index()
        self.assertEqual(index.notices, sorted(
            ({"level": "problem", "path": "song_packs/evil.zip/" + n, "text": si.NOTICE_UNSAFE_NAME}
             for n in bad), key=lambda n: (n["path"], n["text"])))
        self.assertEqual([e.filename for e in index.entries()], ["fine.mid"])
        for probe in bad + ["evil.mid", "abs.mid", "b.mid", "x.mid", "up.mid", "nul", "nul.mid", "win.mid",
                            "a\\b.mid", "C:x.mid", ".."]:
            self.assertIsNone(index.lookup(probe), probe)
        self.assertEqual(index.sources[1]["files"], 1)

    def test_encrypted_and_unsupported_methods(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([
            member("locked.mid", b"MThd", flags=0x1),
            member("bzip2.mid", b"MThd", method=12, raw=b"BZh9"),
            member("ppmd.mid", b"MThd", method=98, raw=b"??"),
            member("ok.mid", b"MThd ok"),
        ]))
        index = lib.index()
        self.assertEqual(index.notices, [
            {"level": "problem", "path": "song_packs/p.zip/bzip2.mid", "text": si.NOTICE_METHOD},
            {"level": "problem", "path": "song_packs/p.zip/locked.mid", "text": si.NOTICE_ENCRYPTED},
            {"level": "problem", "path": "song_packs/p.zip/ppmd.mid", "text": si.NOTICE_METHOD},
        ])
        for name in ("locked.mid", "bzip2.mid", "ppmd.mid"):
            self.assertIsNone(index.lookup(name))
        self.assertEqual(index.inflate(index.lookup("ok.mid")), b"MThd ok")

    def test_files_in_song_packs_that_are_not_zips(self):
        lib = Lib(self)
        lib.pack_bytes("notes.txt", b"just some text")
        lib.pack_bytes("fake.zip", b"PK\x03\x04 not really a zip at all")
        lib.pack_bytes("empty.zip", b"")
        cut = raw_zip([member("x.mid", b"MThd")])
        lib.pack_bytes("cut.zip", cut[:-10])                     # the end record is cut off
        os.makedirs(os.path.join(lib.packs, "a-folder.zip"))       # a directory: skipped silently
        lib.pack_bytes(".partial.zip", b"hidden while it is written")
        lib.pack_bytes("Thumbs.db", b"\xd0\xcf\x11\xe0")
        lib.pack("good.zip", [("y.mid", b"MThd y", True)])
        index = lib.index()
        self.assertEqual(index.notices, [
            {"level": "problem", "path": "song_packs/" + n, "text": si.NOTICE_BAD_ZIP}
            for n in ("cut.zip", "empty.zip", "fake.zip", "notes.txt")])
        self.assertEqual([s["path"] for s in index.sources], ["songs", "song_packs/good.zip"])
        self.assertIsNone(index.lookup("x.mid"))
        self.assertEqual(index.inflate(index.lookup("y.mid")), b"MThd y")

    def test_hidden_and_ignored_entries_in_a_pack(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([
            member("__MACOSX/._x.mid", b"\x00\x05\x16\x07"), member("d/.DS_Store", b"Bud1"),
            member("desktop.ini", b"[x]"), member("sub/" + si.PACK_MANIFEST, b"{}"),
            member(si.PACK_MANIFEST, b"{}"), member("x.mid", b"MThd"),
        ]))
        index = lib.index()
        self.assertEqual((index.notices, [e.filename for e in index.entries()]), ([], ["x.mid"]))
        self.assertEqual(index.sources[1]["files"], 1)

    def test_manifest_in_data_songs_is_never_a_song(self):
        lib = Lib(self)
        lib.song("mine/" + si.PACK_MANIFEST, b"{}")
        lib.song("mine/x.mp3", sl.MP3_BYTES)
        index = lib.index()
        self.assertIsNone(index.lookup(si.PACK_MANIFEST))
        self.assertEqual([e.filename for e in index.entries()], ["x.mp3"])

    def symlink_or_skip(self, target, link, is_dir=False):
        try:
            os.symlink(target, link, target_is_directory=is_dir)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("no symlinks here: %s" % exc)

    def test_symlinks_are_not_followed(self):
        lib = Lib(self)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = os.path.join(outside.name, "secret.mp3")
        with open(secret, "wb") as fh:
            fh.write(b"outside the library")
        os.makedirs(os.path.join(outside.name, "dir"))
        with open(os.path.join(outside.name, "dir", "inner.mp3"), "wb") as fh:
            fh.write(b"inside a linked folder")
        outside_zip = os.path.join(outside.name, "elsewhere.zip")
        sl.write_pack(outside_zip, [("linked.mid", b"MThd linked", True)])
        lib.song("real.mp3", sl.MP3_BYTES)
        self.symlink_or_skip(secret, os.path.join(lib.songs, "link.mp3"))
        self.symlink_or_skip(os.path.join(outside.name, "dir"), os.path.join(lib.songs, "linkdir"), is_dir=True)
        self.symlink_or_skip(outside_zip, os.path.join(lib.packs, "link.zip"))
        index = lib.index()
        self.assertEqual(index.notices, [
            {"level": "note", "path": "song_packs/link.zip", "text": si.NOTICE_SYMLINK},
            {"level": "note", "path": "songs/link.mp3", "text": si.NOTICE_SYMLINK},
            {"level": "note", "path": "songs/linkdir", "text": si.NOTICE_SYMLINK},
        ])
        for name in ("link.mp3", "secret.mp3", "inner.mp3", "linked.mid"):
            self.assertIsNone(index.lookup(name), name)
        self.assertEqual([s["path"] for s in index.sources], ["songs"])
        self.assertEqual([e.filename for e in index.entries()], ["real.mp3"])

    def test_a_song_file_swapped_for_a_link_after_the_scan(self):
        lib = Lib(self)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = os.path.join(outside.name, "secret.mp3")
        with open(secret, "wb") as fh:
            fh.write(sl.MP3_BYTES)                                # same size as the real one
        path = lib.song("x.mp3", sl.MP3_BYTES)
        index = lib.index()
        entry = index.lookup("x.mp3")
        os.remove(path)
        self.symlink_or_skip(secret, path)
        with self.assertRaises(FileNotFoundError):
            index.read_range(entry, 0, 4)
        self.assertIsNone(index.lookup("x.mp3"))
        self.assertIn({"level": "note", "path": "songs/x.mp3", "text": si.NOTICE_SYMLINK}, index.notices)

    def test_read_range_refuses_deflated_entries_and_bad_ranges(self):
        lib = Lib(self)
        lib.pack("p.zip", [("x.mid", b"MThd" * 10, True), ("y.mp3", sl.MP3_BYTES, False)])
        index = lib.index()
        with self.assertRaises(ValueError):
            index.read_range(index.lookup("x.mid"), 0, 1)
        mp3 = index.lookup("y.mp3")
        self.assertEqual(index.read_range(mp3, 0, 0), b"")
        with self.assertRaises(ValueError):
            index.read_range(mp3, 0, mp3.size + 1)


# ---------------------------------------------------------------- re-stat and re-scan

class TestRescan(unittest.TestCase):
    def test_pack_replaced_with_the_same_files_at_new_offsets(self):
        lib = Lib(self)
        lib.pack("p.zip", [("x.mid", sl.midi_with_text("x"), True), ("y.mp3", sl.MP3_BYTES, False)], BASE_MTIME)
        index = lib.index()
        x, y = index.lookup("x.mid"), index.lookup("y.mp3")
        index.read_range(y, 0, 1)                                 # cache the old data offset
        lib.pack("p.zip", [("padding.bin", os.urandom(5000), False), ("y.mp3", sl.MP3_BYTES, False),
                           ("x.mid", sl.midi_with_text("x"), True)], BASE_MTIME + 5)
        # the old entries still read correctly: the pack is re-stat-ed, re-scanned, re-resolved
        self.assertEqual(index.inflate(x), sl.midi_with_text("x"))
        self.assertEqual(index.read_range(y, 0, y.size), sl.MP3_BYTES)
        self.assertEqual(index.sources[1]["modified"], BASE_MTIME + 5)
        self.assertGreater(index.lookup("y.mp3")._offset, y._offset)
        self.assertIsNotNone(index.lookup("padding.bin"))

    def test_pack_replaced_with_new_contents(self):
        lib = Lib(self)
        lib.pack("p.zip", [("x.mid", sl.midi_with_text("old"), True)], BASE_MTIME)
        index = lib.index()
        old = index.lookup("x.mid")
        lib.pack("p.zip", [("x.mid", sl.midi_with_text("new!"), True)], BASE_MTIME + 5)
        with self.assertRaises(FileNotFoundError):
            index.inflate(old)                     # that file is gone; its name now holds another
        new = index.lookup("x.mid")
        self.assertNotEqual(new.rev, old.rev)
        self.assertEqual(index.inflate(new), sl.midi_with_text("new!"))

    def test_pack_replaced_with_the_same_size_and_a_new_mtime(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member("x.mid", b"MThd AAAA", method=0)]), BASE_MTIME)
        index = lib.index()
        old = index.lookup("x.mid")
        lib.pack_bytes("p.zip", raw_zip([member("x.mid", b"MThd BBBB", method=0)]), BASE_MTIME + 1)
        with self.assertRaises(FileNotFoundError):
            index.read_range(old, 0, 4)
        self.assertEqual(index.read_range(index.lookup("x.mid"), 5, 4), b"BBBB")

    def test_pack_removed(self):
        lib = Lib(self)
        lib.pack("old.zip", [("x.mid", sl.midi_with_text("older"), True)], BASE_MTIME)
        lib.pack("new.zip", [("x.mid", sl.midi_with_text("newer"), True), ("y.mid", b"MThd y", True)],
                 BASE_MTIME + 5)
        index = lib.index()
        x, y = index.lookup("x.mid"), index.lookup("y.mid")
        os.remove(os.path.join(lib.packs, "new.zip"))
        with self.assertRaises(FileNotFoundError):
            index.inflate(y)
        self.assertIsNone(index.lookup("y.mid"))
        with self.assertRaises(FileNotFoundError):
            index.inflate(x)
        fallback = index.lookup("x.mid")                          # the older pack's copy now wins
        self.assertEqual(label_of(index, fallback), "song_packs/old.zip/x.mid")
        self.assertEqual(index.inflate(fallback), sl.midi_with_text("older"))
        self.assertEqual([s["path"] for s in index.sources], ["songs", "song_packs/old.zip"])
        self.assertEqual(index.notices, [])

    def test_pack_replaced_by_something_that_is_not_a_zip(self):
        lib = Lib(self)
        lib.pack("p.zip", [("x.mid", b"MThd", True)], BASE_MTIME)
        index = lib.index()
        entry = index.lookup("x.mid")
        lib.pack_bytes("p.zip", b"garbage", BASE_MTIME + 5)
        with self.assertRaises(FileNotFoundError):
            index.inflate(entry)
        self.assertIsNone(index.lookup("x.mid"))
        self.assertEqual(index.notices, [{"level": "problem", "path": "song_packs/p.zip",
                                          "text": si.NOTICE_BAD_ZIP}])
        lib.pack("p.zip", [("x.mid", b"MThd", True)], BASE_MTIME + 9)
        # once it changes again the pack is re-scanned; the same file (rev, size) reads again
        self.assertEqual(index.inflate(entry), b"MThd")
        self.assertEqual(index.inflate(index.lookup("x.mid")), b"MThd")
        self.assertEqual(index.notices, [])

    def test_deleted_song_file(self):
        lib = Lib(self)
        path = lib.song("a/x.mp3", sl.MP3_BYTES)
        lib.song("a/y.mp3", sl.MP3_BYTES)
        index = lib.index()
        entry = index.lookup("x.mp3")
        os.remove(path)
        with self.assertRaises(FileNotFoundError):
            index.read_range(entry, 0, 1)
        with self.assertRaises(FileNotFoundError):
            index.read_raw(entry)
        self.assertIsNone(index.lookup("x.mp3"))
        self.assertIsNotNone(index.lookup("y.mp3"))
        self.assertEqual(index.sources[0]["files"], 1)

    def test_deleted_song_file_falls_back_to_a_pack(self):
        lib = Lib(self)
        path = lib.song("x.mid", sl.midi_with_text("songs"))
        lib.pack("p.zip", [("x.mid", sl.midi_with_text("pack"), True)], BASE_MTIME)
        index = lib.index()
        entry = index.lookup("x.mid")
        self.assertEqual(entry.source, 0)
        os.remove(path)
        with self.assertRaises(FileNotFoundError):
            index.inflate(entry)
        fallback = index.lookup("x.mid")
        self.assertEqual(label_of(index, fallback), "song_packs/p.zip/x.mid")
        self.assertEqual(index.inflate(fallback), sl.midi_with_text("pack"))
        self.assertEqual(index.notices, [])

    def test_edited_song_file(self):
        lib = Lib(self)
        lib.song("x.lrc", b"[00:01.00]one\n", BASE_MTIME)
        index = lib.index()
        old = index.lookup("x.lrc")
        lib.song("x.lrc", b"[00:01.00]one, two\n", BASE_MTIME + 3)
        with self.assertRaises(FileNotFoundError):
            index.inflate(old)
        new = index.lookup("x.lrc")
        self.assertEqual(new.rev, "%d-%d" % (len(b"[00:01.00]one, two\n"), BASE_MTIME + 3))
        self.assertEqual(index.inflate(new), b"[00:01.00]one, two\n")

    def test_touched_song_file_with_the_same_rev_still_reads(self):
        lib = Lib(self)
        lib.song("x.lrc", b"same", BASE_MTIME)
        index = lib.index()
        entry = index.lookup("x.lrc")
        touched = int(BASE_MTIME) * 10 ** 9 + 5000
        os.utime(os.path.join(lib.songs, "x.lrc"), ns=(touched, touched))
        self.assertEqual(index.read_range(entry, 0, 4), b"same")   # same second: same rev
        self.assertEqual(index.lookup("x.lrc")._mtime_ns, touched)


# ---------------------------------------------------------------- inflate limits

class TestInflateLimits(unittest.TestCase):
    def setUp(self):
        self.lib = Lib(self)

    def index_of(self, *members):
        self.lib.pack_bytes("p.zip", raw_zip(list(members)))
        return self.lib.index()

    def test_declared_size_past_the_cap(self):
        index = self.index_of(member("x.lrc", b"la " * 100))
        entry = index.lookup("x.lrc")
        self.assertEqual(index.inflate(entry), b"la " * 100)
        with mock.patch.object(si, "INFLATE_CAP", 299):
            with self.assertRaises(ValueError):
                index.inflate(entry)
        with mock.patch.object(si, "INFLATE_CAP", 300):
            self.assertEqual(len(index.inflate(entry)), 300)

    def test_actual_size_past_the_cap_under_a_small_declared_size(self):
        bomb = b"\x00" * 100000
        index = self.index_of(member("bomb.mid", bomb, size=10, crc=0))
        entry = index.lookup("bomb.mid")
        self.assertEqual(entry.size, 10)
        with mock.patch.object(si, "INFLATE_CAP", 1000):
            with self.assertRaises(ValueError) as caught:
                index.inflate(entry)
        self.assertIn("INFLATE_CAP", str(caught.exception))

    def test_size_mismatch_under_the_cap(self):
        index = self.index_of(member("x.mid", b"MThd" * 10, size=12))
        with self.assertRaises(ValueError):
            index.inflate(index.lookup("x.mid"))

    def test_read_raw_of_a_deflated_entry_past_the_cap(self):
        data = os.urandom(4000)                                   # incompressible: raw ≈ 4000 bytes
        index = self.index_of(member("x.mid", data))
        entry = index.lookup("x.mid")
        with mock.patch.object(si, "INFLATE_CAP", 1000):
            with self.assertRaises(ValueError):
                index.read_raw(entry)
        self.assertEqual(zlib.decompress(index.read_raw(entry), -15), data)

    def test_stored_files_past_the_cap(self):
        self.lib.song("big.lrc", b"x" * 500)
        index = self.index_of(member("big.txt", b"y" * 500, method=0))
        with mock.patch.object(si, "INFLATE_CAP", 499):
            for name in ("big.lrc", "big.txt"):
                with self.assertRaises(ValueError, msg=name):
                    index.inflate(index.lookup(name))
                self.assertEqual(len(index.read_raw(index.lookup(name))), 500)   # no cap on stored raw

    def test_crc_mismatch(self):
        index = self.index_of(member("bad.lrc", b"la la la\n", crc=0x12345678),
                              member("bad.mp3", sl.MP3_BYTES, method=0, crc=0xDEADBEEF),
                              member("good.lrc", b"la la la\n"))
        for name in ("bad.lrc", "bad.mp3"):
            entry = index.lookup(name)
            with self.assertRaises(ValueError, msg=name) as caught:
                index.inflate(entry)
            self.assertIn("CRC", str(caught.exception))
        self.assertEqual(index.read_range(index.lookup("bad.mp3"), 0, 3), b"ID3")   # ranges do not check
        self.assertEqual(index.inflate(index.lookup("good.lrc")), b"la la la\n")

    def test_corrupt_and_truncated_deflate_streams(self):
        good = deflate(b"la la la " * 50)
        index = self.index_of(member("garbage.lrc", b"la la la " * 50, raw=b"\xff" * 40),
                              member("cut.lrc", b"la la la " * 50, raw=good[:len(good) // 2]))
        for name in ("garbage.lrc", "cut.lrc"):
            with self.assertRaises(ValueError, msg=name):
                index.inflate(index.lookup(name))


# ---------------------------------------------------------------- concurrency

class TestConcurrency(unittest.TestCase):
    def test_lookups_and_reads_during_full_rescans(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        expected = sl.build_data_dir(tmp.name)
        index = si.SongIndex(tmp.name).scan()
        winners = sorted(expected["winners"].items())
        errors, reads = [], [0]
        stop = threading.Event()

        def reader():
            try:
                while not stop.is_set():
                    for filename, key in winners:
                        entry = index.lookup(filename)
                        original = expected["files"][key]
                        if entry.size > 100000:
                            got = index.read_range(entry, 70000, 70000)
                            if got != original[70000:140000]:
                                errors.append("torn range " + key)
                        elif index.inflate(entry) != original:
                            errors.append("torn read " + key)
                        reads[0] += 1
                    if len(index.entries()) != len(winners) or len(index.sources) != 3:
                        errors.append("tables changed size")
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        try:
            for _ in range(25):
                index.scan()
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertGreater(reads[0], 0)

    def test_reads_while_a_pack_is_replaced_and_rescanned(self):
        lib = Lib(self)
        versions = []
        for tag in ("old", "new"):
            members = [("a.mid", sl.midi_with_text(tag * 30), True),
                       ("b.mp3", (tag.encode() * 40000)[:120000], False),
                       ("pad-" + tag, b"p" * (100 if tag == "old" else 7000), False)]
            versions.append(members)
        contents = {name: {dict((n, d) for n, d, _ in v)[name] for v in versions} for name in ("a.mid", "b.mp3")}
        lib.pack("p.zip", versions[0], BASE_MTIME)
        lib.pack("other.zip", [("c.mid", b"MThd c", True)], BASE_MTIME - 50)
        index = lib.index()
        errors, hits, misses = [], [0], [0]
        stop = threading.Event()

        def reader():
            try:
                while not stop.is_set():
                    for name in ("a.mid", "b.mp3", "c.mid"):
                        entry = index.lookup(name)
                        if entry is None:
                            errors.append("lookup lost " + name)
                            continue
                        try:
                            data = index.inflate(entry) if not entry.stored else \
                                index.read_range(entry, 0, entry.size)
                        except FileNotFoundError:
                            misses[0] += 1                # the documented signal: look up again
                            continue
                        if name == "c.mid":
                            ok = data == b"MThd c"
                        else:
                            ok = data in contents[name]
                        if not ok or "%08x" % (zlib.crc32(data) & 0xFFFFFFFF) != entry.rev:
                            errors.append("torn: %s rev %s" % (name, entry.rev))
                        hits[0] += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        try:
            for i in range(1, 41):
                lib.pack("p.zip", versions[i % 2], BASE_MTIME + i)
                if i % 3 == 0:
                    index.scan()                          # some swaps by scan(), the rest by readers
                time.sleep(0.003)
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertGreater(hits[0], 0)
        index.scan()
        final = index.lookup("a.mid")
        self.assertEqual(index.inflate(final), sl.midi_with_text("old" * 30))   # i = 40 wrote versions[0]


# ---------------------------------------------------------------- M9: karaeoke-answers.csv

ANSWERS_CSV = ("﻿Answer id,Kind,Read as,A,B,Keyed by,Files A,Files B\r\n"
               "RA00001,artist: one letter apart,merge,Taylor Swifft,Taylor Swift,names,,\r\n").encode("utf-8")


class TestPackAnswers(unittest.TestCase):
    """PACK_ANSWERS: never an entry (packs and data/songs/, any folder), never a notice of its own,
    a line of its source's digest; SongIndex.read_answers() reads a pack's top-level one in place."""

    def answers_of(self, *members):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip(list(members) + [member("x.mid", sl.MIDI_BYTES)]))
        return lib.index().read_answers(1)

    def test_never_an_entry_in_a_pack(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([
            member(si.PACK_ANSWERS, ANSWERS_CSV), member("sub/" + si.PACK_ANSWERS, ANSWERS_CSV),
            member(si.PACK_MANIFEST, b"{}"), member("x.mid", b"MThd"),
        ]))
        index = lib.index()
        self.assertEqual((index.notices, [e.filename for e in index.entries()]), ([], ["x.mid"]))
        self.assertEqual(index.sources[1]["files"], 1)
        self.assertIsNone(index.lookup(si.PACK_ANSWERS))

    def test_never_a_notice_even_when_unreadable(self):
        # a broken answers file is the catalog's to report (song_catalog.library_answers), once
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, ANSWERS_CSV, flags=0x1),
                                         member("sub/" + si.PACK_ANSWERS, b"x", method=12, raw=b"BZh9"),
                                         member("x.mid", b"MThd")]))
        index = lib.index()
        self.assertEqual((index.notices, [e.filename for e in index.entries()]), ([], ["x.mid"]))

    def test_never_an_entry_in_data_songs(self):
        lib = Lib(self)
        lib.song(si.PACK_ANSWERS, ANSWERS_CSV)
        lib.song("mine/" + si.PACK_ANSWERS, ANSWERS_CSV)
        lib.song("mine/x.mp3", sl.MP3_BYTES)
        index = lib.index()
        self.assertIsNone(index.lookup(si.PACK_ANSWERS))
        self.assertEqual([e.filename for e in index.entries()], ["x.mp3"])
        self.assertEqual((index.notices, index.sources[0]["files"]), ([], 1))
        self.assertIsNone(index.read_answers(0), "data/songs/ answers are never read")

    def test_counts_in_the_digest(self):
        def digest(lib):
            return {s["path"]: s["digest"] for s in lib.index().sources}

        lib = Lib(self)
        song = member("x.mid", b"MThd")
        lib.pack_bytes("p.zip", raw_zip([song]), BASE_MTIME)
        bare = digest(lib)["song_packs/p.zip"]
        lib.pack_bytes("p.zip", raw_zip([song, member(si.PACK_ANSWERS, ANSWERS_CSV)]), BASE_MTIME)
        one = digest(lib)["song_packs/p.zip"]
        lib.pack_bytes("p.zip", raw_zip([song, member(si.PACK_ANSWERS, ANSWERS_CSV + b"RA00002,x\r\n")]),
                       BASE_MTIME)
        two = digest(lib)["song_packs/p.zip"]
        self.assertEqual(len({bare, one, two}), 3, "added answers and changed answers both change it")
        crc = lambda d: "%08x" % (zlib.crc32(d) & 0xFFFFFFFF)     # noqa: E731
        self.assertEqual(one, TestDigest.sha(["x.mid\0004\000%s\n" % crc(b"MThd"),
                                              "%s\000%d\000%s\n" % (si.PACK_ANSWERS, len(ANSWERS_CSV),
                                                                    crc(ANSWERS_CSV))]))
        lib.song("x.mp3", sl.MP3_BYTES, BASE_MTIME)
        before = digest(lib)["songs"]
        lib.song(si.PACK_ANSWERS, ANSWERS_CSV, BASE_MTIME)
        self.assertNotEqual(digest(lib)["songs"], before, "in data/songs/ too")

    def test_the_bytes_exactly_stored_or_deflated_and_the_first_of_two(self):
        self.assertEqual(self.answers_of(member(si.PACK_ANSWERS, ANSWERS_CSV)), ANSWERS_CSV)
        self.assertEqual(self.answers_of(member(si.PACK_ANSWERS, ANSWERS_CSV, method=0)), ANSWERS_CSV)
        self.assertTrue(ANSWERS_CSV.startswith(b"\xef\xbb\xbf"), "the BOM is the caller's to drop")
        self.assertEqual(self.answers_of(member(si.PACK_ANSWERS, ANSWERS_CSV),
                                         member(si.PACK_ANSWERS, b"second")), ANSWERS_CSV)
        self.assertEqual(self.answers_of(member(si.PACK_ANSWERS, b"")), b"", "empty is the caller's")

    def test_none_without_one_and_only_the_top_level_counts(self):
        self.assertIsNone(self.answers_of())
        self.assertIsNone(self.answers_of(member("sub/" + si.PACK_ANSWERS, ANSWERS_CSV)))
        self.assertIsNone(self.answers_of(member(si.PACK_ANSWERS.upper(), ANSWERS_CSV)), "exact name")
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, b'{"format": 1}')]))
        index = lib.index()
        self.assertIsNone(index.read_answers(1))
        self.assertEqual(index.read_manifest(1), {"format": 1}, "the manifest reader is unchanged")
        for bad in (-1, 2):
            with self.assertRaises(IndexError):
                index.read_answers(bad)

    def test_unreadable_is_a_value_error(self):
        cases = {
            "encrypted": member(si.PACK_ANSWERS, ANSWERS_CSV, flags=0x1),
            "bzip2": member(si.PACK_ANSWERS, ANSWERS_CSV, method=12, raw=b"BZh9"),
            "crc": member(si.PACK_ANSWERS, ANSWERS_CSV, crc=0x12345678),
            "size": member(si.PACK_ANSWERS, ANSWERS_CSV, size=99),
            "a corrupt deflate stream": member(si.PACK_ANSWERS, ANSWERS_CSV, raw=b"\xff" * 20),
            "a truncated deflate stream": member(si.PACK_ANSWERS, ANSWERS_CSV, raw=deflate(ANSWERS_CSV)[:-4]),
        }
        for label, m in cases.items():
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    self.answers_of(m)

    def test_the_inflate_cap(self):
        lib = Lib(self)
        body = ANSWERS_CSV + b"x" * 500
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, body)]))
        index = lib.index()
        with mock.patch.object(si, "INFLATE_CAP", 100):
            with self.assertRaises(ValueError) as caught:
                index.read_answers(1)
        self.assertIn("INFLATE_CAP", str(caught.exception))
        bomb = ANSWERS_CSV + b"x" * 5000
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, bomb, size=10, crc=0)]))
        index = lib.index()
        with mock.patch.object(si, "INFLATE_CAP", 1000):
            with self.assertRaises(ValueError):
                index.read_answers(1)

    def test_a_pack_changed_or_gone_since_the_scan(self):
        lib = Lib(self)
        path = lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, ANSWERS_CSV)]), BASE_MTIME)
        index = lib.index()
        changed = ANSWERS_CSV + b"RA00002,artist: one letter apart,keep apart,A,B,names,,\r\n"
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, changed)]), BASE_MTIME)
        with self.assertRaises(ValueError):
            index.read_answers(1)
        self.assertEqual(lib.index().read_answers(1), changed)
        index = lib.index()
        os.remove(path)
        with self.assertRaises(ValueError):
            index.read_answers(1)
        lib.pack_bytes("p.zip", b"not a zip any more")
        with self.assertRaises(ValueError):
            index.read_answers(1)

    def test_a_pack_grown_since_the_scan_is_not_read_even_when_the_entry_still_reads(self):
        # the answers' bytes are where the scan found them, but the pack is not the one scanned
        lib = Lib(self)
        body = raw_zip([member(si.PACK_ANSWERS, ANSWERS_CSV)])
        lib.pack_bytes("p.zip", body, BASE_MTIME)
        index = lib.index()
        lib.pack_bytes("p.zip", body + b"\0" * 16, BASE_MTIME)
        with self.assertRaises(ValueError) as caught:
            index.read_answers(1)
        self.assertIn("changed since the scan", str(caught.exception))
        self.assertEqual(lib.index().read_answers(1), ANSWERS_CSV)

    def test_a_pack_without_one_is_not_opened(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member("x.mid", b"MThd")]))
        index = lib.index()
        with mock.patch.object(si, "_open_regular", side_effect=AssertionError("opened")):
            self.assertIsNone(index.read_answers(1))
            self.assertIsNone(index.read_manifest(1))

    def test_reads_in_place(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_ANSWERS, ANSWERS_CSV),
                                         member(si.PACK_MANIFEST, b'{"format": 1}')], zip64=True,
                                        prefix=b"stub " * 7))
        index = lib.index()
        with mock.patch("zipfile.ZipFile.open", side_effect=AssertionError("zipfile.open")):
            self.assertEqual(index.read_answers(1), ANSWERS_CSV)
            self.assertEqual(index.read_manifest(1), {"format": 1})
        self.assertEqual(sorted(os.listdir(lib.packs)), ["p.zip"])


if __name__ == "__main__":
    unittest.main()
