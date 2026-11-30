#!/usr/bin/env python3
"""
test_rebuild.py — tools/rebuild.py, the offline "Rebuild" command.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)

import rebuild  # noqa: E402
import sample_library  # noqa: E402


class RebuildTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = self._tmp.name
        sample_library.build_data_dir(self.data)

    def test_run_writes_the_catalog_and_summarises(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(rebuild.run(self.data, out, err), 0)
        path = os.path.join(self.data, "song-catalog.json")
        self.assertTrue(os.path.isfile(path))
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        text = out.getvalue()
        self.assertIn("song catalog: %d files," % len(doc["files"]), text)
        last = text.splitlines()[-1]
        for word in ("song", "artist", "problem"):
            self.assertRegex(last, r"\b(\d+|no) %ss?\b" % word)
        self.assertEqual(err.getvalue(), "")

    def test_summary_counts_are_singular_for_one(self):
        doc = {"files": ["a"], "songs": ["s"], "artists": ["x", "y"], "notices": [{"level": "problem"}, {"level": "note"}]}
        self.assertEqual(rebuild.summary_line(doc, 0.04), "song catalog: 1 file, 1 song, 2 artists, 1 problem (0.0 s)")
        self.assertEqual(rebuild.summary_line({"files": []}, 1.0), "song catalog: 0 files, no songs, no artists, 0 problems (1.0 s)")

    def test_missing_data_dir_exits_2(self):
        err = io.StringIO()
        self.assertEqual(rebuild.run(os.path.join(self.data, "nope"), io.StringIO(), err), 2)
        self.assertIn("not a directory", err.getvalue())

    def test_a_failing_build_exits_1(self):
        real = rebuild.song_catalog.build

        def boom(*a, **k):
            raise RuntimeError("disk full")

        rebuild.song_catalog.build = boom
        self.addCleanup(setattr, rebuild.song_catalog, "build", real)
        err = io.StringIO()
        self.assertEqual(rebuild.run(self.data, io.StringIO(), err), 1)
        self.assertIn("disk full", err.getvalue())

    def test_default_data_dir_follows_the_environment(self):
        old = os.environ.get("KARAEOKE_DATA_DIR")
        self.addCleanup(lambda: os.environ.pop("KARAEOKE_DATA_DIR", None) if old is None
                        else os.environ.__setitem__("KARAEOKE_DATA_DIR", old))
        os.environ["KARAEOKE_DATA_DIR"] = self.data
        self.assertEqual(rebuild.default_data_dir(), os.path.abspath(self.data))

    def test_command_line_with_data_flag(self):
        env = dict(os.environ)
        env.pop("KARAEOKE_DATA_DIR", None)
        proc = subprocess.run([sys.executable, os.path.join(TOOLS, "rebuild.py"), "--data", self.data],
                              capture_output=True, text=True, env=env, cwd=self._tmp.name)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("song catalog:", proc.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.data, "song-catalog.json")))

    def test_imports_neither_serve_nor_pack(self):
        with open(os.path.join(TOOLS, "rebuild.py"), encoding="utf-8") as fh:
            src = fh.read()
        for bad in ("import serve", "import pack", "from serve", "from pack"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
