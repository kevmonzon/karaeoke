#!/usr/bin/env python3
"""
test_pack.py — tools/pack.py (step M6 of song packs): build, verify and export song packs.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

On sample_library.pack_source() folders and small hand-made ones, in temporary directories:

  * compression per kind, names byte-exact (NFD, NFC non-ASCII, a control character), entry dates;
  * the manifest: keys and their order, rows in filename order, song_catalog._manifest_facts;
  * a built pack read by song_index.SongIndex (no problem notices) and by song_catalog.build(),
    which sees the same files as when the same folder is data/songs/;
  * every refusal writes nothing; --songbook keeps a song's lyrics with it;
  * parts: by bytes and by entries, no song spanning parts, -1/-2/-3 names, part/parts;
  * writing: the hidden temp file, gone after success and after a failure; --force; --dry-run;
  * facts from a masterlist CSV; content_hash (raw-deflated MIDI = the hash of its inflated bytes);
  * verify: a changed byte, a missing source file, an extra source song, a renamed entry;
  * export: the columns and one row per song;
  * --answers (M9): karaeoke-answers.csv after the song list, the rows each pack or part carries
    (by names, by its song or lyrics files, naming no file), the manifest's "answers", the part
    plan counting them, refusals; verify / export never read it as a song, verify reports a
    malformed or miscounted one; song_index reads it.
"""

import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import pack_build  # noqa: E402
import sample_library as sl  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_files as sf  # noqa: E402
import song_index as si  # noqa: E402
import test_pack_answers as tpa  # noqa: E402  (M9: the review-answers helpers)


def setUpModule():
    """pack.py's default data folder (its command line, and the calls that name none) is a folder
    holding only the sample songbooks.json."""
    global _env
    _env = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": sl.songbooks_data_dir()})
    _env.start()


def tearDownModule():
    _env.stop()



VERSION = "2026-11-29"
MANIFEST_KEYS = ["format", "id", "title", "version", "songbook", "part", "parts", "made_by", "files"]
ROW_KEYS = ["filename", "kind", "lyrics", "content_hash", "length_s", "lyric_lines", "health",
            "language"]


# ---------------------------------------------------------------- helpers

def temp_dir(test) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


def write(folder, name, data, mtime=None) -> str:
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def read(path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def overwrite(path, data) -> None:
    with open(path, "wb") as fh:
        fh.write(data)


def build(sources, out, **kw):
    """(exit code, report text) of pack.build with a pinned version."""
    kw.setdefault("version", VERSION)
    buf = io.StringIO()
    code = pack.build(sources if isinstance(sources, list) else [sources], out, out_stream=buf, **kw)
    return code, buf.getvalue()


def verify(zips, against, **kw):
    buf = io.StringIO()
    code = pack.verify(zips if isinstance(zips, list) else [zips],
                       against if isinstance(against, list) else [against], out_stream=buf, **kw)
    return code, buf.getvalue()


def entry_names(path) -> list:
    with zipfile.ZipFile(path) as zf:
        return [si._entry_name(i) for i in zf.infolist()]


def manifest_of(path) -> dict:
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read(pack.MANIFEST).decode("utf-8"))


def sha12(data) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


def mp3(tag: str, size: int = 0) -> bytes:
    """Distinct MP3-ish bytes, padded to `size` with non-repeating filler when given."""
    data = sl.MP3_BYTES + tag.encode("utf-8")
    if size > len(data):
        data += hashlib.sha256(tag.encode("utf-8")).digest() * ((size - len(data)) // 32 + 1)
        data = data[:size]
    return data


def central_names(path) -> list:
    """(raw name bytes, UTF-8 flag) of every central-directory record, read byte by byte."""
    data = read(path)
    end = data.rfind(b"PK\x05\x06")
    count, _size, offset = struct.unpack_from("<HII", data, end + 10)
    out = []
    for _ in range(count):
        flags = struct.unpack_from("<H", data, offset + 8)[0]
        n, m, k = struct.unpack_from("<HHH", data, offset + 28)
        out.append((data[offset + 46:offset + 46 + n], bool(flags & 0x800)))
        offset += 46 + n + m + k
    return out


def masterlist(path, rows, columns=("row", "filename", "length_s", "lyric_lines", "health",
                                    "language_guess", "content_hash")):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(columns)
        for r in rows:
            w.writerow([r.get(c, "") for c in columns])
    return path


class PackCase(unittest.TestCase):
    """A temp dir with src/ (sample_library.pack_source) and out/."""

    def setUp(self):
        self.root = temp_dir(self)
        self.src = os.path.join(self.root, "src")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)
        self.sample = sl.pack_source(self.src)

    def packed(self, **kw):
        path = os.path.join(self.out, "2026-11-29-sample.zip")
        code, report = build(self.src, path, **kw)
        self.assertEqual(code, 0, report)
        return path, report


# ---------------------------------------------------------------- content_hash and facts

class TestContentHash(unittest.TestCase):
    def test_raw_deflated_midi_hashes_as_its_inflated_bytes(self):
        midi = sl.midi_with_text("hash me " * 8)
        raw = sl.raw_deflate(midi)
        self.assertFalse(raw.startswith(b"MThd"))
        self.assertEqual(pack.content_hash(raw, "midi"), sha12(midi))
        self.assertEqual(pack.content_hash(midi, "midi"), sha12(midi))

    def test_other_kinds_and_undecodable_midi_hash_as_is(self):
        raw = sl.raw_deflate(sl.midi_with_text("x"))
        self.assertEqual(pack.content_hash(raw, "audio"), sha12(raw), "only MIDI is inflated")
        self.assertEqual(pack.content_hash(sl.MP3_BYTES, "audio"), sha12(sl.MP3_BYTES))
        junk = b"RIFF\x00\x01\x02 not deflate"
        self.assertEqual(pack.content_hash(junk, "midi"), sha12(junk))
        self.assertRegex(pack.content_hash(b"", "video"), r"^[0-9a-f]{12}$")


class TestReadFacts(unittest.TestCase):
    def test_columns_bom_empty_and_unreadable_values(self):
        root = temp_dir(self)
        nfc = "Beyoncé - Café.mp3"
        path = masterlist(os.path.join(root, "ml.csv"), [
            {"filename": "A.kar", "length_s": "195.6", "lyric_lines": "64", "health": "ok",
             "language_guess": "English", "content_hash": "a35b61d0c0de"},
            {"filename": "B.kar", "length_s": "", "lyric_lines": "x", "health": "fine",
             "language_guess": "", "content_hash": ""},
            {"filename": nfc, "length_s": "nan", "lyric_lines": "-3", "health": "check"},
            {"filename": "A.kar", "length_s": "1.0"},                     # a second row: ignored
        ])
        facts, left_out, rows = pack._read_facts(path)
        self.assertEqual(rows, 4)
        self.assertEqual(pack.read_facts(path), facts)
        self.assertEqual(facts["A.kar"], {"length_s": 195.6, "lyric_lines": 64, "health": "ok",
                                          "language": "English", "content_hash": "a35b61d0c0de"})
        self.assertEqual(list(facts["A.kar"]), ["length_s", "lyric_lines", "health", "language",
                                                "content_hash"])
        self.assertEqual(facts["B.kar"], {})
        self.assertEqual(sorted(left_out["B.kar"]), [
            ("content_hash", "empty"), ("health", "unreadable"), ("language_guess", "empty"),
            ("length_s", "empty"), ("lyric_lines", "unreadable")])
        self.assertEqual(facts[sf.norm_name(nfc)], {"health": "check"})

    def test_a_file_without_a_filename_column_is_bad_input(self):
        root = temp_dir(self)
        bad = masterlist(os.path.join(root, "bad.csv"), [{"name": "x"}], columns=("name",))
        with self.assertRaises(pack._InputError):
            pack._read_facts(bad)
        src = os.path.join(root, "src")
        write(src, "A - B.kar", sl.MIDI_BYTES)
        code, report = build(src, os.path.join(root, "p.zip"), facts=bad)
        self.assertEqual(code, 2, report)
        self.assertFalse(os.path.exists(os.path.join(root, "p.zip")))


# ---------------------------------------------------------------- a built pack

class TestBuiltPack(PackCase):
    def test_compression_per_kind(self):
        path, _ = self.packed()
        with zipfile.ZipFile(path) as zf:
            methods = {si._entry_name(i): i.compress_type for i in zf.infolist()}
        self.assertEqual(methods.pop(pack.MANIFEST), zipfile.ZIP_DEFLATED)
        self.assertEqual(set(methods), set(self.sample["files"]))
        for name, method in methods.items():
            ext = os.path.splitext(name)[1].lower()
            want = zipfile.ZIP_DEFLATED if ext in pack.DEFLATED_EXTS else zipfile.ZIP_STORED
            self.assertEqual(method, want, name)
        exts = {os.path.splitext(n)[1].lower() for n in methods}
        for ext in (".mid", ".midi", ".kar", ".lrc", ".vtt", ".srt", ".txt", ".mp3", ".ogg",
                    ".mp4", ".mov", ".webm"):
            self.assertIn(ext, exts, "the sample covers every kind")

    def test_entries_in_filename_order_manifest_first_bytes_unchanged(self):
        path, _ = self.packed()
        names = entry_names(path)
        self.assertEqual(names[0], pack.MANIFEST)
        self.assertEqual(names[1:], sorted(self.sample["files"]))
        with zipfile.ZipFile(path) as zf:
            for name, data in self.sample["files"].items():
                self.assertEqual(zf.read(name), data, name)

    def test_names_are_byte_exact(self):
        path, _ = self.packed()
        on_disk = set(os.listdir(self.src)) - set(self.sample["skipped"])
        self.assertIn(sl.NFD_MP3, on_disk, "APFS and ext4 keep an NFD name as written")
        self.assertNotEqual(sl.NFD_MP3, sf.norm_name(sl.NFD_MP3))
        self.assertEqual(set(entry_names(path)) - {pack.MANIFEST}, on_disk)
        raw = dict(central_names(path))
        for name in (sl.NFD_MP3, sl.NFC_KAR, sl.CTRL_MP3):
            self.assertIn(name, entry_names(path))
            self.assertIn(name.encode("utf-8"), raw, name)
            self.assertTrue(raw[name.encode("utf-8")], "non-ASCII names carry the UTF-8 flag")
        self.assertFalse(raw[b"Ben&Ben - Leaves.mp3"])

    def test_manifest_shape_and_order(self):
        path, _ = self.packed()
        doc = manifest_of(path)
        self.assertEqual(list(doc), ["format", "id", "title", "version", "part", "made_by", "files"])
        self.assertEqual(doc["format"], 1)
        self.assertEqual((doc["id"], doc["title"], doc["version"]),
                         ("2026-11-29-sample", "2026-11-29-sample", VERSION))
        self.assertEqual(doc["part"], 1)
        self.assertEqual(doc["made_by"], "tools/pack.py")
        songs, _ = sf.pair_files(list(self.sample["files"]), [sl.NO_PICTURE_MP4])
        self.assertEqual([r["filename"] for r in doc["files"]], [s["filename"] for s in songs])
        for row, song in zip(doc["files"], songs):
            self.assertEqual(row["kind"], song["kind"])
            self.assertEqual(row.get("lyrics"), song["lyrics"])
            keys = [k for k in ROW_KEYS if k in row]
            self.assertEqual(list(row), keys, "row keys in the contract's order")
            self.assertNotIn("folder", row)
            self.assertRegex(row["content_hash"], r"^[0-9a-f]{12}$")
        self.assertTrue(sc._manifest_facts(doc))
        with zipfile.ZipFile(path) as zf:
            raw = zf.read(pack.MANIFEST)
        self.assertNotIn(b"\\u", raw, "ensure_ascii=False: names as UTF-8")

    def test_manifest_with_every_key(self):
        path = os.path.join(self.out, "x.zip")
        with mock.patch.object(pack_build, "MAX_ENTRIES", 2):                 # one song per part
            code, report = build(self.src, path, songbook="SBA", pack_id="sba-pack",
                                 title="SBA Pack")
        self.assertEqual(code, 0, report)
        self.assertFalse(os.path.exists(path))
        for n in (1, 2):
            doc = manifest_of(os.path.join(self.out, "x-%d.zip" % n))
            self.assertEqual(list(doc), MANIFEST_KEYS)
            self.assertEqual((doc["id"], doc["title"], doc["songbook"], doc["part"], doc["parts"]),
                             ("sba-pack", "SBA Pack", "SBA", n, 2))

    def test_content_hash_of_every_song(self):
        path, _ = self.packed()
        rows = {r["filename"]: r for r in manifest_of(path)["files"]}
        files = self.sample["files"]
        raw = files[sl.RAW_DEFLATED_MID]
        self.assertFalse(raw.startswith(b"MThd"))
        self.assertEqual(rows[sl.RAW_DEFLATED_MID]["content_hash"], sha12(zlib.decompress(raw, -15)))
        for name, row in rows.items():
            if name != sl.RAW_DEFLATED_MID:
                self.assertEqual(row["content_hash"], sha12(files[name]), name)

    def test_entry_dates(self):
        mtime = sl.PACK_SOURCE_MTIME
        os.utime(os.path.join(self.src, "Ben&Ben - Leaves.lrc"), (0, 0))
        os.utime(os.path.join(self.src, "Ben&Ben - Leaves.mp3"), (7258118400, 7258118400))  # 2200
        path, _ = self.packed()
        with zipfile.ZipFile(path) as zf:
            dates = {si._entry_name(i): i.date_time for i in zf.infolist()}
        self.assertEqual(dates.pop(pack.MANIFEST), (2026, 11, 29, 0, 0, 0))
        self.assertEqual(dates.pop("Ben&Ben - Leaves.lrc"), (1980, 1, 1, 0, 0, 0))
        self.assertEqual(dates.pop("Ben&Ben - Leaves.mp3"), (2107, 12, 31, 23, 59, 58))
        for name, dt in dates.items():
            self.assertEqual(dt, time.localtime(mtime)[:6], name)

    def test_two_builds_are_byte_for_byte_the_same(self):
        first, _ = self.packed()
        data = read(first)
        second = os.path.join(self.out, "again.zip")
        code, report = build(self.src, second, pack_id="2026-11-29-sample")
        self.assertEqual(code, 0, report)
        self.assertEqual(read(second), data)

    def test_song_index_reads_it_with_no_problems(self):
        data_dir = os.path.join(self.root, "data")
        os.makedirs(os.path.join(data_dir, si.PACK_DIR))
        code, report = build(self.src, os.path.join(data_dir, si.PACK_DIR, "p.zip"))
        self.assertEqual(code, 0, report)
        index = si.SongIndex(data_dir).scan()
        self.assertEqual(index.notices, [])
        self.assertEqual({e.filename for e in index.entries()}, set(self.sample["files"]))
        for name, data in self.sample["files"].items():
            entry = index.lookup(name)
            self.assertEqual(entry.folder, "")
            self.assertEqual(index.inflate(entry), data, name)
            self.assertEqual(entry.stored, not name.lower().endswith(pack.DEFLATED_EXTS), name)
        self.assertEqual(index.read_manifest(1), manifest_of(os.path.join(data_dir, si.PACK_DIR,
                                                                          "p.zip")))

    def test_catalog_of_the_pack_is_the_catalog_of_the_folder(self):
        packed_dir = os.path.join(self.root, "packed")
        os.makedirs(os.path.join(packed_dir, si.PACK_DIR))
        code, report = build(self.src, os.path.join(packed_dir, si.PACK_DIR, "p.zip"))
        self.assertEqual(code, 0, report)
        loose_dir = os.path.join(self.root, "loose")
        for name, data in self.sample["files"].items():
            write(os.path.join(loose_dir, si.SONGS_DIR), name, data)

        def files(data_dir):
            doc = sc.build(data_dir, phase2=False)
            problems = [n for n in doc["notices"] if n["level"] == "problem"]
            self.assertEqual(problems, [], data_dir)
            return doc["files"]

        def shape(rows):
            return [(f["kind"], f["filename"], f.get("lyrics"), f.get("flags")) for f in rows]
        in_pack, in_songs = files(packed_dir), files(loose_dir)
        self.assertEqual(shape(in_pack), shape(in_songs))
        self.assertIn(("audio", sl.NO_PICTURE_MP4, "Audio Only - Track.lrc", ["no-picture"]),
                      shape(in_pack))
        rows = {r["filename"]: r for r in manifest_of(os.path.join(packed_dir, si.PACK_DIR,
                                                                   "p.zip"))["files"]}
        for f in in_pack:
            self.assertEqual(f["content_hash"], rows[f["filename"]]["content_hash"],
                             "the catalog joins the manifest's facts")

    def test_walk_skips_hidden_files_and_folders_and_links(self):
        write(os.path.join(self.src, ".hidden"), "Hidden - Song.mp3", mp3("hidden"))
        try:
            os.symlink(os.path.join(self.src, "Ben&Ben - Leaves.mp3"),
                       os.path.join(self.src, "Link - Song.mp3"))
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        path, report = self.packed()
        names = set(entry_names(path))
        self.assertNotIn("Hidden - Song.mp3", names)
        self.assertNotIn("Link - Song.mp3", names)
        for skipped in self.sample["skipped"]:
            self.assertNotIn(skipped, names - {pack.MANIFEST})
        self.assertIn("links not followed", report)

    def test_overlapping_sources_count_each_file_once(self):
        one = os.path.join(self.src, "Ben&Ben - Leaves.mp3")
        path = os.path.join(self.out, "p.zip")
        code, report = build([self.src, self.src, one], path)
        self.assertEqual(code, 0, report)
        self.assertEqual(sorted(entry_names(path)[1:]), sorted(self.sample["files"]))

    def test_report(self):
        _, report = self.packed()
        for text in ("listed: 30 files in 1 folder\n",
                     "selected: 21 songs (midi 6 · audio 12 · video 3) · 30 files (9 lyrics)",
                     "21 songs · 31 entries", "verified: 30 entries", "deflated: 15 files",
                     "stored: 15 files", "time "):
            self.assertIn(text, report)


# ---------------------------------------------------------------- refusals

class TestRefusals(unittest.TestCase):
    def setUp(self):
        self.root = temp_dir(self)
        self.a = os.path.join(self.root, "a")
        self.b = os.path.join(self.root, "b")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)
        write(self.a, "Fine - Song.mp3", mp3("fine"))

    def refused(self, reason, sources=None, **kw):
        """Build, expect exit 1 with `reason` in the report, and nothing written."""
        code, report = build(sources or [self.a, self.b], os.path.join(self.out, "p.zip"), **kw)
        self.assertEqual(code, 1, report)
        self.assertIn("REFUSED (nothing written):", report)
        self.assertIn(reason, report)
        self.assertEqual(os.listdir(self.out), [], "nothing written")
        return report

    def test_the_same_name_in_two_folders(self):
        write(self.b, "Fine - Song.mp3", mp3("other fine"))
        report = self.refused(pack.R_SAME_NAME)
        self.assertIn(os.path.join(self.a, "Fine - Song.mp3"), report)
        self.assertIn(os.path.join(self.b, "Fine - Song.mp3"), report)

    def test_the_same_name_after_norm_name(self):
        write(self.a, sl.NFD_MP3, mp3("nfd"))
        write(self.b, sf.norm_name(sl.NFD_MP3), mp3("nfc"))
        self.refused(pack.R_SAME_NAME)

    def test_a_midi_and_an_audio_song_sharing_a_stem(self):
        # the SBC case: a .mid in kar_raw/, an .mp3 + .lrc in audio_lyrics/. Flat pairing
        # keeps both songs (.lrc beats .mid), so only the stem rule catches it.
        stem = "10002 - Shared Stem - Song - KPOP - SBC"
        write(self.a, stem + ".mid", sl.MIDI_BYTES)
        write(self.b, stem + ".mp3", mp3("tj"))
        write(self.b, stem + ".lrc", sl.LRC_BYTES)
        report = self.refused(pack.R_SHARED_STEM)
        self.assertNotIn(pack.R_PAIRING, report, "the pairing is the same, flat or per folder")
        self.assertIn(os.path.join(self.a, stem + ".mid") + " (midi)", report)
        self.assertIn(os.path.join(self.b, stem + ".mp3") + " (audio)", report)

    def test_a_midi_and_a_video_song_sharing_a_stem(self):
        write(self.a, "Clip - Song.mid", sl.MIDI_BYTES)
        write(self.b, "Clip - Song.mp4", sl.mp4_file(sl.VIDEO_TRACKS))
        self.refused(pack.R_SHARED_STEM)

    def test_flat_pairing_that_differs_from_the_folders(self):
        # a/: an .mp3 with .txt lyrics; b/: an .ogg of the same stem, no lyrics. Flat, the .ogg
        # would take a/'s lyrics. No MIDI, no shared name, no problem in either folder.
        write(self.a, "Pair - Song.mp3", mp3("pair"))
        write(self.a, "Pair - Song.txt", sl.TXT_BYTES)
        write(self.b, "Pair - Song.ogg", sl.OGG_BYTES)
        report = self.refused(pack.R_PAIRING)
        self.assertIn("Pair - Song.ogg — in its folder: audio Pair - Song.ogg · in one pack: audio "
                      "Pair - Song.ogg + Pair - Song.txt", report)
        for other in (pack.R_SAME_NAME, pack.R_SHARED_STEM, pack.R_UNUSED):
            self.assertNotIn(other, report)

    def test_a_lyrics_file_alone(self):
        write(self.b, "Lonely - Lyrics.lrc", sl.LRC_BYTES)
        report = self.refused(pack.R_UNUSED)
        self.assertIn(os.path.join(self.b, "Lonely - Lyrics.lrc") + ": " + sf.NOTICE_LYRICS_ALONE,
                      report)

    def test_a_format_not_supported(self):
        write(self.b, "Old Song - Tape.wma", sl.WMA_BYTES)
        report = self.refused(pack.R_UNUSED)
        self.assertIn(sf.NOTICE_UNSUPPORTED, report)

    def test_a_second_lyrics_file_and_lyrics_beside_a_video(self):
        write(self.b, "Two - Lyrics.mp3", mp3("two"))
        write(self.b, "Two - Lyrics.lrc", sl.LRC_BYTES)
        write(self.b, "Two - Lyrics.txt", sl.TXT_BYTES)
        write(self.b, "Vid - Clip.mp4", sl.mp4_file(sl.VIDEO_TRACKS))
        write(self.b, "Vid - Clip.lrc", sl.LRC_BYTES)
        report = self.refused(pack.R_UNUSED)
        self.assertIn(sf.NOTICE_LYRICS_NOT_USED.format(other="Two - Lyrics.lrc"), report)
        self.assertIn(sf.NOTICE_LYRICS_BESIDE_VIDEO, report)

    def test_an_unsafe_name(self):
        try:
            write(self.b, "Back\\slash - Song.mp3", mp3("bs"))
        except OSError:
            self.skipTest("this file system refuses a backslash in a name")
        report = self.refused(pack.R_UNSAFE)
        self.assertIn(si.NOTICE_UNSAFE_NAME, report)

    def test_a_drive_like_name(self):
        try:
            write(self.b, "C:Drive - Song.mp3", mp3("drive"))
        except OSError:
            self.skipTest("this file system refuses a colon in a name")
        self.refused(pack.R_UNSAFE)

    def test_every_reason_and_at_most_50_names_each(self):
        for i in range(55):
            write(self.b, "Lonely %02d - Lyrics.lrc" % i, sl.LRC_BYTES)
        write(self.b, "Fine - Song.mp3", mp3("dup"))
        report = self.refused(pack.R_UNUSED)
        self.assertIn(pack.R_SAME_NAME, report)
        self.assertIn(pack.R_UNUSED + ": 55", report)
        self.assertIn("… and 5 more", report)
        self.assertEqual(report.count(sf.NOTICE_LYRICS_ALONE), 50)

    def test_a_problem_file_of_another_songbook_is_not_selected(self):
        write(self.a, "00001 - Ok - Song - SBA.kar", sl.MIDI_BYTES)
        write(self.a, "00002 - Lone - Lyrics - SBB.lrc", sl.LRC_BYTES)
        code, report = build(self.a, os.path.join(self.root, "sba.zip"), songbook="SBA")
        self.assertEqual(code, 0, report)
        self.refused(pack.R_UNUSED, sources=[self.a], songbook="SBB")

    def test_nothing_selected(self):
        self.refused(pack.R_EMPTY, sources=[self.a], songbook="SBC")

    def test_an_unreadable_sub_folder(self):
        sub = os.path.join(self.a, "locked")
        write(sub, "X - Y.mp3", mp3("locked"))
        os.chmod(sub, 0)
        self.addCleanup(os.chmod, sub, 0o755)
        try:
            os.listdir(sub)
            self.skipTest("this user reads any folder")
        except PermissionError:
            pass
        self.refused(pack.R_UNREADABLE, sources=[self.a])


class TestBadUsage(unittest.TestCase):
    def setUp(self):
        self.root = temp_dir(self)
        self.src = os.path.join(self.root, "src")
        write(self.src, "A - B.kar", sl.MIDI_BYTES)

    def usage(self, out, **kw):
        code, report = build(self.src, out, **kw)
        self.assertEqual(code, 2, report)
        return report

    def test_bad_outputs_and_options(self):
        self.usage(os.path.join(self.root, "missing", "p.zip"))
        self.usage(os.path.join(self.root, "p.tar"))
        self.usage(os.path.join(self.root, ".hidden.zip"))
        self.usage(os.path.join(self.root, "p.zip"), songbook="sba")
        self.usage(os.path.join(self.root, "p.zip"), split=0)
        self.usage(os.path.join(self.root, "p.zip"), version="29-11-2026")
        self.usage(os.path.join(self.root, "p.zip"), version="2026-02-30")
        code, report = build(os.path.join(self.root, "nope"), os.path.join(self.root, "p.zip"))
        self.assertEqual(code, 2, report)
        self.assertEqual(sorted(os.listdir(self.root)), ["src"])

    def test_the_command_line(self):
        out = os.path.join(self.root, "cli.zip")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pack.main(["build", self.src, "--out", out, "--version", VERSION,
                                        "--split", "1_000_000"]), 0)
            self.assertEqual(pack.main(["verify", out, "--against", self.src]), 0)
            self.assertEqual(pack.main(["export", out, "--out", os.path.join(self.root, "x.csv")]), 0)
            self.assertEqual(pack.main(["build", self.src]), 2)                 # no --out
            self.assertEqual(pack.main(["build", self.src, "--out", out, "--songbook", "XX"]), 2)
            self.assertEqual(pack.main(["build", self.src, "--out", out, "--split", "-5"]), 2)
            self.assertEqual(pack.main([]), 2)
            self.assertEqual(pack.main(["build", self.src, "--out", out]), 1)  # it exists
        self.assertIn("EQUAL", buf.getvalue())


# ---------------------------------------------------------------- --songbook

class TestSongbook(unittest.TestCase):
    def test_a_songs_lyrics_go_with_it(self):
        root = temp_dir(self)
        src = os.path.join(root, "src")
        plat = "00005 - Whitney Houston - I Wanna Dance - SBB"
        write(src, plat + ".mp3", mp3("plat"))
        write(src, plat + ".mid", sl.midi_with_text("sidecar"))          # lyrics, not a song
        write(src, "00009 - Lrc - Song - SBB.mp3", mp3("lrc"))
        write(src, "00009 - Lrc - Song - SBB.lrc", sl.LRC_BYTES)
        write(src, "00001 - Other - Song - SBA.kar", sl.MIDI_BYTES)
        write(src, "Untagged - Song.mp3", mp3("untagged"))
        out = os.path.join(root, "plat.zip")
        code, report = build(src, out, songbook="SBB")
        self.assertEqual(code, 0, report)
        self.assertEqual(entry_names(out)[1:], sorted([
            plat + ".mid", plat + ".mp3", "00009 - Lrc - Song - SBB.lrc",
            "00009 - Lrc - Song - SBB.mp3"]))
        doc = manifest_of(out)
        self.assertEqual(doc["songbook"], "SBB")
        self.assertEqual([(r["filename"], r["kind"], r.get("lyrics")) for r in doc["files"]], [
            (plat + ".mp3", "audio", plat + ".mid"),
            ("00009 - Lrc - Song - SBB.mp3", "audio", "00009 - Lrc - Song - SBB.lrc")])
        self.assertEqual(verify(out, src, songbook="SBB")[0], 0)
        code, report = verify(out, src)
        self.assertEqual(code, 1, "without --songbook every SRC song must be packed")
        self.assertIn(pack.V_NOT_PACKED, report)


# ---------------------------------------------------------------- parts

class TestParts(unittest.TestCase):
    SONG = 10_000

    def setUp(self):
        self.root = temp_dir(self)
        self.src = os.path.join(self.root, "src")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)
        self.names = []
        for i in range(6):
            stem = "Artist %d - Song" % i
            write(self.src, stem + ".mp3", mp3(stem, self.SONG))
            self.names.append(stem + ".mp3")
        write(self.src, "Artist 3 - Song.lrc", sl.LRC_BYTES)            # one song with lyrics

    def parts_of(self, report):
        return sorted(n for n in os.listdir(self.out))

    def test_split_forces_three_parts(self):
        split = 25_000                                                  # two songs fit, not three
        out = os.path.join(self.out, "big.zip")
        code, dry = build(self.src, out, split=split, dry_run=True)
        self.assertEqual(code, 0, dry)
        self.assertEqual(os.listdir(self.out), [], "--dry-run writes nothing")
        code, report = build(self.src, out, split=split)
        self.assertEqual(code, 0, report)
        names = ["big-1.zip", "big-2.zip", "big-3.zip"]
        self.assertEqual(sorted(os.listdir(self.out)), names)
        for n in names:
            self.assertIn(n, dry, "the dry run plans the same parts")
        seen = []
        for i, n in enumerate(names):
            path = os.path.join(self.out, n)
            self.assertLessEqual(os.path.getsize(path), split)
            doc = manifest_of(path)
            self.assertEqual((doc["id"], doc["part"], doc["parts"]), ("big", i + 1, 3))
            entries = entry_names(path)[1:]
            songs, notices = sf.pair_files(entries)
            self.assertEqual([r["filename"] for r in doc["files"]], [s["filename"] for s in songs])
            self.assertEqual([n_ for n_ in notices if n_["level"] == "problem"], [])
            seen.extend(entries)
            self.assertEqual(len(songs), 2)
        self.assertEqual(sorted(seen), sorted(self.names + ["Artist 3 - Song.lrc"]))
        self.assertIn("Artist 3 - Song.lrc", entry_names(os.path.join(self.out, "big-2.zip")))
        self.assertIn("Artist 3 - Song.mp3", entry_names(os.path.join(self.out, "big-2.zip")))
        self.assertEqual(verify([os.path.join(self.out, n) for n in names], self.src)[0], 0)

    def test_a_split_never_cuts_a_song_from_its_lyrics(self):
        # a split that would fit the .mp3 of song 3 but not its .lrc next to it
        out = os.path.join(self.out, "edge.zip")
        code, report = build(self.src, out, split=2 * self.SONG + 700)
        self.assertEqual(code, 0, report)
        for n in os.listdir(self.out):
            entries = entry_names(os.path.join(self.out, n))
            self.assertEqual("Artist 3 - Song.mp3" in entries, "Artist 3 - Song.lrc" in entries, n)

    def test_songs_sharing_a_lyrics_file_stay_together(self):
        # an .mp3 and an .ogg of one stem share one .lrc: one unit, never two parts
        src = os.path.join(self.root, "shared")
        for name in ("A - Song.mp3", "Shared - Song.mp3", "Shared - Song.ogg", "Z - Song.mp3"):
            write(src, name, mp3(name, self.SONG))
        write(src, "Shared - Song.lrc", sl.LRC_BYTES)
        code, report = build(src, os.path.join(self.out, "s.zip"), split=25_000)
        self.assertEqual(code, 0, report)
        self.assertEqual(sorted(os.listdir(self.out)), ["s-1.zip", "s-2.zip", "s-3.zip"])
        self.assertEqual(entry_names(os.path.join(self.out, "s-2.zip"))[1:],
                         ["Shared - Song.lrc", "Shared - Song.mp3", "Shared - Song.ogg"])
        rows = manifest_of(os.path.join(self.out, "s-2.zip"))["files"]
        self.assertEqual([r.get("lyrics") for r in rows], ["Shared - Song.lrc"] * 2)

    def test_the_entry_limit(self):
        with mock.patch.object(pack_build, "MAX_ENTRIES", 4):                 # the manifest + 3 files
            code, report = build(self.src, os.path.join(self.out, "e.zip"))
        self.assertEqual(code, 0, report)
        parts = sorted(os.listdir(self.out))
        self.assertEqual(parts, ["e-1.zip", "e-2.zip", "e-3.zip"])
        counts = [len(entry_names(os.path.join(self.out, n))) for n in parts]
        self.assertTrue(all(c <= 4 for c in counts), counts)
        self.assertEqual(sum(counts), 3 + 7)
        for n in parts:
            entries = entry_names(os.path.join(self.out, n))
            self.assertEqual("Artist 3 - Song.mp3" in entries, "Artist 3 - Song.lrc" in entries)

    def test_a_song_too_big_for_a_part(self):
        code, report = build(self.src, os.path.join(self.out, "p.zip"), split=self.SONG)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_TOO_BIG, report)
        self.assertEqual(os.listdir(self.out), [])

    def test_a_song_with_more_files_than_a_part_holds(self):
        with mock.patch.object(pack_build, "MAX_ENTRIES", 2):
            code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_TOO_MANY, report)
        self.assertIn("Artist 3 - Song", report)
        self.assertEqual(os.listdir(self.out), [])

    def test_one_part_is_written_at_out(self):
        code, report = build(self.src, os.path.join(self.out, "one.zip"))
        self.assertEqual(code, 0, report)
        self.assertEqual(os.listdir(self.out), ["one.zip"])
        doc = manifest_of(os.path.join(self.out, "one.zip"))
        self.assertEqual(doc["part"], 1)
        self.assertNotIn("parts", doc)

    def test_the_plan_bound_holds_and_compression_is_counted(self):
        # MIDI files that deflate well: before compression they pass the split, deflated they fit
        src = os.path.join(self.root, "midi")
        for i in range(8):
            write(src, "Midi %d - Song.mid" % i, sl.midi_with_text(("la %d " % i) * 2000))
        before = sum(os.path.getsize(os.path.join(src, n)) for n in os.listdir(src))
        split = before // 2
        out = os.path.join(self.out, "m.zip")
        code, report = build(src, out, split=split)
        self.assertEqual(code, 0, report)
        self.assertEqual(os.listdir(self.out), ["m.zip"], "one part: deflated sizes count")
        self.assertLessEqual(os.path.getsize(out), split)


# ---------------------------------------------------------------- writing

class TestWriting(PackCase):
    def test_the_temp_file_is_hidden_and_gone_after_success(self):
        seen = []
        real = pack._check_zips

        def spy(zips, by_name, expected):
            seen.append(sorted(os.listdir(self.out)))
            return real(zips, by_name, expected)
        with mock.patch.object(pack_build, "_check_zips", side_effect=spy):
            self.packed()
        self.assertEqual(seen, [[".2026-11-29-sample.zip.part"]])
        self.assertEqual(os.listdir(self.out), ["2026-11-29-sample.zip"])

    def test_gone_after_a_verification_failure(self):
        with mock.patch.object(pack_build, "_check_zips",
                               return_value=([("entries whose bytes differ", ["x"])], {})):
            code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn("FAILED (nothing written)", report)
        self.assertEqual(os.listdir(self.out), [])

    def test_gone_after_a_write_failure(self):
        calls = []
        real = pack._copy_into

        def fail_later(zf, f):
            calls.append(f.name)
            if len(calls) == 3:
                raise OSError("disk full")
            return real(zf, f)
        with mock.patch.object(pack_build, "_copy_into", side_effect=fail_later):
            code, report = build(self.src, os.path.join(self.out, "p.zip"), split=4000)
        self.assertEqual(code, 1, report)
        self.assertIn("disk full", report)
        self.assertEqual(os.listdir(self.out), [])

    def test_a_file_changed_after_it_was_listed(self):
        real = pack._copy_into

        def grow(zf, f):
            if f.name == "Ben&Ben - Leaves.mp3":
                with open(f.path, "ab") as fh:
                    fh.write(b"more")
            return real(zf, f)
        with mock.patch.object(pack_build, "_copy_into", side_effect=grow):
            code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn("changed size", report)
        self.assertEqual(os.listdir(self.out), [])

    def test_a_source_changed_between_writing_and_verifying(self):
        real = pack._check_zips

        def edit_then_check(zips, by_name, expected):
            path = os.path.join(self.src, "Ben&Ben - Leaves.lrc")
            data = bytearray(read(path))
            data[3] ^= 0xFF
            overwrite(path, bytes(data))
            return real(zips, by_name, expected)
        with mock.patch.object(pack_build, "_check_zips", side_effect=edit_then_check):
            code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn(pack.V_BYTES, report)
        self.assertEqual(os.listdir(self.out), [])

    def test_an_existing_output_needs_force(self):
        path = write(self.out, "2026-11-29-sample.zip", b"an older pack")
        code, report = build(self.src, path)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_EXISTS, report)
        self.assertEqual(read(path), b"an older pack")
        code, report = build(self.src, path, force=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(manifest_of(path)["id"], "2026-11-29-sample")
        self.assertEqual(os.listdir(self.out), ["2026-11-29-sample.zip"])

    def test_an_existing_part_needs_force(self):
        write(self.out, "x-2.zip", b"older")
        code, report = build(self.src, os.path.join(self.out, "x.zip"), split=4000)
        self.assertEqual(code, 1, report)
        self.assertIn(os.path.join(self.out, "x-2.zip"), report)
        self.assertEqual(os.listdir(self.out), ["x-2.zip"])

    def test_the_output_exists_is_listed_with_other_refusals(self):
        write(self.out, "p.zip", b"older")
        write(self.src, "Lonely - Lyrics.lrc", sl.LRC_BYTES)
        code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_UNUSED, report)
        self.assertIn(pack.R_EXISTS, report)

    def test_parts_of_an_earlier_build_are_a_warning(self):
        write(self.out, "x.zip", b"an earlier one-part build")
        write(self.out, "x-7.zip", b"an earlier part")
        write(self.out, "x-extra.zip", b"another pack")
        code, report = build(self.src, os.path.join(self.out, "x.zip"), split=4000, force=True)
        self.assertEqual(code, 0, report)
        self.assertIn("other parts of this pack in the output folder", report)
        self.assertIn(os.path.join(self.out, "x.zip"), report.split("warnings:")[1])
        self.assertIn(os.path.join(self.out, "x-7.zip"), report)
        self.assertNotIn(os.path.join(self.out, "x-extra.zip"), report)
        self.assertEqual(read(os.path.join(self.out, "x.zip")), b"an earlier one-part build")

    def test_a_temp_file_from_another_build(self):
        stale = write(self.out, ".p.zip.part", b"another build")
        code, report = build(self.src, os.path.join(self.out, "p.zip"))
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_TEMP, report)
        self.assertEqual(read(stale), b"another build", "never removed")
        code, report = build(self.src, os.path.join(self.out, "p.zip"), force=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(os.listdir(self.out), ["p.zip"])

    def test_dry_run_writes_nothing(self):
        code, report = build(self.src, os.path.join(self.out, "p.zip"), dry_run=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(os.listdir(self.out), [])
        self.assertIn("dry run", report)
        self.assertIn("p.zip  21 songs · 31 entries", report)
        self.assertIn("at most", report)


# ---------------------------------------------------------------- facts

class TestFacts(PackCase):
    def test_facts_joined_from_a_masterlist(self):
        files = self.sample["files"]
        police = "05973 - Police - Roxanne - SBA.kar"
        rows = [
            {"row": 3, "filename": police, "length_s": "195.6", "lyric_lines": "64",
             "health": "ok", "language_guess": "English", "content_hash": sha12(files[police])},
            {"row": 4, "filename": "Ben&Ben - Leaves.mp3", "length_s": "201", "lyric_lines": "40",
             "health": "check", "language_guess": "", "content_hash": "000000000000"},
            {"row": 5, "filename": sf.norm_name(sl.NFD_MP3), "length_s": "x", "health": "ok"},
            {"row": 6, "filename": "Not - Here.mp3", "length_s": "1"},
        ]
        ml = masterlist(os.path.join(self.root, "ml.csv"), rows)
        path, report = self.packed(facts=ml)
        doc = manifest_of(path)
        by = {r["filename"]: r for r in doc["files"]}
        self.assertEqual(by[police], {"filename": police, "kind": "midi",
                                      "content_hash": sha12(files[police]), "length_s": 195.6,
                                      "lyric_lines": 64, "health": "ok", "language": "English"})
        leaves = by["Ben&Ben - Leaves.mp3"]
        self.assertEqual(list(leaves), ["filename", "kind", "lyrics", "content_hash", "length_s",
                                        "lyric_lines", "health"], "the empty language left out")
        self.assertEqual(leaves["content_hash"], sha12(files["Ben&Ben - Leaves.mp3"]),
                         "the computed hash is written")
        self.assertEqual(by[sl.NFD_MP3], {"filename": sl.NFD_MP3, "kind": "audio",
                                          "lyrics": by[sl.NFD_MP3]["lyrics"],
                                          "content_hash": by[sl.NFD_MP3]["content_hash"],
                                          "health": "ok"}, "joined by norm_name")
        self.assertEqual(sc._manifest_facts(doc)[("", police)],
                         {"length_s": 195.6, "lyric_lines": 64, "health": "ok",
                          "content_hash": sha12(files[police])})
        self.assertIn("4 rows · joined 3 songs · not in the masterlist 18", report)
        self.assertIn("values left out (joined songs): content_hash empty 1 · language_guess "
                      "empty 2 · length_s unreadable 1 · lyric_lines empty 1", report)
        self.assertIn("changed since the masterlist: 1", report)
        self.assertIn("Ben&Ben - Leaves.mp3: masterlist 000000000000, now %s"
                      % sha12(files["Ben&Ben - Leaves.mp3"]), report)


# ---------------------------------------------------------------- verify

class TestVerify(PackCase):
    def setUp(self):
        super().setUp()
        self.zip, _ = self.packed()

    def check(self, kind, *texts, against=None):
        code, report = verify(self.zip, against or self.src)
        self.assertEqual(code, 1, report)
        self.assertIn(kind, report)
        for text in texts:
            self.assertIn(text, report)
        return report

    def test_equal(self):
        code, report = verify(self.zip, self.src)
        self.assertEqual(code, 0, report)
        self.assertIn("EQUAL", report)
        self.assertIn("entries checked: 30 · zip songs: 21 · SRC songs selected: 21", report)

    def test_a_changed_byte(self):
        path = os.path.join(self.src, "Vtt Artist - Song.mp3")
        data = bytearray(read(path))
        data[-1] ^= 0x01
        overwrite(path, bytes(data))
        self.check(pack.V_BYTES, "Vtt Artist - Song.mp3 ≠ " + path)

    def test_a_changed_byte_in_a_midi(self):
        path = os.path.join(self.src, "05973 - Police - Roxanne - SBA.kar")
        data = bytearray(read(path))
        data[-5] ^= 0x01
        overwrite(path, bytes(data))
        self.check(pack.V_BYTES, "05973 - Police - Roxanne - SBA.kar")

    def test_a_missing_source_file(self):
        os.remove(os.path.join(self.src, "Txt Artist - Song.txt"))
        self.check(pack.V_NO_FILE, "Txt Artist - Song.txt", pack.V_SRC_PAIRING)

    def test_an_extra_source_song(self):
        write(self.src, "New Artist - New Song.mp3", mp3("new"))
        self.check(pack.V_NOT_PACKED, "New Artist - New Song.mp3")

    def test_a_renamed_entry(self):
        renamed = os.path.join(self.out, "renamed.zip")
        with zipfile.ZipFile(self.zip) as src, zipfile.ZipFile(renamed, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename == "Ogg Artist - No Lyrics.ogg":
                    info.filename = "Ogg Artist - Renamed.ogg"
                dst.writestr(info, data)
        self.zip = renamed
        report = self.check(pack.V_NO_FILE, "Ogg Artist - Renamed.ogg")
        self.assertIn(pack.V_NOT_PACKED, report)
        self.assertIn(pack.V_MANIFEST_EXTRA, report)
        self.assertIn(pack.V_MANIFEST_MISSING, report)

    def test_a_bad_crc_and_a_bad_song_list(self):
        broken = os.path.join(self.out, "broken.zip")
        with zipfile.ZipFile(self.zip) as src, zipfile.ZipFile(broken, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename == pack.MANIFEST:
                    data = b'{"format": 2}'
                dst.writestr(info, data)
        raw = bytearray(read(broken))
        name = b"Web - Clip.webm"
        at = raw.find(name) + len(name)                     # the first (local) copy: data follows
        raw[at] ^= 0xFF
        overwrite(broken, bytes(raw))
        self.zip = broken
        self.check(pack.V_ENTRY, "Web - Clip.webm", pack.V_BAD_MANIFEST)

    def test_two_zips_holding_one_song(self):
        second = os.path.join(self.out, "second.zip")
        code, report = build(self.src, second)
        self.assertEqual(code, 0, report)
        code, report = verify([self.zip, second], self.src)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.V_PACKED_TWICE, report)
        self.assertIn(pack.V_TWO_ZIPS, report)

    def test_a_zip_with_folders_and_a_lone_lyrics_entry(self):
        odd = os.path.join(self.out, "odd.zip")
        sl.write_pack(odd, [("sub/", None, False), ("sub/Ben&Ben - Leaves.mp3",
                                                     self.sample["files"]["Ben&Ben - Leaves.mp3"],
                                                     False),
                            ("Ben&Ben - Leaves.lrc", self.sample["files"]["Ben&Ben - Leaves.lrc"],
                             True)])
        self.zip = odd
        self.check(pack.V_FOLDERS, "sub/", pack.V_PAIRING, pack.V_NO_MANIFEST)

    def test_missing_inputs(self):
        code, report = verify(os.path.join(self.out, "nope.zip"), self.src)
        self.assertEqual(code, 2, report)
        code, report = verify(self.zip, os.path.join(self.root, "nope"))
        self.assertEqual(code, 2, report)


# ---------------------------------------------------------------- export

class TestExport(PackCase):
    def read_sheet(self, path):
        raw = read(path)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 with BOM, like the masterlist")
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            return header, [dict(zip(header, r)) for r in reader]

    def test_columns_and_one_row_per_song(self):
        ml = masterlist(os.path.join(self.root, "ml.csv"), [
            {"filename": "05973 - Police - Roxanne - SBA.kar", "length_s": "195.6",
             "lyric_lines": "64", "health": "ok", "language_guess": "English"}])
        one, _ = self.packed(facts=ml)
        sheet = os.path.join(self.root, "sheet.csv")
        buf = io.StringIO()
        self.assertEqual(pack.export([one], sheet, out_stream=buf), 0, buf.getvalue())
        header, rows = self.read_sheet(sheet)
        self.assertEqual(tuple(header), pack.EXPORT_COLUMNS)
        self.assertEqual(header, ["pack", "part", "filename", "ext", "sidecar", "kind", "fn_source",
                                  "fn_number", "fn_artist", "fn_title", "fn_genre", "size_bytes",
                                  "stored_bytes", "method", "crc32", "content_hash", "length_s",
                                  "lyric_lines", "health", "language_guess"])
        doc = manifest_of(one)
        self.assertEqual([r["filename"] for r in rows], [r["filename"] for r in doc["files"]])
        by = {r["filename"]: r for r in rows}
        police = by["05973 - Police - Roxanne - SBA.kar"]
        data = self.sample["files"]["05973 - Police - Roxanne - SBA.kar"]
        with zipfile.ZipFile(one) as zf:
            info = zf.getinfo("05973 - Police - Roxanne - SBA.kar")
        self.assertEqual(police, {
            "pack": "2026-11-29-sample.zip", "part": "1",
            "filename": "05973 - Police - Roxanne - SBA.kar", "ext": "kar", "sidecar": "",
            "kind": "midi", "fn_source": "SBA", "fn_number": "05973", "fn_artist": "Police",
            "fn_title": "Roxanne", "fn_genre": "", "size_bytes": str(len(data)),
            "stored_bytes": str(info.compress_size), "method": "deflated",
            "crc32": "%08x" % (zlib.crc32(data) & 0xFFFFFFFF), "content_hash": sha12(data),
            "length_s": "195.6", "lyric_lines": "64", "health": "ok", "language_guess": "English"})
        whitney = by[sl.WHITNEY + ".mp3"]
        self.assertEqual((whitney["sidecar"], whitney["kind"], whitney["method"], whitney["ext"]),
                         (sl.WHITNEY + ".mid", "audio", "stored", "mp3"))
        self.assertEqual((whitney["fn_number"], whitney["fn_source"]), ("00005", "SBB"))
        self.assertEqual(whitney["stored_bytes"], whitney["size_bytes"])
        self.assertEqual(by["Upper Case - Ext.MP3"]["ext"], "mp3")
        self.assertEqual(by["Ogg Artist - No Lyrics.ogg"]["sidecar"], "")
        self.assertEqual(by[sl.NO_PICTURE_MP4]["kind"], "audio")
        self.assertEqual(by[sl.NO_PICTURE_MP4]["sidecar"], "Audio Only - Track.lrc")
        self.assertEqual(by[sl.MOIRA + ".mp4"]["kind"], "video")
        self.assertEqual(by["Ogg Artist - No Lyrics.ogg"]["length_s"], "")

    def test_rows_in_pack_order_across_parts(self):
        code, report = build(self.src, os.path.join(self.out, "x.zip"), split=4000)
        self.assertEqual(code, 0, report)
        parts = sorted(os.listdir(self.out), reverse=True)              # pack order = given order
        sheet = os.path.join(self.root, "sheet.csv")
        self.assertEqual(pack.export([os.path.join(self.out, p) for p in parts], sheet,
                                     out_stream=io.StringIO()), 0)
        _, rows = self.read_sheet(sheet)
        self.assertEqual(len(rows), 21)
        packs = [r["pack"] for r in rows]
        self.assertEqual(sorted(set(packs), key=packs.index), parts)
        for p in parts:
            names = [r["filename"] for r in rows if r["pack"] == p]
            self.assertEqual(names, sorted(names))
            self.assertEqual({r["part"] for r in rows if r["pack"] == p},
                             {str(manifest_of(os.path.join(self.out, p))["part"])})

    def test_an_existing_sheet_needs_force(self):
        one, _ = self.packed()
        sheet = write(self.root, "sheet.csv", b"keep me")
        self.assertEqual(pack.export([one], sheet, out_stream=io.StringIO()), 1)
        self.assertEqual(read(sheet), b"keep me")
        self.assertEqual(pack.export([one], sheet, force=True, out_stream=io.StringIO()), 0)
        self.assertEqual(len(self.read_sheet(sheet)[1]), 21)
        self.assertEqual(sorted(n for n in os.listdir(self.root) if n.startswith(".")), [])


# ---------------------------------------------------------------- --answers (M9)

class TestBuildAnswers(PackCase):
    """build --answers: karaeoke-answers.csv per pack / part, the manifest's "answers"."""

    def setUp(self):
        super().setUp()
        self.csv = os.path.join(self.root, "answers.csv")
        tpa.write_answers(self.csv, [r for r, _ in tpa.SAMPLE_ROWS])
        self.carried = [r for r, ok in tpa.SAMPLE_ROWS if ok]

    def test_the_answers_entry_and_the_manifest(self):
        path, report = self.packed(answers=self.csv)
        names = entry_names(path)
        self.assertEqual(names[:2], [pack.MANIFEST, pack.ANSWERS], "right after the song list")
        self.assertEqual(names[2:], sorted(self.sample["files"]))
        with zipfile.ZipFile(path) as zf:
            info = zf.getinfo(pack.ANSWERS)
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(info.date_time, (2026, 11, 29, 0, 0, 0))
            self.assertEqual(info.external_attr, 0o100644 << 16)
            data = zf.read(pack.ANSWERS)
        self.assertEqual(data, tpa.csv_bytes(self.carried), "the source's BOM, header, columns, "
                                                            "quoting and line ends; source order")
        doc = manifest_of(path)
        self.assertEqual(list(doc), ["format", "id", "title", "version", "part", "made_by",
                                     "answers", "files"])
        self.assertEqual(doc["answers"], len(self.carried))
        self.assertEqual(sc._manifest_facts(doc), sc._manifest_facts(
            {k: v for k, v in doc.items() if k != "answers"}), "_manifest_facts ignores it")
        self.assertIn("answers %s: 10 rows (2 by names · 8 by files)" % self.csv, report)
        self.assertIn("21 songs · 32 entries", report)
        self.assertIn("8 answers (2 by names · 6 by files)", report)
        code, text = verify(path, self.src)
        self.assertEqual(code, 0, text)
        self.assertIn("entries checked: 30 · zip songs: 21", text, "the answers are not an entry")

    def test_which_rows(self):
        path, _ = self.packed(answers=self.csv)
        ids = tpa.answer_ids(tpa.answers_in(path))
        self.assertEqual(ids, ["RA00001", "RA00002", "RA00004", "RA00005", "RA00006", "RA00007",
                               "RA00008", "RA00009"])
        # RA00001 / RA00007 by names; RA00002 a song file; RA00004 names no file; RA00005 a .mid
        # sidecar (a lyrics file); RA00006 an NFD name spelled NFC; RA00008 a .LRC in a CRLF
        # cell; RA00009 a MIDI song. RA00003 / RA00010 name no file of this pack.
        lyrics_only = os.path.join(self.root, "lyrics.csv")
        tpa.write_answers(lyrics_only, [tpa.answer("RA1", "files", (), ["Ben&Ben - Leaves.lrc"])])
        other = os.path.join(self.out, "lyrics.zip")
        code, report = build(self.src, other, answers=lyrics_only)
        self.assertEqual(code, 0, report)
        self.assertEqual(tpa.answer_ids(tpa.answers_in(other)), ["RA1"], "a lyrics file's name")

    def test_no_rows_no_entry(self):
        none = os.path.join(self.root, "none.csv")
        tpa.write_answers(none, [tpa.answer("RA1", "files", ["Elsewhere - Song.mp3"])])
        path, _ = self.packed(answers=none)
        self.assertNotIn(pack.ANSWERS, entry_names(path))
        self.assertNotIn("answers", manifest_of(path))
        plain = os.path.join(self.out, "plain.zip")
        self.assertEqual(build(self.src, plain, pack_id="2026-11-29-sample")[0], 0)
        self.assertEqual(read(path), read(plain), "the pack built without --answers")

    def test_parts_carry_their_own_rows(self):
        src = os.path.join(self.root, "six")
        for i in range(6):
            write(src, "Artist %d - Song.mp3" % i, mp3("artist %d" % i, 10_000))
        write(src, "Artist 3 - Song.lrc", sl.LRC_BYTES)
        answers = os.path.join(self.root, "six.csv")
        tpa.write_answers(answers, [
            tpa.answer("RA1", "names", a="Artist 1", b="Artist One"),
            tpa.answer("RA2", "files", ["Artist 0 - Song.mp3"]),
            tpa.answer("RA3", "files", ["Artist 1 - Song.mp3"], ["Artist 5 - Song.mp3"]),
            tpa.answer("RA4", "files", ["Artist 3 - Song.lrc"]),
            tpa.answer("RA5", "files"),
            tpa.answer("RA6", "files", ["Nobody - Song.mp3"])])
        code, report = build(src, os.path.join(self.out, "six.zip"), split=25_000, answers=answers)
        self.assertEqual(code, 0, report)
        want = [["RA1", "RA2", "RA3", "RA5"], ["RA1", "RA4", "RA5"], ["RA1", "RA3", "RA5"]]
        for n, ids in enumerate(want, 1):
            path = os.path.join(self.out, "six-%d.zip" % n)
            self.assertLessEqual(os.path.getsize(path), 25_000)
            self.assertEqual(tpa.answer_ids(tpa.answers_in(path)), ids, path)
            doc = manifest_of(path)
            self.assertEqual((doc["part"], doc["parts"], doc["answers"]), (n, 3, len(ids)))
            self.assertEqual(list(doc), ["format", "id", "title", "version", "part", "parts",
                                         "made_by", "answers", "files"])
        self.assertEqual(verify([os.path.join(self.out, "six-%d.zip" % n) for n in (1, 2, 3)],
                                src)[0], 0, "no \"names in more than one zip\" for the answers")

    def test_the_part_plan_counts_the_answers(self):
        # answers that barely deflate (~6.5 kB in every part): two songs and them pass 25,000
        # bytes, so a plan that left them out would write parts past --split
        src = os.path.join(self.root, "six")
        for i in range(6):
            write(src, "Artist %d - Song.mp3" % i, mp3("artist %d" % i, 10_000))
        noise = base64.b64encode(b"".join(hashlib.sha512(b"%d" % i).digest()
                                          for i in range(100))).decode("ascii")
        answers = os.path.join(self.root, "noisy.csv")
        tpa.write_answers(answers, [tpa.answer("RA1", "names", note=noise),
                                    tpa.answer("RA2", "files", ["Artist 2 - Song.mp3"])])
        out = os.path.join(self.out, "noisy.zip")
        code, dry = build(src, out, split=25_000, answers=answers, dry_run=True)
        self.assertEqual(code, 0, dry)
        code, report = build(src, out, split=25_000, answers=answers)
        self.assertEqual(code, 0, report)
        parts = sorted(os.listdir(self.out))
        self.assertGreater(len(parts), 3, "the answers take room in every part")
        for name in parts:
            self.assertLessEqual(os.path.getsize(os.path.join(self.out, name)), 25_000, name)
            self.assertIn(name, dry, "the dry run plans the same parts")
        self.assertIn("1 answer (1 by names · 0 by files)", dry)

    def test_answers_the_library_could_not_read_are_refused(self):
        with mock.patch.object(si, "INFLATE_CAP", 500):
            code, report = build(self.src, os.path.join(self.out, "p.zip"), answers=self.csv)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.R_ANSWERS_TOO_BIG, report)
        self.assertEqual(os.listdir(self.out), [])

    def test_a_csv_that_cannot_be_used_is_exit_2(self):
        bad = os.path.join(self.root, "bad.csv")
        for column in pack.ANSWER_COLUMNS:
            tpa.write_answers(bad, [], header=[c for c in tpa.HEADER if c != column])
            code, report = build(self.src, os.path.join(self.out, "p.zip"), answers=bad)
            self.assertEqual(code, 2, report)
            self.assertIn('no "%s" column' % column, report)
        with open(bad, "wb") as fh:
            fh.write(b"Answer id,Keyed by,Files A,Files B\r\n\xff\xfe\r\n")
        code, report = build(self.src, os.path.join(self.out, "p.zip"), answers=bad)
        self.assertEqual(code, 2, report)
        code, report = build(self.src, os.path.join(self.out, "p.zip"),
                             answers=os.path.join(self.root, "missing.csv"))
        self.assertEqual(code, 2, report)
        self.assertEqual(os.listdir(self.out), [])

    def test_the_answers_written_are_checked_before_the_rename(self):
        real = pack._write_part

        def other(tmp, manifest, version_time, files, force, done, created, answers=None):
            return real(tmp, manifest, version_time, files, force, done, created,
                        answers=answers.replace(b"RA00009", b"RA00099"))
        with mock.patch.object(pack_build, "_write_part", side_effect=other):
            code, report = build(self.src, os.path.join(self.out, "p.zip"), answers=self.csv)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.V_ANSWERS_WRITTEN, report)
        self.assertEqual(os.listdir(self.out), [])

    def test_a_karaeoke_answers_csv_in_src_is_never_a_song(self):
        write(self.src, pack.ANSWERS, tpa.csv_bytes([]))
        path, report = self.packed()
        self.assertNotIn(pack.ANSWERS, entry_names(path))
        self.assertIn("listed: 30 files", report)

    def test_the_command_line(self):
        out = os.path.join(self.out, "cli.zip")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pack.main(["build", self.src, "--out", out, "--version", VERSION,
                                        "--answers", self.csv]), 0)
        self.assertEqual(manifest_of(out)["answers"], len(self.carried))


class TestVerifyAnswers(PackCase):
    """verify reads a pack's karaeoke-answers.csv: never an entry, reported when malformed."""

    def setUp(self):
        super().setUp()
        self.csv = os.path.join(self.root, "answers.csv")
        tpa.write_answers(self.csv, [r for r, _ in tpa.SAMPLE_ROWS])
        self.zip, _ = self.packed(answers=self.csv)

    def rewritten(self, answers=b"", doc=None, drop_answers=False):
        """A copy of the pack with other answers bytes and / or another song list."""
        path = os.path.join(self.out, "changed.zip")
        with zipfile.ZipFile(self.zip) as src, zipfile.ZipFile(path, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename == pack.ANSWERS:
                    if drop_answers:
                        continue
                    data = answers if answers != b"" else data
                if info.filename == pack.MANIFEST and doc is not None:
                    data = json.dumps(doc).encode("utf-8")
                dst.writestr(info, data)
        return path

    def malformed(self, path, text):
        code, report = verify(path, self.src)
        self.assertEqual(code, 1, report)
        self.assertIn(pack.V_BAD_ANSWERS, report)
        self.assertIn(text, report)

    def test_equal(self):
        code, report = verify(self.zip, self.src)
        self.assertEqual(code, 0, report)

    def test_malformed_answers(self):
        self.malformed(self.rewritten(answers=b"\xff\xfe not utf-8"), "karaeoke-answers.csv: ")
        self.malformed(self.rewritten(answers=b"Answer id,Kind\r\nRA1,x\r\n"),
                       'no "Keyed by", "Files A", "Files B" column')
        doc = manifest_of(self.zip)
        doc["answers"] = 3
        self.malformed(self.rewritten(doc=doc), "the song list says 3 answers; "
                                                "karaeoke-answers.csv has 8 rows")
        self.malformed(self.rewritten(drop_answers=True), "the song list says 8 answers; "
                                                          "there is no karaeoke-answers.csv")
        del doc["answers"]
        self.malformed(self.rewritten(doc=doc), "karaeoke-answers.csv has 8 rows; the song list "
                                                "gives no \"answers\"")
        doc["answers"] = "8"
        self.malformed(self.rewritten(doc=doc), "the song list's \"answers\" is not a count: '8'")

    def test_export_ignores_them(self):
        sheet = os.path.join(self.root, "sheet.csv")
        self.assertEqual(pack.export([self.zip], sheet, out_stream=io.StringIO()), 0)
        with open(sheet, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 21)
        self.assertNotIn(pack.ANSWERS, {r["filename"] for r in rows})

    def test_song_index_reads_it(self):
        data_dir = os.path.join(self.root, "data")
        os.makedirs(os.path.join(data_dir, si.PACK_DIR))
        os.rename(self.zip, os.path.join(data_dir, si.PACK_DIR, "p.zip"))
        index = si.SongIndex(data_dir).scan()
        self.assertEqual(index.notices, [])
        self.assertEqual({e.filename for e in index.entries()}, set(self.sample["files"]))
        self.assertEqual(index.read_answers(1), tpa.csv_bytes([r for r, ok in tpa.SAMPLE_ROWS
                                                                if ok]))


if __name__ == "__main__":
    unittest.main()
