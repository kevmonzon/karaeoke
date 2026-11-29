#!/usr/bin/env python3
"""
test_song_facts.py — tools/song_facts.py (song packs M8): the facts of one song file read from its
bytes, and the local oracle tools/check-song-facts.py (its comparison, --renamed and a whole run on
a made-up data directory; the run on the real library is by hand, see its docstring).

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

Every fixture is built here or in sample_library.py, its facts known by construction:

  * MIDI: the tempo map, SMPTE timing, lyric lines (0x05 lyric events, KAR 0x01 text events, the
    line rules), every health rule (ok / check / broken) with its boundaries, a raw-deflated file,
    broken files; the values are the masterlist builder's (its code is ported, see song_facts.py);
  * MP3: a Xing, an Info and a VBRI frame count, MPEG-2 mono, CBR with ID3v2 tags (and a v2.4
    footer) and an ID3v1 tail, junk before the first frame, a "concatenated" Xing, a VBR file with
    no frame count (ffprobe's probed bit rate), Layer II; lengths as ffprobe 9.0.2 gives them;
  * lyrics files: .lrc by the masterlist's rule, .vtt / .srt cues, .txt lines, a MIDI sidecar
    (plain, raw-deflated, rejected by the synth, unreadable);
  * content_hash equal to tools/pack.py content_hash() on every file of the sample libraries;
  * keys left out, never None; bad bytes never raise; errors raised by read() do.

Stdlib unittest only. Python 3.7+.
"""

import contextlib
import csv
import hashlib
import importlib.util
import io
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)
sys.path.insert(0, os.path.join(ROOT, "test"))

import pack  # noqa: E402
import sample_library as sl  # noqa: E402
import song_facts as sf  # noqa: E402
import song_files  # noqa: E402

_writes_bytecode = sys.dont_write_bytecode
_spec = importlib.util.spec_from_file_location("check_song_facts", os.path.join(TOOLS, "check-song-facts.py"))
csf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(csf)
sys.dont_write_bytecode = _writes_bytecode   # the check turns it off for itself; not for the suite

HEALTH = ("ok", "check", "broken")


def sha12(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


def reader(data: bytes):
    return lambda offset, length: data[offset:offset + length]


def facts(data: bytes, kind="midi", name=None, lyrics=None, lyrics_name=None) -> dict:
    name = name or {"midi": "x.mid", "audio": "x.mp3", "video": "x.mp4"}[kind]
    if lyrics is None:
        return sf.file_facts(reader(data), len(data), kind, name)
    return sf.file_facts(reader(data), len(data), kind, name, lyrics_read=reader(lyrics),
                         lyrics_size=len(lyrics), lyrics_name=lyrics_name)


# ---------------------------------------------------------------- MIDI building blocks

M, T = sl.midi_meta, sl.midi_track


def tempo(us: int) -> bytes:
    return M(0x51, us.to_bytes(3, "big"))


def note_on(pitch=60, ch=0) -> bytes:
    return bytes([0x90 | ch, pitch, 100])


def note_off(pitch=60, ch=0) -> bytes:
    return bytes([0x80 | ch, pitch, 0])


def lyric(text: str) -> bytes:
    return M(0x05, text.encode("utf-8"))


def text_event(text: str) -> bytes:
    return M(0x01, text.encode("utf-8"))


LYRICS = [(0, lyric("one/")), (0, lyric("two"))]          # two lyric lines at tick 0


def timed(notes, lyrics=LYRICS, extra=(), division=100, us=1000000) -> bytes:
    """A MIDI at `division` ticks per beat and one beat per `us`: with the defaults, 100 ticks per
    second. notes [(start s, end s)] on channel 0 (pitch 60 + n), then `lyrics`, then `extra`
    tracks (raw MTrk chunks)."""
    per_s = division * 1e6 / us
    marks = []
    for n, (start, end) in enumerate(notes):
        marks.append((int(round(start * per_s)), 0, note_on(60 + n)))
        marks.append((int(round(end * per_s)), 1, note_off(60 + n)))
    events, tick = list(lyrics), 0
    for at, _order, event in sorted(marks):
        events.append((at - tick, event))
        tick = at
    return sl.midi_bytes([T([(0, tempo(us))]), T(events)] + list(extra), division)


def mp3(seconds: float, **kw) -> bytes:
    """A CBR MP3 of about `seconds` at 32 kbit/s, 32 kHz (144-byte frames of 36 ms)."""
    return sl.mp3_bytes(int(round(seconds / 0.036)), 32, 32000, **kw)


LRC = b"[00:01.00]one\n[00:02.00]two\n[00:03.00]three\n"


# ---------------------------------------------------------------- MIDI


class TestMidiLength(unittest.TestCase):
    def test_a_tempo_map(self):
        # 96 ticks per beat: 0.5 s per beat for 10 beats (5 s), 0.25 s for 10 (2.5 s), then 1 s per
        # beat for the 30 beats left of the note (30 s): 37.5 s
        conductor = T([(0, tempo(500000)), (960, tempo(250000)), (960, tempo(1000000))])
        song = T(LYRICS + [(0, note_on()), (4800, note_off())])
        got = facts(sl.midi_bytes([conductor, song], 96))
        self.assertEqual(got["length_s"], 37.5)
        self.assertEqual(got["health"], "ok")

    def test_no_tempo_is_120_bpm(self):
        song = T(LYRICS + [(0, note_on()), (96 * 80, note_off())])        # 80 beats of 0.5 s
        self.assertEqual(facts(sl.midi_bytes([song], 96, fmt=0))["length_s"], 40.0)

    def test_the_end_of_the_last_note_rounded_to_one_decimal(self):
        got = facts(timed([(0, 12.0), (3.0, 31.27)]))
        self.assertEqual(got["length_s"], 31.3)
        self.assertIsInstance(got["length_s"], float)

    def test_smpte_timing(self):
        song = T(LYRICS + [(0, note_on()), (45000, note_off())])
        self.assertEqual(facts(sl.midi_bytes([song], -(25 << 8) | 40))["length_s"], 45.0)   # 1000 /s
        song = T(LYRICS + [(0, note_on()), (36000, note_off())])
        self.assertEqual(facts(sl.midi_bytes([song], -(29 << 8) | 30))["length_s"], 40.0)   # 29.97 fps

    def test_the_sample_song_builder(self):
        got = facts(sl.midi_song(41.0))
        self.assertEqual((got["length_s"], got["lyric_lines"], got["health"]), (41.0, 2, "ok"))


class TestMidiLyrics(unittest.TestCase):
    def lines(self, events, extra=()):
        return facts(timed([(0, 40)], lyrics=events, extra=extra))["lyric_lines"]

    def test_the_line_rules(self):
        events = [(0, lyric(t)) for t in ("Hel", "lo ", "world/", "sec", "ond\\", "#1", "third",
                                          "\r", "fourth")]
        # "Hello world" / "second" / (a count-in cue) "third" / (a CR ends it) "fourth"
        self.assertEqual(self.lines(events), 4)

    def test_kar_text_events_when_there_are_no_lyric_events(self):
        events = [(0, text_event(t)) for t in ("@KMIDI KARAOKE FILE", "@T Title", "\\Hello",
                                               "/world")]
        self.assertEqual(self.lines(events), 2)

    def test_lyric_events_win_over_text_events(self):
        events = [(0, text_event("a/")), (0, text_event("b/")), (0, text_event("c")),
                  (0, lyric("only line"))]
        self.assertEqual(self.lines(events), 1)

    def test_singer_marks_and_headers(self):
        events = [(0, lyric(t)) for t in ("@T a title", "@m ", "M: man/", "@w woman/", "  /")]
        self.assertEqual(self.lines(events), 2)

    def test_lyrics_in_another_track_count(self):
        extra = [T([(0, lyric("from/")), (0, lyric("track three"))])]
        self.assertEqual(self.lines([], extra), 2)


class TestMidiHealth(unittest.TestCase):
    def health(self, notes, **kw):
        return facts(timed(notes, **kw))

    def test_ok(self):
        self.assertEqual(self.health([(0, 40)])["health"], "ok")

    def test_length_boundaries_use_the_rounded_length(self):
        cases = [(4.94, "broken"), (4.99, "check"), (29.9, "check"), (30.0, "ok"), (600.0, "ok"),
                 (600.1, "check")]
        for seconds, want in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(self.health([(0, seconds)])["health"], want)

    def test_no_lyrics_is_check(self):
        got = self.health([(0, 40)], lyrics=[])
        self.assertEqual((got["lyric_lines"], got["health"]), (0, "check"))

    def test_a_long_silence(self):
        self.assertEqual(self.health([(0, 10), (41, 61)])["health"], "check")        # 31 s
        self.assertEqual(self.health([(0, 10), (39, 61)])["health"], "ok")           # 29 s
        self.assertEqual(self.health([(0, 10), (40, 61)])["health"], "check")        # 30 s: >= 30
        self.assertEqual(self.health([(0, 30), (5, 10), (31, 61)])["health"], "ok",
                         "a gap is measured from the furthest note end so far")

    def test_a_long_tail(self):
        late = [T([(10100, M(0x01, b"x"))])]                    # this track ends at 101 s
        self.assertEqual(self.health([(0, 40)], extra=late)["health"], "check")      # 61 s tail
        early = [T([(9900, M(0x01, b"x"))])]
        self.assertEqual(self.health([(0, 40)], extra=early)["health"], "ok")        # 59 s
        edge = [T([(10000, M(0x01, b"x"))])]
        self.assertEqual(self.health([(0, 40)], extra=edge)["health"], "check")      # 60 s: >= 60

    def test_no_notes_is_broken(self):
        got = facts(sl.midi_bytes([T(LYRICS)], 96))
        self.assertEqual(got["health"], "broken")
        self.assertNotIn("length_s", got, "no notes: no length")
        self.assertEqual(got["lyric_lines"], 2)

    def test_a_data_byte_with_no_running_status_is_broken(self):
        stray = [T([(0, b"\x40")])]                             # a data byte where a status goes
        got = self.health([(0, 40)], extra=stray)
        self.assertEqual((got["health"], got["length_s"]), ("broken", 40.0))

    def test_damage_is_check(self):
        good = timed([(0, 40)])
        cut = good + b"MTrk" + (1000).to_bytes(4, "big") + b"\x00\x90\x3c"      # cut off
        cut = cut[:10] + (3).to_bytes(2, "big") + cut[12:]
        self.assertEqual(facts(cut)["health"], "check")
        junk = good[:14] + b"JUNK" + good[14:]                                  # junk between tracks
        self.assertEqual(facts(junk)["health"], "check")
        missing = good[:10] + (3).to_bytes(2, "big") + good[12:]                # 1 of 3 tracks missing
        self.assertEqual(facts(missing)["health"], "check")

    def test_a_program_past_127_on_a_played_channel_is_broken(self):
        # the masterlist names each played channel's instrument from a 128-name table: past it its
        # parser fails ("broken"); the drum channel is never looked up
        bad = [(0, b"\xc0\x85")] + LYRICS
        self.assertEqual(facts(timed([(0, 40)], lyrics=bad))["health"], "broken")
        drums = sl.midi_bytes([T([(0, tempo(1000000))]),
                               T(LYRICS + [(0, b"\xc9\x85"), (0, note_on(36, 9)), (4000, note_off(36, 9))])], 100)
        self.assertEqual(facts(drums)["health"], "ok")

    def test_smpte_with_no_ticks_per_frame_is_broken(self):
        song = T(LYRICS + [(0, note_on()), (100, note_off())])
        self.assertEqual(facts(sl.midi_bytes([song], -(25 << 8)))["health"], "broken")

    def test_unreadable_files_are_broken_and_keep_their_hash(self):
        header = b"MThd" + (6).to_bytes(4, "big") + b"\x00\x00\x00\x01\x00\x60"
        for data in (b"", b"hello", b"MThd\x00\x00\x00\x06\x00", header + b"MTrk\x00",
                     b"RIFF....RMIDdata"):
            with self.subTest(data=data):
                self.assertEqual(facts(data), {"health": "broken", "content_hash": sha12(data)})
        empty = b"MThd" + b"\x00" * 10                         # no tracks: it parses, with no notes
        self.assertEqual(facts(empty), {"lyric_lines": 0, "health": "broken", "content_hash": sha12(empty)})


class TestMidiDecoding(unittest.TestCase):
    def test_a_raw_deflated_midi_reads_as_its_inflated_bytes(self):
        plain = timed([(0, 40)])
        packed = sl.raw_deflate(plain)
        self.assertFalse(packed.startswith(b"MThd"))
        self.assertEqual(facts(packed), facts(plain))
        self.assertEqual(facts(packed)["content_hash"], sha12(plain))

    def test_a_deflate_stream_that_is_not_a_midi_is_broken(self):
        packed = sl.raw_deflate(b"not a midi at all")
        self.assertEqual(facts(packed), {"health": "broken", "content_hash": sha12(b"not a midi at all")})

    def test_a_midi_past_the_inflate_cap_is_only_hashed(self):
        data = timed([(0, 40)])
        with mock.patch.object(sf, "_TEXT_CAP", len(data) - 1):
            self.assertEqual(facts(data), {"content_hash": sha12(data)})


# ---------------------------------------------------------------- MP3


class TestMp3Length(unittest.TestCase):
    """Lengths as ffprobe 9.0.2 gave them for these exact files (rounded to 0.1, as the masterlist)."""

    def length(self, data):
        return facts(data, "audio").get("length_s")

    def test_frame_counts(self):
        self.assertEqual(self.length(sl.mp3_bytes(2000, tag="Xing")), 52.2)   # 2000 * 1152 / 44100
        self.assertEqual(self.length(sl.mp3_bytes(2000, tag="Info")), 52.2)
        self.assertEqual(self.length(sl.mp3_bytes(2000, tag="VBRI")), 52.2)
        self.assertEqual(self.length(sl.mp3_bytes(3000, 64, 22050, 2, mono=True, tag="Xing")), 78.4)
        self.assertEqual(self.length(sl.mp3_bytes(2000, tag="Xing", tag_frames=500)), 13.1,
                         "the tag's count, not the frames in the file")

    def test_cbr_by_bit_rate_after_the_id3_tags(self):
        self.assertEqual(self.length(sl.mp3_bytes(2000)), 52.1)               # 834,000 B at 128 kbit/s
        tagged = sl.mp3_bytes(2000, id3=sl.id3v2_tag(1000), tail=b"TAG" + b"\x00" * 125)
        self.assertEqual(self.length(tagged), 52.1, "52.133: the ID3v1 tail counts, the ID3v2 does not")
        two = sl.mp3_bytes(2000, id3=sl.id3v2_tag(50, footer=True) + sl.id3v2_tag(30))
        self.assertEqual(self.length(two), 52.1)
        big_tag = sl.mp3_bytes(2000, id3=sl.id3v2_tag(400000))
        self.assertEqual(self.length(big_tag), 52.1, "a tag bigger than the junk search")

    def test_junk_before_the_first_frame_is_skipped(self):
        junk = b"\x01\x02\xff\xfb\x00junk" * 20                 # with a false sync in it
        self.assertEqual(self.length(sl.mp3_bytes(2000, junk=junk)), 52.1)

    def test_junk_past_the_64_kb_search_counts_as_audio(self):
        # FFmpeg looks for two matching frames in the first 64 KB; past that it gives up looking
        # and estimates over everything from where it started (ffprobe: 57.125 s and 52.125 s)
        self.assertEqual(self.length(b"\x00" * 80000 + sl.mp3_bytes(2000)), 57.1)
        self.assertEqual(self.length(b"\x00" * 60000 + sl.mp3_bytes(2000)), 52.1)

    def test_frames_that_never_pair_before_the_end_are_unreadable(self):
        # ffprobe: "Failed to find two consecutive MPEG audio frames"
        unpaired = b"".join(sl.mpeg_frame(128, 44100)[:200] for _ in range(30)) + b"\x00" * 1000
        got = facts(unpaired, "audio")
        self.assertEqual(got["health"], "broken")
        self.assertNotIn("length_s", got)

    def test_a_concatenated_file_goes_by_bit_rate(self):
        # the Xing byte count is far below the file's size: FFmpeg ignores the frame count
        self.assertEqual(self.length(sl.mp3_bytes(2000, tag="Xing", tag_frames=10, tag_bytes=5000)), 52.1)

    def test_vbr_with_no_frame_count_uses_ffprobes_probed_bit_rate(self):
        pattern = (64, 128, 192, 256, 320)
        vbr = b"".join(sl.mpeg_frame(pattern[i % 5], 44100) for i in range(1500))
        # ffprobe: 39.89 s (its parser's mean over the first ~52 frames); the first frame's bit
        # rate would say 117.4 s and the frames themselves 39.2 s
        self.assertEqual(self.length(vbr), 39.9)

    def test_layer_ii(self):
        self.assertEqual(self.length(b"".join(sl.mpeg_frame(192, 48000, 1, layer=2) for _ in range(1000))), 24.0)

    def test_no_frames_no_length(self):
        for data in (b"", b"ID3", sl.MP3_BYTES, b"\x00" * 5000, sl.id3v2_tag(100), sl.OGG_BYTES * 100,
                     sl.mp3_bytes(1)[:300]):
            with self.subTest(data=data[:12]):
                got = facts(data, "audio")
                self.assertNotIn("length_s", got)
                self.assertEqual(got["health"], "broken", "audio unreadable")


class TestMp3Health(unittest.TestCase):
    def test_ok_with_lyrics(self):
        got = facts(mp3(40), "audio", lyrics=LRC, lyrics_name="x.lrc")
        self.assertEqual(got, {"length_s": 40.0, "lyric_lines": 3, "health": "ok",
                               "content_hash": sha12(mp3(40))})

    def test_no_lyrics_file_is_check_with_no_lyric_lines(self):
        got = facts(mp3(40), "audio")
        self.assertEqual(got["health"], "check")
        self.assertNotIn("lyric_lines", got, "no lyrics file: unknown, as the masterlist")

    def test_a_lyrics_file_with_no_lines_is_check(self):
        got = facts(mp3(40), "audio", lyrics=b"[ti:nothing]\n", lyrics_name="x.lrc")
        self.assertEqual((got["lyric_lines"], got["health"]), (0, "check"))

    def test_length_rules(self):
        for seconds, want in ((4.0, "broken"), (20.0, "check"), (601.0, "check"), (599.0, "ok")):
            with self.subTest(seconds=seconds):
                self.assertEqual(facts(mp3(seconds), "audio", lyrics=LRC, lyrics_name="x.lrc")["health"], want)

    def test_unreadable_audio_is_broken_even_with_lyrics(self):
        got = facts(b"\x00" * 1000, "audio", lyrics=LRC, lyrics_name="x.lrc")
        self.assertEqual((got["health"], got["lyric_lines"]), ("broken", 3))
        self.assertNotIn("length_s", got)

    def test_a_midi_sidecar(self):
        side = sl.midi_song(10.0, lyrics=("a/", "b/", "c"))
        got = facts(mp3(40), "audio", lyrics=side, lyrics_name="x.mid")
        self.assertEqual((got["lyric_lines"], got["health"]), (3, "ok"),
                         "a sidecar's own length (10 s) is not the song's")
        deflated = facts(mp3(40), "audio", lyrics=sl.raw_deflate(side), lyrics_name="x.kar")
        self.assertEqual((deflated["lyric_lines"], deflated["health"]), (3, "ok"))

    def test_a_midi_sidecar_the_synth_rejects_makes_the_song_broken(self):
        side = sl.midi_bytes([T([(0, lyric("words"))]), T([(0, b"\x40")])])
        got = facts(mp3(40), "audio", lyrics=side, lyrics_name="x.mid")
        self.assertEqual((got["lyric_lines"], got["health"]), (1, "broken"))

    def test_a_sidecar_that_cannot_be_read_is_check_with_no_lyric_lines(self):
        got = facts(mp3(40), "audio", lyrics=b"not a midi", lyrics_name="x.kar")
        self.assertEqual(got["health"], "check")
        self.assertNotIn("lyric_lines", got)

    def test_a_damaged_sidecar_is_check(self):
        side = sl.midi_song(10.0)
        side = side[:10] + (5).to_bytes(2, "big") + side[12:]   # 3 of 5 tracks missing
        got = facts(mp3(40), "audio", lyrics=side, lyrics_name="x.mid")
        self.assertEqual((got["lyric_lines"], got["health"]), (2, "check"))


# ---------------------------------------------------------------- lyrics files


class TestLyricsFiles(unittest.TestCase):
    def lines(self, data, ext, kind="audio", name="x.mp3"):
        return facts(mp3(40) if kind == "audio" else b"", kind, name, lyrics=data,
                     lyrics_name="x" + ext).get("lyric_lines")

    def test_lrc_by_the_masterlists_rule(self):
        data = ("\ufeff[ti:Title]\n[ar:Artist]\n[00:01.00]one\n[00:02.00][00:03.00]two twice\n"
                "[00:04.00]\n[00:05.00]   \nno stamp\n[00:06.00]<00:06.50>word\n[offset:+100]\n"
                "[1:02]three\r\n").encode("utf-8")
        self.assertEqual(self.lines(data, ".lrc"), 4)
        self.assertEqual(self.lines(b"[00:01.00]caf\xe9\n[00:02.00]\x93quoted\x94\n", ".lrc"), 2,
                         "cp1252 text reads too")

    def test_vtt_srt_and_txt_as_the_app_reads_them(self):
        self.assertEqual(self.lines(sl._lyrics("x", ".vtt"), ".vtt"), 40)
        self.assertEqual(self.lines(sl._lyrics("x", ".srt"), ".srt"), 40)
        self.assertEqual(self.lines(sl._lyrics("x", ".txt"), ".txt"), 40)
        vtt = (b"WEBVTT\n\n00:01.000 --> 00:02.000\none\n\nNOTE x\n\n00:03.000 --> 00:04.000\n<b></b>\n\n"
               b"1:2 --> x\nhh:mm:ss, not a time\n\nabc --> x\nnot a time\n\n00:05.000 --> 00:06.000 align:start\ntwo <i>words</i>\n")
        self.assertEqual(self.lines(vtt, ".vtt"), 3, "one, 1:2 (minutes:seconds) and two words")
        self.assertEqual(self.lines(b"\xef\xbb\xbfone\r\n\r\n  \ntwo\rthree\n", ".txt"), 3)

    def test_other_audio_has_lyric_lines_but_no_length_or_health(self):
        got = facts(sl.OGG_BYTES, "audio", "x.ogg", lyrics=LRC, lyrics_name="x.lrc")
        self.assertEqual(got, {"lyric_lines": 3, "content_hash": sha12(sl.OGG_BYTES)})
        mp4 = sl.mp4_file([(b"soun", b"mp4a")])
        self.assertEqual(facts(mp4, "audio", "x.mp4"), {"content_hash": sha12(mp4)},
                         "an MP4 with no picture is audio, not an MP3")

    def test_video_is_only_hashed(self):
        data = sl.mp4_file(sl.VIDEO_TRACKS)
        self.assertEqual(facts(data, "video"), {"content_hash": sha12(data)})

    def test_a_lyrics_file_past_the_cap_is_unreadable(self):
        with mock.patch.object(sf, "_TEXT_CAP", 10):
            got = facts(mp3(40), "audio", lyrics=LRC, lyrics_name="x.lrc")
        self.assertEqual(got["health"], "check")
        self.assertNotIn("lyric_lines", got)


# ---------------------------------------------------------------- the content hash


class TestContentHash(unittest.TestCase):
    def kind_of(self, name):
        ext = os.path.splitext(name)[1].lower()
        if ext in song_files.MIDI_EXTS:
            return "midi"
        if ext in song_files.AUDIO_EXTS:
            return "audio"
        if ext in song_files.VIDEO_EXTS:
            return "video"
        return None

    def check(self, files):
        seen = 0
        for name, data in files:
            kind = self.kind_of(name)
            if kind is None:
                continue
            with self.subTest(name=name):
                self.assertEqual(sf.file_facts(reader(data), len(data), kind, name)["content_hash"],
                                 pack.content_hash(data, kind))
                seen += 1
        return seen

    def test_equal_to_pack_content_hash_on_the_sample_libraries(self):
        files = [f for entries in sl.LIBRARY.values() for f in entries]
        files += sl._pack_source_files()
        files += [(name, data) for _folder, name, data in sl.DATA_SONGS]
        files += [(name.rpartition("/")[2], data) for members in sl.DATA_PACKS.values()
                  for name, data, _z in members if data is not None]
        self.assertGreater(self.check(files), 60)
        self.assertIn(sl.RAW_DEFLATED_MID, dict(sl._pack_source_files()))

    def test_equal_to_pack_content_hash_on_odd_bytes(self):
        odd = [("a.mid", b""), ("b.mid", b"MThd"), ("c.kar", sl.raw_deflate(b"x" * 100)),
               ("d.midi", sl.raw_deflate(sl.MIDI_BYTES)[:-3]), ("e.mp3", b""), ("f.webm", sl.EBML_BYTES)]
        self.assertEqual(self.check(odd), len(odd))

    def test_a_big_file_is_hashed_whole_in_chunks(self):
        data = bytes(range(256)) * 9000                          # past one 1 MiB chunk
        calls = []

        def read(offset, length):
            calls.append(length)
            return data[offset:offset + length]
        self.assertEqual(sf.file_facts(read, len(data), "video", "x.mp4")["content_hash"], sha12(data))
        self.assertLessEqual(max(calls), 1 << 20)


# ---------------------------------------------------------------- the contract


class TestContract(unittest.TestCase):
    def samples(self):
        yield facts(timed([(0, 40)]))
        yield facts(b"junk")
        yield facts(mp3(40), "audio", lyrics=LRC, lyrics_name="x.lrc")
        yield facts(mp3(40), "audio")
        yield facts(sl.OGG_BYTES, "audio", "x.ogg")
        yield facts(sl.EBML_BYTES, "video", "x.webm")

    def test_keys_in_order_never_none(self):
        for got in self.samples():
            self.assertEqual(list(got), [k for k in sf.FACT_KEYS if k in got])
            self.assertIn("content_hash", got)
            self.assertRegex(got["content_hash"], r"^[0-9a-f]{12}$")
            self.assertNotIn(None, got.values())
            if "health" in got:
                self.assertIn(got["health"], HEALTH)
            if "length_s" in got:
                self.assertIsInstance(got["length_s"], float)
            if "lyric_lines" in got:
                self.assertIs(type(got["lyric_lines"]), int)

    def test_bad_bytes_never_raise(self):
        rng = random.Random(8)
        good_midi = timed([(0, 40)], extra=[T([(5, lyric("x")), (0, b"\xf0\x05\x7e\x7f\x09\x01\xf7")])])
        good_mp3 = sl.mp3_bytes(12, tag="Xing")
        cases = [good_midi[:n] for n in range(len(good_midi))]
        cases += [good_mp3[:n] for n in range(0, len(good_mp3), 37)]
        for _ in range(300):
            base = bytearray(rng.choice((good_midi, good_mp3, sl.raw_deflate(good_midi))))
            for _ in range(rng.randrange(1, 6)):
                base[rng.randrange(len(base))] = rng.randrange(256)
            cases.append(bytes(base))
        cases += [bytes(rng.randrange(256) for _ in range(rng.randrange(0, 3000))) for _ in range(50)]
        for data in cases:
            for kind, name in (("midi", "x.kar"), ("audio", "x.mp3")):
                got = facts(data, kind, name, lyrics=data, lyrics_name="x.mid")
                self.assertEqual(got["content_hash"], pack.content_hash(data, kind))
                if "health" in got:
                    self.assertIn(got["health"], HEALTH)

    def test_a_short_read_is_bad_bytes_not_an_error(self):
        data = timed([(0, 40)])
        got = sf.file_facts(reader(data), len(data) + 500, "midi", "x.mid")       # the file shrank
        self.assertEqual(got["content_hash"], sha12(data))
        got = sf.file_facts(reader(mp3(40)), len(mp3(40)) + 500, "audio", "x.mp3",
                            lyrics_read=reader(LRC), lyrics_size=len(LRC) + 9, lyrics_name="x.lrc")
        self.assertEqual(got["lyric_lines"], 3)

    def test_errors_from_read_propagate(self):
        def gone(offset, length):
            raise FileNotFoundError("gone")
        for kind, name in (("midi", "x.mid"), ("audio", "x.mp3"), ("video", "x.mp4")):
            with self.subTest(kind=kind), self.assertRaises(FileNotFoundError):
                sf.file_facts(gone, 100, kind, name)
        with self.assertRaises(FileNotFoundError):
            sf.file_facts(reader(mp3(40)), len(mp3(40)), "audio", "x.mp3",
                          lyrics_read=gone, lyrics_size=10, lyrics_name="x.lrc")

    def test_reads_stay_inside_the_file(self):
        data = sl.mp3_bytes(300, id3=sl.id3v2_tag(20))

        def strict(offset, length):
            self.assertTrue(0 <= offset and length >= 0 and offset + length <= len(data),
                            (offset, length))
            return data[offset:offset + length]
        for kind in ("audio", "midi", "video"):
            sf.file_facts(strict, len(data), kind, "x.mp3" if kind == "audio" else "x.bin",
                          lyrics_read=reader(LRC), lyrics_size=len(LRC), lyrics_name="x.lrc")


# ---------------------------------------------------------------- the oracle (check-song-facts.py)


def catalog_row(name, kind="midi", source=1, lyrics=None):
    row = {"kind": kind, "filename": name, "from": source}
    if lyrics:
        row["lyrics"] = lyrics
    return row


def ml_row(name, **facts_):
    row = {"row": "1", "filename": name, "length_s": "", "lyric_lines": "", "health": "",
           "content_hash": ""}
    row.update({k: str(v) for k, v in facts_.items()})
    return row


class TestOracleCompare(unittest.TestCase):
    def test_want_of(self):
        self.assertEqual(csf.want_of(ml_row("a.kar", length_s=195.6, lyric_lines=64, health="ok",
                                            content_hash="abc")),
                         {"length_s": 195.6, "lyric_lines": 64, "health": "ok", "content_hash": "abc"})
        self.assertEqual(csf.want_of(ml_row("a.kar", health="broken")), {"health": "broken"})
        self.assertEqual(csf.want_of(ml_row("a.kar", length_s="x", lyric_lines="1.5")),
                         {"length_s": "x", "lyric_lines": "1.5"}, "kept as text, so it differs")

    def run_compare(self, got, want, renames=()):
        files = [catalog_row(n, "audio" if n.endswith(".mp3") else "midi") for n in got]
        computed = [(got[n], None) if not isinstance(got[n], str) else (None, got[n]) for n in got]
        masterlist = {n: ml_row(n, **w) for n, w in want.items()}
        return csf.compare(files, computed, masterlist, list(renames))

    def test_equal_and_different(self):
        same = {"length_s": 40.0, "lyric_lines": 2, "health": "ok", "content_hash": "aaa"}
        table, diffs, mp3_, join = self.run_compare(
            {"a.kar": same, "b.kar": dict(same, length_s=40.1), "c.kar": dict(same, health="check"),
             "d.kar": {"health": "broken", "content_hash": "ddd"},
             "e.mp3": dict(same, length_s=40.4), "f.mp3": dict(same, length_s=40.6)},
            {"a.kar": same, "b.kar": same, "c.kar": same, "d.kar": dict(same, health="broken"),
             "e.mp3": same, "f.mp3": same})
        self.assertEqual(table[("MIDI", "length_s")], [2, 2], "d.kar: a length left out differs too")
        self.assertEqual(table[("MIDI", "health")], [3, 1])
        self.assertEqual(table[("MP3", "length_s")], [1, 1])
        self.assertEqual([c for c, _ in diffs], ["MIDI content_hash", "MIDI health", "MIDI length_s",
                                                 "MIDI lyric_lines"])
        self.assertEqual((mp3_["total"], mp3_["within"], mp3_["exact"]), (2, 1, 0))
        self.assertEqual(len(mp3_["far"]), 1)
        self.assertTrue(mp3_["far"][0].startswith("f.mp3"))
        self.assertEqual(join, [])

    def test_join_problems_and_unreadable_files(self):
        _t, _d, _m, join = self.run_compare({"a.kar": {"content_hash": "a"}, "b.kar": "OSError: gone",
                                             "new.kar": {"content_hash": "n"}},
                                            {"a.kar": {"content_hash": "a"}, "b.kar": {}, "old.kar": {}})
        self.assertEqual([c for c, _ in join], ["library files not in the masterlist",
                                                "masterlist rows not in the library",
                                                "library files that could not be read"])
        self.assertEqual(join[0][1], ["new.kar"])
        self.assertEqual(join[1][1], ["old.kar"])

    def test_renamed_compares_with_the_old_row(self):
        t, diffs, _m, join = self.run_compare({"new.kar": {"health": "ok", "content_hash": "n"}},
                                              {"old.kar": {"health": "ok", "content_hash": "n"}},
                                              renames=[("old.kar", "new.kar")])
        self.assertEqual((diffs, join), ([], []))
        self.assertEqual(t[("MIDI", "health")], [1, 0])

    def test_check_renames(self):
        ok = csf.check_renames([("old.kar", "new.kar")], {"new.kar": 1}, {"old.kar": {}})
        self.assertEqual(ok, [])
        cases = {
            "same": ([("a.kar", "a.kar")], {"a.kar": 1}, {"a.kar": {}}),
            "new missing": ([("old.kar", "new.kar")], {}, {"old.kar": {}}),
            "old still there": ([("old.kar", "new.kar")], {"new.kar": 1, "old.kar": 1}, {"old.kar": {}}),
            "old not in the masterlist": ([("old.kar", "new.kar")], {"new.kar": 1}, {}),
            "new in the masterlist": ([("old.kar", "new.kar")], {"new.kar": 1},
                                      {"old.kar": {}, "new.kar": {}}),
            "another extension": ([("old.kar", "new.mid")], {"new.mid": 1}, {"old.kar": {}}),
        }
        for label, args in cases.items():
            with self.subTest(label):
                self.assertEqual(len(csf.check_renames(*args)), 1)
        with self.assertRaises(ValueError):
            csf.parse_renamed("a=b=c")


class TestOracleRun(unittest.TestCase):
    """main() over a made-up data directory (one process), against a masterlist of its own facts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        songs = os.path.join(self.root, "songs")
        os.makedirs(songs)
        self.files = {"01 - A - Song - SBA.kar": timed([(0, 40)]),
                      "02 - B - Raw - MIDI.mid": sl.raw_deflate(timed([(0, 50)])),
                      "C - Audio.mp3": mp3(40), "C - Audio.lrc": LRC}
        for name, data in self.files.items():
            with open(os.path.join(songs, name), "wb") as fh:
                fh.write(data)
        pack_members = [("03 - D - Packed - SBA.kar", timed([(0, 33)]), True),
                        ("E - Packed Audio.mp3", mp3(35), False), ("E - Packed Audio.lrc", LRC, True)]
        os.makedirs(os.path.join(self.root, "song_packs"))
        sl.write_pack(os.path.join(self.root, "song_packs", "p.zip"), pack_members)
        rows = {}
        for name, data in list(self.files.items()) + [(n, d) for n, d, _z in pack_members]:
            if name.endswith(".lrc"):
                continue
            kind = "audio" if name.endswith(".mp3") else "midi"
            lyr = LRC if kind == "audio" else None
            rows[name] = facts(data, kind, name, lyrics=lyr, lyrics_name="x.lrc" if lyr else None)
        self.rows = rows
        p = mock.patch.object(csf, "DATA_DIR", self.root)
        p.start()
        self.addCleanup(p.stop)

    def write_masterlist(self, rows):
        path = os.path.join(self.root, "ml.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, ["row", "filename"] + list(sf.FACT_KEYS))
            w.writeheader()
            for n, (name, f) in enumerate(sorted(rows.items()), 1):
                w.writerow(dict({"row": n, "filename": name}, **f))
        return path

    def main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = csf.main(list(argv) + ["--jobs", "1"])
        return code, out.getvalue()

    def test_equal_facts_pass(self):
        code, text = self.main("--masterlist", self.write_masterlist(self.rows))
        self.assertEqual(code, 0, text)
        self.assertIn("MIDI health                           3          0", text)
        self.assertIn("2 of 2 within 0.5 s (100.00 %)", text)

    def test_one_fact_off_fails(self):
        rows = dict(self.rows)
        rows["03 - D - Packed - SBA.kar"] = dict(rows["03 - D - Packed - SBA.kar"], lyric_lines=7)
        code, text = self.main("--masterlist", self.write_masterlist(rows))
        self.assertEqual(code, 1)
        self.assertIn("MIDI lyric_lines:", text)
        self.assertIn("03 - D - Packed - SBA.kar: masterlist 7, file_facts 2", text)

    def test_mp3_lengths_past_the_tolerance_fail_below_99_percent(self):
        rows = dict(self.rows)
        rows["C - Audio.mp3"] = dict(rows["C - Audio.mp3"], length_s=39.4)
        code, text = self.main("--masterlist", self.write_masterlist(rows))
        self.assertEqual(code, 1)
        self.assertIn("MP3 length_s past 0.5 s:", text)

    def test_renamed(self):
        rows = dict(self.rows)
        rows["01 - A - Old - SBA.kar"] = rows.pop("01 - A - Song - SBA.kar")
        path = self.write_masterlist(rows)
        self.assertEqual(self.main("--masterlist", path)[0], 1, "without --renamed: one miss each way")
        code, text = self.main("--masterlist", path, "--renamed", "01 - A - Old - SBA.kar=01 - A - Song - SBA.kar")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.main("--masterlist", path, "--renamed", "x.kar=y.kar")[0], 2)

    def test_missing_input(self):
        self.assertEqual(self.main("--masterlist", os.path.join(self.root, "none.csv"))[0], 2)


if __name__ == "__main__":
    unittest.main()
