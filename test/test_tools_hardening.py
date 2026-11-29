#!/usr/bin/env python3
"""
test_tools_hardening.py — small robustness fixes in the song-pack tools.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

Each test names one failure that used to be a traceback or a wrong answer:

  * pack.py verify / export on a zip whose central directory says "version needed" 7.5, or whose
    end record points to the wrong place: a "cannot be read" report, never a traceback;
  * a split build whose second rename fails leaves nothing in the output folder;
  * a manifest version / my-songs date is exactly YYYY-MM-DD (no trailing newline, ASCII digits);
  * a masterlist's lyric_lines cell of thousands of digits is unreadable, not a crash;
  * song_files.parse_name, song_catalog._natural and songbooks.load on over-long digit runs and
    over-deep JSON.

Digit runs are 5,000 long on purpose: Python 3.11+ refuses int() over 4,300 digits, 3.8 does not,
so the fixes must hold on both. Everything is made in temporary folders.
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, HERE)

import pack  # noqa: E402
import sample_library as sl  # noqa: E402
import song_catalog  # noqa: E402
import song_files  # noqa: E402
import song_index  # noqa: E402
import songbooks  # noqa: E402


class _Base(unittest.TestCase):
    _env = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": sl.songbooks_data_dir()})

    def setUp(self):
        self._env.start()
        self.addCleanup(self._env.stop)
        self.root = tempfile.mkdtemp(prefix="karaeoke-hardening-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.src = os.path.join(self.root, "src")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.src)
        os.makedirs(self.out)

    def song(self, name="A - B.mid", extra=b""):
        with open(os.path.join(self.src, name), "wb") as fh:
            fh.write(sl.MIDI_BYTES + extra)

    def build(self, name="p.zip", **kw):
        path = os.path.join(self.out, name)
        code = pack.build([self.src], path, out_stream=io.StringIO(), **kw)
        return code, path


class BadZips(_Base):
    def _damaged(self, mutate):
        self.song()
        code, good = self.build(version="2026-01-01")
        self.assertEqual(code, 0)
        data = bytearray(open(good, "rb").read())
        mutate(data)
        bad = os.path.join(self.out, "bad.zip")
        with open(bad, "wb") as fh:
            fh.write(bytes(data))
        return bad

    def _central_version(self, data):
        data[data.rfind(b"PK\x01\x02") + 6] = 75      # "needs 7.5"

    def _central_offset(self, data):
        # the song entry's local-header offset in its central record (+42) points elsewhere
        i = data.rfind(b"PK\x01\x02")
        data[i + 42:i + 46] = (len(data) + 10).to_bytes(4, "little")

    def _run(self, bad):
        report = io.StringIO()
        v = pack.verify([bad], [self.src], out_stream=report)
        e = pack.export([bad], os.path.join(self.root, "e.csv"), out_stream=io.StringIO())
        return v, e, report.getvalue()

    def test_verify_and_export_report_a_zip_needing_a_newer_version(self):
        v, e, text = self._run(self._damaged(self._central_version))
        self.assertEqual(v, 1)
        self.assertIn("bad.zip", text)
        self.assertIn(e, (0, 1))        # a report, not NotImplementedError

    def test_verify_and_export_report_a_wrong_entry_offset(self):
        v, e, text = self._run(self._damaged(self._central_offset))
        self.assertEqual(v, 1)
        self.assertIn("bad.zip", text)
        self.assertIn(e, (0, 1))        # a report, not OSError


class SplitRename(_Base):
    def test_a_failed_second_rename_leaves_no_part_behind(self):
        for i in range(4):
            self.song("A - B%d.mid" % i, os.urandom(2000))
        os.makedirs(os.path.join(self.out, "p-2.zip"))   # os.replace cannot replace a folder with a file
        text = io.StringIO()
        code = pack.build([self.src], os.path.join(self.out, "p.zip"), split=4000, force=True,
                          out_stream=text)
        self.assertNotEqual(code, 0)
        self.assertIn("nothing written", text.getvalue())
        self.assertEqual(sorted(os.listdir(self.out)), ["p-2.zip"])


class VersionText(_Base):
    def test_a_manifest_version_with_a_trailing_newline_is_refused(self):
        self.song()
        code, path = self.build(version="2026-01-01\n")
        self.assertNotEqual(code, 0)
        self.assertFalse(os.path.exists(path))

    def test_a_non_ascii_digit_version_is_refused(self):
        self.song()
        code, _ = self.build(version="٢026-01-01")     # Arabic-Indic digit two
        self.assertNotEqual(code, 0)

    def test_a_plain_date_still_builds(self):
        self.song()
        code, path = self.build(version="2026-01-01")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(path))

    def test_my_songs_refuses_a_date_with_a_newline(self):
        data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(data, "songs"))
        with open(os.path.join(data, "songs", "A - B.mid"), "wb") as fh:
            fh.write(sl.MIDI_BYTES)
        code, _res = pack.my_songs(data, date="2026-01-01\n", out_stream=io.StringIO())
        self.assertNotEqual(code, 0)
        self.assertEqual(os.listdir(os.path.join(data, "songs")), ["A - B.mid"])


class FactCells(_Base):
    def test_a_huge_lyric_lines_cell_is_unreadable_not_a_crash(self):
        self.assertIsNone(pack._fact_value("lyric_lines", "9" * 5000))
        self.assertEqual(pack._fact_value("lyric_lines", "42"), 42)

    def test_build_with_such_a_masterlist_exits_without_raising(self):
        self.song()
        facts = os.path.join(self.root, "m.csv")
        with open(facts, "w") as fh:
            fh.write("filename,lyric_lines\nA - B.mid,%s\n" % ("9" * 5000))
        code, _ = self.build(facts=facts)
        self.assertIn(code, (0, 2))


class LongDigits(_Base):
    def test_parse_name_treats_a_5000_digit_first_field_as_text(self):
        parsed = song_files.parse_name("1" * 5000 + " - A - B.mid", songbooks.BUILTIN)
        self.assertIsNone(parsed["code"])
        self.assertEqual(parsed["artistName"], "1" * 5000)
        self.assertEqual(parsed["name"], "A - B")

    def test_parse_name_still_reads_an_ordinary_number(self):
        parsed = song_files.parse_name("00123 - A - B.mid", songbooks.BUILTIN)
        self.assertEqual(parsed["code"], 123)
        parsed = song_files.parse_name("%s - A - B.mid" % ("9" * 18), songbooks.BUILTIN)
        self.assertEqual(parsed["code"], int("9" * 18))

    def test_a_catalog_build_survives_such_an_entry(self):
        data = os.path.join(self.root, "d")
        os.makedirs(os.path.join(data, "song_packs"))
        with zipfile.ZipFile(os.path.join(data, "song_packs", "p.zip"), "w") as z:
            z.writestr("A - Ok.mid", sl.MIDI_BYTES)
            z.writestr("1" * 5000 + " - A - B.mid", sl.MIDI_BYTES)
        doc = song_catalog.build(data)
        self.assertEqual(len(doc["files"]), 2)
        self.assertTrue(os.path.isfile(os.path.join(data, "song-catalog.json")))

    def test_natural_order_of_ordinary_ids_is_unchanged(self):
        ids = ["RA10", "RA9", "RA00002", "RA2", "RA02", "RB1", "RA", "RA1x2", "RA1x10", "1", "01", "0"]
        def by_int(answer_id):          # the order before the fix: digit runs read with int()
            parts = song_catalog._DIGIT_RUN.split(answer_id)
            return tuple(int(p) if i % 2 else p for i, p in enumerate(parts)), answer_id

        self.assertEqual(sorted(ids, key=song_catalog._natural), sorted(ids, key=by_int))

    def test_natural_orders_a_5000_digit_run_by_value(self):
        big, bigger = "RA" + "9" * 5000, "RA1" + "0" * 5000
        order = sorted([bigger, "RA7", big, "RA" + "0" * 5000 + "3"], key=song_catalog._natural)
        self.assertEqual(order, ["RA" + "0" * 5000 + "3", "RA7", big, bigger])

    def test_library_answers_survives_a_huge_answer_id(self):
        data = os.path.join(self.root, "d")
        os.makedirs(os.path.join(data, "songs"))
        with open(os.path.join(data, "songs", "A - B.mid"), "wb") as fh:
            fh.write(sl.MIDI_BYTES)
        with open(os.path.join(data, "review-answers.csv"), "w") as fh:
            fh.write("Answer id,Keyed by,Files A,Files B\nRA%s,names,,\nRA1,names,,\n" % ("9" * 5000))
        rows = song_catalog.library_answers(song_index.SongIndex(data).scan(), data, lambda n: None)
        self.assertEqual(len(rows), 2)


class DeepJson(_Base):
    def test_songbooks_load_returns_the_built_ins_for_over_deep_json(self):
        with open(os.path.join(self.root, "songbooks.json"), "w") as fh:
            fh.write("[" * 200000 + "]" * 200000)
        sb, reason = songbooks.load(self.root)
        self.assertIs(sb, songbooks.BUILTIN)
        self.assertTrue(reason)


if __name__ == "__main__":
    unittest.main()
