#!/usr/bin/env python3
"""
test_pack_my_songs.py — tools/pack.py my-songs, Pack my songs (step M8 of song packs, C3).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

A data folder in a temporary directory whose data/songs/ is sample_library.pack_source() (every
kind and lyrics format, names in NFD / NFC / with a control character, files a walk skips).
song_facts.file_facts is a stand-in that records its calls.

  * the pack: song_packs/<date>-my-songs.zip, manifest songbook "MY", facts from file_facts for
    every song, verified byte for byte (pack.verify against the moved originals);
  * the originals: ONE rename of data/songs/ into .trash/<date>/songs (the same folder, inode and
    all, hidden files too), then an empty data/songs/; -2 / -3 names when a pack or a trash
    folder of that name is taken;
  * ids stay kind + filename, and the catalog reads the packed files as the same songs;
  * refusals, an empty songs/, a failed verify, a crash while writing, a move that fails, facts
    that fail: nothing written, nothing moved; the result's paths are relative to the data folder;
  * the review answers (M9): the pack carries the rows of data/review-answers.csv naming its
    files, every row by names and every row naming no file; the file itself stays as it is;
    answers that cannot be read: nothing written, nothing moved;
  * the command line.
"""

import contextlib
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import pack_build  # noqa: E402
import sample_library as sl  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_facts  # noqa: E402
import song_files as sf  # noqa: E402
import song_index as si  # noqa: E402
import test_pack_answers as tpa  # noqa: E402  (M9: the review-answers helpers)
from test_song_catalog import fake_group  # noqa: E402


def setUpModule():
    """pack.py's default data folder (its command line, and the calls that name none) is a folder
    holding only the sample songbooks.json."""
    global _env
    _env = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": sl.songbooks_data_dir()})
    _env.start()


def tearDownModule():
    _env.stop()


DATE = "2026-11-29"
PACK = DATE + "-my-songs.zip"
RESULT_KEYS = ["ok", "pack", "songs", "trash", "error", "reasons"]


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


def tree(root) -> dict:
    """{relative path: sha1} of every file under root (hidden ones too); {} when root is missing."""
    out = {}
    for folder, _dirs, files in os.walk(root):
        for f in files:
            path = os.path.join(folder, f)
            with open(path, "rb") as fh:
                out[os.path.relpath(path, root)] = hashlib.sha1(fh.read()).hexdigest()
    return out


def listing(path) -> list:
    return sorted(os.listdir(path)) if os.path.isdir(path) else None


class MySongsCase(unittest.TestCase):
    def setUp(self):
        self.data = os.path.join(temp_dir(self), "data")
        self.songs = os.path.join(self.data, si.SONGS_DIR)
        self.packs = os.path.join(self.data, si.PACK_DIR)
        os.makedirs(self.packs)
        self.made = sl.pack_source(self.songs)
        self.calls = []
        p = mock.patch.object(song_facts, "file_facts", side_effect=self.fake_facts)
        p.start()
        self.addCleanup(p.stop)

    def fake_facts(self, read, size, kind, filename, *, lyrics_read=None, lyrics_size=None,
                   lyrics_name=None):
        """file_facts stand-in: records the call; the content hash as pack.py computes it."""
        data = read(0, size)
        lyrics = lyrics_read(0, lyrics_size) if lyrics_read is not None else None
        self.calls.append({"filename": filename, "kind": kind, "size": size, "data": data,
                           "lyrics_name": lyrics_name, "lyrics": lyrics})
        found = {"length_s": 12.5, "health": "ok", "content_hash": pack.content_hash(data, kind)}
        if kind == "midi" or lyrics is not None:
            found["lyric_lines"] = 3
        return found

    def run_my_songs(self, **kw):
        kw.setdefault("date", DATE)
        out = io.StringIO()
        code, result = pack.my_songs(self.data, out_stream=out, **kw)
        self.assertEqual(list(result), RESULT_KEYS)
        return code, result, out.getvalue()

    def song_names(self):
        return sorted(s["filename"] for s in pack._library([self.songs]).songs)

    def assert_nothing_done(self, songs_before, packs_before):
        self.assertEqual(tree(self.songs), songs_before, "the originals are where they were")
        self.assertEqual(listing(self.packs), packs_before, "no pack, no temp file")
        self.assertFalse(os.path.exists(os.path.join(self.data, pack.TRASH_DIR)), "no trash")


# ---------------------------------------------------------------- the pack and the move


class TestPackMySongs(MySongsCase):
    def test_packs_verifies_then_moves_the_originals(self):
        songs = self.song_names()
        originals = tree(self.songs)
        self.assertIn(".DS_Store", originals)
        self.assertIn("karaeoke-pack.json", originals)
        inode = os.stat(self.songs).st_ino
        with mock.patch.object(pack.os, "rename", wraps=os.rename) as rename:
            code, result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        trash = os.path.join(self.data, pack.TRASH_DIR, DATE, si.SONGS_DIR)
        self.assertEqual(result, {"ok": True, "pack": PACK, "songs": len(songs),
                                  "trash": os.path.join(pack.TRASH_DIR, DATE, si.SONGS_DIR),
                                  "error": None, "reasons": []})
        rename.assert_called_once_with(self.songs, trash)
        self.assertEqual(os.stat(trash).st_ino, inode, "one rename of the whole folder, not a copy")
        self.assertEqual(tree(trash), originals, "every original, hidden ones too, byte for byte")
        self.assertEqual(listing(self.songs), [], "an empty data/songs/ again")
        self.assertEqual(listing(self.packs), [PACK])

        zpath = os.path.join(self.packs, PACK)
        with zipfile.ZipFile(zpath) as zf:
            doc = json.loads(zf.read(pack.MANIFEST))
            names = sorted(si._entry_name(i) for i in zf.infolist())
        self.assertEqual((doc["id"], doc["title"], doc["version"], doc["songbook"]),
                         (DATE + "-my-songs", "My songs", DATE, "MY"))
        self.assertEqual(sorted(r["filename"] for r in doc["files"]), songs)
        self.assertEqual(names, sorted([pack.MANIFEST] + list(self.made["files"])))
        for row in doc["files"]:
            self.assertEqual((row["length_s"], row["health"]), (12.5, "ok"), row["filename"])
        self.assertEqual(pack.verify([zpath], [trash], out_stream=io.StringIO()), 0,
                         "the pack equals the moved originals byte for byte")
        self.assertIn("packed %d songs" % len(songs), text)

    def test_facts_from_file_facts_for_every_song(self):
        lib = pack._library([self.songs])
        code, _result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        self.assertEqual(sorted(c["filename"] for c in self.calls),
                         sorted(s["filename"] for s in lib.songs), "once per song")
        by_name = {c["filename"]: c for c in self.calls}
        for s in lib.songs:
            call = by_name[s["filename"]]
            self.assertEqual(call["kind"], s["kind"])
            self.assertEqual(call["data"], self.made["files"][s["filename"]], "the file's real bytes")
            self.assertEqual(call["lyrics_name"], s["lyrics"])
            if s["lyrics"]:
                self.assertEqual(call["lyrics"], self.made["files"][s["lyrics"]])
        with zipfile.ZipFile(os.path.join(self.packs, PACK)) as zf:
            rows = {r["filename"]: r for r in json.loads(zf.read(pack.MANIFEST))["files"]}
        self.assertEqual(rows[sl.SHARED_LYRICS + ".mp3"]["lyric_lines"], 3)
        self.assertNotIn("lyric_lines", rows["Ogg Artist - No Lyrics.ogg"])
        self.assertEqual(rows[sl.RAW_DEFLATED_MID]["content_hash"],
                         pack.content_hash(self.made["files"][sl.RAW_DEFLATED_MID], "midi"))
        self.assertNotIn("changed since", text, "file_facts' hash = pack.py's: no hash warning")
        self.assertNotIn("masterlist", text, "my-songs facts come from the files, not a masterlist")
        self.assertIn("facts: read from the files for", text)

    def test_values_a_manifest_cannot_hold_are_left_out(self):
        bad = {"length_s": math.nan, "lyric_lines": True, "health": "great", "content_hash": 5}
        with mock.patch.object(song_facts, "file_facts", return_value=bad):
            code, _result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        with zipfile.ZipFile(os.path.join(self.packs, PACK)) as zf:
            rows = json.loads(zf.read(pack.MANIFEST))["files"]
        for row in rows:
            self.assertEqual(set(row) - {"lyrics"}, {"filename", "kind", "content_hash"}, row)
            self.assertRegex(row["content_hash"], r"^[0-9a-f]{12}$", "computed by the build")

    def test_ids_stay_kind_and_filename(self):
        with mock.patch.object(sc.song_groups, "group", side_effect=fake_group):
            before = sc.build(self.data)
            code, _result, text = self.run_my_songs()
            self.assertEqual(code, 0, text)
            after = sc.build(self.data)

        def ids(doc):
            return sorted((f["kind"], sf.norm_name(f["filename"]), f.get("lyrics"), f["source"])
                          for f in doc["files"])
        self.assertEqual(ids(after), ids(before), "same kinds, names, lyrics and songbooks")
        self.assertEqual({before["sources"][f["from"]]["path"] for f in before["files"]}, {"songs"})
        self.assertEqual({after["sources"][f["from"]]["path"] for f in after["files"]},
                         {si.PACK_DIR + "/" + PACK})
        self.assertIn("MY", {f["source"] for f in after["files"]},
                      "an untagged packed file keeps songbook MY (the manifest's)")

    def test_names_taken_get_2_and_3(self):
        write(self.packs, PACK, b"an older pack")
        os.makedirs(os.path.join(self.data, pack.TRASH_DIR, DATE, si.SONGS_DIR))
        code, result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        self.assertEqual((result["pack"], result["trash"]),
                         (DATE + "-my-songs-2.zip",
                          os.path.join(pack.TRASH_DIR, DATE, si.SONGS_DIR + "-2")))
        sl.pack_source(self.songs)
        code, result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        self.assertEqual((result["pack"], result["trash"]),
                         (DATE + "-my-songs-3.zip",
                          os.path.join(pack.TRASH_DIR, DATE, si.SONGS_DIR + "-3")))

    def test_a_part_or_a_temp_file_of_a_name_takes_it(self):
        for taken in (DATE + "-my-songs-1.zip", "." + PACK + ".part"):
            folder = os.path.join(temp_dir(self), "packs")
            write(folder, taken, b"x")
            self.assertEqual(pack._free_stem(folder, DATE), DATE + "-my-songs-2", taken)
        folder = os.path.join(temp_dir(self), "packs")
        write(folder, DATE + "-my-songs-2.zip", b"x")
        self.assertEqual(pack._free_stem(folder, DATE), DATE + "-my-songs-3",
                         "a part name of the plain stem: never write next to it")
        self.assertEqual(pack._free_stem(os.path.join(folder, "missing"), DATE), DATE + "-my-songs")

    def test_the_pack_folder_is_made_when_missing(self):
        shutil.rmtree(self.packs)
        code, result, text = self.run_my_songs()
        self.assertEqual((code, result["pack"]), (0, PACK), text)


# ---------------------------------------------------------------- nothing written, nothing moved


class TestNothingDone(MySongsCase):
    def assert_refused(self, reasons_have, error=None):
        songs, packs = tree(self.songs), listing(self.packs)
        code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertFalse(result["ok"])
        self.assertEqual((result["pack"], result["trash"], result["songs"]), (None, None, 0))
        if error is not None:
            self.assertEqual(result["error"], error)
        for line in reasons_have:
            self.assertIn(line, result["reasons"])
        for line in result["reasons"] + [result["error"]]:
            self.assertNotIn(self.data, line, "paths relative to the data folder")
        self.assert_nothing_done(songs, packs)
        return result

    def test_build_refusals(self):
        write(self.songs, "Lonely - Lyrics.lrc", sl.LRC_BYTES)
        write(self.songs, "sub/" + sl.SHARED_LYRICS + ".mp3", sl.MP3_BYTES + b"again")
        write(self.songs, "sub/Ben&Ben - Leaves.kar", sl.MIDI_BYTES)
        result = self.assert_refused([
            "%s: songs/Lonely - Lyrics.lrc: %s" % (pack.R_UNUSED, sf.NOTICE_LYRICS_ALONE),
        ], "refused (nothing written, nothing moved)")
        reasons = "\n".join(result["reasons"])
        self.assertIn(pack.R_SAME_NAME + ": " + sl.SHARED_LYRICS + ".mp3", reasons)
        self.assertIn(pack.R_SHARED_STEM + ": Ben&Ben - Leaves", reasons)
        self.assertEqual(self.calls, [], "no facts are read for a refused pack")

    def test_no_songs_to_pack(self):
        for name in os.listdir(self.songs):
            path = os.path.join(self.songs, name)
            if not name.startswith(".") and name.lower() not in sf.IGNORE_NAMES \
                    and name != pack.MANIFEST:
                os.remove(path)
        self.assertEqual(pack.songs_to_pack(self.data), 0)
        self.assert_refused([], pack.NOTHING_TO_PACK)
        write(self.songs, "Lonely - Lyrics.lrc", sl.LRC_BYTES)
        self.assert_refused(["%s: songs/Lonely - Lyrics.lrc: %s" % (pack.R_UNUSED, sf.NOTICE_LYRICS_ALONE)],
                            pack.NOTHING_TO_PACK)
        shutil.rmtree(self.songs)
        self.assertEqual(pack.songs_to_pack(self.data), 0)
        code, result, _text = self.run_my_songs()
        self.assertEqual((code, result["error"]), (1, pack.NOTHING_TO_PACK))
        self.assertEqual(listing(self.packs), [])

    def test_a_failed_verify_moves_nothing_and_leaves_no_pack(self):
        songs, packs = tree(self.songs), listing(self.packs)
        with mock.patch.object(pack_build, "_check_zips",
                               return_value=([(pack.V_BYTES, ["x ≠ y"])], {})):
            code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertIn("differs", result["error"])
        self.assertIn(pack.V_BYTES + ": x ≠ y", result["reasons"])
        self.assert_nothing_done(songs, packs)

    def test_a_crash_while_writing_moves_nothing_and_leaves_no_pack(self):
        songs, packs = tree(self.songs), listing(self.packs)
        with mock.patch.object(pack.os, "replace", side_effect=OSError("disk full")):
            code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertIn("disk full", result["error"])
        self.assert_nothing_done(songs, packs)

    def test_a_move_that_fails_removes_the_pack(self):
        songs, packs = tree(self.songs), listing(self.packs)
        with mock.patch.object(pack.os, "rename", side_effect=OSError(18, "Cross-device link")):
            code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertIn("could not be moved", result["error"])
        self.assertIn("the pack was removed, nothing changed", result["error"])
        self.assert_nothing_done(songs, packs)

    def test_facts_that_cannot_be_read(self):
        songs, packs = tree(self.songs), listing(self.packs)
        with mock.patch.object(song_facts, "file_facts", side_effect=OSError("gone")):
            code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertIn("gone", result["error"])
        self.assert_nothing_done(songs, packs)

    def test_bad_usage(self):
        for date in ("29-11-2026", "2026-02-30", "today"):
            code, result, _text = self.run_my_songs(date=date)
            self.assertEqual((code, result["ok"]), (2, False), date)
        code, result = pack.my_songs(os.path.join(self.data, "missing"), date=DATE,
                                     out_stream=io.StringIO())
        self.assertEqual(code, 2)
        self.assertEqual(listing(self.packs), [])


# ---------------------------------------------------------------- the review answers (M9)


class TestAnswers(MySongsCase):
    def write_answers(self, rows, **kw):
        path = os.path.join(self.data, sc.ANSWERS_NAME)
        return path, tpa.write_answers(path, rows, **kw)

    def test_the_pack_carries_the_answers_naming_its_files(self):
        rows = [tpa.answer("RA00001", "names", a="Ben&Ben", b="Ben & Ben"),
                tpa.answer("RA00002", "files", ["Ben&Ben - Leaves.mp3"], ["Elsewhere - Song.mp3"]),
                tpa.answer("RA00003", "files", ["Elsewhere - Song.mp3"]),
                tpa.answer("RA00004", "files", (), [sl.SHARED_LYRICS + ".lrc"]),
                tpa.answer("RA00005", "files")]
        path, data = self.write_answers(rows)
        code, result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        zpath = os.path.join(self.packs, PACK)
        carried = tpa.answers_in(zpath)
        self.assertEqual(carried, tpa.csv_bytes([rows[0], rows[1], rows[3], rows[4]]))
        with zipfile.ZipFile(zpath) as zf:
            doc = json.loads(zf.read(pack.MANIFEST))
        self.assertEqual(doc["answers"], 4)
        self.assertEqual(list(doc)[-2:], ["answers", "files"])
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), data, "data/review-answers.csv is left as it is")
        self.assertNotIn(sc.ANSWERS_NAME, tree(os.path.join(self.data, pack.TRASH_DIR)))
        self.assertIn("4 answers (1 by names · 3 by files)", text)
        self.assertEqual(pack.verify([zpath], [os.path.join(self.data, result["trash"])],
                                     out_stream=io.StringIO()), 0)

    def test_no_review_answers_no_answers_entry(self):
        code, _result, text = self.run_my_songs()
        self.assertEqual(code, 0, text)
        zpath = os.path.join(self.packs, PACK)
        self.assertIsNone(tpa.answers_in(zpath))
        with zipfile.ZipFile(zpath) as zf:
            self.assertNotIn("answers", json.loads(zf.read(pack.MANIFEST)))

    def test_answers_that_cannot_be_read(self):
        path, data = self.write_answers([tpa.answer("RA1", "names")],
                                        header=[c for c in tpa.HEADER if c != "Keyed by"])
        songs, packs = tree(self.songs), listing(self.packs)
        code, result, text = self.run_my_songs()
        self.assertEqual(code, 1, text)
        self.assertIn('no "Keyed by" column', result["error"])
        self.assertIn("nothing written, nothing moved", result["error"])
        self.assertNotIn(self.data, result["error"], "paths relative to the data folder")
        self.assertEqual(self.calls, [], "no facts are read")
        self.assert_nothing_done(songs, packs)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), data)


# ---------------------------------------------------------------- the command line


class TestCommandLine(MySongsCase):
    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = pack.main(list(argv))
        return code, out.getvalue()

    def test_my_songs(self):
        code, text = self.run_main("my-songs", "--data", self.data, "--date", DATE)
        self.assertEqual(code, 0, text)
        self.assertEqual(listing(self.packs), [PACK])
        self.assertIn("the originals are in " + os.path.join(self.data, pack.TRASH_DIR, DATE, "songs"), text)
        code, text = self.run_main("my-songs", "--data", self.data, "--date", DATE)
        self.assertEqual(code, 1, "the new data/songs/ is empty")
        self.assertIn(pack.NOTHING_TO_PACK, text)
        self.assertEqual(self.run_main("my-songs", "--data", self.data, "--date", "soon")[0], 2)

    def test_the_default_data_folder(self):
        with mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": self.data}):
            code, text = self.run_main("my-songs", "--date", DATE)
        self.assertEqual(code, 0, text)
        self.assertEqual(listing(self.packs), [PACK])

    def test_songs_to_pack(self):
        self.assertEqual(pack.songs_to_pack(self.data), len(pack._library([self.songs]).songs))
        self.assertEqual(pack.songs_to_pack(os.path.join(self.data, "missing")), 0)


if __name__ == "__main__":
    unittest.main()
