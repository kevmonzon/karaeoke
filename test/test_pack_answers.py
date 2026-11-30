#!/usr/bin/env python3
"""
test_pack_answers.py — tools/pack.py add-answers (step M9 of song packs, N1 / N3): the review
answers written into existing song packs, every song entry as it was.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

On packs pack.build makes from sample_library.pack_source() and small hand-made folders, in
temporary directories:

  * the new pack: the new song list first (the old one + "answers", after "made_by"), then
    karaeoke-answers.csv, then every song entry of the old pack in its order with its name, date,
    method, CRC-32, sizes, attributes and raw bytes — checked here independently, entry by entry;
    add-answers on a pack built without answers is byte for byte build --answers;
  * the rows: every row by names, every row by files naming a song or lyrics file of THAT zip
    (song_files.norm_name), every row by files naming no file; source order, BOM, header, line
    ends and quoting as written; parts of a split pack part by part;
  * a pack already carrying answers: the new selection replaces them (the same CSV: a no-op);
  * the proof before the rename: a writer that changes one byte, swaps two entries or changes a
    date is caught, and nothing is written; data descriptors and ZIP64 records are copied right;
  * refusals and --out rules: the zip's own folder needs --force, an existing output or temp
    file, two zips of one name, a zip without a song list, bad input: nothing written;
  * the library reads it: song_index and song_catalog.library_answers.
"""

import contextlib
import copy
import csv
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import pack_answers  # noqa: E402
import sample_library as sl  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_files as sf  # noqa: E402
import song_index as si  # noqa: E402


def setUpModule():
    """pack.py's default data folder (its command line, and the calls that name none) is a folder
    holding only the sample songbooks.json."""
    global _env
    _env = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": sl.songbooks_data_dir()})
    _env.start()


def tearDownModule():
    _env.stop()



VERSION = "2026-11-29"
HEADER = ["Answer id", "Kind", "Read as", "A", "B", "Artist", "How", "Check id (28 Nov)",
          "Your answer", "Your note", "Proposal", "From file", "Keyed by", "Files A", "Files B",
          "Changed since review"]
BOM = b"\xef\xbb\xbf"


# ---------------------------------------------------------------- helpers (test_pack.py and
# test_pack_my_songs.py use them too)

def temp_dir(test) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


def answer(answer_id, keyed, files_a=(), files_b=(), *, a="", b="", note="", sep="\n"):
    """One review-answers row (HEADER's columns): keyed "files" or "names"."""
    row = dict.fromkeys(HEADER, "")
    row.update({"Answer id": answer_id, "Kind": "song: near-same titles", "Read as": "same song",
                "A": a, "B": b, "Check id (28 Nov)": "C" + answer_id[2:], "Your answer": "Y",
                "Your note": note, "From file": "check.csv", "Keyed by": keyed,
                "Files A": sep.join(files_a), "Files B": sep.join(files_b)})
    return [row[c] for c in HEADER]


def csv_bytes(rows, header=HEADER, bom=True, terminator="\r\n") -> bytes:
    """A review-answers CSV as a spreadsheet saves it: BOM, CRLF rows, LF inside cells."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator=terminator)
    if header is not None:
        w.writerow(header)
    w.writerows(rows)
    return (BOM if bom else b"") + buf.getvalue().encode("utf-8")


def write_answers(path, rows, **kw) -> bytes:
    data = csv_bytes(rows, **kw)
    with open(path, "wb") as fh:
        fh.write(data)
    return data


def read(path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def names_in(path) -> list:
    with zipfile.ZipFile(path) as zf:
        return [si._entry_name(i) for i in zf.infolist()]


def manifest_of(path) -> dict:
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read(pack.MANIFEST).decode("utf-8"))


def answers_in(path):
    """The bytes of a pack's karaeoke-answers.csv, None when it has none."""
    with zipfile.ZipFile(path) as zf:
        infos = [i for i in zf.infolist() if si._entry_name(i) == pack.ANSWERS]
        return zf.read(infos[0]) if infos else None


def answer_ids(data) -> list:
    """The Answer ids of a karaeoke-answers.csv, in order (read with csv, not with pack.py)."""
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    return [r["Answer id"] for r in rows]


def raw_entries(path) -> list:
    """Every entry but the song list and the answers, read byte by byte from the zip (not through
    pack.py): (name, date_time, method, CRC-32, size, compressed size, external attributes,
    flags, the local header and raw data as they sit in the file, the bytes zipfile reads)."""
    data = read(path)
    out = []
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = si._entry_name(info)
            if name in (pack.MANIFEST, pack.ANSWERS):
                continue
            at = info.header_offset
            n, m = struct.unpack_from("<HH", data, at + 26)
            local = data[at:at + 30 + n + m + info.compress_size]
            local = local[:14] + local[26:]                 # CRC and sizes compared on their own
            out.append((name, info.date_time, info.compress_type, info.CRC, info.file_size,
                        info.compress_size, info.external_attr, info.flag_bits, local,
                        zf.read(info)))
    return out


def run(fn, *args, **kw):
    """(exit code, report) of a pack.py function that takes out_stream."""
    buf = io.StringIO()
    with contextlib.redirect_stderr(io.StringIO()):
        code = fn(*args, out_stream=buf, **kw)
    return code, buf.getvalue()


def build(src, out, **kw):
    kw.setdefault("version", VERSION)
    return run(pack.build, [src], out, **kw)


def add_answers(zips, answers, out, **kw):
    return run(pack.add_answers, zips if isinstance(zips, list) else [zips], answers, out, **kw)


# The sample's answers: (row, is it carried by a pack of the whole sample?)
SAMPLE_ROWS = [
    (answer("RA00001", "names", a="Hillsong", b="Hillsong Music Australia"), True),
    (answer("RA00002", "files", ["Ben&Ben - Leaves.mp3"], ["Elsewhere - Song.mp3"]), True),
    (answer("RA00003", "files", ["Elsewhere - One.mp3", "Elsewhere - Two.mp3"]), False),
    (answer("RA00004", "files"), True),                                 # names no file: everywhere
    (answer("RA00005", "files", (), [sl.WHITNEY + ".mid"]), True),       # a lyrics file (a .mid)
    (answer("RA00006", "files", [sf.norm_name(sl.NFD_MP3)]), True),     # NFC spelling of an NFD name
    (answer("RA00007", "names", a="Moira", b="Moira Dela Torre",
            note="line one\nline two, \"quoted\""), True),
    (answer("RA00008", "files", ["Elsewhere - X.mp3", "Upper Case - Ext.LRC"], sep="\r\n"), True),
    (answer("RA00009", "files", ["05973 - Police - Roxanne - SBA.kar"]), True),
    (answer("RA00010", "files", ["Ben&Ben - Leaves (Live).mp3"]), False),
]


class AnswersCase(unittest.TestCase):
    """src/ (sample_library.pack_source), old/ with old/sample.zip built WITHOUT answers, new/
    (the add-answers output) and answers.csv (SAMPLE_ROWS)."""

    def setUp(self):
        self.root = temp_dir(self)
        self.src = os.path.join(self.root, "src")
        self.old_dir = os.path.join(self.root, "old")
        self.new_dir = os.path.join(self.root, "new")
        os.makedirs(self.old_dir)
        os.makedirs(self.new_dir)
        self.sample = sl.pack_source(self.src)
        self.old = os.path.join(self.old_dir, "sample.zip")
        code, report = build(self.src, self.old)
        self.assertEqual(code, 0, report)
        self.old_bytes = read(self.old)
        self.csv = os.path.join(self.root, "answers.csv")
        write_answers(self.csv, [r for r, _ in SAMPLE_ROWS])
        self.new = os.path.join(self.new_dir, "sample.zip")

    def added(self, zips=None, answers=None, out=None, **kw):
        code, report = add_answers(zips or self.old, answers or self.csv, out or self.new_dir, **kw)
        self.assertEqual(code, 0, report)
        return report

    def assert_nothing_written(self, folder=None):
        self.assertEqual(os.listdir(folder or self.new_dir), [], "nothing written, no temp file")
        self.assertEqual(read(self.old), self.old_bytes, "the old pack is untouched")


# ---------------------------------------------------------------- the new pack


class TestNewPack(AnswersCase):
    def test_every_song_entry_is_the_old_one(self):
        report = self.added()
        old, new = raw_entries(self.old), raw_entries(self.new)
        self.assertEqual(len(new), 30)
        self.assertEqual([e[0] for e in new], [e[0] for e in old], "the same names, in order")
        for a, b in zip(old, new):
            self.assertEqual(a, b, "%s: date, method, CRC-32, sizes, attributes, flags, local "
                                   "header and raw (compressed) bytes, decoded bytes" % a[0])
        with zipfile.ZipFile(self.new) as zf:
            for name, data in self.sample["files"].items():
                self.assertEqual(zf.read(name), data, name)
        self.assertEqual(read(self.old), self.old_bytes, "the old pack is untouched")
        self.assertIn("30 entries copied as they were", report)
        self.assertIn("verified: 30 song entries equal the old packs'", report)

    def test_the_song_list_then_the_answers_then_the_old_entries(self):
        self.added()
        names = names_in(self.new)
        self.assertEqual(names[:2], [pack.MANIFEST, pack.ANSWERS])
        self.assertEqual(names[2:], names_in(self.old)[1:])
        with zipfile.ZipFile(self.new) as zf:
            info = zf.getinfo(pack.ANSWERS)
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(info.date_time, zf.getinfo(pack.MANIFEST).date_time)
            self.assertEqual(info.date_time, (2026, 11, 29, 0, 0, 0), "the old song list's date")
        old_doc, doc = manifest_of(self.old), manifest_of(self.new)
        keys = list(old_doc)
        keys.insert(keys.index("made_by") + 1, "answers")
        self.assertEqual(list(doc), keys, "\"answers\" right after \"made_by\"")
        self.assertEqual(doc["answers"], sum(1 for _, carried in SAMPLE_ROWS if carried))
        self.assertEqual({k: v for k, v in doc.items() if k != "answers"}, old_doc)
        self.assertEqual(sc._manifest_facts(doc), sc._manifest_facts(old_doc),
                         "song_catalog ignores \"answers\"")

    def test_the_rows_chosen_exactly_as_written(self):
        self.added()
        carried = [r for r, ok in SAMPLE_ROWS if ok]
        data = answers_in(self.new)
        self.assertEqual(data, csv_bytes(carried), "BOM, header, the rows in file order, CRLF "
                                                   "rows, LF and CRLF inside cells, quoting")
        self.assertEqual(answer_ids(data), ["RA00001", "RA00002", "RA00004", "RA00005", "RA00006",
                                            "RA00007", "RA00008", "RA00009"])
        self.assertTrue(data.startswith(BOM + ",".join(HEADER).encode("utf-8") + b"\r\n"),
                        "every column kept, \"Changed since review\" too")

    def test_add_answers_is_build_with_answers_byte_for_byte(self):
        self.added()
        built = os.path.join(self.root, "built")
        os.makedirs(built)
        code, report = build(self.src, os.path.join(built, "sample.zip"), answers=self.csv)
        self.assertEqual(code, 0, report)
        self.assertEqual(read(self.new), read(os.path.join(built, "sample.zip")))

    def test_verify_and_export_see_the_same_pack(self):
        self.added()
        code, report = run(pack.verify, [self.new], [self.src])
        self.assertEqual(code, 0, report)
        self.assertIn("entries checked: 30 · zip songs: 21", report)
        sheets = []
        for path in (self.old, self.new):
            sheet = os.path.join(self.root, "sheet-%d.csv" % len(sheets))
            self.assertEqual(run(pack.export, [path], sheet)[0], 0)
            sheets.append(read(sheet))
        self.assertEqual(sheets[0], sheets[1], "the same rows: the answers are not a song")

    def test_the_library_reads_the_new_pack(self):
        self.added()
        data_dir = os.path.join(self.root, "data")
        os.makedirs(os.path.join(data_dir, si.PACK_DIR))
        os.rename(self.new, os.path.join(data_dir, si.PACK_DIR, "sample.zip"))
        index = si.SongIndex(data_dir).scan()
        self.assertEqual([n for n in index.notices if n["level"] == "problem"], [])
        self.assertEqual({e.filename for e in index.entries()}, set(self.sample["files"]),
                         "the answers are never an entry")
        rows = sc.library_answers(index, data_dir)
        self.assertEqual([r["id"] for r in rows], [r[0] for r, ok in SAMPLE_ROWS if ok])
        police = [r for r in rows if r["id"] == "RA00009"][0]
        self.assertEqual(police["files_a"], ["05973 - Police - Roxanne - SBA.kar"])


# ---------------------------------------------------------------- which rows


class TestSelection(unittest.TestCase):
    """A pack in three parts (two songs each) and answers naming files of one, two or no part."""

    def setUp(self):
        self.root = temp_dir(self)
        self.src = os.path.join(self.root, "src")
        self.out = os.path.join(self.root, "old")
        self.new_dir = os.path.join(self.root, "new")
        os.makedirs(self.out)
        os.makedirs(self.new_dir)
        os.makedirs(self.src)
        for i in range(6):
            with open(os.path.join(self.src, "Artist %d - Song.mp3" % i), "wb") as fh:
                fh.write(sl.MP3_BYTES + bytes([i]) * 10_000)
        with open(os.path.join(self.src, "Artist 3 - Song.lrc"), "wb") as fh:
            fh.write(sl.LRC_BYTES)
        code, report = build(self.src, os.path.join(self.out, "big.zip"), split=25_000)
        self.assertEqual(code, 0, report)
        self.parts = [os.path.join(self.out, "big-%d.zip" % n) for n in (1, 2, 3)]
        self.assertEqual(sorted(os.listdir(self.out)), ["big-1.zip", "big-2.zip", "big-3.zip"])
        self.csv = os.path.join(self.root, "answers.csv")
        write_answers(self.csv, [
            answer("RA00001", "names", a="Artist 1", b="Artist One"),
            answer("RA00002", "files", ["Artist 0 - Song.mp3"]),
            answer("RA00003", "files", ["Artist 1 - Song.mp3"], ["Artist 4 - Song.mp3"]),
            answer("RA00004", "files", ["Artist 3\x81 - Song.lrc"]),             # lyrics, norm_name
            answer("RA00005", "files"),                                         # names no file
            answer("RA00006", "files", ["Nobody - Song.mp3"]),
            answer("", "names", a="no id", b="still carried"),
        ])

    def test_part_by_part(self):
        code, report = add_answers(self.parts, self.csv, self.new_dir)
        self.assertEqual(code, 0, report)
        want = {"big-1.zip": ["RA00001", "RA00002", "RA00003", "RA00005", ""],
                "big-2.zip": ["RA00001", "RA00004", "RA00005", ""],
                "big-3.zip": ["RA00001", "RA00003", "RA00005", ""]}
        for name, ids in want.items():
            path = os.path.join(self.new_dir, name)
            self.assertEqual(answer_ids(answers_in(path)), ids, name)
            doc = manifest_of(path)
            self.assertEqual(doc["answers"], len(ids), name)
            self.assertEqual((doc["part"], doc["parts"]), (int(name[4]), 3), "part / parts kept")
            self.assertEqual(raw_entries(path), raw_entries(os.path.join(self.out, name)), name)
        self.assertIn("big-2.zip  2 songs · 3 entries copied as they were", report)
        self.assertIn("answers: 4 rows (2 by names · 2 by files)", report)

    def test_a_row_naming_nothing_of_a_pack_is_left_out_and_no_rows_no_entry(self):
        only = os.path.join(self.root, "only-files.csv")
        write_answers(only, [answer("RA00002", "files", ["Artist 0 - Song.mp3"])])
        code, report = add_answers(self.parts[1], only, self.new_dir)
        self.assertEqual(code, 0, report)
        path = os.path.join(self.new_dir, "big-2.zip")
        self.assertIsNone(answers_in(path), "no rows: no karaeoke-answers.csv")
        self.assertNotIn("answers", manifest_of(path))
        self.assertEqual(manifest_of(path), manifest_of(self.parts[1]))
        self.assertIn("answers: 0 rows", report)


# ---------------------------------------------------------------- a pack that carries answers


class TestReselection(AnswersCase):
    def test_new_answers_replace_the_old_ones(self):
        self.added()
        again = os.path.join(self.root, "again")
        os.makedirs(again)
        other = os.path.join(self.root, "other.csv")
        write_answers(other, [answer("RA00011", "files", ["Ogg Artist - No Lyrics.ogg"]),
                              answer("RA00012", "files", ["Elsewhere - Song.mp3"])])
        code, report = add_answers(self.new, other, again)
        self.assertEqual(code, 0, report)
        path = os.path.join(again, "sample.zip")
        self.assertEqual(answer_ids(answers_in(path)), ["RA00011"])
        self.assertEqual(manifest_of(path)["answers"], 1)
        self.assertEqual(names_in(path)[:2], [pack.MANIFEST, pack.ANSWERS])
        self.assertEqual(names_in(path).count(pack.ANSWERS), 1, "the old answers are gone")
        self.assertEqual(raw_entries(path), raw_entries(self.old))
        self.assertIn("replacing the 8 rows it carried", report)

    def test_the_same_answers_again_change_nothing(self):
        self.added()
        again = os.path.join(self.root, "again")
        os.makedirs(again)
        code, report = add_answers(self.new, self.csv, again)
        self.assertEqual(code, 0, report)
        self.assertEqual(read(os.path.join(again, "sample.zip")), read(self.new))

    def test_answers_that_choose_no_row_remove_them(self):
        self.added()
        again = os.path.join(self.root, "again")
        os.makedirs(again)
        none = os.path.join(self.root, "none.csv")
        write_answers(none, [answer("RA00003", "files", ["Elsewhere - One.mp3"])])
        code, report = add_answers(self.new, none, again)
        self.assertEqual(code, 0, report)
        self.assertEqual(read(os.path.join(again, "sample.zip")), self.old_bytes,
                         "back to the pack without answers, byte for byte")


# ---------------------------------------------------------------- the proof before the rename


class TestTheProof(AnswersCase):
    """Writers that get one thing wrong: each is caught before the rename, nothing is written."""

    def caught(self, title, patch):
        with patch:
            code, report = add_answers(self.old, self.csv, self.new_dir)
        self.assertEqual(code, 1, report)
        self.assertIn("FAILED (nothing written)", report)
        self.assertIn(title, report)
        self.assert_nothing_written()
        return report

    def test_one_byte_changed(self):
        real = pack._copy_entry

        def flip(old, info, dst):
            if si._entry_name(info) != "Vtt Artist - Song.mp3":
                return real(old, info, dst)
            buf = io.BytesIO()
            real(old, info, buf)
            data = bytearray(buf.getvalue())
            data[-1] ^= 0x01                             # the last byte of the (stored) data
            dst.write(bytes(data))
        report = self.caught(pack.A_BYTES, mock.patch.object(pack_answers, "_copy_entry", side_effect=flip))
        self.assertIn("Vtt Artist - Song.mp3", report)

    def test_one_byte_changed_in_a_deflated_entry(self):
        real = pack._copy_entry

        def flip(old, info, dst):
            buf = io.BytesIO()
            real(old, info, buf)
            data = bytearray(buf.getvalue())
            if si._entry_name(info) == "05973 - Police - Roxanne - SBA.kar":
                data[-3] ^= 0x40
            dst.write(bytes(data))
        self.caught(pack.A_BYTES, mock.patch.object(pack_answers, "_copy_entry", side_effect=flip))

    def test_two_entries_swapped(self):
        real = pack._write_answers_copy

        def swap(src, kept, *args):
            kept = list(kept)
            kept[3], kept[4] = kept[4], kept[3]
            return real(src, kept, *args)
        report = self.caught(pack.A_FIELDS, mock.patch.object(pack_answers, "_write_answers_copy",
                                                              side_effect=swap))
        self.assertIn("name", report)

    def test_an_entry_left_out(self):
        real = pack._write_answers_copy

        def drop(src, kept, *args):
            return real(src, kept[:-1], *args)
        report = self.caught(pack.A_FIELDS, mock.patch.object(pack_answers, "_write_answers_copy",
                                                              side_effect=drop))
        self.assertIn("29 song entries, the old pack has 30 song entries", report)

    def test_a_date_changed(self):
        real = pack._central

        def later(info, offset, name=None):
            if si._entry_name(info) == "Ben&Ben - Leaves.lrc":
                info = copy.copy(info)
                info.date_time = (2030, 1, 1, 0, 0, 0)
            return real(info, offset, name)
        report = self.caught(pack.A_FIELDS, mock.patch.object(pack_answers, "_central", side_effect=later))
        self.assertIn("sample.zip: Ben&Ben - Leaves.lrc — date\n", report)

    def test_answers_other_than_the_rows_chosen(self):
        real = pack._write_answers_copy

        def other(src, kept, tmp, manifest, answers, *args):
            return real(src, kept, tmp, manifest, answers + b"RA09999,extra\r\n", *args)
        self.caught(pack.A_NEW, mock.patch.object(pack_answers, "_write_answers_copy", side_effect=other))

    def test_a_failure_while_writing_leaves_nothing(self):
        calls = []
        real = pack._copy_entry

        def fail_later(old, info, dst):
            calls.append(info)
            if len(calls) == 5:
                raise OSError("disk full")
            return real(old, info, dst)
        with mock.patch.object(pack_answers, "_copy_entry", side_effect=fail_later):
            code, report = add_answers(self.old, self.csv, self.new_dir)
        self.assertEqual(code, 1, report)
        self.assertIn("disk full", report)
        self.assert_nothing_written()

    def test_one_bad_pack_of_two_renames_neither(self):
        second_dir = os.path.join(self.root, "second")
        os.makedirs(second_dir)
        second = os.path.join(second_dir, "other.zip")
        code, report = build(self.src, second)
        self.assertEqual(code, 0, report)
        real = pack._check_copy

        def second_fails(src, new, label, *args):
            found = real(src, new, label, *args)
            return found + ([(pack.A_BYTES, ["x"])] if label == "other.zip" else [])
        with mock.patch.object(pack_answers, "_check_copy", side_effect=second_fails):
            code, report = add_answers([self.old, second], self.csv, self.new_dir)
        self.assertEqual(code, 1, report)
        self.assert_nothing_written()

    def test_the_check_compares_the_bytes_themselves(self):
        # two zips whose entry differs in one byte (each zip right in itself): "differs"
        paths = []
        for i, data in enumerate((b"MThd abc", b"MThd abd")):
            path = os.path.join(self.root, "z%d.zip" % i)
            sl.write_pack(path, [("A - B.mp3", data, False)])
            paths.append(path)
        with zipfile.ZipFile(paths[0]) as za, zipfile.ZipFile(paths[1]) as zb:
            self.assertEqual(pack._same_bytes(za, za.infolist()[0], zb, zb.infolist()[0]), "differs")
            self.assertEqual(pack._same_bytes(za, za.infolist()[0], za, za.infolist()[0]), "equal")


# ---------------------------------------------------------------- zips not made by pack.build


class NoSeek:
    """A file zipfile cannot seek in: it writes a data descriptor after each entry."""

    def __init__(self, fh):
        self.fh = fh

    def write(self, data):
        return self.fh.write(data)

    def tell(self):
        return self.fh.tell()

    def seek(self, *_args):
        raise OSError("not seekable")

    def flush(self):
        self.fh.flush()


class TestOtherZips(AnswersCase):
    def test_entries_with_data_descriptors(self):
        doc = {"format": 1, "id": "streamed", "files": [{"filename": "Ben&Ben - Leaves.mp3",
                                                         "kind": "audio"}]}
        path = os.path.join(self.root, "streamed", "streamed.zip")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as fh, zipfile.ZipFile(NoSeek(fh), "w") as zf:
            zf.writestr(zipfile.ZipInfo(pack.MANIFEST, (2026, 1, 2, 3, 4, 6)), json.dumps(doc))
            for name, deflate in (("Ben&Ben - Leaves.mp3", False), ("Ben&Ben - Leaves.lrc", True),
                                  ("A - Kar.kar", True)):
                info = zipfile.ZipInfo(name, (2025, 5, 6, 7, 8, 10))
                info.compress_type = zipfile.ZIP_DEFLATED if deflate else zipfile.ZIP_STORED
                zf.writestr(info, self.sample["files"].get(name, sl.MIDI_BYTES))
        with zipfile.ZipFile(path) as zf:
            self.assertTrue(all(i.flag_bits & 0x08 for i in zf.infolist()), "data descriptors")
        code, report = add_answers(path, self.csv, self.new_dir)
        self.assertEqual(code, 0, report)
        new = os.path.join(self.new_dir, "streamed.zip")
        self.assertEqual(raw_entries(new), raw_entries(path))

        def descriptors(zpath):
            """The 16 bytes after each song entry's data (zipfile itself never reads them)."""
            data = read(zpath)
            with zipfile.ZipFile(zpath) as zf:
                out = []
                for i in zf.infolist():
                    if si._entry_name(i) not in (pack.MANIFEST, pack.ANSWERS):
                        n, m = struct.unpack_from("<HH", data, i.header_offset + 26)
                        end = i.header_offset + 30 + n + m + i.compress_size
                        out.append(data[end:end + 16])
                return out
        old_dd = descriptors(path)
        self.assertTrue(all(d[:4] == b"PK\x07\x08" for d in old_dd))
        self.assertEqual(descriptors(new), old_dd, "each data descriptor copied with its entry")
        self.assertEqual(answer_ids(answers_in(new)), ["RA00001", "RA00002", "RA00004", "RA00007"])
        out = manifest_of(new)
        self.assertEqual(list(out), ["format", "id", "answers", "files"],
                         "no \"made_by\": \"answers\" before \"files\"")
        with zipfile.ZipFile(new) as zf:
            self.assertIsNone(zf.testzip())

    def test_zip64_records_when_offsets_and_sizes_pass_the_limit(self):
        with mock.patch.object(pack_answers, "_ZIP64_LIMIT", 40):
            code, report = add_answers(self.old, self.csv, self.new_dir)
        self.assertEqual(code, 0, report)
        raw = read(self.new)
        self.assertIn(b"PK\x06\x06", raw, "the ZIP64 end record")
        self.assertIn(b"PK\x06\x07", raw, "its locator")
        with zipfile.ZipFile(self.new) as zf:
            self.assertIsNone(zf.testzip())
            infos = zf.infolist()
        self.assertEqual(raw_entries(self.new), raw_entries(self.old))
        self.assertTrue(all(pack._has_zip64(i.extra) for i in infos[1:]),
                        "every entry past offset 40: its offset in a ZIP64 record")
        self.assertEqual(infos[0].header_offset, 0)
        self.assertGreater(infos[0].file_size, 40, "the song list's sizes in a ZIP64 record")
        self.assertTrue(pack._has_zip64(infos[0].extra))

    def test_a_zip_comment_is_kept(self):
        with zipfile.ZipFile(self.old, "a") as zf:
            zf.comment = b"made for Rae"
        code, report = add_answers(self.old, self.csv, self.new_dir)
        self.assertEqual(code, 0, report)
        with zipfile.ZipFile(self.new) as zf:
            self.assertEqual(zf.comment, b"made for Rae")


# ---------------------------------------------------------------- refusals and --out


class TestRefusals(AnswersCase):
    def refused(self, reason, zips=None, out=None, answers=None, **kw):
        code, report = add_answers(zips or self.old, answers or self.csv, out or self.new_dir, **kw)
        self.assertEqual(code, 1, report)
        self.assertIn("REFUSED (nothing written):", report)
        self.assertIn(reason, report)
        return report

    def test_the_zips_own_folder_needs_force(self):
        self.refused(pack.R_SAME_FOLDER, out=self.old_dir)
        self.assertEqual(os.listdir(self.old_dir), ["sample.zip"])
        self.assertEqual(read(self.old), self.old_bytes)
        link = os.path.join(self.root, "link-to-old")
        os.symlink(self.old_dir, link)
        self.refused(pack.R_SAME_FOLDER, out=link)            # the same folder by another path
        self.assertEqual(read(self.old), self.old_bytes)
        self.added()                                          # elsewhere: the wanted pack
        code, report = add_answers(self.old, self.csv, self.old_dir, force=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(os.listdir(self.old_dir), ["sample.zip"], "no temp file left")
        self.assertEqual(read(self.old), read(self.new), "replaced in place by the same pack")

    def test_an_existing_output_needs_force(self):
        with open(self.new, "wb") as fh:
            fh.write(b"an older one")
        self.refused(pack.R_EXISTS)
        self.assertEqual(read(self.new), b"an older one")
        self.added(force=True)
        self.assertEqual(answer_ids(answers_in(self.new))[0], "RA00001")

    def test_a_temp_file_from_another_run(self):
        stale = os.path.join(self.new_dir, ".sample.zip.part")
        with open(stale, "wb") as fh:
            fh.write(b"another run")
        self.refused(pack.R_TEMP)
        self.assertEqual(read(stale), b"another run", "never removed")
        self.added(force=True)
        self.assertEqual(os.listdir(self.new_dir), ["sample.zip"])

    def test_two_zips_with_one_name(self):
        other = os.path.join(self.root, "elsewhere")
        os.makedirs(other)
        code, report = build(self.src, os.path.join(other, "sample.zip"))
        self.assertEqual(code, 0, report)
        self.refused(pack.R_SAME_OUTPUT, zips=[self.old, os.path.join(other, "sample.zip")])
        self.assert_nothing_written()

    def test_zips_that_are_not_packs(self):
        bare = os.path.join(self.root, "bare.zip")
        sl.write_pack(bare, [("A - B.mp3", sl.MP3_BYTES, False)])
        bad_list = os.path.join(self.root, "badlist.zip")
        sl.write_pack(bad_list, [(pack.MANIFEST, b'{"format": 2}', True)])
        junk = os.path.join(self.root, "junk.zip")
        with open(junk, "wb") as fh:
            fh.write(b"PK not a zip")
        report = self.refused(pack.R_NO_LIST, zips=[bare, bad_list, junk, self.old])
        self.assertIn(pack.R_BAD_PACK, report)
        self.assertIn("bare.zip: no karaeoke-pack.json", report)
        self.assert_nothing_written()

    def test_encrypted_entries_cannot_be_checked(self):
        enc = os.path.join(self.root, "enc.zip")
        sl.write_pack(enc, [(pack.MANIFEST, b'{"format": 1}', True), ("A - B.mp3", b"x", False)])
        raw = bytearray(read(enc))
        raw[raw.rfind(b"A - B.mp3") - 46 + 8] |= 0x01        # its central record: encrypted
        with open(enc, "wb") as fh:
            fh.write(bytes(raw))
        self.refused(pack.R_CANNOT_CHECK, zips=enc)
        self.assert_nothing_written()

    def test_answers_too_large_for_the_library(self):
        big = os.path.join(self.root, "big.csv")
        write_answers(big, [answer("RA00001", "names", note="la " * 30_000)])
        with mock.patch.object(si, "INFLATE_CAP", 50_000):
            self.refused(pack.R_ANSWERS_TOO_BIG, answers=big)
        self.assert_nothing_written()

    def test_bad_input_is_exit_2(self):
        bad_columns = os.path.join(self.root, "bad.csv")
        for header in ([c for c in HEADER if c != "Files B"], [c for c in HEADER if c != "Answer id"],
                       [c for c in HEADER if c != "Keyed by"], [c for c in HEADER if c != "Files A"]):
            write_answers(bad_columns, [], header=header)
            code, report = add_answers(self.old, bad_columns, self.new_dir)
            self.assertEqual(code, 2, report)
            self.assertIn("no \"", report)
        latin = os.path.join(self.root, "latin.csv")
        with open(latin, "wb") as fh:
            fh.write(",".join(HEADER).encode("utf-8") + b"\r\nRA1,caf\xe9\r\n")
        for zips, answers, out in (
                ([self.old], latin, self.new_dir),
                ([self.old], os.path.join(self.root, "missing.csv"), self.new_dir),
                ([os.path.join(self.root, "missing.zip")], self.csv, self.new_dir),
                ([self.csv], self.csv, self.new_dir),                     # not a .zip
                ([self.old], self.csv, os.path.join(self.root, "missing")),
                ([], self.csv, self.new_dir)):
            code, report = add_answers(zips, answers, out)
            self.assertEqual(code, 2, report)
        self.assert_nothing_written()

    def test_the_command_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pack.main(["add-answers", self.old, "--answers", self.csv,
                                        "--out", self.new_dir]), 0)
            self.assertEqual(pack.main(["add-answers", self.old, "--answers", self.csv,
                                        "--out", self.new_dir]), 1)          # it exists
            self.assertEqual(pack.main(["add-answers", self.old, "--answers", self.csv,
                                        "--out", self.new_dir, "--force"]), 0)
            self.assertEqual(pack.main(["add-answers", self.old, "--out", self.new_dir]), 2)
            self.assertEqual(pack.main(["add-answers", "--answers", self.csv, "--out",
                                        self.new_dir]), 2)
        self.assertIn("wrote " + self.new, out.getvalue())
        self.assertEqual(raw_entries(self.new), raw_entries(self.old))


# ---------------------------------------------------------------- the answers CSV itself


class TestParseAnswers(unittest.TestCase):
    def test_records_are_cut_as_written(self):
        rows = [answer("RA1", "names", note="a\nb"), answer("RA2", "files", ["X.mp3"])]
        for terminator in ("\r\n", "\n"):
            data = csv_bytes(rows, terminator=terminator)
            bom, header, cells, records = pack._parse_answers(data)
            self.assertEqual(bom, "﻿")
            self.assertEqual(cells, HEADER)
            self.assertEqual(header, ",".join(HEADER) + terminator)
            self.assertEqual("".join(r for r, _ in records), data.decode("utf-8")[1 + len(header):])
            self.assertEqual([c[0] for _, c in records], ["RA1", "RA2"])
        data = csv_bytes(rows, bom=False).replace(b"\r\nRA2", b"\r\n\r\nRA2")   # a blank line
        bom, _h, _c, records = pack._parse_answers(data)
        self.assertEqual((bom, len(records)), ("", 2), "a blank line is not a row")

    def test_rows_by_files_and_by_names(self):
        table = pack._answers_of(csv_bytes([
            answer("RA1", "names"), answer("RA2", " files ", ["A - B.mp3"]),
            answer("RA3", "files"), answer("RA4", "", ["C - D.mp3"]),
            answer("RA5", "files", [sl.NFD_MP3], ["E - F.lrc"])]), "x.csv")
        self.assertEqual(table.keys[0], None)
        self.assertEqual(table.keys[1], frozenset(["A - B.mp3"]), "\"Keyed by\" stripped")
        self.assertEqual(table.keys[2], frozenset(), "by files, naming no file")
        self.assertEqual(table.keys[3], None, "not \"files\": read by names (song_groups' rule)")
        self.assertEqual(table.keys[4], frozenset([sf.norm_name(sl.NFD_MP3), "E - F.lrc"]))
        self.assertEqual(table.always, [0, 2, 3])
        self.assertEqual(table.select({"E - F.lrc"}), [0, 2, 3, 4])
        self.assertEqual(table.split([0, 2, 3, 4]), (2, 2))


if __name__ == "__main__":
    unittest.main()
