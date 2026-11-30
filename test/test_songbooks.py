#!/usr/bin/env python3
"""
test_songbooks.py — which songbooks a library has, and what the code does with them
(tools/songbooks.py and its users).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

The code knows two songbooks, MY and MIDI. Every other one is declared by the library in
DATA_DIR/songbooks.json. These tests pin: every rule parse() rejects and the default orders;
load() with no file, an unreadable one, one that is not JSON, a BOM and a broken rule;
catalog_entry()'s shape; parse_name with and without a declared tag; the catalog's "songbooks"
entry in both phases, and one problem for a bad file; changed() noticing an edited file; a pack
manifest that names a songbook the library lacks; the compact body's "songbooks"; pack.py's
--songbook check; and the audio title repair, which only the songbooks that ask for it get.

Stdlib unittest only. Python 3.7+.
"""

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
sys.path.insert(0, HERE)

import pack  # noqa: E402
import sample_library as sl  # noqa: E402
import serve  # noqa: E402
import library_api  # noqa: E402
import relay  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_files as sf  # noqa: E402
import song_groups as sg  # noqa: E402
import song_index as si  # noqa: E402
import songbooks  # noqa: E402
from test_song_catalog import by_filename, patch_group  # noqa: E402
from test_song_index import Lib  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks


def doc(*books, **extra):
    """A songbooks.json document of these entries (strings are bare tags)."""
    out = {"format": 1, "songbooks": [{"tag": b} if isinstance(b, str) else b for b in books]}
    out.update(extra)
    return out


def write_file(root, text=None, raw=None):
    path = os.path.join(root, songbooks.FILE_NAME)
    with open(path, "wb") as fh:
        fh.write(raw if raw is not None else text.encode("utf-8"))
    return path


def temp_dir(test) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


class TestParseRejects(unittest.TestCase):
    def rejects(self, document, *words):
        with self.assertRaises(ValueError) as caught:
            songbooks.parse(document)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_not_an_object_or_the_wrong_format(self):
        for bad in (None, [], "x", 1, [{"format": 1}]):
            self.rejects(bad)
        for bad in ({}, {"format": 2}, {"format": "1"}, {"format": True}, {"format": 1.0, "x": 1}):
            with self.subTest(bad=bad):
                if bad.get("format") == 1.0:
                    songbooks.parse(bad)            # 1.0 == 1 in JSON terms, as the contract has it
                else:
                    self.rejects(bad, "format")

    def test_songbooks_must_be_a_list_of_objects(self):
        self.rejects({"format": 1, "songbooks": {"tag": "SBA"}}, "list")
        self.rejects({"format": 1, "songbooks": ["SBA"]}, "songbook 1", "object")

    def test_a_tag_is_capitals_and_digits_a_capital_first_at_most_16(self):
        for tag in ("sba", "1SB", "SB A", "SB-A", "", "A" * 17, None, 5, ["SBA"], "SBÄ"):
            with self.subTest(tag=tag):
                self.rejects({"format": 1, "songbooks": [{"tag": tag}]}, "songbook 1", "tag")
        self.rejects({"format": 1, "songbooks": [{}]}, "tag")
        for tag in ("S", "A" + "1" * 15, "SB1", "X9Z"):
            self.assertIn(tag, songbooks.parse(doc(tag)).tags)

    def test_the_built_in_tags_and_repeats_are_refused(self):
        self.rejects(doc("MY"), "MY", "built in")
        self.rejects(doc("MIDI"), "MIDI", "built in")
        self.rejects(doc("SBA", "SBB", "SBA"), "SBA", "twice")

    def test_a_name_is_1_to_40_characters_after_trimming(self):
        for name in ("", "   ", "x" * 41, 5, None, ["a"]):
            with self.subTest(name=name):
                self.rejects(doc({"tag": "SBA", "name": name}), "SBA", "name")
        self.assertEqual(songbooks.parse(doc({"tag": "SBA", "name": "  Book  "})).name("SBA"), "Book")
        self.assertEqual(songbooks.parse(doc({"tag": "SBA", "name": "x" * 40})).name("SBA"), "x" * 40)

    def test_number_digits_is_an_int_1_to_9(self):
        for digits in (0, 10, -1, True, "5", 5.0, 1.5, [5]):
            with self.subTest(digits=digits):
                self.rejects(doc({"tag": "SBA", "number_digits": digits}), "SBA", "number_digits")
        self.assertEqual(songbooks.parse(doc({"tag": "SBA", "number_digits": 1})).digits, (("SBA", 1),))
        self.assertEqual(songbooks.parse(doc({"tag": "SBA", "number_digits": 9})).digits, (("SBA", 9),))

    def test_the_two_rules_are_true_or_false(self):
        for key in ("genre_field", "audio_title_junk"):
            for bad in (1, 0, "true", None, []):
                with self.subTest(key=key, bad=bad):
                    self.rejects(doc({"tag": "SBA", key: bad}), "SBA", key)

    def test_the_order_lists(self):
        for key in ("plays_first", "number_order"):
            self.rejects(doc("SBA", **{key: "SBA"}), key)
            self.rejects(doc("SBA", **{key: ["SBA", 5]}), key)
            self.rejects(doc("SBA", **{key: ["SBA", "SBZ"]}), key, "SBZ", "not a songbook")
            self.rejects(doc("SBA", **{key: ["SBA", "SBA"]}), key, "twice")
            self.rejects(doc("SBA", **{key: ["sba"]}), key, "sba")
            self.assertEqual(len(songbooks.parse(doc("SBA", **{key: ["MIDI", "MY", "SBA"]})).plays_first), 3)

    def test_a_broken_rule_rejects_the_whole_file(self):
        good, bad = {"tag": "SBA"}, {"tag": "SBB", "number_digits": 0}
        self.rejects(doc(good, bad), "SBB")
        self.rejects(doc(bad, good), "SBB")


class TestParseDefaults(unittest.TestCase):
    def test_no_songbooks_is_the_built_in_pair(self):
        for document in ({"format": 1}, {"format": 1, "songbooks": []}):
            self.assertEqual(songbooks.parse(document), songbooks.BUILTIN)
        self.assertEqual(songbooks.BUILTIN.tags, frozenset(("MY", "MIDI")))
        self.assertEqual(songbooks.BUILTIN.plays_first, ("MY", "MIDI"))
        self.assertEqual(songbooks.BUILTIN.number_order, ("MY", "MIDI"))
        self.assertEqual(songbooks.BUILTIN.name("MY"), "My songs")
        self.assertEqual(songbooks.BUILTIN.genre, frozenset(("MIDI",)), "MIDI always has a genre field")
        self.assertEqual(songbooks.BUILTIN.audio_title_junk, frozenset())

    def test_the_default_order_is_my_then_the_declared_in_file_order_then_midi(self):
        sb = songbooks.parse(doc("SBB", "SBA", "SBC"))
        self.assertEqual(sb.plays_first, ("MY", "SBB", "SBA", "SBC", "MIDI"))
        self.assertEqual(sb.number_order, ("MY", "SBB", "SBA", "SBC", "MIDI"))
        self.assertEqual(sb.tags, frozenset(("MY", "MIDI", "SBA", "SBB", "SBC")))

    def test_a_tag_a_list_leaves_out_follows_the_ones_it_names_in_the_default_order(self):
        sb = songbooks.parse(doc("SBA", "SBB", "SBC", plays_first=["SBC"], number_order=["MIDI", "SBB"]))
        self.assertEqual(sb.plays_first, ("SBC", "MY", "SBA", "SBB", "MIDI"))
        self.assertEqual(sb.number_order, ("MIDI", "SBB", "MY", "SBA", "SBC"))

    def test_the_sample_library_has_its_documented_orders_and_rules(self):
        self.assertEqual(SB.plays_first, ("MY", "SBA", "MIDI", "SBB", "SBC"))
        self.assertEqual(SB.number_order, ("MY", "SBA", "SBB", "SBC", "MIDI"))
        self.assertEqual(SB.genre, frozenset(("MIDI", "SBC")))
        self.assertEqual(SB.audio_title_junk, frozenset(("SBB",)))
        self.assertEqual(dict(SB.digits), {"SBA": 5, "SBB": 5, "SBC": 6})
        self.assertEqual(SB.name("SBA"), "Songbook A")
        self.assertEqual(SB.name("ZZ"), "ZZ", "a tag it does not know names itself")

    def test_unknown_keys_are_ignored(self):
        sb = songbooks.parse({"format": 1, "colour": "red",
                              "songbooks": [{"tag": "SBA", "icon": "x"}]})
        self.assertEqual(sb.tags, frozenset(("MY", "MIDI", "SBA")))

    def test_the_plays_rank(self):
        self.assertEqual([SB.plays_rank(t) for t in ("MY", "SBA", "MIDI", "SBB", "SBC")], [0, 1, 2, 3, 4])
        self.assertEqual(SB.plays_rank("KPOP"), 5, "a tag it does not know ranks after every known one")
        self.assertEqual(SB.plays_rank(""), 5)


class TestLoad(unittest.TestCase):
    def test_no_file_is_the_built_in_pair_and_no_reason(self):
        self.assertEqual(songbooks.load(temp_dir(self)), (songbooks.BUILTIN, None))
        self.assertEqual(songbooks.load(os.path.join(temp_dir(self), "missing")), (songbooks.BUILTIN, None))

    def test_a_good_file(self):
        root = temp_dir(self)
        sl.write_songbooks(root)
        self.assertEqual(songbooks.load(root), (SB, None))

    def test_a_byte_order_mark_is_fine(self):
        root = temp_dir(self)
        write_file(root, raw=b"\xef\xbb\xbf" + json.dumps(sl.SAMPLE_SONGBOOKS).encode("utf-8"))
        self.assertEqual(songbooks.load(root), (SB, None))

    def test_a_file_that_cannot_be_opened(self):
        root = temp_dir(self)
        os.mkdir(os.path.join(root, songbooks.FILE_NAME))      # a folder where the file should be
        books, reason = songbooks.load(root)
        self.assertIs(books, songbooks.BUILTIN)
        self.assertTrue(reason.startswith("cannot open"), reason)

    def test_text_that_is_not_json_or_not_utf8(self):
        for raw in (b"{not json", b"", b"\xff\xfe\x00", b"\xc3\x28"):
            with self.subTest(raw=raw):
                root = temp_dir(self)
                write_file(root, raw=raw)
                self.assertEqual(songbooks.load(root), (songbooks.BUILTIN, "not UTF-8 JSON"))

    def test_a_file_over_one_megabyte(self):
        root = temp_dir(self)
        write_file(root, raw=b" " * (1024 * 1024 + 1))
        self.assertEqual(songbooks.load(root), (songbooks.BUILTIN, "larger than 1 MB"))

    def test_a_rule_broken_gives_the_built_in_pair_and_the_reason(self):
        root = temp_dir(self)
        write_file(root, text=json.dumps(doc("SBA", {"tag": "SBB", "number_digits": 12})))
        books, reason = songbooks.load(root)
        self.assertIs(books, songbooks.BUILTIN)
        self.assertEqual(reason, "songbook SBB: number_digits is 1-9")
        write_file(root, text="[]")
        self.assertEqual(songbooks.load(root), (songbooks.BUILTIN, "not a JSON object"))

    def test_the_notice_text_carries_the_reason(self):
        self.assertEqual(songbooks.NOTICE_BAD_SONGBOOKS.format(reason="not UTF-8 JSON"),
                         "the songbooks cannot be read (not UTF-8 JSON); only MY and MIDI are songbooks")


class TestCatalogEntry(unittest.TestCase):
    def test_the_shape(self):
        self.assertEqual(songbooks.catalog_entry(SB), {
            "books": [{"tag": "MY", "name": "My songs"},
                      {"tag": "SBA", "name": "Songbook A", "digits": 5},
                      {"tag": "SBB", "name": "Songbook B", "digits": 5},
                      {"tag": "SBC", "name": "Songbook C", "digits": 6},
                      {"tag": "MIDI", "name": "MIDI"}],
            "plays_first": ["MY", "SBA", "MIDI", "SBB", "SBC"],
            "genre": ["MIDI", "SBC"],
            "audio_title_junk": ["SBB"]})

    def test_the_built_in_pair(self):
        self.assertEqual(songbooks.catalog_entry(songbooks.BUILTIN), {
            "books": [{"tag": "MY", "name": "My songs"}, {"tag": "MIDI", "name": "MIDI"}],
            "plays_first": ["MY", "MIDI"], "genre": ["MIDI"], "audio_title_junk": []})

    def test_books_follow_number_order_and_the_sets_are_sorted(self):
        sb = songbooks.parse(doc({"tag": "SBZ", "genre_field": True}, {"tag": "SBA", "genre_field": True},
                                 number_order=["SBA", "SBZ"]))
        entry = songbooks.catalog_entry(sb)
        self.assertEqual([b["tag"] for b in entry["books"]], ["SBA", "SBZ", "MY", "MIDI"])
        self.assertEqual(entry["genre"], ["MIDI", "SBA", "SBZ"])

    def test_it_is_json(self):
        entry = songbooks.catalog_entry(SB)
        self.assertEqual(json.loads(json.dumps(entry)), entry)


class TestParseNameUnderTheLibrarysSongbooks(unittest.TestCase):
    def test_a_tag_is_a_tag_only_when_declared(self):
        name = "00001 - Artist - Title - SBA.kar"
        self.assertEqual(sf.parse_name(name, SB)["source"], "SBA")
        self.assertEqual(sf.parse_name(name, SB)["name"], "Title")
        built_in = sf.parse_name(name, songbooks.BUILTIN)
        self.assertEqual((built_in["source"], built_in["name"]), ("", "Title - SBA"))
        self.assertEqual(sf.parse_name("x - SBA.mid", SB)["source"], "SBA")
        self.assertEqual(sf.parse_name("x - SBA.mid", songbooks.BUILTIN),
                         {"code": None, "name": "SBA", "artistName": "x", "langName": "", "source": ""})

    def test_my_and_midi_are_always_tags(self):
        for books in (SB, songbooks.BUILTIN):
            self.assertEqual(sf.parse_name("1 - A - B - MY.kar", books)["source"], "MY")
            self.assertEqual(sf.parse_name("1 - A - B - OPM - MIDI.kar", books)["langName"], "OPM")

    def test_the_genre_field_belongs_to_the_songbook_that_declares_it(self):
        self.assertEqual(sf.parse_name("1 - A - B - OPM - SBC.mid", SB)["langName"], "OPM")
        self.assertEqual(sf.parse_name("1 - A - B - OPM - SBA.mid", SB)["langName"], "")
        self.assertEqual(sf.parse_name("1 - A - B - OPM - SBA.mid", SB)["name"], "B - OPM")


# ---------------------------------------------------------------- the catalog


def catalog_notices(built):
    return [n for n in built["notices"] if n["path"] == songbooks.FILE_NAME]


class TestCatalogSongbooks(unittest.TestCase):
    NAMES = ("00001 - Artist - Song - SBA.kar", "Plain - Song.mp3")

    def lib(self, books=None):
        lib = Lib(self)
        if books is None:
            os.remove(os.path.join(lib.root, songbooks.FILE_NAME))
        else:
            sl.write_songbooks(lib.root, books)
        lib.song(self.NAMES[0], sl.MIDI_BYTES)
        lib.song(self.NAMES[1], sl.MP3_BYTES)
        return lib

    def test_both_phases_carry_the_songbooks_entry(self):
        patch_group(self)
        lib = self.lib(sl.SAMPLE_SONGBOOKS)
        for phase2 in (False, True):
            built = sc.build(lib.root, phase2=phase2)
            self.assertEqual(built["phase"], 2 if phase2 else 1)
            self.assertEqual(built["songbooks"], songbooks.catalog_entry(SB), phase2)
            self.assertEqual(catalog_notices(built), [], "a good file is no notice")
            self.assertEqual(by_filename(built)[self.NAMES[0]]["source"], "SBA")
            with open(os.path.join(lib.root, sc.CATALOG_NAME), "rb") as fh:
                self.assertEqual(json.loads(fh.read())["songbooks"], built["songbooks"])

    def test_no_file_is_the_built_in_pair_and_no_notice(self):
        patch_group(self)
        lib = self.lib(None)
        built = sc.build(lib.root)
        self.assertEqual(built["songbooks"], songbooks.catalog_entry(songbooks.BUILTIN))
        self.assertEqual(catalog_notices(built), [])
        row = by_filename(built)[self.NAMES[0]]
        self.assertEqual((row["source"], row["name"]), ("MY", "Song - SBA"), "SBA is part of the title")

    def test_a_bad_file_is_one_problem_in_both_phases_and_the_built_in_pair_is_used(self):
        group = patch_group(self)
        lib = self.lib(None)
        write_file(lib.root, text=json.dumps(doc({"tag": "SBA", "number_digits": 0})))
        want = [{"level": "problem", "path": "songbooks.json",
                 "text": songbooks.NOTICE_BAD_SONGBOOKS.format(reason="songbook SBA: number_digits is 1-9")}]
        for phase2 in (False, True):
            built = sc.build(lib.root, phase2=phase2)
            self.assertEqual(catalog_notices(built), want, "phase %d" % built["phase"])
            self.assertEqual(built["songbooks"], songbooks.catalog_entry(songbooks.BUILTIN))
            row = by_filename(built)[self.NAMES[0]]
            self.assertEqual((row["source"], row["name"]), ("MY", "Song - SBA"))
        self.assertIs(group.call_args[1]["songbooks"], songbooks.BUILTIN, "grouped with the built-in pair")

    def test_the_problem_sits_among_the_sorted_notices(self):
        patch_group(self)
        lib = self.lib(None)
        write_file(lib.root, text="{")
        lib.song("lyrics only.lrc", sl.LRC_BYTES)
        built = sc.build(lib.root, phase2=False)
        keys = [(n["path"], n["text"], n["level"]) for n in built["notices"]]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(catalog_notices(built)), 1)
        self.assertGreater(len(built["notices"]), 1)

    def test_the_library_plays_first_order_ranks_the_copies(self):
        patch_group(self)
        lib = Lib(self)                                         # the sample: SBA before SBB
        lib.song("02 - Some Artist - Some Song - SBB.kar", sl.MIDI_BYTES)
        lib.song("01 - Some Artist - Some Song - SBA.kar", sl.MIDI_BYTES + b"2")
        built = sc.build(lib.root)
        [song] = built["songs"]
        first = built["files"][song["plays_first"]]["source"]
        self.assertEqual(first, "SBA")
        write_file(lib.root, text=json.dumps(doc("SBA", "SBB", plays_first=["SBB"])))
        built = sc.build(lib.root)
        [song] = built["songs"]
        self.assertEqual(built["files"][song["plays_first"]]["source"], "SBB")


class TestChanged(unittest.TestCase):
    def test_an_edited_songbooks_file_turns_changed_true(self):
        patch_group(self)
        lib = Lib(self)
        lib.song("A - Song.mp3", sl.MP3_BYTES)
        built = sc.build(lib.root)
        self.assertFalse(sc.changed(built, lib.index(), SB))
        self.assertFalse(sc.changed(built, lib.index()), "without songbooks only the sources count")
        edited = copy.deepcopy(sl.SAMPLE_SONGBOOKS)
        edited["songbooks"][0]["name"] = "Another name"
        sl.write_songbooks(lib.root, edited)
        books, reason = songbooks.load(lib.root)
        self.assertIsNone(reason)
        self.assertTrue(sc.changed(built, lib.index(), books), "a name changed")
        self.assertFalse(sc.changed(built, lib.index()), "the sources did not")
        sl.write_songbooks(lib.root)
        self.assertFalse(sc.changed(built, lib.index(), songbooks.load(lib.root)[0]), "back as it was")
        os.remove(os.path.join(lib.root, songbooks.FILE_NAME))
        self.assertTrue(sc.changed(built, lib.index(), songbooks.load(lib.root)[0]), "the file is gone")

    def test_every_part_of_the_entry_counts(self):
        patch_group(self)
        lib = Lib(self)
        lib.song("A - Song.mp3", sl.MP3_BYTES)
        built = sc.build(lib.root)
        variants = {
            "plays_first": dict(sl.SAMPLE_SONGBOOKS, plays_first=["SBC"]),
            "number_order": dict(sl.SAMPLE_SONGBOOKS, number_order=["SBC"]),
            "digits": dict(sl.SAMPLE_SONGBOOKS, songbooks=[dict(b, number_digits=7) for b in sl.SAMPLE_SONGBOOKS["songbooks"]]),
            "junk": dict(sl.SAMPLE_SONGBOOKS, songbooks=[dict(b, audio_title_junk=True) for b in sl.SAMPLE_SONGBOOKS["songbooks"]]),
        }
        for what, document in variants.items():
            with self.subTest(what=what):
                self.assertTrue(sc.changed(built, lib.index(), songbooks.parse(document)))

    def test_a_catalog_without_the_entry_has_changed_when_songbooks_are_given(self):
        patch_group(self)
        lib = Lib(self)
        built = sc.build(lib.root)
        old = {k: v for k, v in built.items() if k != "songbooks"}
        self.assertTrue(sc.changed(old, lib.index(), SB))
        self.assertFalse(sc.changed(old, lib.index()))


class TestUnknownManifestSongbook(unittest.TestCase):
    def test_the_note_and_the_facts_stay(self):
        lib = Lib(self)
        os.remove(os.path.join(lib.root, songbooks.FILE_NAME))     # only MY and MIDI are songbooks
        manifest = {"format": 1, "songbook": "SBA",
                    "files": [{"filename": "Gloc-9 - Upuan.mp3", "health": "ok", "length_s": 12.5}]}
        lib.pack("p.zip", [(si.PACK_MANIFEST, json.dumps(manifest).encode(), True),
                           ("Gloc-9 - Upuan.mp3", sl.MP3_BYTES, False),
                           ("Other - Song - SBA.kar", sl.MIDI_BYTES, True)])
        built = sc.build(lib.root, phase2=False)
        files = by_filename(built)
        self.assertEqual(files["Gloc-9 - Upuan.mp3"]["source"], "", "its untagged files have none")
        self.assertEqual((files["Gloc-9 - Upuan.mp3"]["health"], files["Gloc-9 - Upuan.mp3"]["length_s"]),
                         ("ok", 12.5), "the pack's facts are used")
        self.assertEqual(files["Other - Song - SBA.kar"]["source"], "", "SBA is no tag here: a title")
        notes = [n for n in built["notices"] if n["text"] == sc.NOTICE_UNKNOWN_SONGBOOK.format(tag="SBA")]
        self.assertEqual(notes, [{"level": "note", "path": "song_packs/p.zip",
                                  "text": "the pack's songbook SBA is not one of this library's songbooks; "
                                          "its untagged files have none"}], "one note for the pack")
        self.assertEqual([n for n in built["notices"] if n["text"] == sc.NOTICE_BAD_MANIFEST], [])

    def test_a_declared_songbook_is_no_note(self):
        lib = Lib(self)
        lib.pack("p.zip", [(si.PACK_MANIFEST, json.dumps({"format": 1, "songbook": "SBC"}).encode(), True),
                           ("Gloc-9 - Upuan.mp3", sl.MP3_BYTES, False)])
        built = sc.build(lib.root, phase2=False)
        self.assertEqual(by_filename(built)["Gloc-9 - Upuan.mp3"]["source"], "SBC")
        self.assertEqual([n for n in built["notices"] if "songbook" in n["text"]], [])


# ---------------------------------------------------------------- the compact body


class TestCompactBody(unittest.TestCase):
    FILES = [{"kind": "midi", "filename": "a.kar", "source": "SBA", "code": 1, "name": "A",
              "artistName": "X", "langName": ""},
             {"kind": "audio", "filename": "b.mp3", "source": "MY", "code": None, "name": "B",
              "artistName": "", "langName": ""},
             {"kind": "midi", "filename": "c.kar", "source": "", "code": 3, "name": "C",
              "artistName": "", "langName": ""}]

    def test_the_dictionary_starts_with_the_empty_tag_and_meets_the_rest(self):
        self.assertEqual(relay._COMPACT_SOURCES, ("",))
        body = relay._compact_song_rows({"files": self.FILES})
        self.assertEqual(body["sources"], ["", "SBA", "MY"])
        self.assertEqual([r[3] for r in body["rows"]], [1, 2, 0])

    def test_the_body_carries_the_librarys_books(self):
        entry = songbooks.catalog_entry(SB)
        body = relay._compact_song_rows({"files": self.FILES, "songbooks": entry})
        self.assertEqual(body["songbooks"], entry["books"])
        self.assertIn("songbooks", relay._compact_song_rows({"files": self.FILES, "songs": [], "songbooks": entry}))

    def test_without_a_usable_entry_the_key_is_absent(self):
        for entry in (None, [], "x", {}, {"books": None}, {"books": "x"}, {"books": {"SBA": 1}}, 5):
            with self.subTest(entry=entry):
                body = relay._compact_song_rows({"files": self.FILES, "songbooks": entry})
                self.assertNotIn("songbooks", body)
        self.assertNotIn("songbooks", relay._compact_song_rows({"files": self.FILES}))
        self.assertNotIn("songbooks", relay._compact_song_rows(None))
        self.assertEqual(relay._compact_song_rows({"files": self.FILES, "songbooks": {"books": []}})["songbooks"], [])


class TestLibraryChangedInTheServer(unittest.TestCase):
    """library_api._library_changed also notices an edited songbooks.json."""

    def setUp(self):
        patch_group(self)
        self.root = temp_dir(self)
        sl.build_data_dir(self.root)
        self.built = sc.build(self.root)
        for target, name, value in ((serve, "DATA_DIR", self.root), (library_api, "_library_changed_cache", None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(library_api, "LIBRARY_CHANGED_TTL", 0.0)
        p.start()
        self.addCleanup(p.stop)

    def changed(self):
        library_api._library_changed_cache = None
        return library_api._library_changed(("key",), self.built["sources"], self.built["songbooks"])

    def test_an_edited_songbooks_file_is_noticed(self):
        self.assertFalse(self.changed())
        edited = copy.deepcopy(sl.SAMPLE_SONGBOOKS)
        edited["number_order"] = ["MIDI"]
        sl.write_songbooks(self.root, edited)
        self.assertTrue(self.changed())
        sl.write_songbooks(self.root)
        self.assertFalse(self.changed())

    def test_the_catalog_info_keeps_the_entry_beside_the_sources(self):
        with mock.patch.object(library_api, "_catalog_info_cache", None), \
                mock.patch.object(library_api, "_song_catalog_path", return_value=os.path.join(self.root, sc.CATALOG_NAME)):
            _key, summary, _notices, sources, books = library_api._catalog_info()
        self.assertEqual(sources, self.built["sources"])
        self.assertEqual(books, songbooks.catalog_entry(SB))
        self.assertEqual(summary["sources"], len(sources))


# ---------------------------------------------------------------- pack.py


class TestPackSongbookOption(unittest.TestCase):
    def setUp(self):
        self.root = temp_dir(self)
        self.data = os.path.join(self.root, "data")
        sl.write_songbooks(self.data)
        self.src = os.path.join(self.root, "src")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "00001 - A - B - SBA.kar"), "wb") as fh:
            fh.write(sl.MIDI_BYTES)
        self.out = os.path.join(self.root, "out.zip")
        p = mock.patch.dict(os.environ, {"KARAEOKE_DATA_DIR": self.data})
        p.start()
        self.addCleanup(p.stop)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pack.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_an_unknown_songbook_exits_2_and_lists_the_libraries_tags_in_number_order(self):
        for argv in (("build", self.src, "--out", self.out, "--songbook", "XX"),
                     ("verify", self.out, "--against", self.src, "--songbook", "XX")):
            code, out, _err = self.main(*argv)
            self.assertEqual(code, 2, argv[0])
            self.assertIn("--songbook must be one of MY, SBA, SBB, SBC, MIDI", out)
        self.assertFalse(os.path.exists(self.out))

    def test_a_declared_songbook_is_accepted(self):
        code, out, _err = self.main("build", self.src, "--out", self.out, "--songbook", "SBA",
                                    "--version", "2026-11-29")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.main("verify", self.out, "--against", self.src, "--songbook", "SBA")[0], 0)

    def test_the_list_follows_the_librarys_own_number_order(self):
        sl.write_songbooks(self.data, doc("SBZ", "SBY", number_order=["SBY"]))
        code, out, _err = self.main("build", self.src, "--out", self.out, "--songbook", "SBA")
        self.assertEqual(code, 2)
        self.assertIn("--songbook must be one of SBY, MY, SBZ, MIDI", out)

    def test_a_library_without_the_file_knows_only_my_and_midi(self):
        os.remove(os.path.join(self.data, songbooks.FILE_NAME))
        code, out, err = self.main("build", self.src, "--out", self.out, "--songbook", "SBA")
        self.assertEqual((code, err), (2, ""), "no file is no notice")
        self.assertIn("--songbook must be one of MY, MIDI", out)

    def test_a_bad_file_is_said_once_on_stderr_and_the_built_in_pair_is_used(self):
        write_file(self.data, text="{")
        code, out, err = self.main("build", self.src, "--out", self.out, "--songbook", "SBA")
        self.assertEqual(code, 2)
        self.assertEqual(err, songbooks.NOTICE_BAD_SONGBOOKS.format(reason="not UTF-8 JSON") + "\n")
        self.assertIn("--songbook must be one of MY, MIDI", out)

    def test_add_and_my_songs_read_the_data_folder_they_are_given(self):
        other = os.path.join(self.root, "other")
        os.makedirs(other)
        sl.write_songbooks(other, doc("SBQ"))
        with mock.patch.object(pack, "_songbooks_of", wraps=pack._songbooks_of) as read:
            self.main("add", self.src, "--data", other, "--json")
            self.main("my-songs", "--data", other, "--date", "2026-11-29")
            self.assertEqual([c.args for c in read.call_args_list], [(other,), (other,)])
            read.reset_mock()
            self.main("verify", self.out, "--against", self.src)
            self.main("build", self.src, "--out", self.out)
            self.assertEqual([c.args for c in read.call_args_list], [(None,), (None,)],
                             "every other command: the default data folder")


# ---------------------------------------------------------------- the audio title repair


class TestAudioTitleJunk(unittest.TestCase):
    JUNK = "éé3Hello World"

    def group(self, tag, books, ext=".mp3"):
        name = "00001 - Some Artist - %s - %s%s" % (self.JUNK, tag, ext)
        row = {"label": "f0", "filename": name}
        row.update(sf.parse_name(name, books))
        return sg.group([row], [], songbooks=books)["songs"][0]["title"]

    def test_the_repair_applies_to_an_audio_file_of_a_junk_songbook(self):
        self.assertEqual(self.group("SBB", SB), "Hello World")

    def test_an_audio_file_of_another_songbook_keeps_the_same_title(self):
        for tag in ("SBA", "SBC", "MY", "MIDI"):
            with self.subTest(tag=tag):
                self.assertIn("Hello World", self.group(tag, SB))
                self.assertNotEqual(self.group(tag, SB), "Hello World")
                self.assertIn("é", self.group(tag, SB))

    def test_a_midi_file_of_a_junk_songbook_is_not_repaired(self):
        self.assertIn("é", self.group("SBB", SB, ext=".kar"))

    def test_the_library_decides_which_songbook_has_the_rule(self):
        only_a = songbooks.parse(doc({"tag": "SBA", "audio_title_junk": True}, "SBB"))
        self.assertEqual(self.group("SBA", only_a), "Hello World")
        self.assertIn("é", self.group("SBB", only_a))
        self.assertIn("é", self.group("SBB", songbooks.BUILTIN), "SBB is no songbook: the title keeps it")

    def test_group_needs_the_songbooks(self):
        with self.assertRaises(TypeError):
            sg.group([], [])


if __name__ == "__main__":
    unittest.main()
