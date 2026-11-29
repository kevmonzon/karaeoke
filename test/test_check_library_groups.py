"""
test_check_library_groups.py — the --renamed option of tools/check-library-groups.py.

The check itself needs the real library and is run by hand (see its docstring); only its rename
step is tested here, on made-up catalog rows: a song file renamed after the reviewed build is
counted under its old name, with the old name's fields, and a rename that does not fit the library
stops the check before anything runs.

Stdlib unittest only. Python 3.7+.
"""

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path.insert(0, TOOLS)

import song_files as sf  # noqa: E402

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
    parsed = sf.parse_name(filename)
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
        self.assertEqual(clg.apply_renames(SOURCES, files, [(OLD, NEW)]), [])
        want = row(OLD)
        for key in ("filename", "code", "name", "artistName", "langName", "source"):
            self.assertEqual(files[1][key], want[key], key)
        self.assertEqual(files[1]["artistName"], "Mac Man\\001nA")
        self.assertEqual(files[1]["rev"], "1-1")           # nothing else about the file changes
        self.assertEqual(files[0], row("41712 - Jamir Garcia - Dapat Tama - SBA.kar"))

    def test_an_untagged_file_in_songs_keeps_my(self):
        files = [row("Some Artist - New Title.mid", source=1, untagged="MY")]
        self.assertEqual(clg.apply_renames(SOURCES, files, [("Some Artist - Old Title.mid",
                                                             "Some Artist - New Title.mid")]), [])
        self.assertEqual(files[0]["source"], "MY")
        self.assertEqual(files[0]["name"], "Old Title")

    def test_a_tagged_old_name_in_a_pack_keeps_its_songbook(self):
        files = [row("Some Artist - New Title.mid")]
        clg.apply_renames(SOURCES, files, [("Some Artist - Old Title - SBC.mid",
                                            "Some Artist - New Title.mid")])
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
                problems = clg.apply_renames(SOURCES, files, renames)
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


if __name__ == "__main__":
    unittest.main()
