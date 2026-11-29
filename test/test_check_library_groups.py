"""
test_check_library_groups.py — the --renamed option of tools/check-library-groups.py, and where
its review answers come from (M9).

The check itself needs the real library and is run by hand (see its docstring); only its rename
step is tested here, on made-up catalog rows: a song file renamed after the reviewed build is
counted under its old name, with the old name's fields, and a rename that does not fit the library
stops the check before anything runs. M9: without --answers the check groups with the answers the
library carries (song_catalog.library_answers, what the app uses), shown on a made-up library of
one pack whose karaeoke-answers.csv changes the grouping, against an oracle written for it.

Stdlib unittest only. Python 3.7+.
"""

import contextlib
import csv
import importlib.util
import io
import os
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path.insert(0, TOOLS)

import song_files as sf  # noqa: E402
import sample_library as sl  # noqa: E402
import songbooks  # noqa: E402
import song_groups as sg  # noqa: E402
import song_index as si  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks

_writes_bytecode = sys.dont_write_bytecode
_spec = importlib.util.spec_from_file_location("check_library_groups",
                                               os.path.join(TOOLS, "check-library-groups.py"))
clg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clg)
sys.dont_write_bytecode = _writes_bytecode   # the check turns it off for itself; not for the suite

OLD = "41711 - Mac Man\\001nA - Paraiso - SBA.kar"
NEW = "41711 - Jamir Garcia - Paraiso - SBA.kar"
SOURCES = [{"path": "song_packs/2026-11-29-sba.zip"}, {"path": "songs"}]


def row(filename, source=0, untagged=""):
    """One phase-1 catalog row, as song_catalog._folder_files writes it."""
    parsed = sf.parse_name(filename, SB)
    return {"kind": "midi", "filename": filename, "from": source, "rev": "1-1",
            "code": parsed["code"], "name": parsed["name"], "artistName": parsed["artistName"],
            "langName": parsed["langName"], "source": parsed["source"] or untagged, "song": None}


class TestParseRenamed(unittest.TestCase):
    def test_old_and_new(self):
        self.assertEqual(clg.parse_renamed(OLD + "=" + NEW), (OLD, NEW))

    def test_not_exactly_one_equals_sign(self):
        for value in (OLD, "a=b=c.kar", OLD + "=" + NEW + "=x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                clg.parse_renamed(value)

    def test_a_side_left_empty(self):
        for value in ("=" + NEW, OLD + "=", "="):
            with self.subTest(value=value), self.assertRaises(ValueError):
                clg.parse_renamed(value)


class TestApplyRenames(unittest.TestCase):
    def test_the_renamed_file_is_counted_under_its_old_name(self):
        other = row("41712 - Jamir Garcia - Dapat Tama - SBA.kar")
        files = [other, row(NEW)]
        self.assertEqual(clg.apply_renames(SOURCES, files, [(OLD, NEW)], SB), [])
        want = row(OLD)
        for key in ("filename", "code", "name", "artistName", "langName", "source"):
            self.assertEqual(files[1][key], want[key], key)
        self.assertEqual(files[1]["artistName"], "Mac Man\\001nA")
        self.assertEqual(files[1]["rev"], "1-1")           # nothing else about the file changes
        self.assertEqual(files[0], row("41712 - Jamir Garcia - Dapat Tama - SBA.kar"))

    def test_an_untagged_file_in_songs_keeps_my(self):
        files = [row("Some Artist - New Title.mid", source=1, untagged="MY")]
        self.assertEqual(clg.apply_renames(SOURCES, files, [("Some Artist - Old Title.mid",
                                                             "Some Artist - New Title.mid")], SB), [])
        self.assertEqual(files[0]["source"], "MY")
        self.assertEqual(files[0]["name"], "Old Title")

    def test_a_tagged_old_name_in_a_pack_keeps_its_songbook(self):
        files = [row("Some Artist - New Title.mid")]
        clg.apply_renames(SOURCES, files, [("Some Artist - Old Title - SBC.mid",
                                            "Some Artist - New Title.mid")], SB)
        self.assertEqual(files[0]["source"], "SBC")

    def test_renames_that_do_not_fit_the_library_change_nothing(self):
        cases = {
            "new name missing": ([row("Other - Song.kar")], [(OLD, NEW)]),
            "new name twice": ([row(NEW), dict(row(NEW), **{"from": 1})], [(OLD, NEW)]),
            "old name still there": ([row(NEW), row(OLD)], [(OLD, NEW)]),
            "same name": ([row(NEW)], [(NEW, NEW)]),
            "other extension": ([row(NEW)], [(OLD[:-4] + ".mid", NEW)]),
            "a name given twice": ([row(NEW), row("B - C.kar")], [(OLD, NEW), (OLD, "B - C.kar")]),
        }
        for what, (files, renames) in cases.items():
            with self.subTest(what=what):
                before = [dict(f) for f in files]
                problems = clg.apply_renames(SOURCES, files, renames, SB)
                self.assertTrue(problems)
                self.assertEqual(files, before)


class TestMainStopsOnABadRename(unittest.TestCase):
    def test_exit_2_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("answers.csv", "masterlist.csv"):
                open(os.path.join(tmp, name), "w").close()
            os.mkdir(os.path.join(tmp, "data"))
            was = clg.DATA_DIR
            clg.DATA_DIR = os.path.join(tmp, "data")
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = clg.main(["--answers", os.path.join(tmp, "answers.csv"),
                                     "--masterlist", os.path.join(tmp, "masterlist.csv"),
                                     "--oracle", tmp, "--renamed", OLD + "=" + NEW])
            finally:
                clg.DATA_DIR = was
        self.assertEqual(code, 2)
        self.assertIn("not 1", err.getvalue())
        self.assertNotIn("masterlist:", out.getvalue())   # stopped before the masterlist join

    def test_exit_2_on_a_value_without_equals_sign(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err):
            for name in ("a.csv", "m.csv"):
                open(os.path.join(tmp, name), "w").close()
            code = clg.main(["--answers", os.path.join(tmp, "a.csv"),
                             "--masterlist", os.path.join(tmp, "m.csv"),
                             "--oracle", tmp, "--renamed", NEW])
        self.assertEqual(code, 2)


# ---------------------------------------------------------------- M9: the answers the library carries

LIB_FILES = ["45163 - Affirmation - SBA.kar", "47755 - Affirmation - SBA.kar",
             "8522 - Take That - Affirmation - PHILIPPINES - MIDI.mid",
             "00012 - Taylor Swift - Love Story - SBA.kar", "00014 - Taylor Swifft - Fifteen - SBA.kar"]
ANSWER_HEADER = ["Answer id", "Kind", "Read as", "A", "B", "Artist", "How", "Check id (28 Nov)",
                 "Your answer", "Your note", "Proposal", "From file", "Keyed by", "Files A", "Files B",
                 "Changed since review"]
ANSWER_ROWS = [
    ["RA00001", "song: no-artist lyrics check", "same song", "", "", "", "", "", "Y", "", "", "x.csv",
     "files", LIB_FILES[0] + "\n" + LIB_FILES[1], LIB_FILES[2], ""],
    ["RA00002", "artist: one letter apart", "merge", "Taylor Swifft", "Taylor Swift", "", "", "", "Y", "",
     "", "x.csv", "names", "", "", ""]]
MIDI = b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0MTrk\x00\x00\x00\x04\x00\xff\x2f\x00"


def answers_csv(rows=ANSWER_ROWS) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(ANSWER_HEADER)
    w.writerows(rows)
    return ("﻿" + buf.getvalue()).encode("utf-8")


def write_rows(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


class TestAnswersDefault(unittest.TestCase):
    """No --answers: the check groups with song_catalog.library_answers(), the app's answers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(os.path.join(self.data, si.SONGS_DIR))
        os.makedirs(os.path.join(self.data, si.PACK_DIR))
        sl.write_songbooks(self.data)
        self.answers_path = os.path.join(self.tmp, "answers.csv")
        with open(self.answers_path, "wb") as fh:
            fh.write(answers_csv())
        self.masterlist = os.path.join(self.tmp, "masterlist.csv")
        self.oracle = os.path.join(self.tmp, "oracle")
        os.makedirs(self.oracle)
        self.pack(answers=None)
        self.write_inputs()

    def pack(self, answers, name="p.zip"):
        path = os.path.join(self.data, si.PACK_DIR, name)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in LIB_FILES:
                zf.writestr(f, MIDI)
            if answers is not None:
                zf.writestr(si.PACK_ANSWERS, answers)

    def with_data_dir(self, fn):
        was = clg.DATA_DIR
        clg.DATA_DIR = self.data
        try:
            return fn()
        finally:
            clg.DATA_DIR = was

    def write_inputs(self):
        """The masterlist (rows in the app's label order) and an oracle: the reviewed build of this
        library, i.e. group() with ANSWER_ROWS, written as the 2026-11-29-karaeoke-song-groups-*.csv."""
        def make():
            _sources, files, _notices = clg.list_library()
            return clg.app_group(files, sg.parse_review_answers(answers_csv().decode("utf-8-sig")))
        rows, res = self.with_data_dir(make)
        by_label = sorted(rows, key=lambda r: r["label"])
        write_rows(self.masterlist, ["row", "filename"],
                   [[str(n + 1), r["filename"]] for n, r in enumerate(by_label)])
        names = [a["name"] for a in res["artists"]]
        aid = ["A%05d" % (i + 1) for i in range(len(names))]

        def path(sheet):
            return os.path.join(self.oracle, "%s-%s.csv" % (clg.ORACLE_STEM, sheet))
        write_rows(path("artists"), ["Artist id", "Name"], [[aid[i], n] for i, n in enumerate(names)])
        write_rows(path("spellings"), ["Artist id", "Spelling"],
                   [[aid[i], sp] for i, a in enumerate(res["artists"]) for sp in a["spellings"]])
        write_rows(path("files"), ["Song id", "Filename"],
                   [["S%d" % k, rows[c]["filename"]] for k, s in enumerate(res["songs"]) for c in s["copies"]])
        write_rows(path("songs"), ["Song id", "Title", "Version", "From show", "Artist", "Main artist ids",
                                   "Featured ids", "Also credited", "Category", "Genre (filename)",
                                   "Other title", "Writers", "Names shown from"],
                   [["S%d" % k, s["title"], s["version"], s["show"], s["artist"],
                     " | ".join(aid[a] for a in s["artists"]), " | ".join(aid[a] for a in s["featured"]),
                     " | ".join(names[a] for a in s["also"][:6]), s["category"], s["genre"], s["other_title"],
                     s["writers"], rows[s["anchor"]]["filename"]] for k, s in enumerate(res["songs"])])
        write_rows(path("check"), [h for h, _ in clg.CHECK_FIELDS],
                   [[str(c.get(k, "")) for _, k in clg.CHECK_FIELDS] for c in res["checks"]])
        self.assertEqual(len(res["songs"]), 3, "Affirmation is one song by the answer")

    def main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.with_data_dir(lambda: clg.main(["--masterlist", self.masterlist,
                                                        "--oracle", self.oracle] + list(extra)))
        return code, out.getvalue(), err.getvalue()

    def test_without_answers_the_check_uses_the_answers_inside_the_packs(self):
        self.pack(answers=answers_csv())
        code, out, err = self.main()
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("answers: 2 (1 keyed by files) from the library, as the app reads them (the song packs)", out)
        self.assertIn("EXACT", out)

    def test_without_answers_a_library_without_any_differs(self):
        code, out, _err = self.main()
        self.assertEqual(code, 1, out)
        self.assertIn("answers: 0 (0 keyed by files) from the library", out)

    def test_the_data_file_counts_too(self):
        with open(os.path.join(self.data, "review-answers.csv"), "wb") as fh:
            fh.write(answers_csv())
        code, out, _err = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("(the song packs + review-answers.csv)", out)

    def test_with_answers_as_before(self):
        code, out, _err = self.main("--answers", self.answers_path)
        self.assertEqual(code, 0, out)
        self.assertIn("answers: 2 (1 keyed by files) from %s" % self.answers_path, out)
        self.pack(answers=answers_csv(ANSWER_ROWS[1:]))          # the given file wins over the packs
        self.assertEqual(self.main("--answers", self.answers_path)[0], 0)

    def test_the_answers_problems_are_printed(self):
        self.pack(answers=answers_csv(), name="good.zip")
        os.remove(os.path.join(self.data, si.PACK_DIR, "p.zip"))
        with zipfile.ZipFile(os.path.join(self.data, si.PACK_DIR, "bad.zip"), "w") as zf:
            zf.writestr(si.PACK_ANSWERS, b"\xff not utf-8")
        code, out, _err = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("problem: song_packs/bad.zip/%s: %s" % (si.PACK_ANSWERS, clg.sc.NOTICE_BAD_ANSWERS), out)

    def test_a_missing_answers_file_is_exit_2(self):
        code, _out, err = self.main("--answers", os.path.join(self.tmp, "no-such.csv"))
        self.assertEqual(code, 2)
        self.assertIn("missing input", err)


if __name__ == "__main__":
    unittest.main()
