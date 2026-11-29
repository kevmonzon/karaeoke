#!/usr/bin/env python3
"""
test_song_files.py — the naming and pairing rules every song source shares (tools/song_files.py).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

Song packs and data/songs/ read files by one set of rules, so a folder of songs behaves the same
before and after it is packed. These tests pin each NAMING rule, each PAIRING rule, every notice
text, norm_name (the form ids will use), the MP4 track check, and the made-up sample library in
test/sample_library.py end to end. That the rules read the real library as the catalog builders
before song packs read it was proven on the real library, by hand, in song packs M2 — never here.

Stdlib unittest only. Python 3.7+.
"""

import os
import random
import struct
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
sys.path.insert(0, HERE)

import song_files as sf  # noqa: E402
import songbooks  # noqa: E402
import sample_library as sl  # noqa: E402
from sample_library import box, full_box, mp4_file, trak  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks


def reading(code, artist, name, lang="", source=""):
    return {"code": code, "name": name, "artistName": artist, "langName": lang, "source": source}


def song(kind, filename, lyrics=None):
    return {"kind": kind, "filename": filename, "lyrics": lyrics}


def note(name, text):
    return {"level": "note", "name": name, "text": text}


def problem(name, text):
    return {"level": "problem", "name": name, "text": text}


class Reader:
    """A read(offset, length) over bytes that records every request."""

    def __init__(self, data: bytes):
        self.data = data
        self.calls = []

    def __call__(self, offset, length):
        self.calls.append((offset, length))
        return self.data[offset:offset + length]

    @property
    def total(self):
        return sum(length for _, length in self.calls)


class Sparse(Reader):
    """A virtual file of `size` bytes: the given (offset, bytes) regions, zeros elsewhere."""

    def __init__(self, size, regions):
        super().__init__(b"")
        self.size = size
        self.regions = regions

    def __call__(self, offset, length):
        self.calls.append((offset, length))
        out = bytearray(max(0, min(length, self.size - offset)))
        for start, data in self.regions:
            lo, hi = max(offset, start), min(offset + len(out), start + len(data))
            if lo < hi:
                out[lo - offset:hi - offset] = data[lo - start:hi - start]
        return bytes(out)


def tracks(data: bytes) -> dict:
    return sf.mp4_tracks(Reader(data), len(data))


def result(video, audio, hevc, ok=True):
    return {"video": video, "audio": audio, "hevc": hevc, "ok": ok}


NOT_OK = result(False, False, False, ok=False)


# ---------------------------------------------------------------- norm_name

class TestNormName(unittest.TestCase):
    def test_nfd_becomes_nfc(self):
        self.assertEqual(sf.norm_name("Beyoncé - Café.mp3"), "Beyoncé - Café.mp3")
        self.assertEqual(sf.norm_name("Beyoncé.mp3"), "Beyoncé.mp3")

    def test_control_characters_are_removed(self):
        self.assertEqual(sf.norm_name("Ctrl\x81Char - Song.mp3"), "CtrlChar - Song.mp3")
        # as the real library has them: mojibake C1 controls and DEL
        self.assertEqual(sf.norm_name("05085 - Paul Anka - You\x92re Having-My Baby - SBA.kar"),
                         "05085 - Paul Anka - Youre Having-My Baby - SBA.kar")
        self.assertEqual(sf.norm_name("a\x00b\x07c\td\ne\x1ff\x7fg\x9fh"), "abcdefgh")

    def test_a_control_between_a_letter_and_its_accent_does_not_block_nfc(self):
        self.assertEqual(sf.norm_name("e\x81́"), "é")

    def test_only_category_cc_goes(self):
        # format (Cf), space separators and compatibility forms are not control characters,
        # and NFC (not NFKC) keeps fullwidth digits and the slash/question look-alikes
        for kept in ("a​b", "a b", "１２", "AC∕DC", "Why﹖", "あ"):
            self.assertEqual(sf.norm_name(kept), kept)

    def test_result_is_nfc_without_controls_and_stable(self):
        samples = ["", "plain.mid", "Beyoncé.mp3", "x\x81́y", "각", "Å\x7f"]
        for s in samples:
            n = sf.norm_name(s)
            self.assertEqual(unicodedata.normalize("NFC", n), n)
            self.assertFalse(any(unicodedata.category(c) == "Cc" for c in n))
            self.assertEqual(sf.norm_name(n), n)

    def test_case_is_kept(self):
        self.assertEqual(sf.norm_name("ABC - def.MP3"), "ABC - def.MP3")


# ---------------------------------------------------------------- parse_name

class TestParseName(unittest.TestCase):
    def test_full_grammar(self):
        self.assertEqual(sf.parse_name("1 - Bryan Chong - Tahan - International - MIDI.mid", SB),
                         reading(1, "Bryan Chong", "Tahan", "International", "MIDI"))

    def test_the_plans_examples(self):
        cases = {
            "05973 - Police - Roxanne - SBA.kar": reading(5973, "Police", "Roxanne", source="SBA"),
            "28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid":
                reading(28744, "Barry Manilow", "Copacabana (Spanish Version)", "International", "MIDI"),
            "Ben&Ben - Leaves.mp3": reading(None, "Ben&Ben", "Leaves"),
            "101 - Ben&Ben - Leaves.kar": reading(101, "Ben&Ben", "Leaves"),
            "311 - Amber.mp3": reading(None, "311", "Amber"),
            "Moira Dela Torre feat. Jason Marvin - Ikaw At Ako (Live).mp4":
                reading(None, "Moira Dela Torre feat. Jason Marvin", "Ikaw At Ako (Live)"),
            "Leaves.mp3": reading(None, "", "Leaves"),
        }
        for filename, want in cases.items():
            self.assertEqual(sf.parse_name(filename, SB), want, filename)

    def test_always_a_dict_with_exactly_these_keys(self):
        for filename in ("", ".mp3", " - ", "-", "   ", "No Code Here - Artist - Title.mid", "SBA"):
            r = sf.parse_name(filename, SB)
            self.assertIsInstance(r, dict, filename)
            self.assertEqual(set(r), {"code", "name", "artistName", "langName", "source"})

    # -- the separator

    def test_a_hyphen_without_spaces_belongs_to_the_name(self):
        self.assertEqual(sf.parse_name("Jay-Z - 99 Problems.mp3", SB), reading(None, "Jay-Z", "99 Problems"))
        self.assertEqual(sf.parse_name("Gloc-9 - Upuan - MY.kar", SB), reading(None, "Gloc-9", "Upuan", source="MY"))
        self.assertEqual(sf.parse_name("21-Savage - a lot.mp3", SB), reading(None, "21-Savage", "a lot"))
        self.assertEqual(sf.parse_name("Anti-Hero.mp3", SB), reading(None, "", "Anti-Hero"))

    def test_only_space_hyphen_space_separates(self):
        self.assertEqual(sf.parse_name("A -B - C.mp3", SB), reading(None, "A -B", "C"))
        self.assertEqual(sf.parse_name("A- B - C.mp3", SB), reading(None, "A- B", "C"))
        self.assertEqual(sf.parse_name("A – B.mp3", SB), reading(None, "", "A – B"))   # en dash

    def test_extra_spaces_around_a_separator_are_trimmed_from_the_fields(self):
        self.assertEqual(sf.parse_name("A  -  B.mp3", SB), reading(None, "A", "B"))

    def test_a_number_joined_by_a_bare_hyphen_is_not_a_dial_number(self):
        # today's regex `^(\d+)\s*-\s*` read 12 here; the exact separator does not
        self.assertEqual(sf.parse_name("12-Title - SBA.mid", SB), reading(None, "", "12-Title", source="SBA"))
        self.assertEqual(sf.parse_name("12 -A - B - SBA.mid", SB), reading(None, "12 -A", "B", source="SBA"))

    # -- the songbook tag

    def test_every_songbook_tag_in_exact_capitals(self):
        for tag in sorted(SB.tags):
            r = sf.parse_name("7 - Artist - Title - %s.mid" % tag, SB)
            self.assertEqual((r["code"], r["artistName"], r["source"]), (7, "Artist", tag), tag)

    def test_only_a_tag_the_library_declares_is_a_tag(self):
        # the sample library declares SBA; with only the built-in songbooks "x - SBA" is a title
        self.assertEqual(sf.parse_name("1 - A - B - SBA.kar", SB), reading(1, "A", "B", source="SBA"))
        self.assertEqual(sf.parse_name("1 - A - B - SBA.kar", songbooks.BUILTIN),
                         reading(1, "A", "B - SBA"))
        self.assertEqual(sf.parse_name("1 - A - B - MY.kar", songbooks.BUILTIN),
                         reading(1, "A", "B", source="MY"))
        self.assertEqual(sf.parse_name("1 - A - B - OPM - MIDI.kar", songbooks.BUILTIN),
                         reading(1, "A", "B", "OPM", "MIDI"))

    def test_a_genre_is_read_only_for_a_songbook_with_a_genre_field(self):
        no_genre = songbooks.parse({"format": 1, "songbooks": [{"tag": "SBC"}]})
        self.assertEqual(sf.parse_name("1 - A - B - KPOP - SBC.mid", no_genre),
                         reading(1, "A", "B - KPOP", source="SBC"))
        self.assertEqual(sf.parse_name("1 - A - B - KPOP - SBC.mid", SB),
                         reading(1, "A", "B", "KPOP", "SBC"))

    def test_a_tag_in_other_capitals_is_part_of_the_title(self):
        self.assertEqual(sf.parse_name("Song - Midi.mid", SB), reading(None, "Song", "Midi"))
        self.assertEqual(sf.parse_name("00001 - A - B - sba.mid", SB), reading(1, "A", "B - sba"))
        self.assertEqual(sf.parse_name("00001 - A - B - Sbb.mid", SB), reading(1, "A", "B - Sbb"))
        self.assertEqual(sf.parse_name("00001 - A - B - My.mid", SB), reading(1, "A", "B - My"))

    def test_spaces_around_the_tag_are_ignored(self):
        self.assertEqual(sf.parse_name("1 - A - B -  SBA .kar", SB), reading(1, "A", "B", source="SBA"))

    def test_the_tag_is_the_last_field_only(self):
        self.assertEqual(sf.parse_name("1 - A - SBA - B.kar", SB), reading(1, "A", "SBA - B"))

    def test_a_name_that_is_only_a_tag_is_a_title(self):
        self.assertEqual(sf.parse_name("SBA.kar", SB), reading(None, "", "SBA"))
        self.assertEqual(sf.parse_name("MIDI.mid", SB), reading(None, "", "MIDI"))

    def test_my_is_a_songbook(self):
        self.assertEqual(sf.parse_name("101 - Ben&Ben - Leaves - MY.kar", SB),
                         reading(101, "Ben&Ben", "Leaves", source="MY"))

    # -- the dial number

    def test_a_dial_number_needs_two_more_fields_and_a_tag_counts(self):
        self.assertEqual(sf.parse_name("00099 - Bosom Buddies - SBA.kar", SB),
                         reading(99, "", "Bosom Buddies", source="SBA"))
        self.assertEqual(sf.parse_name("311 - Amber.mp3", SB), reading(None, "311", "Amber"))
        self.assertEqual(sf.parse_name("311 - Amber - Down.mp3", SB), reading(311, "Amber", "Down"))
        self.assertEqual(sf.parse_name("42 - SBA.kar", SB), reading(None, "", "42", source="SBA"))
        self.assertEqual(sf.parse_name("00042.mid", SB), reading(None, "", "00042"))

    def test_dial_number_is_an_int_and_leading_zeros_go(self):
        self.assertEqual(sf.parse_name("000400 - Stephen Speaks - Passenger Seat - AD - SBC.mid", SB)["code"], 400)

    def test_a_digit_artist_after_a_dial_number(self):
        self.assertEqual(sf.parse_name("00001 - 112 - Crazy Over You - SBA.kar", SB),
                         reading(1, "112", "Crazy Over You", source="SBA"))

    def test_the_number_field_must_be_all_digits(self):
        self.assertEqual(sf.parse_name("12a - A - B.mid", SB), reading(None, "12a", "A - B"))
        self.assertEqual(sf.parse_name(" 12 - A - B.mid", SB), reading(None, "12", "A - B"))
        self.assertEqual(sf.parse_name("12  - A - B.mid", SB), reading(None, "12", "A - B"))

    def test_digits_are_the_same_set_todays_parser_used(self):
        # str.isdecimal(), the \d of the regex the builders before song packs used: fullwidth
        # digits are a dial number
        r = sf.parse_name("１２ - A - B - SBA.kar", SB)
        self.assertEqual(r["code"], 12)
        self.assertIsNone(sf.parse_name("² - A - B - SBA.kar", SB)["code"])   # superscript: not decimal

    # -- genre and title

    def test_genre_only_before_a_genre_songbook_with_three_fields(self):
        self.assertEqual(sf.parse_name("1 - A - B - KPOP - SBC.mid", SB), reading(1, "A", "B", "KPOP", "SBC"))
        self.assertEqual(sf.parse_name("1 - A - B - OPM - MIDI.mid", SB), reading(1, "A", "B", "OPM", "MIDI"))
        self.assertEqual(sf.parse_name("1 - A - B - SBC.mid", SB), reading(1, "A", "B", source="SBC"))
        self.assertEqual(sf.parse_name("1 - A - B - C - SBA.kar", SB), reading(1, "A", "B - C", source="SBA"))
        self.assertEqual(sf.parse_name("1 - A - B - C - SBB.mid", SB), reading(1, "A", "B - C", source="SBB"))
        self.assertEqual(sf.parse_name("1 - A - B - C - MY.mid", SB), reading(1, "A", "B - C", source="MY"))

    def test_without_a_tag_everything_after_the_artist_is_the_title(self):
        self.assertEqual(sf.parse_name("1 - A - B - C - D.mid", SB), reading(1, "A", "B - C - D"))
        self.assertEqual(sf.parse_name("A - B - C.mp3", SB), reading(None, "A", "B - C"))

    def test_a_title_with_separators_is_rejoined_and_trimmed(self):
        self.assertEqual(sf.parse_name("42 - Artist - Some - Long - Title - OPM - MIDI.mid", SB),
                         reading(42, "Artist", "Some - Long - Title", "OPM", "MIDI"))
        self.assertEqual(sf.parse_name("42 - Artist -  Spaced Title  - SBA.kar", SB),
                         reading(42, "Artist", "Spaced Title", source="SBA"))

    def test_one_field_is_a_title_with_no_artist(self):
        self.assertEqual(sf.parse_name("Leaves.mp3", SB), reading(None, "", "Leaves"))
        self.assertEqual(sf.parse_name("Leaves - SBA.mp3", SB), reading(None, "", "Leaves", source="SBA"))

    def test_the_extension_goes_by_splitext(self):
        self.assertEqual(sf.parse_name("A - B.C.mp3", SB)["name"], "B.C")
        self.assertEqual(sf.parse_name("A - B.tar.gz", SB)["name"], "B.tar")
        self.assertEqual(sf.parse_name("A - B", SB)["name"], "B")
        self.assertEqual(sf.parse_name("Ft. Somebody - Title.mp3", SB)["artistName"], "Ft. Somebody")

    def test_names_are_read_as_given_not_normalised(self):
        self.assertEqual(sf.parse_name("Beyoncé - Café.mp3", SB), reading(None, "Beyoncé", "Café"))
        self.assertEqual(sf.parse_name("Ctrl\x81Char - Song.mp3", SB)["artistName"], "Ctrl\x81Char")


# ---------------------------------------------------------------- pair_files

class TestPairFiles(unittest.TestCase):
    def pair(self, *names):
        return sf.pair_files(list(names))

    def test_empty(self):
        self.assertEqual(sf.pair_files([]), ([], []))

    def test_a_midi_file_alone_is_a_midi_song(self):
        for ext in sf.MIDI_EXTS:
            self.assertEqual(self.pair("A - B" + ext), ([song("midi", "A - B" + ext)], []), ext)

    def test_audio_alone_is_an_audio_song_without_lyrics(self):
        for ext in sf.AUDIO_EXTS:
            self.assertEqual(self.pair("A - B" + ext), ([song("audio", "A - B" + ext)], []), ext)

    def test_audio_with_lyrics(self):
        for ext in sf.LYRIC_EXTS + sf.MIDI_EXTS:
            self.assertEqual(self.pair("A - B.mp3", "A - B" + ext),
                             ([song("audio", "A - B.mp3", "A - B" + ext)], []), ext)

    def test_a_midi_beside_audio_with_no_better_lyrics_is_its_lyrics(self):
        # today's SBB audio: X.mp3 + X.mid is one audio song, and no notice
        stem = "00005 - Whitney Houston - I Wanna Dance With Somebody - SBB"
        self.assertEqual(self.pair(stem + ".mp3", stem + ".mid"),
                         ([song("audio", stem + ".mp3", stem + ".mid")], []))

    def test_a_video_is_a_video_song(self):
        for ext in sf.VIDEO_EXTS:
            self.assertEqual(self.pair("A - B" + ext), ([song("video", "A - B" + ext)], []), ext)

    def test_lyrics_alone_are_a_problem(self):
        for ext in sf.LYRIC_EXTS:
            self.assertEqual(self.pair("A - B" + ext), ([], [problem("A - B" + ext, sf.NOTICE_LYRICS_ALONE)]), ext)

    def test_anything_else_is_not_supported(self):
        for name in ("A.wma", "A.avi", "A.mkv", "A.cdg", "A.part", "README", "A.mp3.bak", "A.zip"):
            self.assertEqual(self.pair(name), ([], [problem(name, sf.NOTICE_UNSUPPORTED)]), name)

    def test_extensions_match_in_any_case(self):
        self.assertEqual(self.pair("A.MP3", "A.Lrc"), ([song("audio", "A.MP3", "A.Lrc")], []))
        self.assertEqual(self.pair("A.KAR"), ([song("midi", "A.KAR")], []))
        self.assertEqual(self.pair("A.Mp4"), ([song("video", "A.Mp4")], []))
        self.assertEqual(self.pair("A.WMA"), ([], [problem("A.WMA", sf.NOTICE_UNSUPPORTED)]))

    def test_lyrics_priority_lrc_then_midi_then_vtt_srt_then_txt(self):
        chain = ["A.lrc", "A.kar", "A.mid", "A.midi", "A.vtt", "A.srt", "A.txt"]
        winners = ["A.lrc", "A.kar", "A.mid", "A.midi", "A.srt", "A.vtt", "A.txt"]
        for i, want in enumerate(winners):
            left = [n for n in chain if n not in winners[:i]]
            songs, _ = sf.pair_files(["A.mp3"] + left)
            audio = [s for s in songs if s["kind"] == "audio"]
            self.assertEqual(audio, [song("audio", "A.mp3", want)], left)

    def test_ties_go_by_filename(self):
        songs, notices = self.pair("T.mp3", "T.mid", "T.kar")
        self.assertEqual(songs, [song("midi", "T.mid"), song("audio", "T.mp3", "T.kar")])
        self.assertEqual(notices, [note("T.mid", sf.NOTICE_MIDI_NOT_LYRICS.format(other="T.mp3"))])
        songs, notices = self.pair("T.mp3", "T.vtt", "T.srt")
        self.assertEqual(songs, [song("audio", "T.mp3", "T.srt")])
        self.assertEqual(notices, [problem("T.vtt", sf.NOTICE_LYRICS_NOT_USED.format(other="T.srt"))])

    def test_a_midi_not_picked_stays_its_own_midi_song_with_a_note(self):
        songs, notices = self.pair("X.mp3", "X.lrc", "X.mid")
        self.assertEqual(songs, [song("midi", "X.mid"), song("audio", "X.mp3", "X.lrc")])
        self.assertEqual(notices, [note("X.mid", "also a MIDI song of its own; X.mp3 uses other lyrics")])

    def test_a_second_lyrics_file_is_a_problem(self):
        songs, notices = self.pair("X.mp3", "X.lrc", "X.txt")
        self.assertEqual(songs, [song("audio", "X.mp3", "X.lrc")])
        self.assertEqual(notices, [problem("X.txt", "a second lyrics file; X.lrc is used")])

    def test_the_same_name_as_mid_and_kar_gives_two_midi_songs_and_notes(self):
        songs, notices = self.pair("X.mid", "X.kar")
        self.assertEqual(songs, [song("midi", "X.kar"), song("midi", "X.mid")])
        self.assertEqual(notices, [note("X.kar", sf.NOTICE_SAME_NAME_MIDI), note("X.mid", sf.NOTICE_SAME_NAME_MIDI)])

    def test_two_unpicked_midis_beside_audio_carry_both_notes(self):
        songs, notices = self.pair("X.mp3", "X.lrc", "X.mid", "X.kar")
        self.assertEqual(songs, [song("midi", "X.kar"), song("midi", "X.mid"), song("audio", "X.mp3", "X.lrc")])
        not_lyrics = sf.NOTICE_MIDI_NOT_LYRICS.format(other="X.mp3")
        self.assertEqual(notices, [
            note("X.kar", not_lyrics), note("X.kar", sf.NOTICE_SAME_NAME_MIDI),
            note("X.mid", not_lyrics), note("X.mid", sf.NOTICE_SAME_NAME_MIDI),
        ])

    def test_several_audio_files_share_one_name_and_one_lyrics_file(self):
        songs, notices = self.pair("X.ogg", "X.mp3", "X.lrc", "X.mid")
        self.assertEqual(songs, [song("midi", "X.mid"), song("audio", "X.mp3", "X.lrc"),
                                 song("audio", "X.ogg", "X.lrc")])
        self.assertEqual(notices, [
            note("X.mid", sf.NOTICE_MIDI_NOT_LYRICS.format(other="X.mp3")),
            note("X.mp3", sf.NOTICE_SAME_NAME_AUDIO),
            note("X.ogg", sf.NOTICE_SAME_NAME_AUDIO),
        ])

    def test_lyrics_beside_a_video_are_not_used(self):
        self.assertEqual(self.pair("V.mp4", "V.lrc", "V.srt"), ([song("video", "V.mp4")], [
            problem("V.lrc", sf.NOTICE_LYRICS_BESIDE_VIDEO), problem("V.srt", sf.NOTICE_LYRICS_BESIDE_VIDEO)]))

    def test_audio_and_video_of_one_name_are_two_songs_and_the_audio_takes_the_lyrics(self):
        self.assertEqual(self.pair("V.mp4", "V.mp3", "V.lrc"),
                         ([song("audio", "V.mp3", "V.lrc"), song("video", "V.mp4")], []))

    def test_two_videos_of_one_name_are_two_songs_with_a_note(self):
        self.assertEqual(self.pair("V.mp4", "V.webm"), (
            [song("video", "V.mp4"), song("video", "V.webm")],
            [note("V.mp4", sf.NOTICE_SAME_NAME_VIDEO), note("V.webm", sf.NOTICE_SAME_NAME_VIDEO)]))

    def test_an_mp4_with_no_picture_pairs_as_audio_and_takes_the_lyrics(self):
        songs, notices = sf.pair_files(["V.mp4", "V.lrc"], audio_mp4={"V.mp4"})
        self.assertEqual((songs, notices), ([song("audio", "V.mp4", "V.lrc")], [note("V.mp4", sf.NOTICE_NO_PICTURE)]))

    def test_an_mp4_with_no_picture_beside_an_mp3_is_a_second_audio_song(self):
        songs, notices = sf.pair_files(["V.mp4", "V.mp3", "V.kar"], audio_mp4=["V.mp4"])
        self.assertEqual(songs, [song("audio", "V.mp3", "V.kar"), song("audio", "V.mp4", "V.kar")])
        self.assertEqual(notices, sorted([note("V.mp3", sf.NOTICE_SAME_NAME_AUDIO), note("V.mp4", sf.NOTICE_NO_PICTURE),
                                          note("V.mp4", sf.NOTICE_SAME_NAME_AUDIO)], key=lambda n: (n["name"], n["text"])))

    def test_audio_mp4_never_turns_other_formats_into_audio(self):
        # only ISO media files can be looked inside; a .webm named in audio_mp4 stays a video
        self.assertEqual(sf.pair_files(["V.webm", "V.lrc"], audio_mp4={"V.webm"}),
                         ([song("video", "V.webm")], [problem("V.lrc", sf.NOTICE_LYRICS_BESIDE_VIDEO)]))

    def test_a_midi_beside_a_video_is_its_own_song(self):
        self.assertEqual(self.pair("V.mp4", "V.kar"), ([song("midi", "V.kar"), song("video", "V.mp4")], []))

    def test_lyrics_beside_a_midi_without_audio_name_the_midi(self):
        # a gap in the PAIRING table (lyrics + MIDI, no audio): the MIDI plays its own lyrics
        self.assertEqual(self.pair("K.kar", "K.lrc"), ([song("midi", "K.kar")], [
            problem("K.lrc", sf.NOTICE_LYRICS_NOT_USED.format(other="K.kar"))]))
        self.assertEqual(self.pair("K.mid", "K.kar", "K.txt")[1][-1],
                         problem("K.txt", sf.NOTICE_LYRICS_NOT_USED.format(other="K.kar")))

    def test_unsupported_files_beside_a_song_are_problems_and_the_song_stands(self):
        self.assertEqual(self.pair("Disc.mp3", "Disc.cdg"),
                         ([song("audio", "Disc.mp3")], [problem("Disc.cdg", sf.NOTICE_UNSUPPORTED)]))

    def test_ignore_names_and_hidden_files_are_skipped(self):
        names = [".DS_Store", "desktop.ini", "Desktop.ini", "THUMBS.DB", "Thumbs.db", "._x.mp3", ".hidden.mid", ".lrc"]
        self.assertEqual(sf.pair_files(names), ([], []))
        self.assertEqual(self.pair("._x.mp3", "x.mp3"), ([song("audio", "x.mp3")], []))

    def test_names_pair_after_norm_name(self):
        nfd, nfc = "Beyoncé - Café", "Beyoncé - Café"
        self.assertEqual(self.pair(nfd + ".mp3", nfc + ".lrc"), ([song("audio", nfd + ".mp3", nfc + ".lrc")], []))
        self.assertEqual(self.pair("A\x81 - B.mp3", "A - B.lrc"), ([song("audio", "A\x81 - B.mp3", "A - B.lrc")], []))

    def test_one_name_in_two_normal_forms_is_two_audio_songs_with_the_note(self):
        nfd, nfc = "Café.mp3", "Café.mp3"
        songs, notices = self.pair(nfd, nfc)
        self.assertEqual(songs, [song("audio", nfc), song("audio", nfd)] if nfc < nfd else
                         [song("audio", nfd), song("audio", nfc)])
        self.assertEqual(sorted(n["name"] for n in notices), sorted([nfd, nfc]))
        self.assertTrue(all(n["text"] == sf.NOTICE_SAME_NAME_AUDIO for n in notices))

    def test_stems_are_case_sensitive(self):
        self.assertEqual(self.pair("a - b.mp3", "A - B.lrc"),
                         ([song("audio", "a - b.mp3")], [problem("A - B.lrc", sf.NOTICE_LYRICS_ALONE)]))

    def test_output_is_sorted_and_order_free(self):
        names = ["b.mp3", "a.lrc", "c.kar", "a.mp3", "c.mid", "z.wma", "y.lrc", "b.txt", "b.lrc"]
        want = sf.pair_files(sorted(names))
        rng = random.Random(7)
        for _ in range(20):
            shuffled = names[:]
            rng.shuffle(shuffled)
            self.assertEqual(sf.pair_files(shuffled), want)
        songs, notices = want
        self.assertEqual([s["filename"] for s in songs], sorted(s["filename"] for s in songs))
        self.assertEqual([n["name"] for n in notices], sorted(n["name"] for n in notices))

    def test_the_input_list_is_not_changed(self):
        names = ["b.mp3", "a.mp3", ".DS_Store"]
        sf.pair_files(names)
        self.assertEqual(names, ["b.mp3", "a.mp3", ".DS_Store"])

    def test_no_file_is_dropped_silently(self):
        rng = random.Random(11)
        exts = list(sf.MIDI_EXTS + sf.AUDIO_EXTS + sf.VIDEO_EXTS + sf.LYRIC_EXTS) + [".wma", ".cdg", ""]
        for _ in range(200):
            names = sorted({rng.choice("ABC") + rng.choice(exts) for _ in range(rng.randint(1, 12))})
            songs, notices = sf.pair_files(names)
            used = {s["filename"] for s in songs} | {s["lyrics"] for s in songs if s["lyrics"]}
            used |= {n["name"] for n in notices if n["level"] == "problem"}
            self.assertEqual(used, set(names), names)
            # a problem means the file is not used; a note means it is
            for n in notices:
                in_use = n["name"] in {s["filename"] for s in songs} | {s["lyrics"] for s in songs}
                self.assertEqual(n["level"] == "note", in_use, (names, n))

    def test_the_same_name_gives_two_songs_of_one_kind_only_with_a_note(self):
        rng = random.Random(13)
        exts = list(sf.MIDI_EXTS + sf.AUDIO_EXTS + sf.VIDEO_EXTS + sf.LYRIC_EXTS)
        for _ in range(200):
            names = sorted({"S" + rng.choice(exts) for _ in range(rng.randint(1, 8))})
            looked = {n for n in names if n.endswith(sf.MP4_FAMILY) and rng.random() < 0.5}
            songs, notices = sf.pair_files(names, audio_mp4=looked)
            for kind, text in (("midi", sf.NOTICE_SAME_NAME_MIDI), ("audio", sf.NOTICE_SAME_NAME_AUDIO),
                               ("video", sf.NOTICE_SAME_NAME_VIDEO)):
                of_kind = [s["filename"] for s in songs if s["kind"] == kind]
                noted = sorted(n["name"] for n in notices if n["text"] == text)
                self.assertEqual(noted, of_kind if len(of_kind) > 1 else [], names)


# ---------------------------------------------------------------- notices

class TestNotices(unittest.TestCase):
    def test_exact_texts(self):
        # The catalog, the add-songs check and these tests share the strings: a change here is a
        # change everywhere, so it has to be deliberate.
        self.assertEqual(sf.NOTICE_LYRICS_ALONE, "lyrics with no song file")
        self.assertEqual(sf.NOTICE_UNSUPPORTED, "format not supported")
        self.assertEqual(sf.NOTICE_MIDI_NOT_LYRICS, "also a MIDI song of its own; {other} uses other lyrics")
        self.assertEqual(sf.NOTICE_LYRICS_NOT_USED, "a second lyrics file; {other} is used")
        self.assertEqual(sf.NOTICE_LYRICS_BESIDE_VIDEO, "lyrics beside a video are not used")
        self.assertEqual(sf.NOTICE_SAME_NAME_MIDI, "two MIDI files share this name; both are songs")
        self.assertEqual(sf.NOTICE_SAME_NAME_AUDIO,
                         "several audio files share this name; each is a song with the same lyrics")
        self.assertEqual(sf.NOTICE_NO_PICTURE, "no picture track: played as audio")
        self.assertEqual(sf.NOTICE_SAME_NAME_VIDEO, "several video files share this name; each is a song")
        self.assertEqual(sf.NOTICE_HEVC, "HEVC video: may not play on this machine")

    def test_only_two_texts_take_a_filename(self):
        takes = sorted(n for n in dir(sf) if n.startswith("NOTICE_") and "{other}" in getattr(sf, n))
        self.assertEqual(takes, ["NOTICE_LYRICS_NOT_USED", "NOTICE_MIDI_NOT_LYRICS"])
        self.assertEqual(sf.NOTICE_LYRICS_NOT_USED.format(other="a {b}.lrc"), "a second lyrics file; a {b}.lrc is used")

    def test_pair_files_uses_every_pairing_notice(self):
        texts = set()
        for names in (["L.lrc"], ["W.wma"], ["X.mp3", "X.lrc", "X.mid"], ["X.mp3", "X.lrc", "X.txt"],
                      ["V.mp4", "V.lrc"], ["M.mid", "M.kar"], ["A.mp3", "A.ogg"]):
            texts |= {n["text"].split(";")[0] for n in sf.pair_files(names)[1]}
        pairing = [sf.NOTICE_LYRICS_ALONE, sf.NOTICE_UNSUPPORTED, sf.NOTICE_MIDI_NOT_LYRICS,
                   sf.NOTICE_LYRICS_NOT_USED, sf.NOTICE_LYRICS_BESIDE_VIDEO, sf.NOTICE_SAME_NAME_MIDI,
                   sf.NOTICE_SAME_NAME_AUDIO]
        self.assertEqual(texts, {t.split(";")[0] for t in pairing})


# ---------------------------------------------------------------- mp4_tracks

AVC = [(b"vide", b"avc1"), (b"soun", b"mp4a")]


class TestMp4Tracks(unittest.TestCase):
    def test_moov_at_the_start(self):
        self.assertEqual(tracks(mp4_file(AVC)), result(True, True, False))

    def test_moov_at_the_end(self):
        self.assertEqual(tracks(mp4_file(AVC, moov_at_end=True)), result(True, True, False))

    def test_a_64_bit_mdat_before_moov(self):
        data = mp4_file(AVC, moov_at_end=True, large_mdat=True)
        self.assertEqual(struct.unpack(">I", data[24:28])[0], 1)          # mdat really is 64-bit
        self.assertEqual(tracks(data), result(True, True, False))

    def test_a_64_bit_moov(self):
        moov = box(b"moov", full_box(b"mvhd", b"\x00" * 96) + trak(b"vide", b"avc1"), large=True)
        self.assertEqual(tracks(box(b"ftyp", b"isom\x00\x00\x02\x00") + box(b"mdat", b"\x00" * 8) + moov),
                         result(True, False, False))

    def test_size_zero_runs_to_the_end_of_the_file(self):
        moov = mp4_file(AVC)[24:]                  # moov + mdat after the 24-byte ftyp
        moov_len = struct.unpack(">I", moov[:4])[0]
        zero_moov = struct.pack(">I", 0) + moov[4:moov_len]
        self.assertEqual(tracks(box(b"ftyp", b"isom\x00\x00\x02\x00") + zero_moov), result(True, True, False))
        # an mdat of size 0 before moov swallows the rest: there is no moov to find
        data = box(b"ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4s", 0, b"mdat") + b"\x00" * 32 + moov[:moov_len]
        self.assertEqual(tracks(data), NOT_OK)

    def test_hevc(self):
        self.assertEqual(tracks(mp4_file([(b"vide", b"hvc1")])), result(True, False, True))
        self.assertEqual(tracks(mp4_file([(b"vide", b"hev1"), (b"soun", b"mp4a")])), result(True, True, True))
        self.assertEqual(tracks(mp4_file([(b"soun", b"hvc1")])), result(False, True, False))  # only video counts

    def test_no_picture_track(self):
        self.assertEqual(tracks(mp4_file([(b"soun", b"mp4a")])), result(False, True, False))

    def test_quicktime_layout_without_ftyp(self):
        data = box(b"wide") + box(b"mdat", b"\x00" * 40) + box(b"moov", trak(b"vide", b"hvc1", quicktime=True)
                                                              + trak(b"soun", b"lpcm", quicktime=True))
        self.assertEqual(tracks(data), result(True, True, True))

    def test_other_tracks_and_a_moov_with_no_tracks(self):
        self.assertEqual(tracks(mp4_file([(b"text", b"tx3g"), (b"subp", b"mp4s")])), result(False, False, False))
        self.assertEqual(tracks(box(b"ftyp", b"isom\x00\x00\x02\x00") + box(b"moov")), result(False, False, False))

    def test_truncated(self):
        whole = mp4_file(AVC)
        self.assertEqual(tracks(whole[:len(whole) // 2]), NOT_OK)        # inside moov
        at_end = mp4_file(AVC, moov_at_end=True)
        self.assertEqual(tracks(at_end[:60]), NOT_OK)                    # inside mdat, moov never reached
        self.assertEqual(tracks(whole[:5]), NOT_OK)
        self.assertEqual(tracks(b""), NOT_OK)

    def test_truncated_at_every_byte_never_raises(self):
        for data in (mp4_file(AVC), mp4_file(AVC, moov_at_end=True, large_mdat=True)):
            for cut in range(len(data)):
                r = tracks(data[:cut])
                self.assertEqual(set(r), {"video", "audio", "hevc", "ok"})
                if not r["ok"]:
                    self.assertEqual(r, NOT_OK)

    def test_damaged_bytes_never_raise(self):
        rng = random.Random(5)
        whole = mp4_file(AVC)
        for _ in range(500):
            data = bytearray(whole)
            for _ in range(rng.randint(1, 4)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            r = tracks(bytes(data))
            self.assertIn(r["ok"], (True, False))

    def test_a_short_read_is_truncation(self):
        data = mp4_file(AVC, moov_at_end=True)
        self.assertEqual(sf.mp4_tracks(Reader(data[:-10]), len(data)), NOT_OK)   # size says more than there is

    def test_a_box_that_overruns_its_parent(self):
        good = mp4_file([(b"vide", b"avc1")])
        moov_at = good.index(b"moov") - 4
        trak_at = good.index(b"trak") - 4
        bad = bytearray(good)
        bad[trak_at:trak_at + 4] = struct.pack(">I", 0x7FFFFFFF)
        self.assertEqual(tracks(bytes(bad)), NOT_OK)
        bad = bytearray(good)
        bad[moov_at:moov_at + 4] = struct.pack(">I", 4)                  # smaller than its header
        self.assertEqual(tracks(bytes(bad)), NOT_OK)

    def test_not_iso_media(self):
        for data in (b"This is a plain text file, not a video at all.\n" * 4,
                     bytes.fromhex("1a45dfa39f4286810142f7810142f2810442f381084282847765626d"),   # WebM
                     sl.MP3_BYTES, sl.MIDI_BYTES, b"\x00" * 64, bytes(range(256))):
            self.assertEqual(tracks(data), NOT_OK, data[:16])

    def test_reads_only_headers_and_moov_never_media_data(self):
        mdat = b"\xee" * 5000
        data = mp4_file(AVC, moov_at_end=True, large_mdat=True, mdat=mdat)
        start = data.index(mdat)
        reader = Reader(data)
        self.assertEqual(sf.mp4_tracks(reader, len(data)), result(True, True, False))
        for offset, length in reader.calls:
            self.assertFalse(offset < start + len(mdat) and offset + length > start, (offset, length))
        self.assertLess(reader.total, len(data) - len(mdat))

    def test_the_64_mb_cap(self):
        # A virtual 10 GB file: ftyp, a 64-bit mdat, then a moov that claims 65 MB.
        cap = 64 * 1024 * 1024
        size = 10 * 1024 ** 3
        ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00")
        moov_size = cap + 1024 * 1024
        moov_at = size - moov_size
        big = Sparse(size, [(0, ftyp), (len(ftyp), struct.pack(">I4sQ", 1, b"mdat", moov_at - len(ftyp))),
                            (moov_at, struct.pack(">I4s", moov_size, b"moov"))])
        self.assertEqual(sf.mp4_tracks(big, size), NOT_OK)
        self.assertIn((moov_at, 8), big.calls)                             # it did reach the moov
        self.assertLessEqual(big.total, cap)
        self.assertLess(big.total, 1024)                                   # headers only

        # the same 10 GB file with a small moov reads fine, still without touching mdat
        moov = box(b"moov", trak(b"vide", b"hvc1"))
        moov_at = size - len(moov)
        small = Sparse(size, [(0, ftyp), (len(ftyp), struct.pack(">I4sQ", 1, b"mdat", moov_at - len(ftyp))),
                              (moov_at, moov)])
        self.assertEqual(sf.mp4_tracks(small, size), result(True, False, True))
        self.assertLess(small.total, 1024)
        mdat_data = (len(ftyp) + 16, moov_at)
        self.assertFalse([c for c in small.calls if c[0] < mdat_data[1] and c[0] + c[1] > mdat_data[0]])

    def test_the_cap_counts_every_byte_read(self):
        data = mp4_file(AVC, moov_at_end=True)
        needed = Reader(data)
        sf.mp4_tracks(needed, len(data))
        with mock.patch.object(sf, "_MP4_READ_CAP", needed.total):
            self.assertEqual(tracks(data), result(True, True, False))
        with mock.patch.object(sf, "_MP4_READ_CAP", needed.total - 1):
            self.assertEqual(tracks(data), NOT_OK)

    def test_a_wall_of_tiny_boxes_is_not_walked_forever(self):
        data = box(b"free") * 50 + mp4_file(AVC)
        self.assertEqual(tracks(data), result(True, True, False))
        with mock.patch.object(sf, "_MP4_MAX_TOP_BOXES", 50):
            self.assertEqual(tracks(data), NOT_OK)


# ---------------------------------------------------------------- the sample library

class TestSampleLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = cls._tmp.name
        cls.expected = sl.build(cls.root)
        cls.folders = sl.folder_files(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def test_every_file_is_written_under_its_own_name(self):
        written = sorted(f + "/" + n if f else n for f, names in self.folders.items() for n in names)
        self.assertEqual(written, self.expected["files"])

    def test_no_two_names_in_a_folder_clash_on_apfs(self):
        for folder, names in self.folders.items():
            folded = [unicodedata.normalize("NFC", n).casefold() for n in names]
            self.assertEqual(len(folded), len(set(folded)), folder)

    def test_each_folder_pairs_as_expected(self):
        self.assertEqual(sorted(self.folders), sorted(self.expected["folders"]))
        for folder, names in self.folders.items():
            songs, notices = sf.pair_files(names)
            want = self.expected["folders"][folder]
            self.assertEqual(songs, want["songs"], folder)
            self.assertEqual(notices, want["notices"], folder)

    def test_every_song_name_reads_as_expected(self):
        main_files = sorted(f + "/" + s["filename"] if f else s["filename"]
                            for f, want in self.expected["folders"].items() for s in want["songs"])
        self.assertEqual(sorted(self.expected["names"]), main_files)
        for rel, want in self.expected["names"].items():
            self.assertEqual(sf.parse_name(rel.rsplit("/", 1)[-1], SB), want, rel)

    def test_files_never_pair_across_folders(self):
        clash = "30001 - Clash Artist - Clash Song - SBB"
        self.assertIn(song("midi", clash + ".mid"), self.expected["folders"]["kar"]["songs"])
        self.assertIn(song("audio", clash + ".mp3", clash + ".lrc"), self.expected["folders"]["audio"]["songs"])
        self.assertEqual(self.expected["folders"]["audio/sub1"]["songs"],
                         [song("audio", "Dup - Song.mp3", "Dup - Song.lrc")])
        self.assertEqual(self.expected["folders"]["audio/sub2"]["songs"], [song("audio", "Dup - Song.mp3")])
        self.assertNotIn(clash + ".mid", [n["name"] for n in self.expected["folders"]["kar"]["notices"]])
        # pairing the whole library as one folder would tie them together
        everything = [n for names in self.folders.values() for n in names]
        joined_songs, joined_notices = sf.pair_files(everything)
        self.assertIn(note(clash + ".mid", sf.NOTICE_MIDI_NOT_LYRICS.format(other=clash + ".mp3")), joined_notices)
        self.assertEqual([s["lyrics"] for s in joined_songs if s["filename"] == "Dup - Song.mp3"],
                         ["Dup - Song.lrc", "Dup - Song.lrc"])

    def test_skipped_files_are_neither_songs_nor_notices(self):
        mentioned = set()
        for folder, want in self.expected["folders"].items():
            for s in want["songs"]:
                mentioned |= {s["filename"], s["lyrics"]}
            mentioned |= {n["name"] for n in want["notices"]}
        for rel in self.expected["skipped"]:
            self.assertNotIn(rel.rsplit("/", 1)[-1], mentioned)
            self.assertTrue(os.path.isfile(self.path(rel)), rel)

    def test_no_file_is_dropped_silently(self):
        skipped = set(self.expected["skipped"])
        for folder, names in self.folders.items():
            songs, notices = sf.pair_files(names)
            used = {s["filename"] for s in songs} | {s["lyrics"] for s in songs if s["lyrics"]}
            used |= {n["name"] for n in notices}
            for n in names:
                rel = folder + "/" + n if folder else n
                self.assertTrue(n in used or rel in skipped, rel)

    def test_mp4_tracks_of_every_iso_media_song(self):
        isos = sorted(f + "/" + s["filename"] for f, want in self.expected["folders"].items()
                      for s in want["songs"] if s["filename"].lower().endswith(sf.MP4_FAMILY))
        self.assertEqual(sorted(self.expected["mp4"]), isos)
        for rel, want in self.expected["mp4"].items():
            with open(self.path(rel), "rb") as fh:
                def read(offset, length):
                    fh.seek(offset)
                    return fh.read(length)
                self.assertEqual(sf.mp4_tracks(read, os.path.getsize(self.path(rel))), want["tracks"], rel)

    def test_mp4_kind_and_notices_follow_from_the_tracks(self):
        # what a reader does with mp4_tracks(), per the docstrings: no picture -> audio with a note,
        # HEVC -> a note, not walkable -> stays a video
        for rel, want in self.expected["mp4"].items():
            t, name = want["tracks"], rel.rsplit("/", 1)[-1]
            kind = "audio" if t["ok"] and not t["video"] else "video"
            notices = []
            if t["ok"] and not t["video"]:
                notices.append(note(name, sf.NOTICE_NO_PICTURE))
            if t["hevc"]:
                notices.append(note(name, sf.NOTICE_HEVC))
            self.assertEqual((kind, notices), (want["kind"], want["notices"]), rel)

    def test_id_collisions(self):
        ids = {}
        for folder, want in self.expected["folders"].items():
            for s in want["songs"]:
                rel = folder + "/" + s["filename"] if folder else s["filename"]
                ids.setdefault((s["kind"], sf.norm_name(s["filename"])), []).append(rel)
        found = [{"kind": k, "norm_name": n, "paths": sorted(p)} for (k, n), p in sorted(ids.items()) if len(p) > 1]
        self.assertEqual(found, self.expected["collisions"])

    def test_the_awkward_names_survive_the_file_system(self):
        audio = self.folders["audio"]
        self.assertIn("Beyoncé - Café.mp3", audio)                # still NFD on disk
        self.assertIn("Ctrl\x81Char - Song.mp3", audio)
        self.assertEqual(sf.norm_name("Ctrl\x81Char - Song.mp3"), "CtrlChar - Song.mp3")

    def test_build_returns_fresh_copies(self):
        with tempfile.TemporaryDirectory() as other:
            first = sl.build(other)
            first["folders"][""]["songs"].clear()
            first["names"].clear()
            self.assertEqual(sl.build(other), self.expected)

    def test_tiny_contents_are_what_they_claim(self):
        with open(self.path("kar/05973 - Police - Roxanne - SBA.kar"), "rb") as fh:
            midi = fh.read()
        self.assertEqual(midi[:4], b"MThd")
        self.assertEqual(struct.unpack(">IHHH", midi[4:14]), (6, 0, 1, 96))
        self.assertEqual(midi[14:18], b"MTrk")
        self.assertTrue(midi.endswith(b"\xff\x2f\x00"))
        self.assertLess(max(os.path.getsize(self.path(r)) for r in self.expected["files"]), 2048)


if __name__ == "__main__":
    unittest.main()
