#!/usr/bin/env python3
"""
test_song_catalog_answers.py — the review answers travel inside the song packs (M9, lane B):
song_catalog.library_answers(), _group(answers=…) and build() reading them.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

The packs are written here with zipfile (karaeoke-answers.csv at the top level, as tools/pack.py
writes it: the review file's whole header, BOM kept, rows in source order), never with pack.py:

  * a pack's answers are read; none anywhere -> [];
  * ONE row per Answer id: the data file's row wins over a pack's (new ids are added), among packs
    the first in the index's winning order wins (newer mtime; equal mtimes: the later pack name);
    inside one file the first row of an id counts;
  * the result is ordered by Answer id, naturally (RA00002 < RA9 < RA00010); rows without an id
    are all kept, after them, in the order read (packs in winning order, then the data file);
  * answers split across packs the N1 way merge back to the data file's rows, in its order;
  * a pack's malformed answers (bytes, encoding, header) -> ONE problem notice at
    "<pack path>/karaeoke-answers.csv", that pack's rows left out, the others kept; a data file that
    cannot be read -> one notice at "review-answers.csv"; never an exception;
  * _group(): a list is used exactly as given (nothing read, [] included); None reads
    library_answers() itself; build() reads them once, with its own index, and lists their notices
    in both phases;
  * a build whose answers sit only inside the packs groups exactly as one with the data file
    (the real song_groups.group(), not a stand-in);
  * the manifest's "answers" key is ignored by _manifest_facts(); the answers file is never a
    "files" row nor a notice of its own; changed answers make changed() ask for a rebuild.
"""

import csv
import inspect
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import song_catalog as sc  # noqa: E402
import song_files as sf  # noqa: E402
import sample_library as sl  # noqa: E402
import songbooks  # noqa: E402
import song_groups as sg  # noqa: E402
import song_index as si  # noqa: E402
from test_song_catalog import fake_group, patch_group  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks

BASE_MTIME = 1795867200.0          # 2026-11-28T12:00:00Z
HEADER = ["Answer id", "Kind", "Read as", "A", "B", "Artist", "How", "Check id (28 Nov)", "Your answer",
          "Your note", "Proposal", "From file", "Keyed by", "Files A", "Files B", "Changed since review"]
MIDI = b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0MTrk\x00\x00\x00\x04\x00\xff\x2f\x00"

AFFIRMATION = ["45163 - Affirmation - SBA.kar",
               "47755 - Affirmation - SBA.kar",
               "8522 - Take That - Affirmation - PHILIPPINES - MIDI.mid"]
SWIFT = ["00012 - Taylor Swift - Love Story - SBA.kar",
         "00013 - Taylor Swift - Shake It Off - SBA.kar",
         "00014 - Taylor Swifft - Fifteen - SBA.kar"]


def row(answer_id, kind="artist: one letter apart", action="merge", a="", b="", files_a=None,
        files_b=None, note=""):
    """One review-answers CSV row (HEADER's columns). files_a / files_b given: keyed by files."""
    keyed = "names" if files_a is None and files_b is None else "files"
    return [answer_id, kind, action, a, b, "", "", "", "", note, "", "made-up.csv", keyed,
            sg.ANSWERS_SEP.join(files_a or ()), sg.ANSWERS_SEP.join(files_b or ()), ""]


def csv_bytes(rows, header=HEADER, bom=True) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    if header is not None:
        w.writerow(header)
    w.writerows(rows)
    return (("﻿" if bom else "") + buf.getvalue()).encode("utf-8")


def parsed(rows, header=HEADER) -> list:
    """The rows as library_answers() returns them (song_groups' reader, "id" included)."""
    return sg.parse_review_answers(csv_bytes(rows, header).decode("utf-8-sig"))


def ids(answers) -> list:
    return [a["id"] for a in answers]


class Lib:
    """A temporary DATA_DIR whose packs are written here with zipfile."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.packs = os.path.join(self.root, si.PACK_DIR)
        os.makedirs(os.path.join(self.root, si.SONGS_DIR))
        os.makedirs(self.packs)

    def pack(self, name, songs=(), answers=None, mtime=BASE_MTIME, extra=()):
        """A pack of MIDI `songs` (names), plus karaeoke-answers.csv when `answers` (bytes) is given
        and any `extra` (name, bytes) members; written to a hidden name, then renamed into place."""
        tmp = os.path.join(self.packs, ".tmp-" + name)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for song in songs:
                zf.writestr(song, MIDI)
            if answers is not None:
                zf.writestr(si.PACK_ANSWERS, answers)
            for member_name, data in extra:
                zf.writestr(member_name, data)
        os.utime(tmp, (mtime, mtime))
        final = os.path.join(self.packs, name)
        os.replace(tmp, final)
        return final

    def data_answers(self, data: bytes):
        with open(os.path.join(self.root, sc.ANSWERS_NAME), "wb") as fh:
            fh.write(data)

    def index(self):
        return si.SongIndex(self.root).scan()

    def answers(self, report=None):
        return sc.library_answers(self.index(), self.root, report)


def notice(path):
    return {"level": "problem", "path": path, "text": sc.NOTICE_BAD_ANSWERS}


# ---------------------------------------------------------------- library_answers()


class TestLibraryAnswers(unittest.TestCase):
    def test_a_packs_answers_are_read(self):
        lib = Lib(self)
        rows = [row("RA00001", a="Taylor Swifft", b="Taylor Swift"),
                row("RA00002", "song: no-artist lyrics check", "same song",
                    files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:])]
        lib.pack("p.zip", AFFIRMATION, csv_bytes(rows))
        found = []
        got = lib.answers(found.append)
        self.assertEqual(got, parsed(rows))
        self.assertEqual(found, [])
        self.assertEqual((got[1]["id"], got[1]["files_a"], got[1]["files_b"]),
                         ("RA00002", AFFIRMATION[:2], AFFIRMATION[2:]))
        self.assertEqual((got[0]["files_a"], got[0]["action"], got[0]["a"]), (None, "merge", "Taylor Swifft"))

    def test_none_anywhere(self):
        lib = Lib(self)
        lib.pack("p.zip", AFFIRMATION)
        found = []
        self.assertEqual(lib.answers(found.append), [])
        self.assertEqual(found, [])
        self.assertEqual(sc.library_answers(si.SongIndex(lib.root).scan(), lib.root), [])

    def test_the_data_file_wins_by_id_and_adds_new_ids(self):
        lib = Lib(self)
        lib.pack("p.zip", AFFIRMATION, csv_bytes([row("RA00001", action="merge", a="X", b="Y"),
                                                  row("RA00002", action="merge", a="P", b="Q")]))
        lib.data_answers(csv_bytes([row("RA00002", action="keep apart", a="P", b="Q", note="mine"),
                                    row("RA00003", action="merge", a="M", b="N")]))
        got = lib.answers()
        self.assertEqual(ids(got), ["RA00001", "RA00002", "RA00003"])
        self.assertEqual([(a["action"], a["note"]) for a in got],
                         [("merge", ""), ("keep apart", "mine"), ("merge", "")])

    def test_among_packs_the_first_in_winning_order_wins(self):
        lib = Lib(self)
        lib.pack("a.zip", answers=csv_bytes([row("RA00001", action="from a"), row("RA00002", action="only a")]),
                 mtime=BASE_MTIME + 10)
        lib.pack("b.zip", answers=csv_bytes([row("RA00001", action="from b"), row("RA00003", action="only b")]),
                 mtime=BASE_MTIME)
        index = lib.index()
        self.assertEqual([s["path"] for s in index.sources][1:], ["song_packs/a.zip", "song_packs/b.zip"])
        got = sc.library_answers(index, lib.root)
        self.assertEqual([(a["id"], a["action"]) for a in got],
                         [("RA00001", "from a"), ("RA00002", "only a"), ("RA00003", "only b")])
        os.utime(os.path.join(lib.packs, "b.zip"), (BASE_MTIME + 20, BASE_MTIME + 20))   # b is newer now
        self.assertEqual(lib.answers()[0]["action"], "from b")
        os.utime(os.path.join(lib.packs, "a.zip"), (BASE_MTIME + 20, BASE_MTIME + 20))   # a tie: the
        self.assertEqual(lib.answers()[0]["action"], "from b", "later pack name wins, as for songs")

    def test_inside_one_file_the_first_row_of_an_id_counts(self):
        lib = Lib(self)
        lib.pack("p.zip", answers=csv_bytes([row("RA00001", action="first"), row("RA00001", action="second")]))
        lib.data_answers(csv_bytes([row("RA00002", action="first"), row("RA00002", action="second")]))
        self.assertEqual([(a["id"], a["action"]) for a in lib.answers()],
                         [("RA00001", "first"), ("RA00002", "first")])

    def test_ordered_by_answer_id_naturally(self):
        lib = Lib(self)
        lib.pack("a.zip", answers=csv_bytes([row(i) for i in ("RA00010", "RB1", "RA00002")]), mtime=BASE_MTIME + 1)
        lib.pack("b.zip", answers=csv_bytes([row(i) for i in ("RA9", "RA00001", "X")]))
        lib.data_answers(csv_bytes([row(i) for i in ("RA00003", "RA02", "RA2")]))
        self.assertEqual(ids(lib.answers()),
                         ["RA00001", "RA00002", "RA02", "RA2", "RA00003", "RA9", "RA00010", "RB1", "X"])

    def test_rows_without_an_id_are_all_kept_after_them_in_the_order_read(self):
        lib = Lib(self)
        lib.pack("new.zip", answers=csv_bytes([row("", a="new 1"), row("RA00005", a="id 5"), row("", a="new 1")]),
                 mtime=BASE_MTIME + 1)
        lib.pack("old.zip", answers=csv_bytes([row("", a="old 1"), row("RA00004", a="id 4")]))
        # ADDING-SONGS.md's hand-made data file: no "Answer id" column at all
        lib.data_answers(csv_bytes([["artist: one letter apart", "merge", "mine 1", "B", "names", "", ""]],
                                   header=["Kind", "Read as", "A", "B", "Keyed by", "Files A", "Files B"],
                                   bom=False))
        got = lib.answers()
        self.assertEqual([(a["id"], a["a"]) for a in got],
                         [("RA00004", "id 4"), ("RA00005", "id 5"), ("", "new 1"), ("", "new 1"),
                          ("", "old 1"), ("", "mine 1")])

    def test_answers_split_across_packs_merge_back_to_the_data_files_rows_in_order(self):
        # N1: every "names" row in every pack, a "files" row in each pack holding one of its files
        rows = [row("RA00001", "song: no-artist lyrics check", "same song",
                    files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:]),
                row("RA00002", a="Taylor Swifft", b="Taylor Swift"),
                row("RA00003", "song: lyrics check of near-same titles", "keep as two songs",
                    files_a=SWIFT[:1], files_b=SWIFT[1:2]),
                row("RA00004", "artist: one letter apart", "keep apart", a="Vince Gill", b="Vince Hill"),
                row("RA00005", "song: earlier-guess credit", "credit", files_a=[AFFIRMATION[0], SWIFT[2]])]
        whole = csv_bytes(rows)
        lib = Lib(self)
        lib.pack("2026-11-29-sba.zip", AFFIRMATION[:2] + SWIFT[2:], csv_bytes([rows[i] for i in (0, 1, 3, 4)]),
                 mtime=BASE_MTIME)
        lib.pack("2026-11-29-midi.zip", AFFIRMATION[2:] + SWIFT[:2], csv_bytes([rows[i] for i in (0, 1, 2, 3)]),
                 mtime=BASE_MTIME + 5)
        lib.pack("2026-11-29-sbc.zip", ["1 - Someone - Else - OPM - SBC.mid"],
                 csv_bytes([rows[i] for i in (1, 3)]), mtime=BASE_MTIME + 9)
        self.assertEqual(lib.answers(), sg.parse_review_answers(whole.decode("utf-8-sig")))

    def test_each_malformed_pack_is_one_notice_and_its_rows_left_out(self):
        good = csv_bytes([row("RA00001", action="good")])
        bad_rows = [row("RA00002", action="from the bad pack")]
        cases = {
            "not utf-8": csv_bytes(bad_rows)[:-4] + b"\xff\xfe\r\n",
            "empty": b"",
            "a BOM alone": b"\xef\xbb\xbf",
            "no Answer id column": csv_bytes([r[1:] for r in bad_rows], header=HEADER[1:]),
            "no Keyed by column": csv_bytes([r[:12] + r[13:] for r in bad_rows], header=HEADER[:12] + HEADER[13:]),
            "no Files A column": csv_bytes([r[:13] + r[14:] for r in bad_rows], header=HEADER[:13] + HEADER[14:]),
            "no Files B column": csv_bytes([r[:14] + r[15:] for r in bad_rows], header=HEADER[:14] + HEADER[15:]),
            "a header cell past the csv field limit": b'"' + b"x" * 200000 + b'",Answer id\r\n',
            "a csv error (unterminated quote, strict)": None,
        }
        for label, data in cases.items():
            with self.subTest(label):
                lib = Lib(self)
                lib.pack("good.zip", answers=good, mtime=BASE_MTIME)
                if data is None:
                    lib.pack("bad.zip", answers=csv_bytes(bad_rows), mtime=BASE_MTIME + 1)
                    with mock.patch.object(sc.song_groups, "parse_review_answers",
                                           side_effect=csv.Error("unexpected end of data")):
                        found = []
                        self.assertEqual(lib.answers(found.append), [])
                        self.assertEqual(found, [notice("song_packs/bad.zip/" + si.PACK_ANSWERS),
                                                 notice("song_packs/good.zip/" + si.PACK_ANSWERS)])
                    continue
                lib.pack("bad.zip", answers=data, mtime=BASE_MTIME + 1)
                found = []
                got = lib.answers(found.append)
                self.assertEqual(found, [notice("song_packs/bad.zip/" + si.PACK_ANSWERS)])
                self.assertEqual([(a["id"], a["action"]) for a in got], [("RA00001", "good")])
                self.assertEqual(lib.answers(), got, "no report: the same rows, no exception")

    def test_unreadable_bytes_in_a_pack_are_one_notice(self):
        lib = Lib(self)
        lib.pack("good.zip", answers=csv_bytes([row("RA00001")]))
        path = lib.pack("bad.zip", answers=csv_bytes([row("RA00002")]), mtime=BASE_MTIME + 1)
        index = lib.index()
        with open(path, "r+b") as fh:                       # same size and mtime, other bytes:
            body = bytearray(fh.read())                     # the entry's CRC no longer matches
            at = body.index(b"PK\x03\x04") + 30 + len(si.PACK_ANSWERS)
            body[at + 2] ^= 0xFF
            fh.seek(0)
            fh.write(body)
        os.utime(path, (BASE_MTIME + 1, BASE_MTIME + 1))
        found = []
        self.assertEqual(ids(sc.library_answers(index, lib.root, found.append)), ["RA00001"])
        self.assertEqual(found, [notice("song_packs/bad.zip/" + si.PACK_ANSWERS)])

    def test_a_pack_changed_since_the_scan_is_a_notice_not_an_exception(self):
        lib = Lib(self)
        lib.pack("p.zip", answers=csv_bytes([row("RA00001")]))
        index = lib.index()
        lib.pack("p.zip", answers=csv_bytes([row("RA00001"), row("RA00002")]), mtime=BASE_MTIME + 1)
        found = []
        self.assertEqual(sc.library_answers(index, lib.root, found.append), [])
        self.assertEqual(found, [notice("song_packs/p.zip/" + si.PACK_ANSWERS)])
        self.assertEqual(ids(lib.answers()), ["RA00001", "RA00002"], "after a new scan it reads")

    def test_an_index_that_cannot_read_is_a_notice(self):
        class Flaky:
            sources = [{"path": "songs"}, {"path": "song_packs/gone.zip"}, {"path": "song_packs/odd.zip"}]

            def read_answers(self, i):
                if i == 1:
                    raise OSError("gone")
                if i == 2:
                    raise IndexError("the tables were swapped")
                return None
        found = []
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(sc.library_answers(Flaky(), root, found.append), [])
        self.assertEqual(found, [notice("song_packs/gone.zip/" + si.PACK_ANSWERS),
                                 notice("song_packs/odd.zip/" + si.PACK_ANSWERS)])

    def test_a_data_file_that_cannot_be_read_is_one_notice(self):
        lib = Lib(self)
        lib.pack("p.zip", answers=csv_bytes([row("RA00001")]))
        lib.data_answers(csv_bytes([row("RA00002")]) + b"\xff\xfe")
        found = []
        self.assertEqual(ids(lib.answers(found.append)), ["RA00001"], "the packs' answers still count")
        self.assertEqual(found, [notice(sc.ANSWERS_NAME)])
        self.assertEqual(ids(lib.answers()), ["RA00001"])

    def test_a_data_file_is_read_with_song_groups_reader(self):
        lib = Lib(self)
        lib.data_answers(csv_bytes([row("RA00001")]))
        with mock.patch.object(sc.song_groups, "read_review_answers", wraps=sg.read_review_answers) as read:
            got = lib.answers()
        read.assert_called_once_with(os.path.join(lib.root, sc.ANSWERS_NAME))
        self.assertEqual(ids(got), ["RA00001"])

    def test_answers_in_data_songs_are_not_read(self):
        lib = Lib(self)
        with open(os.path.join(lib.root, si.SONGS_DIR, si.PACK_ANSWERS), "wb") as fh:
            fh.write(csv_bytes([row("RA00001")]))
        self.assertEqual(lib.answers(), [])


# ---------------------------------------------------------------- _group() and build()


def catalog_rows(names):
    """build()'s phase-1 "files" rows as _group() reads them, for these MIDI names."""
    out = []
    for name in names:
        f = {"kind": "midi", "filename": name, "song": None}
        f.update(sf.parse_name(name, SB))
        out.append(f)
    return out


class TestGroupAnswers(unittest.TestCase):
    def test_a_list_is_used_exactly_as_given(self):
        lib = Lib(self)
        lib.pack("p.zip", answers=csv_bytes([row("RA00001")]))
        group = patch_group(self)
        given = [{"kind": "x", "action": "y", "files_a": None, "files_b": None, "id": "Z1"}]
        with mock.patch.object(sc, "library_answers", side_effect=AssertionError("read answers")), \
                mock.patch.object(sc.song_index, "SongIndex", side_effect=AssertionError("scanned")):
            sc._group(lib.root, catalog_rows(SWIFT), lambda *a: None, answers=given)
            self.assertIs(group.call_args[0][1], given)
            sc._group(lib.root, catalog_rows(SWIFT), lambda *a: None, answers=[])
            self.assertEqual(group.call_args[0][1], [], "an empty list is no answers, not 'read them'")

    def test_none_reads_the_librarys_own(self):
        lib = Lib(self)
        rows = [row("RA00002", action="b"), row("RA00001", action="a")]
        lib.pack("p.zip", answers=csv_bytes(rows))
        group = patch_group(self)
        sc._group(lib.root, catalog_rows(SWIFT), lambda *a: None)
        self.assertEqual(group.call_args[0][1], lib.answers())
        self.assertEqual(ids(group.call_args[0][1]), ["RA00001", "RA00002"])
        sc._group(lib.root, catalog_rows(SWIFT), lambda *a: None, None)
        self.assertEqual(ids(group.call_args[0][1]), ["RA00001", "RA00002"], "positional too")

    def test_the_positional_parameters_stay(self):
        self.assertEqual(list(inspect.signature(sc._group).parameters),
                         ["data_dir", "files", "report", "answers", "songbooks"])


class TestBuild(unittest.TestCase):
    def test_build_groups_with_the_library_answers(self):
        lib = Lib(self)
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00002", action="two"), row("RA00001", action="one")]))
        lib.data_answers(csv_bytes([row("RA00003", action="three")]))
        group = patch_group(self)
        sc.build(lib.root)
        self.assertEqual(group.call_args[0][1], lib.answers())
        self.assertEqual(ids(group.call_args[0][1]), ["RA00001", "RA00002", "RA00003"])

    def test_build_reads_the_answers_once_with_its_own_index(self):
        lib = Lib(self)
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00001")]))
        patch_group(self)
        index = lib.index()
        with mock.patch.object(sc, "library_answers", wraps=sc.library_answers) as read, \
                mock.patch.object(sc.song_index, "SongIndex", side_effect=AssertionError("scanned")):
            sc.build(lib.root, index=index)
        self.assertEqual(read.call_count, 1)
        self.assertIs(read.call_args[0][0], index)
        self.assertEqual(read.call_args[0][1], lib.root)

    def test_malformed_answers_are_a_notice_in_both_phases_and_the_build_goes_on(self):
        lib = Lib(self)
        lib.pack("bad.zip", SWIFT, b"\xff not utf-8", mtime=BASE_MTIME + 1)
        lib.pack("good.zip", AFFIRMATION, csv_bytes([row("RA00001")]))
        caught = []

        def hook(state):
            if state["phase"] == 2 and not caught:
                with open(os.path.join(lib.root, sc.CATALOG_NAME), encoding="utf-8") as fh:
                    caught.append(json.load(fh))

        group = patch_group(self)
        doc = sc.build(lib.root, progress=hook)
        want = notice("song_packs/bad.zip/" + si.PACK_ANSWERS)
        self.assertEqual([n for n in doc["notices"] if n["text"] == sc.NOTICE_BAD_ANSWERS], [want])
        self.assertEqual(caught[0]["phase"], 1)
        self.assertEqual(caught[0]["notices"], doc["notices"], "phase 1 lists it too")
        self.assertEqual(doc["notices"], sorted(doc["notices"], key=lambda n: (n["path"], n["text"], n["level"])))
        self.assertEqual((doc["phase"], len(doc["files"])), (2, 6))
        self.assertEqual(ids(group.call_args[0][1]), ["RA00001"], "the good pack's answers still count")
        self.assertEqual(sc.build(lib.root, phase2=False)["notices"], doc["notices"],
                         "a phase-1-only build lists it the same")

    def test_the_answers_file_is_never_a_file_row_nor_a_notice(self):
        lib = Lib(self)
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00001")]), extra=[("sub/" + si.PACK_ANSWERS, b"x")])
        with open(os.path.join(lib.root, si.SONGS_DIR, si.PACK_ANSWERS), "wb") as fh:
            fh.write(b"mine")
        doc = sc.build(lib.root, phase2=False)
        self.assertEqual(sorted(f["filename"] for f in doc["files"]), sorted(SWIFT))
        self.assertEqual(doc["notices"], [])

    def test_changed_answers_ask_for_a_rebuild(self):
        lib = Lib(self)
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00001")]))
        patch_group(self)
        catalog = sc.build(lib.root)
        self.assertFalse(sc.changed(catalog, lib.index()))
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00001", action="keep apart")]))   # same mtime
        self.assertTrue(sc.changed(catalog, lib.index()))
        lib.pack("p.zip", SWIFT)                                                    # answers removed
        self.assertTrue(sc.changed(catalog, lib.index()))


class TestRealGrouping(unittest.TestCase):
    """The real song_groups.group(): answers only inside the packs group as the data file does."""

    ROWS = [row("RA00001", "song: no-artist lyrics check", "same song",
                files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:]),
            row("RA00002", "artist: one letter apart", "merge", a="Taylor Swifft", b="Taylor Swift")]

    def grouped(self, doc):
        return (doc["songs"], doc["artists"], [f["song"] for f in doc["files"]],
                sorted((doc["files"][s["plays_first"]]["filename"], s["artist"], s["title"]) for s in doc["songs"]))

    def build(self, packs, data=None):
        lib = Lib(self)
        for name, songs, answers, mtime in packs:
            lib.pack(name, songs, answers, mtime=mtime)
        if data is not None:
            lib.data_answers(data)
        return sc.build(lib.root)

    def test_answers_inside_the_packs_group_as_the_data_file_does(self):
        plain = [("sba.zip", AFFIRMATION[:2] + SWIFT, None, BASE_MTIME),
                 ("midi.zip", AFFIRMATION[2:], None, BASE_MTIME + 1)]
        with_file = self.build(plain, data=csv_bytes(self.ROWS))
        in_packs = self.build([("sba.zip", AFFIRMATION[:2] + SWIFT, csv_bytes(self.ROWS), BASE_MTIME),
                               ("midi.zip", AFFIRMATION[2:], csv_bytes(self.ROWS[:1] + self.ROWS[1:]), BASE_MTIME + 1)])
        none = self.build(plain)
        self.assertEqual(self.grouped(in_packs), self.grouped(with_file))
        self.assertNotEqual(self.grouped(none), self.grouped(with_file), "the answers change the grouping")
        self.assertEqual(len(with_file["songs"]), len(none["songs"]) - 1, "Affirmation: one song")
        self.assertEqual([a["name"] for a in with_file["artists"]].count("Taylor Swifft"), 0)
        self.assertIn("Taylor Swifft", [a["name"] for a in none["artists"]])

    def test_a_data_file_row_overrides_the_packs_row_of_its_id(self):
        packs = [("sba.zip", AFFIRMATION[:2] + SWIFT, csv_bytes(self.ROWS), BASE_MTIME),
                 ("midi.zip", AFFIRMATION[2:], csv_bytes(self.ROWS[:1]), BASE_MTIME + 1)]
        keep = row("RA00002", "artist: one letter apart", "keep apart", a="Taylor Swifft", b="Taylor Swift")
        overridden = self.build(packs, data=csv_bytes([keep]))
        self.assertIn("Taylor Swifft", [a["name"] for a in overridden["artists"]])
        self.assertEqual(len(overridden["songs"]), len(self.build(packs)["songs"]))


# ---------------------------------------------------------------- the manifest's "answers" key


class TestManifestAnswersKey(unittest.TestCase):
    def test_manifest_facts_ignores_answers(self):
        files = [{"filename": SWIFT[0], "length_s": 12.5, "health": "ok"}]
        plain = {"format": 1, "made_by": "tools/pack.py", "files": files}
        for value in (9104, 0, "not a count", None, [1, 2], {"rows": 3}):
            with self.subTest(answers=value):
                doc = {"format": 1, "made_by": "tools/pack.py", "answers": value, "files": files}   # N1's place
                self.assertEqual(sc._manifest_facts(doc), sc._manifest_facts(plain))
                self.assertEqual(sc._manifest_songbook(doc, SB), ("", None))

    def test_a_built_pack_with_an_answers_count_keeps_its_facts(self):
        lib = Lib(self)
        manifest = {"format": 1, "made_by": "tools/pack.py", "answers": 1,
                    "files": [{"filename": SWIFT[0], "length_s": 12.5, "health": "check"}]}
        lib.pack("p.zip", SWIFT, csv_bytes([row("RA00001")]),
                 extra=[(si.PACK_MANIFEST, json.dumps(manifest).encode("utf-8"))])
        doc = sc.build(lib.root, phase2=False)
        first = {f["filename"]: f for f in doc["files"]}[SWIFT[0]]
        self.assertEqual((first["length_s"], first["health"]), (12.5, "check"))
        self.assertEqual(doc["notices"], [])


if __name__ == "__main__":
    unittest.main()
