#!/usr/bin/env python3
"""
test_pack_add.py — tools/pack.py add, the add-songs check (step M8 of song packs, C3).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

A data folder made in a temporary directory: data/songs/ plus one pack built by pack.build (so
its manifest carries real content hashes), and song-catalog.json from song_catalog.build with
the real grouping. song_facts.file_facts is a stand-in that gives only the content hash, as
pack.py computes it (C1 keeps the two equal).

  * the REPORT: its keys, every row's read / shown names, kind, lyrics, folder; problems;
  * joins: a copy of a song already there, a new song by a known artist, a new artist; review
    answers in DIR are read; a file that replaces a library file of the same name;
  * (M9) the grouping takes its answers from song_catalog.library_answers (mocked here: the
    library's packs and DIR's file, as the catalog build reads them), never from the file itself;
  * repairs, as sentences; exact copies by contents (a raw-deflated MIDI too), never grouping;
  * phase 1, no catalog, an unreadable one, a grouping that fails: joins left out, said so;
  * a .zip by the pack rules: entry names are names, unsafe ones are problems;
  * it writes nothing anywhere; the command line (--json is the REPORT; exit 0 / 2).
"""

import builtins
import contextlib
import csv
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unicodedata
import unittest
import warnings
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import pack_check  # noqa: E402
import sample_library as sl  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_facts  # noqa: E402
import song_files as sf  # noqa: E402
import songbooks  # noqa: E402
import song_index as si  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks


def setUpModule():
    """pack.py's default data folder (its command line, and the calls that name none) is a folder
    holding only the sample songbooks.json."""
    global _env
    _env = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": sl.songbooks_data_dir()})
    _env.start()


def tearDownModule():
    _env.stop()



REPORT_KEYS = ["ok", "source", "phase", "summary", "files", "problems"]
SUMMARY_KEYS = ["files", "songs", "new_songs", "joins", "exact_copies", "replaces", "problems"]
FILE_KEYS = ["name", "folder", "kind", "lyrics", "read", "shown", "repairs", "song", "artist_new",
             "replaces", "exact_copy_of", "notes"]
READ_KEYS = ["code", "artist", "title", "version", "songbook"]
SHOWN_KEYS = ["title", "artist", "version"]
SONG_KEYS = ["title", "artist", "version", "copies", "new"]

ROXANNE = "05973 - Police - Roxanne - SBA.kar"
ROXANNE_BYTES = sl.midi_with_text("Roxanne " * 6)
COPACABANA_BYTES = sl.midi_with_text("Copacabana " * 6)
UPUAN = "Gloc-9 - Upuan.mp3"
UPUAN_BYTES = sl.MP3_BYTES + b"upuan"
BRUNO = "Bruno Mars - Just the Way You Are.mp3"

# The pack of the library: name -> bytes (built with pack.build)
PACKED = {
    ROXANNE: ROXANNE_BYTES,
    "Ben&Ben - Leaves.mp3": sl.MP3_BYTES + b"leaves",
    "Ben&Ben - Leaves.lrc": sl.LRC_BYTES,
    "00010 - Moira Dela Torre - Paubaya - SBA.kar": sl.midi_with_text("Paubaya " * 5),
    BRUNO: sl.MP3_BYTES + b"bruno",
    sl.RAW_DEFLATED_MID: sl.raw_deflate(COPACABANA_BYTES),
}
# data/songs/ of the library: relative path -> bytes
OWN = {
    UPUAN: UPUAN_BYTES,
    "sub/Rey Valera - Kahit Maputi Na Ang Buhok Ko.mp3": sl.MP3_BYTES + b"rey",
}
PACK_NAME = "2026-11-29-library.zip"


def fake_facts(read, size, kind, filename, *, lyrics_read=None, lyrics_size=None, lyrics_name=None):
    """song_facts.file_facts stand-in: the content hash pack.py computes, nothing else."""
    return {"content_hash": pack.content_hash(read(0, size), kind)}


def temp_dir(test) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


def write(root, rel, data) -> str:
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def make_library(root) -> str:
    """root/data: data/songs/ (OWN), data/song_packs/PACK_NAME (PACKED) and its catalog."""
    data = os.path.join(root, "data")
    src = os.path.join(root, "to-pack")
    sl.write_songbooks(data)
    for name, contents in PACKED.items():
        write(src, name, contents)
    for rel, contents in OWN.items():
        write(os.path.join(data, si.SONGS_DIR), rel, contents)
    os.makedirs(os.path.join(data, si.PACK_DIR))
    code = pack.build([src], os.path.join(data, si.PACK_DIR, PACK_NAME), version="2026-11-29",
                      out_stream=io.StringIO())
    if code != 0:
        raise AssertionError("the library's pack was not built")
    with mock.patch.object(song_facts, "file_facts", side_effect=fake_facts):
        doc = sc.build(data)
    if doc["phase"] != 2:
        raise AssertionError("the library's catalog is not grouped")
    return data


def write_answers(data, rows) -> None:
    header = ["Answer id", "Kind", "Read as", "A", "B", "Artist", "How", "Check id (28 Nov)",
              "Your answer", "Your note", "Proposal", "From file", "Keyed by", "Files A", "Files B"]
    with open(os.path.join(data, sc.ANSWERS_NAME), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def snapshot(root) -> dict:
    """Every path under root (folders too) with what it holds: a change of anything shows."""
    out = {}
    for folder, dirs, files in os.walk(root):
        for d in dirs:
            path = os.path.join(folder, d)
            st = os.lstat(path)
            out[os.path.relpath(path, root)] = ("dir", st.st_mtime_ns)
        for f in files:
            path = os.path.join(folder, f)
            st = os.lstat(path)
            if os.path.islink(path):
                out[os.path.relpath(path, root)] = ("link", os.readlink(path))
                continue
            with open(path, "rb") as fh:
                digest = hashlib.sha1(fh.read()).hexdigest()
            out[os.path.relpath(path, root)] = ("file", st.st_size, st.st_mtime_ns, digest)
    return out


class AddCase(unittest.TestCase):
    """A library in self.data and an empty SRC folder in self.src."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = cls._tmp.name
        cls.data = make_library(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.src = os.path.join(temp_dir(self), "new songs")
        os.makedirs(self.src)

    def add(self, rel, data=None):
        return write(self.src, rel, sl.MP3_BYTES + rel.encode("utf-8") if data is None else data)

    def check(self, src=None, data=None):
        return pack.check(src or self.src, data or self.data)

    def row(self, report, name):
        found = [f for f in report["files"] if f["name"] == name]
        self.assertEqual(len(found), 1, [f["name"] for f in report["files"]])
        return found[0]


# ---------------------------------------------------------------- the REPORT of a folder


class TestFolder(AddCase):
    def test_the_report_shape_rows_and_problems(self):
        self.add("Ben&Ben - Leaves (Live).mp3")
        self.add("Ben&Ben - Leaves (Live).lrc", sl.LRC_BYTES)
        self.add("disc 1/00042 - Fresh Artist - Fresh Song - SBA.kar", sl.midi_with_text("fresh"))
        self.add("Lonely - Lyrics.lrc", sl.LRC_BYTES)
        self.add("disc 1/Old Song - Tape.wma", sl.WMA_BYTES)
        self.add(".DS_Store", b"\x00\x00\x00\x01Bud1")              # hidden: skipped silently
        self.add("Thumbs.db", b"\xd0\xcf\x11\xe0")                   # IGNORE_NAMES
        self.add(".git/Hidden - Folder.mp3")                         # a hidden folder: not walked
        self.add("karaeoke-pack.json", b'{"format": 1}')             # never a song
        os.symlink(os.path.join(self.src, "Lonely - Lyrics.lrc"), os.path.join(self.src, "A Link.lrc"))

        report = self.check()
        self.assertEqual(list(report), REPORT_KEYS)
        self.assertEqual(list(report["summary"]), SUMMARY_KEYS)
        self.assertEqual((report["ok"], report["source"], report["phase"]), (True, self.src, 2))
        self.assertEqual([(f["folder"], f["name"]) for f in report["files"]],
                         [("", "Ben&Ben - Leaves (Live).mp3"),
                          ("disc 1", "00042 - Fresh Artist - Fresh Song - SBA.kar")])
        for f in report["files"]:
            self.assertEqual(list(f), FILE_KEYS)
            self.assertEqual(list(f["read"]), READ_KEYS)
            self.assertEqual(list(f["shown"]), SHOWN_KEYS)
            self.assertEqual(list(f["song"]), SONG_KEYS)
        live, fresh = report["files"]
        self.assertEqual((live["kind"], live["lyrics"]), ("audio", "Ben&Ben - Leaves (Live).lrc"))
        self.assertEqual(live["read"], {"code": None, "artist": "Ben&Ben", "title": "Leaves (Live)",
                                        "version": "Live", "songbook": "MY"})
        self.assertEqual((fresh["kind"], fresh["lyrics"]), ("midi", None))
        self.assertEqual(fresh["read"], {"code": 42, "artist": "Fresh Artist", "title": "Fresh Song",
                                         "version": "", "songbook": "SBA"})
        self.assertEqual(report["problems"], [
            {"path": "A Link.lrc", "text": si.NOTICE_SYMLINK},
            {"path": "Lonely - Lyrics.lrc", "text": sf.NOTICE_LYRICS_ALONE},
            {"path": "disc 1/Old Song - Tape.wma", "text": sf.NOTICE_UNSUPPORTED}])
        self.assertEqual(report["summary"], {"files": 2, "songs": 2, "new_songs": 2, "joins": 0,
                                             "exact_copies": 0, "replaces": 0, "problems": 3})

    def test_a_copy_of_a_song_already_there(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("leaves, new"))
        f = self.row(self.check(), "101 - BEN&BEN - Leaves - SBA.kar")
        self.assertEqual(f["shown"], {"title": "Leaves", "artist": "Ben&Ben", "version": ""})
        self.assertEqual(f["song"], {"title": "Leaves", "artist": "Ben&Ben", "version": "",
                                     "copies": 2, "new": False})
        self.assertIs(f["artist_new"], False)
        self.assertEqual(f["repairs"], ["artist: BEN&BEN → Ben&Ben"])
        self.assertEqual((f["replaces"], f["exact_copy_of"], f["notes"]), (None, [], []))

    def test_a_new_song_by_an_artist_already_there(self):
        self.add("Ben&Ben - Leaves (Live).mp3")
        report = self.check()
        f = report["files"][0]
        self.assertEqual(f["song"], {"title": "Leaves", "artist": "Ben&Ben", "version": "Live",
                                     "copies": 1, "new": True})
        self.assertIs(f["artist_new"], False)
        self.assertEqual(f["shown"], {"title": "Leaves", "artist": "Ben&Ben", "version": "Live"})
        self.assertEqual(f["repairs"], ["version: (Live) → Live"])
        self.assertEqual((report["summary"]["new_songs"], report["summary"]["joins"]), (1, 0))

    def test_a_new_artist(self):
        self.add("Brand New Singer - A Song Nobody Has.mp3")
        self.add("Brand New Singer feat. Moira Dela Torre - Duet.mp3")
        report = self.check()
        solo = self.row(report, "Brand New Singer - A Song Nobody Has.mp3")
        self.assertEqual((solo["song"]["new"], solo["artist_new"]), (True, True))
        self.assertEqual(solo["notes"], [pack.NOTE_NEW_ARTIST.format(name="Brand New Singer")])
        duet = self.row(report, "Brand New Singer feat. Moira Dela Torre - Duet.mp3")
        self.assertEqual(duet["shown"]["artist"], "Brand New Singer feat. Moira Dela Torre")
        self.assertIs(duet["artist_new"], True)
        self.assertEqual(duet["notes"], [pack.NOTE_NEW_ARTIST.format(name="Brand New Singer")],
                         "Moira Dela Torre is already in the library")

    def test_repairs_as_sentences(self):
        cases = {
            "Rey Valera - Pare`ng Pare.mp3": ["accent: Pare`ng Pare → Pareñg Pare"],
            "Gloc~9 - Pag~Ibig.mp3": ["dash: Pag~Ibig → Pag-Ibig", "dash: Gloc~9 → Gloc-9"],
            "R,Carlos - Song.mp3": ["initials: R,Carlos → R. Carlos"],
            "Bad Artist - CafÃ© Song.mp3": ["characters: CafÃ© Song → Café Song"],
            "Loud Band - THIS IS LOUD.mp3": ["capitals: THIS IS LOUD → This Is Loud"],
            "Children's Song - Twinkle Twinkle.mp3":
                ["not an artist: Children's Song → Unknown Artist, category Children's song"],
            "Only A Title.mp3": ["no artist in the name → Unknown Artist"],
            "Moira Dela Torre - Paubaya (feat. Somebody).mp3":
                ["featured artist: (feat. Somebody) → Somebody",
                 "artist: Moira Dela Torre → Moira Dela Torre feat. Somebody"],
            "Frozen Cast - Let It Go (From Frozen).mp3": ["show: (From Frozen) → Frozen"],
            "Spaced  Out - Two   Spaces.mp3":
                ["tidied: Two   Spaces → Two Spaces", "tidied: Spaced  Out → Spaced Out"],
        }
        for name in cases:
            self.add(name)
        report = self.check()
        for name, repairs in cases.items():
            self.assertEqual(self.row(report, name)["repairs"], repairs, name)
        self.assertEqual(self.row(report, "Only A Title.mp3")["shown"],
                         {"title": "Only A Title", "artist": "Unknown Artist", "version": ""})

    def test_a_title_spelled_as_the_song_s_copies(self):
        self.add("Bruno Mars - JUST THE WAY YOU ARE.mp3")
        f = self.check()["files"][0]
        self.assertEqual(f["song"]["new"], False)
        self.assertEqual(f["shown"]["title"], "Just the Way You Are")
        self.assertEqual(f["repairs"], ["title: JUST THE WAY YOU ARE → Just the Way You Are "
                                        "(as the song's copies spell it)"])

    def test_review_answers_in_the_data_folder_are_read(self):
        self.add("Someone Else - Totally Different.mp3")
        f = self.check()["files"][0]
        self.assertEqual(f["song"]["new"], True)
        data = os.path.join(temp_dir(self), "data")
        shutil.copytree(self.data, data)
        write_answers(data, [["RA1", "song: lyrics check of near-same titles", "same song", "", "",
                              "", "", "C1", "Y", "", "", "check.csv", "files", BRUNO,
                              "Someone Else - Totally Different.mp3"]])
        f = self.check(data=data)["files"][0]
        self.assertEqual((f["song"]["copies"], f["song"]["new"]), (2, False),
                         "the answer joins it to Bruno Mars' song (one copy each: the shorter "
                         "names show, by the rules' tie-break)")

    def test_the_answers_come_from_library_answers(self):
        self.add("Someone Else - Totally Different.mp3")
        joining = {"kind": "song: lyrics check of near-same titles", "action": "same song",
                   "a": "", "b": "", "artist": "", "how": "", "check_id": "C1", "answer": "Y",
                   "note": "", "proposal": "", "file": "check.csv", "id": "RA00001",
                   "files_a": [BRUNO], "files_b": ["Someone Else - Totally Different.mp3"]}
        real_group = sc._group
        with mock.patch.object(pack.song_catalog, "library_answers",
                               return_value=[joining]) as answers, \
                mock.patch.object(pack.song_catalog, "_group", wraps=real_group) as group:
            f = self.check()["files"][0]
        self.assertEqual((f["song"]["copies"], f["song"]["new"]), (2, False),
                         "the answer library_answers gives joins it to Bruno Mars' song")
        answers.assert_called_once()
        index, data_dir = answers.call_args[0][:2]
        self.assertIsInstance(index, si.SongIndex)
        self.assertEqual(data_dir, os.path.abspath(self.data))
        self.assertEqual({e.filename for e in index.entries()},
                         set(PACKED) | {os.path.basename(r) for r in OWN},
                         "a scanned index of the library")
        self.assertEqual(group.call_args[1]["answers"], [joining], "grouped with exactly those")

    def test_the_data_folders_file_is_not_read_by_the_check(self):
        self.add("Someone Else - Totally Different.mp3")
        data = os.path.join(temp_dir(self), "data")
        shutil.copytree(self.data, data)
        write_answers(data, [["RA1", "song: lyrics check of near-same titles", "same song", "", "",
                              "", "", "C1", "Y", "", "", "check.csv", "files", BRUNO,
                              "Someone Else - Totally Different.mp3"]])
        with mock.patch.object(pack.song_catalog, "library_answers", return_value=[]) as answers:
            f = self.check(data=data)["files"][0]
        self.assertEqual(f["song"]["new"], True, "only what library_answers gives is used")
        self.assertEqual(answers.call_args[0][1], os.path.abspath(data))

    def test_replaces_and_exact_copies(self):
        self.add(ROXANNE, ROXANNE_BYTES)                       # the same name and bytes
        self.add("Copy - Roxanne.kar", ROXANNE_BYTES)           # another name, the same bytes
        self.add("Gloc 9 - Upuan (Copy).mp3", UPUAN_BYTES)      # a copy of a data/songs/ file
        self.add("Barry - Copacabana.mid", COPACABANA_BYTES)    # = the inflated raw-deflated MIDI
        self.add("Ben&Ben - Leaves.mp3", b"other bytes")        # the same name, other bytes
        report = self.check()
        same = self.row(report, ROXANNE)
        self.assertEqual((same["replaces"], same["exact_copy_of"]), (ROXANNE, [ROXANNE]))
        self.assertEqual(same["song"], {"title": "Roxanne", "artist": "Police", "version": "",
                                        "copies": 1, "new": False},
                         "it takes the library copy's place: not a new song")
        copy = self.row(report, "Copy - Roxanne.kar")
        self.assertEqual((copy["replaces"], copy["exact_copy_of"]), (None, [ROXANNE]))
        self.assertEqual((copy["song"]["title"], copy["song"]["artist"], copy["song"]["new"]),
                         ("Roxanne", "Copy", True), "an exact copy never changes the grouping")
        self.assertIn(pack.NOTE_SAME_CONTENTS.format(other=ROXANNE), copy["notes"])
        self.assertIn(pack.NOTE_SAME_CONTENTS.format(other="Copy - Roxanne.kar"), same["notes"])
        self.assertEqual(self.row(report, "Gloc 9 - Upuan (Copy).mp3")["exact_copy_of"], [UPUAN])
        self.assertEqual(self.row(report, "Barry - Copacabana.mid")["exact_copy_of"],
                         [sl.RAW_DEFLATED_MID])
        other = self.row(report, "Ben&Ben - Leaves.mp3")
        self.assertEqual((other["replaces"], other["exact_copy_of"]), ("Ben&Ben - Leaves.mp3", []))
        self.assertEqual(report["summary"]["exact_copies"], 4)
        self.assertEqual(report["summary"]["replaces"], 2)

    def test_a_name_that_differs_only_in_normalisation_replaces(self):
        nfd = unicodedata.normalize("NFD", "Rey Valera - Kahit Maputi Na Ang Buhok Kó.mp3")
        self.add(nfd)
        data = os.path.join(temp_dir(self), "data")
        shutil.copytree(self.data, data)
        with open(os.path.join(data, sc.CATALOG_NAME), "rb") as fh:
            doc = json.loads(fh.read())
        doc["files"][0]["filename"] = unicodedata.normalize("NFC", nfd)
        with open(os.path.join(data, sc.CATALOG_NAME), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        f = self.check(data=data)["files"][0]
        self.assertEqual(f["replaces"], unicodedata.normalize("NFC", nfd))

    def test_one_name_twice_in_the_check(self):
        self.add("disc 1/Twice - Song.mp3")
        self.add("disc 2/Twice - Song.mp3")
        report = self.check()
        first, second = report["files"]
        self.assertEqual((first["folder"], second["folder"]), ("disc 1", "disc 2"))
        self.assertIn(pack.NOTE_SAME_NAME.format(other="disc 2/Twice - Song.mp3"), first["notes"])
        self.assertIn(pack.NOTE_SAME_NAME.format(other="disc 1/Twice - Song.mp3"), second["notes"])

    def test_mp4_without_a_picture_and_hevc(self):
        self.add(sl.NO_PICTURE_MP4, sl.mp4_file([(b"soun", b"mp4a")], moov_at_end=True))
        self.add("Audio Only - Track.lrc", sl.LRC_BYTES)
        self.add("Hevc Artist - Clip.mov", sl.mp4_file([(b"vide", b"hvc1"), (b"soun", b"mp4a")],
                                                       quicktime=True))
        report = self.check()
        audio = self.row(report, sl.NO_PICTURE_MP4)
        self.assertEqual((audio["kind"], audio["lyrics"]), ("audio", "Audio Only - Track.lrc"))
        self.assertIn(sf.NOTICE_NO_PICTURE, audio["notes"])
        hevc = self.row(report, "Hevc Artist - Clip.mov")
        self.assertEqual(hevc["kind"], "video")
        self.assertIn(sf.NOTICE_HEVC, hevc["notes"])

    def test_a_file_that_cannot_be_read_is_not_compared(self):
        self.add(ROXANNE, ROXANNE_BYTES)
        with mock.patch.object(pack_check, "_file_hash", side_effect=OSError("gone")):
            f = self.check()["files"][0]
        self.assertEqual(f["exact_copy_of"], [])
        self.assertIn(pack.NOTE_NOT_COMPARED.format(why="gone"), f["notes"])
        self.assertEqual(f["replaces"], ROXANNE, "the name is still compared")


# ---------------------------------------------------------------- not grouped


class TestNotGrouped(AddCase):
    def library_copy(self):
        data = os.path.join(temp_dir(self), "data")
        shutil.copytree(self.data, data)
        return data

    def assert_not_grouped(self, report, phase, why):
        self.assertEqual(report["phase"], phase)
        for f in report["files"]:
            self.assertIsNone(f["song"])
            self.assertIsNone(f["artist_new"])
            self.assertIn(pack.NOTE_NOT_GROUPED.format(why=why), f["notes"])
            self.assertEqual(list(f["shown"]), SHOWN_KEYS, "shown names from the check's own files")
        self.assertEqual((report["summary"]["new_songs"], report["summary"]["joins"]), (0, 0))

    def test_phase_1(self):
        data = self.library_copy()
        with mock.patch.object(song_facts, "file_facts", side_effect=fake_facts):
            sc.build(data, phase2=False)
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        self.add(ROXANNE, ROXANNE_BYTES)
        report = self.check(data=data)
        self.assert_not_grouped(report, 1, pack.WHY_PHASE_1)
        ben = self.row(report, "101 - BEN&BEN - Leaves - SBA.kar")
        self.assertEqual(ben["shown"], {"title": "Leaves", "artist": "BEN&BEN", "version": ""})
        same = self.row(report, ROXANNE)
        self.assertEqual((same["replaces"], same["exact_copy_of"]), (ROXANNE, [ROXANNE]),
                         "phase 1 still names the files")
        self.assertEqual(report["summary"]["songs"], 2)

    def test_no_catalog_and_an_unreadable_one(self):
        data = self.library_copy()
        os.remove(os.path.join(data, sc.CATALOG_NAME))
        self.add("Someone - Song.mp3")
        self.assert_not_grouped(self.check(data=data), None, pack.WHY_NO_CATALOG)
        for body in (b"{half a catalog", b"[1, 2]", b'{"files": 3}', b'{"phase": 3, "files": []}'):
            with open(os.path.join(data, sc.CATALOG_NAME), "wb") as fh:
                fh.write(body)
            self.assert_not_grouped(self.check(data=data), None, pack.WHY_BAD_CATALOG)
        self.assert_not_grouped(self.check(data=os.path.join(data, "missing")), None,
                                pack.WHY_NO_CATALOG)

    def test_a_grouping_that_fails(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        with mock.patch.object(pack.song_catalog, "_group", side_effect=RuntimeError("bad rows")):
            report = self.check()
        self.assertIn(pack.NOTE_GROUPING_FAILED.format(why="bad rows"), report["files"][0]["notes"])
        with mock.patch.object(pack.song_catalog, "library_answers",
                               side_effect=RuntimeError("bad rows")):
            report = self.check()
        f = report["files"][0]
        self.assertEqual((report["phase"], f["song"], f["artist_new"]), (2, None, None))
        self.assertIn(pack.NOTE_GROUPING_FAILED.format(why="bad rows"), f["notes"])
        self.assertEqual(f["shown"], {"title": "Leaves", "artist": "BEN&BEN", "version": ""},
                         "the file's own names")


# ---------------------------------------------------------------- a .zip


class TestZip(AddCase):
    def zip_src(self, members, name="songs.zip"):
        path = os.path.join(temp_dir(self), name)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)        # "Duplicate name": on purpose
            sl.write_pack(path, members)
        return path

    def test_entry_names_are_names_and_unsafe_ones_are_problems(self):
        path = self.zip_src([
            ("disc/", None, False),
            ("disc/Ben&Ben - Leaves (Live).mp3", sl.MP3_BYTES + b"live", False),
            ("disc/Ben&Ben - Leaves (Live).lrc", sl.LRC_BYTES, True),
            ("__MACOSX/disc/._Ben&Ben - Leaves (Live).mp3", b"\x00\x05", True),
            ("../evil.mp3", sl.MP3_BYTES, False),
            ("a\\b.mp3", sl.MP3_BYTES, False),
            ("/abs.mp3", sl.MP3_BYTES, False),
            ("C:x.mp3", sl.MP3_BYTES, False),
            ("Twice - Song.mp3", sl.MP3_BYTES + b"1", False),
            ("Twice - Song.mp3", sl.MP3_BYTES + b"2", False),
            ("Untagged - Song.kar", ROXANNE_BYTES, True),
            ("Lonely - Lyrics.lrc", sl.LRC_BYTES, True),
            (pack.MANIFEST, json.dumps({"format": 1, "songbook": "SBA", "files": []}).encode(), True),
        ])
        report = self.check(path)
        self.assertEqual(report["source"], path)
        self.assertEqual([(f["folder"], f["name"], f["kind"], f["lyrics"]) for f in report["files"]], [
            ("", "Twice - Song.mp3", "audio", None),
            ("", "Untagged - Song.kar", "midi", None),
            ("disc", "Ben&Ben - Leaves (Live).mp3", "audio", "Ben&Ben - Leaves (Live).lrc")])
        self.assertEqual(self.row(report, "Untagged - Song.kar")["read"]["songbook"], "SBA",
                         "the manifest's songbook is the untagged files' songbook")
        self.assertEqual(self.row(report, "Untagged - Song.kar")["exact_copy_of"], [ROXANNE])
        self.assertEqual(self.row(report, "Twice - Song.mp3")["notes"], [
            pack.NOTE_NEW_ARTIST.format(name="Twice")])
        self.assertEqual(report["problems"], [
            {"path": "../evil.mp3", "text": si.NOTICE_UNSAFE_NAME},
            {"path": "/abs.mp3", "text": si.NOTICE_UNSAFE_NAME},
            {"path": "C:x.mp3", "text": si.NOTICE_UNSAFE_NAME},
            {"path": "Lonely - Lyrics.lrc", "text": sf.NOTICE_LYRICS_ALONE},
            {"path": "Twice - Song.mp3", "text": pack.PROBLEM_TWICE},
            {"path": "a\\b.mp3", "text": si.NOTICE_UNSAFE_NAME}])

    def test_a_pack_built_by_pack_py(self):
        folder = os.path.join(temp_dir(self), "folder")
        made = sl.pack_source(folder)
        out = os.path.join(temp_dir(self), "2026-11-29-mine.zip")
        self.assertEqual(pack.build([folder], out, version="2026-11-29", out_stream=io.StringIO()), 0)
        from_zip, from_folder = self.check(out), self.check(folder)
        self.assertEqual(from_zip["problems"], [])
        self.assertEqual(from_folder["problems"], [])
        strip = lambda r: [(f["name"], f["kind"], f["lyrics"], f["exact_copy_of"]) for f in r["files"]]  # noqa: E731
        self.assertEqual(strip(from_zip), strip(from_folder), "a pack reads as the folder it was made of")
        self.assertEqual(len(from_zip["files"]), len(pack._library([folder]).songs))
        self.assertTrue(set(made["files"]) >= {f["name"] for f in from_zip["files"]})
        self.assertEqual({f["read"]["songbook"] for f in from_zip["files"]} - set(SB.tags),
                         {""}, "no songbook in the manifest: untagged songs have none")

    def test_a_song_list_that_cannot_be_read(self):
        path = self.zip_src([(pack.MANIFEST, b"{not json", True),
                             ("A - Song.mp3", sl.MP3_BYTES, False)])
        report = self.check(path)
        self.assertEqual(report["problems"], [{"path": pack.MANIFEST, "text": sc.NOTICE_BAD_MANIFEST}])
        self.assertEqual(report["files"][0]["read"]["songbook"], "")

    def test_not_a_folder_or_a_readable_zip(self):
        junk = write(temp_dir(self), "junk.zip", b"not a zip at all")
        text = write(temp_dir(self), "notes.txt", b"hello")
        for src in (junk, text, os.path.join(self.src, "missing"), ""):
            with self.assertRaises(pack.InputError, msg=src):
                self.check(src) if src else pack.check(src, self.data)


# ---------------------------------------------------------------- read only


class TestReadOnly(AddCase):
    def test_writes_nothing_anywhere(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        self.add(ROXANNE, ROXANNE_BYTES)
        self.add("Lonely - Lyrics.lrc", sl.LRC_BYTES)
        zipped = os.path.join(os.path.dirname(self.src), "songs.zip")
        sl.write_pack(zipped, [("Zip - Song.mp3", sl.MP3_BYTES, False)])
        roots = [self.root, os.path.dirname(self.src)]
        before = [snapshot(r) for r in roots]
        real_open = builtins.open

        def guarded_open(file, mode="r", *args, **kwargs):
            if any(c in mode for c in "wax+"):
                raise AssertionError("opened for writing: %r" % (file,))
            return real_open(file, mode, *args, **kwargs)

        def refuse(*_args, **_kwargs):
            raise AssertionError("a write")

        real_os_open = os.open

        def guarded_os_open(path, flags, *args, **kwargs):
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
                raise AssertionError("os.open for writing: %r" % (path,))
            return real_os_open(path, flags, *args, **kwargs)

        guards = [mock.patch("builtins.open", guarded_open), mock.patch("io.open", guarded_open),
                  mock.patch.object(os, "open", guarded_os_open),
                  mock.patch.object(tempfile, "mkstemp", refuse)]
        guards += [mock.patch.object(os, name, refuse) for name in (
            "replace", "rename", "remove", "unlink", "mkdir", "makedirs", "rmdir", "utime",
            "truncate", "symlink", "link")]
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            for g in guards:
                stack.enter_context(g)
            reports = [self.check(), self.check(zipped)]
            codes = [pack.main(["add", self.src, "--data", self.data, "--json"]),
                     pack.main(["add", zipped, "--data", self.data])]
        self.assertEqual(codes, [0, 0])
        self.assertEqual([len(r["files"]) for r in reports], [2, 1])
        self.assertEqual([snapshot(r) for r in roots], before)


# ---------------------------------------------------------------- the command line


class TestCommandLine(AddCase):
    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = pack.main(list(argv))
        return code, out.getvalue()

    def test_json_is_the_report(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        self.add("Lonely - Lyrics.lrc", sl.LRC_BYTES)
        code, text = self.run_main("add", self.src, "--data", self.data, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text), self.check())

    def test_text_for_people(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        self.add("Brand New - Song.mp3")
        self.add(ROXANNE, ROXANNE_BYTES)
        self.add("Lonely - Lyrics.lrc", sl.LRC_BYTES)
        code, text = self.run_main("add", self.src, "--data", self.data)
        self.assertEqual(code, 0)
        for line in ("pack.py add · " + self.src,
                     "  3 files · 3 songs (1 new, 2 files joining a song already there)",
                     "      read:  101 · BEN&BEN – Leaves · SBA",
                     "      shown: Ben&Ben – Leaves",
                     "      joins: Ben&Ben – Leaves (2 copies)",
                     "      repair: artist: BEN&BEN → Ben&Ben",
                     "      a new song by a new artist",
                     "      replaces: " + ROXANNE,
                     "      exact copy of: " + ROXANNE,
                     "  problems (not added as songs):",
                     "    Lonely - Lyrics.lrc: lyrics with no song file"):
            self.assertIn(line, text)
        self.assertIn("nothing written", text.splitlines()[-1])

    def test_exit_2_for_a_bad_src(self):
        junk = write(temp_dir(self), "junk.zip", b"PK nothing")
        for argv in (["add", os.path.join(self.src, "missing")], ["add", junk],
                     ["add", write(temp_dir(self), "a.mp3", sl.MP3_BYTES)], ["add"]):
            code, _text = self.run_main(*argv, *(["--data", self.data] if len(argv) > 1 else []))
            self.assertEqual(code, 2, argv)

    def test_the_default_data_folder(self):
        self.add("101 - BEN&BEN - Leaves - SBA.kar", sl.midi_with_text("x"))
        with mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": self.data}):
            self.assertEqual(pack.default_data_dir(), os.path.abspath(self.data))
            self.assertEqual(pack.check(self.src)["phase"], 2)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(pack.default_data_dir(), os.path.join(ROOT, "data"))
        with mock.patch.dict(os.environ, {"KARAEOKE_APP_DIR": self.root}, clear=True):
            self.assertEqual(pack.default_data_dir(), os.path.join(self.root, "data"))


if __name__ == "__main__":
    unittest.main()
