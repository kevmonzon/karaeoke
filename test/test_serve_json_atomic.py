#!/usr/bin/env python3
"""
test_serve_json_atomic.py — playcounts.write_json_atomic, the atomic JSON write behind playcounts.json.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

The function moved into serve.py, verbatim, when the old catalog builders were retired (song packs
M6), and these are its tests from beside them, copied unchanged but for the import (the file names
inside the temporary directories are theirs). A reader must never see a half-written file, and a
crash mid-serialize must leave the previous one intact and no temp file behind.

Stdlib unittest only. Every file lives in a temporary directory.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

from playcounts import write_json_atomic  # noqa: E402


class TestWriteJsonAtomic(unittest.TestCase):
    def test_writes_and_replaces(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "catalog.json")
            write_json_atomic(path, [{"code": 1}])
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), [{"code": 1}])
            write_json_atomic(path, [{"code": 2}])       # overwrite in place
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), [{"code": 2}])

    def test_leaves_no_temp_files_behind(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "catalog.json")
            write_json_atomic(path, {"a": 1})
            self.assertEqual(os.listdir(d), ["catalog.json"])

    def test_a_failed_write_neither_clobbers_nor_litters(self):
        # The whole point of the temp-file dance: a reader must never see a half-written
        # catalog, and a crash mid-serialize must leave the previous one intact.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "catalog.json")
            write_json_atomic(path, [{"code": 1}])

            class Unserializable:
                pass

            with self.assertRaises(TypeError):
                write_json_atomic(path, [Unserializable()])
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), [{"code": 1}])   # previous content survived
            self.assertEqual(os.listdir(d), ["catalog.json"])    # no .tmp left behind

    def test_non_ascii_survives_the_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            write_json_atomic(path, [{"name": "Ka-Rae-oke — Tagalog · 日本語"}])
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)[0]["name"], "Ka-Rae-oke — Tagalog · 日本語")


if __name__ == "__main__":
    unittest.main()
