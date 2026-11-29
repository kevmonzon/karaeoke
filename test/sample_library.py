#!/usr/bin/env python3
"""
sample_library.py — a small made-up song library, and what song_files.py should make of it.

Not a test module (unittest collects only test_*.py): a helper that test_song_files.py and the
later steps (the pack reader, the catalog) share, so they all check against one library.

    build(root) -> dict

writes the library under `root` (an empty temporary directory) and returns the expected
results. Folder keys are POSIX paths relative to root, "" for root itself:

    "folders"  {folder: {"songs": [...], "notices": [...]}}
               exactly what pair_files(<the folder's filenames>) returns, for every folder
               that holds files
    "names"    {"folder/filename": parse_name(...)} for every song's main file
    "mp4"      {"folder/filename": {"tracks": mp4_tracks(...) result,
                                    "kind": "video" | "audio",
                                    "notices": [...]}}
               for every song in MP4_FAMILY: the kind and notices a reader should give it
               once it has looked inside (no picture track -> audio + NOTICE_NO_PICTURE,
               HEVC -> NOTICE_HEVC, not walkable -> stays a video, no notice)
    "skipped"  ["folder/filename"] hidden files and IGNORE_NAMES: neither songs nor notices
    "collisions" [{"kind", "norm_name", "paths"}] songs anywhere in the library that share
               kind + norm_name(filename), as future ids will (the same file in two subfolders)
    "files"    ["folder/filename"] every file written, sorted

SAMPLE_SONGBOOKS is the made-up library's DATA_DIR/songbooks.json (songbooks.py): three songbooks,
SBA, SBB (its audio titles can start with junk bytes) and SBC (its names carry a genre field).
write_songbooks(root) writes it, and build_data_dir() does. songbooks.parse(SAMPLE_SONGBOOKS) is
what a test hands to parse_name, group or plays_first.

folder_files(root) walks a built library back into {folder: [filenames]}, the input
pair_files() takes one folder at a time.

Every made-up name is safe on Linux and on APFS: no two names in one folder differ only by
Unicode normalisation or only by case. Contents are tiny: a minimal valid MIDI, a few bytes of
MP3, and synthetic ISO media boxes (mp4_file()) for the videos.

Stdlib only. Python 3.7+.
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import song_files as sf  # noqa: E402

# ---------------------------------------------------------------- the songbooks

SAMPLE_SONGBOOKS = {
    "format": 1,
    "songbooks": [{"tag": "SBA", "name": "Songbook A", "number_digits": 5},
                  {"tag": "SBB", "name": "Songbook B", "number_digits": 5, "audio_title_junk": True},
                  {"tag": "SBC", "name": "Songbook C", "number_digits": 6, "genre_field": True}],
    "plays_first": ["MY", "SBA", "MIDI", "SBB", "SBC"],
    "number_order": ["MY", "SBA", "SBB", "SBC", "MIDI"],
}


def write_songbooks(root: str, doc=None) -> str:
    """Write `doc` (default SAMPLE_SONGBOOKS) as root/songbooks.json; returns its path."""
    import json
    path = os.path.join(root, "songbooks.json")
    os.makedirs(root, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(SAMPLE_SONGBOOKS if doc is None else doc, fh)
    return path


_SONGBOOKS_DIR = []


def songbooks_data_dir() -> str:
    """A data folder holding only the sample songbooks.json, made once per process and removed at
    exit: the KARAEOKE_DATA_DIR of tests that run tools/pack.py's command line (its default data
    folder), so no test reads the project's own data/."""
    if not _SONGBOOKS_DIR:
        import atexit
        import shutil
        import tempfile
        root = tempfile.mkdtemp(prefix="karaeoke-songbooks-")
        atexit.register(shutil.rmtree, root, True)
        write_songbooks(root)
        _SONGBOOKS_DIR.append(root)
    return _SONGBOOKS_DIR[0]


# ---------------------------------------------------------------- tiny file contents

# MThd (format 0, one track, 96 ticks per quarter) + one MTrk holding only end-of-track.
MIDI_BYTES = (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96)
              + b"MTrk" + struct.pack(">I", 4) + b"\x00\xff\x2f\x00")
MP3_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 16
OGG_BYTES = b"OggS\x00\x02" + b"\x00" * 20
WMA_BYTES = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + b"\x00" * 8   # ASF header GUID
CDG_BYTES = b"\x09" + b"\x00" * 23                                         # one CD+G packet
EBML_BYTES = bytes.fromhex("1a45dfa3") + b"\x9f\x42\x86\x81\x01"           # Matroska / WebM
LRC_BYTES = b"[00:01.00]la la la\n[00:03.00]na na na\n"
VTT_BYTES = b"WEBVTT\n\n00:01.000 --> 00:03.000\nla la la\n"
SRT_BYTES = b"1\n00:00:01,000 --> 00:00:03,000\nla la la\n"
TXT_BYTES = b"la la la\nna na na\n"


# ---------------------------------------------------------------- synthetic ISO media

def box(fourcc: bytes, payload: bytes = b"", large: bool = False) -> bytes:
    """One ISO-BMFF box; `large` writes the 64-bit form (size field 1 + largesize)."""
    if large:
        return struct.pack(">I4sQ", 1, fourcc, 16 + len(payload)) + payload
    return struct.pack(">I4s", 8 + len(payload), fourcc) + payload


def full_box(fourcc: bytes, payload: bytes = b"") -> bytes:
    """A FullBox: version 0, flags 0, then `payload`."""
    return box(fourcc, b"\x00\x00\x00\x00" + payload)


def trak(handler: bytes, entry: bytes, quicktime: bool = False) -> bytes:
    """A track: trak/mdia/hdlr with `handler`, trak/mdia/minf/stbl/stsd with sample entry `entry`.
    QuickTime writes 'mhlr' where ISO writes pre_defined 0."""
    hdlr = full_box(b"hdlr", (b"mhlr" if quicktime else b"\x00" * 4) + handler + b"\x00" * 12 + b"\x00")
    sample_entry = box(entry, b"\x00" * 6 + struct.pack(">H", 1) + b"\x00" * 16)
    stsd = full_box(b"stsd", struct.pack(">I", 1) + sample_entry)
    stbl = box(b"stbl", stsd + full_box(b"stts", b"\x00" * 4) + full_box(b"stsz", b"\x00" * 8)
               + full_box(b"stco", b"\x00" * 4))
    media_header = full_box(b"vmhd", b"\x00" * 8) if handler == b"vide" else full_box(b"smhd", b"\x00" * 4)
    minf = box(b"minf", media_header + stbl)
    mdia = box(b"mdia", full_box(b"mdhd", b"\x00" * 20) + hdlr + minf)
    return box(b"trak", full_box(b"tkhd", b"\x00" * 80) + mdia)


def mp4_file(tracks, moov_at_end: bool = False, large_mdat: bool = False,
             quicktime: bool = False, mdat: bytes = b"\x00" * 64) -> bytes:
    """A small but well-formed ISO media file.
    tracks       [(handler, sample entry)], e.g. [(b"vide", b"avc1"), (b"soun", b"mp4a")]
    moov_at_end  put moov after mdat (as a non-"faststart" encoder does)
    large_mdat   write mdat in the 64-bit box form
    quicktime    a .mov: 'qt  ' brand and QuickTime-style hdlr boxes"""
    brand = b"qt  " if quicktime else b"isom"
    ftyp = box(b"ftyp", brand + struct.pack(">I", 0x200) + brand + b"mp41")
    moov = box(b"moov", full_box(b"mvhd", b"\x00" * 96)
               + b"".join(trak(h, e, quicktime) for h, e in tracks))
    media = box(b"mdat", mdat, large=large_mdat)
    return ftyp + (media + moov if moov_at_end else moov + media)


VIDEO_TRACKS = [(b"vide", b"avc1"), (b"soun", b"mp4a")]


# ---------------------------------------------------------------- the library

def _r(code, artist, name, lang="", source=""):
    return {"code": code, "name": name, "artistName": artist, "langName": lang, "source": source}


def _song(kind, filename, lyrics=None):
    return {"kind": kind, "filename": filename, "lyrics": lyrics}


def _note(name, text):
    return {"level": "note", "name": name, "text": text}


def _problem(name, text):
    return {"level": "problem", "name": name, "text": text}


NFD_ARTIST = "Beyoncé"          # "Beyoncé", decomposed (as macOS HFS+ wrote names)
NFD_TITLE = "Café"
CTRL_ARTIST = "Ctrl\x81Char"           # a C1 control character, as mojibake leaves in names

WHITNEY = "00005 - Whitney Houston - I Wanna Dance With Somebody - SBB"
CLASH = "30001 - Clash Artist - Clash Song - SBB"
BOTH = "20001 - Both Kinds - Lrc Wins - SBC"
TWIN = "10001 - Twin Stem - Same Name - KPOP - SBC"
MOIRA = "Moira Dela Torre feat. Jason Marvin - Ikaw At Ako (Live)"


def _broken_mp4() -> bytes:
    whole = mp4_file(VIDEO_TRACKS)
    return whole[:len(whole) // 2]           # cut inside moov: truncated


# folder -> [(filename, contents)]
LIBRARY = {
    "": [
        ("311 - Amber.mp3", MP3_BYTES),                  # digit artist, no dial number
        ("Ben&Ben - Leaves.mp3", MP3_BYTES),             # mp3 + lrc
        ("Ben&Ben - Leaves.lrc", LRC_BYTES),
        ("101 - Ben&Ben - Leaves.kar", MIDI_BYTES),      # another stem: no pairing
        ("Leaves.mp3", MP3_BYTES),                       # title only
        ("Song - Midi.mid", MIDI_BYTES),                 # "Midi" is a title, not a tag
        ("Jay-Z - 99 Problems - sba.mp3", MP3_BYTES),     # "sba" too; Jay-Z keeps its hyphen
        ("Lonely - Lyrics.lrc", LRC_BYTES),              # lyrics alone
        ("Old Song - Tape.wma", WMA_BYTES),              # unsupported
        (".DS_Store", b"\x00\x00\x00\x01Bud1"),           # hidden + IGNORE_NAMES
        ("desktop.ini", b"[.ShellClassInfo]\r\n"),       # IGNORE_NAMES
        ("Thumbs.db", b"\xd0\xcf\x11\xe0"),              # IGNORE_NAMES, any case
        ("._311 - Amber.mp3", b"\x00\x05\x16\x07"),      # AppleDouble: hidden
    ],
    "kar": [
        ("05973 - Police - Roxanne - SBA.kar", MIDI_BYTES),
        ("00001 - 112 - Crazy Over You - SBA.kar", MIDI_BYTES),     # dial number, then a digit artist
        ("00099 - Bosom Buddies - SBA.kar", MIDI_BYTES),            # number + title + tag
        ("28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid", MIDI_BYTES),
        (TWIN + ".mid", MIDI_BYTES),                               # same stem as .mid and .kar
        (TWIN + ".kar", MIDI_BYTES),
        ("20002 - Two Fields - Only - SBC.mid", MIDI_BYTES),   # SBC, 2 fields: no genre
        ("42 - Artist - Some - Long - Title - OPM - MIDI.mid", MIDI_BYTES),   # " - " in the title
        (CLASH + ".mid", MIDI_BYTES),                              # same stem as audio/CLASH.mp3
        ("Gloc-9 - Upuan - MY.kar", MIDI_BYTES),                   # MY tag, hyphenated artist
    ],
    "audio": [
        (WHITNEY + ".mp3", MP3_BYTES),                             # mp3 + mid: today's SBB audio
        (WHITNEY + ".mid", MIDI_BYTES),
        (CLASH + ".mp3", MP3_BYTES),                               # mp3 + lrc; kar/ has CLASH.mid
        (CLASH + ".lrc", LRC_BYTES),
        (BOTH + ".mp3", MP3_BYTES),                                # mp3 + lrc + mid
        (BOTH + ".lrc", LRC_BYTES),
        (BOTH + ".mid", MIDI_BYTES),
        ("Txt Artist - Text Lyrics.mp3", MP3_BYTES),               # mp3 + lrc + txt
        ("Txt Artist - Text Lyrics.lrc", LRC_BYTES),
        ("Txt Artist - Text Lyrics.txt", TXT_BYTES),
        ("Shared Stem - Many Audio.mp3", MP3_BYTES),               # several audio files, one stem
        ("Shared Stem - Many Audio.ogg", OGG_BYTES),
        ("Shared Stem - Many Audio.lrc", LRC_BYTES),
        ("Karaoke Disc - Track 01.mp3", MP3_BYTES),                # mp3 + cdg
        ("Karaoke Disc - Track 01.cdg", CDG_BYTES),
        ("Upper Case - Ext.MP3", MP3_BYTES),                       # extensions in capitals
        ("Upper Case - Ext.LRC", LRC_BYTES),
        (NFD_ARTIST + " - " + NFD_TITLE + ".mp3", MP3_BYTES),     # accents in NFD
        (NFD_ARTIST + " - " + NFD_TITLE + ".lrc", LRC_BYTES),
        (CTRL_ARTIST + " - Song.mp3", MP3_BYTES),                  # a control character
        (CTRL_ARTIST + " - Song.lrc", LRC_BYTES),
        ("40001 - Lonely Midi - Lyric Only - SBB.mid", MIDI_BYTES),   # a MIDI with no audio
        ("Prio - Chain.mp3", MP3_BYTES),                           # .kar > .vtt > .txt
        ("Prio - Chain.kar", MIDI_BYTES),
        ("Prio - Chain.vtt", VTT_BYTES),
        ("Prio - Chain.txt", TXT_BYTES),
        ("Tie - Break.mp3", MP3_BYTES),                            # .kar / .mid tie: by filename
        ("Tie - Break.kar", MIDI_BYTES),
        ("Tie - Break.mid", MIDI_BYTES),
        ("Srt Vtt - Tie.mp3", MP3_BYTES),                          # .srt / .vtt tie: by filename
        ("Srt Vtt - Tie.vtt", VTT_BYTES),
        ("Srt Vtt - Tie.srt", SRT_BYTES),
    ],
    "audio/sub1": [                                                # the same filename in two
        ("Dup - Song.mp3", MP3_BYTES),                             # subfolders; lyrics in one
        ("Dup - Song.lrc", LRC_BYTES),
    ],
    "audio/sub2": [
        ("Dup - Song.mp3", MP3_BYTES),
    ],
    "video": [
        (MOIRA + ".mp4", mp4_file(VIDEO_TRACKS)),                  # picture + sound, moov first
        (MOIRA + ".lrc", LRC_BYTES),                               # lyrics beside a video
        ("Audio Only - Track.mp4", mp4_file([(b"soun", b"mp4a")], moov_at_end=True)),
        ("Hevc Artist - Clip.mov", mp4_file([(b"vide", b"hvc1"), (b"soun", b"mp4a")],
                                            moov_at_end=True, large_mdat=True, quicktime=True)),
        ("Hev1 Artist - Clip.m4v", mp4_file([(b"vide", b"hev1")])),
        ("Broken - Clip.mp4", _broken_mp4()),
        ("Web - Clip.webm", EBML_BYTES),
        ("Ogv - Clip.ogv", OGG_BYTES),
        ("Matroska - Clip.mkv", EBML_BYTES),                       # unsupported
    ],
}

EXPECTED_FOLDERS = {
    "": {
        "songs": [
            _song("midi", "101 - Ben&Ben - Leaves.kar"),
            _song("audio", "311 - Amber.mp3"),
            _song("audio", "Ben&Ben - Leaves.mp3", "Ben&Ben - Leaves.lrc"),
            _song("audio", "Jay-Z - 99 Problems - sba.mp3"),
            _song("audio", "Leaves.mp3"),
            _song("midi", "Song - Midi.mid"),
        ],
        "notices": [
            _problem("Lonely - Lyrics.lrc", sf.NOTICE_LYRICS_ALONE),
            _problem("Old Song - Tape.wma", sf.NOTICE_UNSUPPORTED),
        ],
    },
    "kar": {
        "songs": [
            _song("midi", "00001 - 112 - Crazy Over You - SBA.kar"),
            _song("midi", "00099 - Bosom Buddies - SBA.kar"),
            _song("midi", "05973 - Police - Roxanne - SBA.kar"),
            _song("midi", TWIN + ".kar"),
            _song("midi", TWIN + ".mid"),
            _song("midi", "20002 - Two Fields - Only - SBC.mid"),
            _song("midi", "28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid"),
            _song("midi", CLASH + ".mid"),
            _song("midi", "42 - Artist - Some - Long - Title - OPM - MIDI.mid"),
            _song("midi", "Gloc-9 - Upuan - MY.kar"),
        ],
        "notices": [
            _note(TWIN + ".kar", sf.NOTICE_SAME_NAME_MIDI),
            _note(TWIN + ".mid", sf.NOTICE_SAME_NAME_MIDI),
        ],
    },
    "audio": {
        "songs": [
            _song("audio", WHITNEY + ".mp3", WHITNEY + ".mid"),
            _song("midi", BOTH + ".mid"),
            _song("audio", BOTH + ".mp3", BOTH + ".lrc"),
            _song("audio", CLASH + ".mp3", CLASH + ".lrc"),
            _song("midi", "40001 - Lonely Midi - Lyric Only - SBB.mid"),
            _song("audio", NFD_ARTIST + " - " + NFD_TITLE + ".mp3", NFD_ARTIST + " - " + NFD_TITLE + ".lrc"),
            _song("audio", CTRL_ARTIST + " - Song.mp3", CTRL_ARTIST + " - Song.lrc"),
            _song("audio", "Karaoke Disc - Track 01.mp3"),
            _song("audio", "Prio - Chain.mp3", "Prio - Chain.kar"),
            _song("audio", "Shared Stem - Many Audio.mp3", "Shared Stem - Many Audio.lrc"),
            _song("audio", "Shared Stem - Many Audio.ogg", "Shared Stem - Many Audio.lrc"),
            _song("audio", "Srt Vtt - Tie.mp3", "Srt Vtt - Tie.srt"),
            _song("midi", "Tie - Break.mid"),
            _song("audio", "Tie - Break.mp3", "Tie - Break.kar"),
            _song("audio", "Txt Artist - Text Lyrics.mp3", "Txt Artist - Text Lyrics.lrc"),
            _song("audio", "Upper Case - Ext.MP3", "Upper Case - Ext.LRC"),
        ],
        "notices": [
            _note(BOTH + ".mid", sf.NOTICE_MIDI_NOT_LYRICS.format(other=BOTH + ".mp3")),
            _problem("Karaoke Disc - Track 01.cdg", sf.NOTICE_UNSUPPORTED),
            _problem("Prio - Chain.txt", sf.NOTICE_LYRICS_NOT_USED.format(other="Prio - Chain.kar")),
            _problem("Prio - Chain.vtt", sf.NOTICE_LYRICS_NOT_USED.format(other="Prio - Chain.kar")),
            _note("Shared Stem - Many Audio.mp3", sf.NOTICE_SAME_NAME_AUDIO),
            _note("Shared Stem - Many Audio.ogg", sf.NOTICE_SAME_NAME_AUDIO),
            _problem("Srt Vtt - Tie.vtt", sf.NOTICE_LYRICS_NOT_USED.format(other="Srt Vtt - Tie.srt")),
            _note("Tie - Break.mid", sf.NOTICE_MIDI_NOT_LYRICS.format(other="Tie - Break.mp3")),
            _problem("Txt Artist - Text Lyrics.txt",
                     sf.NOTICE_LYRICS_NOT_USED.format(other="Txt Artist - Text Lyrics.lrc")),
        ],
    },
    "audio/sub1": {
        "songs": [_song("audio", "Dup - Song.mp3", "Dup - Song.lrc")],
        "notices": [],
    },
    "audio/sub2": {
        "songs": [_song("audio", "Dup - Song.mp3")],
        "notices": [],
    },
    "video": {
        "songs": [
            _song("video", "Audio Only - Track.mp4"),
            _song("video", "Broken - Clip.mp4"),
            _song("video", "Hev1 Artist - Clip.m4v"),
            _song("video", "Hevc Artist - Clip.mov"),
            _song("video", MOIRA + ".mp4"),
            _song("video", "Ogv - Clip.ogv"),
            _song("video", "Web - Clip.webm"),
        ],
        "notices": [
            _problem("Matroska - Clip.mkv", sf.NOTICE_UNSUPPORTED),
            _problem(MOIRA + ".lrc", sf.NOTICE_LYRICS_BESIDE_VIDEO),
        ],
    },
}

EXPECTED_NAMES = {
    "101 - Ben&Ben - Leaves.kar": _r(101, "Ben&Ben", "Leaves"),
    "311 - Amber.mp3": _r(None, "311", "Amber"),
    "Ben&Ben - Leaves.mp3": _r(None, "Ben&Ben", "Leaves"),
    "Jay-Z - 99 Problems - sba.mp3": _r(None, "Jay-Z", "99 Problems - sba"),
    "Leaves.mp3": _r(None, "", "Leaves"),
    "Song - Midi.mid": _r(None, "Song", "Midi"),
    "kar/00001 - 112 - Crazy Over You - SBA.kar": _r(1, "112", "Crazy Over You", source="SBA"),
    "kar/00099 - Bosom Buddies - SBA.kar": _r(99, "", "Bosom Buddies", source="SBA"),
    "kar/05973 - Police - Roxanne - SBA.kar": _r(5973, "Police", "Roxanne", source="SBA"),
    "kar/" + TWIN + ".kar": _r(10001, "Twin Stem", "Same Name", "KPOP", "SBC"),
    "kar/" + TWIN + ".mid": _r(10001, "Twin Stem", "Same Name", "KPOP", "SBC"),
    "kar/20002 - Two Fields - Only - SBC.mid": _r(20002, "Two Fields", "Only", source="SBC"),
    "kar/28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid":
        _r(28744, "Barry Manilow", "Copacabana (Spanish Version)", "International", "MIDI"),
    "kar/" + CLASH + ".mid": _r(30001, "Clash Artist", "Clash Song", source="SBB"),
    "kar/42 - Artist - Some - Long - Title - OPM - MIDI.mid":
        _r(42, "Artist", "Some - Long - Title", "OPM", "MIDI"),
    "kar/Gloc-9 - Upuan - MY.kar": _r(None, "Gloc-9", "Upuan", source="MY"),
    "audio/" + WHITNEY + ".mp3": _r(5, "Whitney Houston", "I Wanna Dance With Somebody", source="SBB"),
    "audio/" + BOTH + ".mid": _r(20001, "Both Kinds", "Lrc Wins", source="SBC"),
    "audio/" + BOTH + ".mp3": _r(20001, "Both Kinds", "Lrc Wins", source="SBC"),
    "audio/" + CLASH + ".mp3": _r(30001, "Clash Artist", "Clash Song", source="SBB"),
    "audio/40001 - Lonely Midi - Lyric Only - SBB.mid":
        _r(40001, "Lonely Midi", "Lyric Only", source="SBB"),
    "audio/" + NFD_ARTIST + " - " + NFD_TITLE + ".mp3": _r(None, NFD_ARTIST, NFD_TITLE),
    "audio/" + CTRL_ARTIST + " - Song.mp3": _r(None, CTRL_ARTIST, "Song"),
    "audio/Karaoke Disc - Track 01.mp3": _r(None, "Karaoke Disc", "Track 01"),
    "audio/Prio - Chain.mp3": _r(None, "Prio", "Chain"),
    "audio/Shared Stem - Many Audio.mp3": _r(None, "Shared Stem", "Many Audio"),
    "audio/Shared Stem - Many Audio.ogg": _r(None, "Shared Stem", "Many Audio"),
    "audio/Srt Vtt - Tie.mp3": _r(None, "Srt Vtt", "Tie"),
    "audio/Tie - Break.mid": _r(None, "Tie", "Break"),
    "audio/Tie - Break.mp3": _r(None, "Tie", "Break"),
    "audio/Txt Artist - Text Lyrics.mp3": _r(None, "Txt Artist", "Text Lyrics"),
    "audio/Upper Case - Ext.MP3": _r(None, "Upper Case", "Ext"),
    "audio/sub1/Dup - Song.mp3": _r(None, "Dup", "Song"),
    "audio/sub2/Dup - Song.mp3": _r(None, "Dup", "Song"),
    "video/Audio Only - Track.mp4": _r(None, "Audio Only", "Track"),
    "video/Broken - Clip.mp4": _r(None, "Broken", "Clip"),
    "video/Hev1 Artist - Clip.m4v": _r(None, "Hev1 Artist", "Clip"),
    "video/Hevc Artist - Clip.mov": _r(None, "Hevc Artist", "Clip"),
    "video/" + MOIRA + ".mp4": _r(None, "Moira Dela Torre feat. Jason Marvin", "Ikaw At Ako (Live)"),
    "video/Ogv - Clip.ogv": _r(None, "Ogv", "Clip"),
    "video/Web - Clip.webm": _r(None, "Web", "Clip"),
}


def _tracks(video, audio, hevc, ok=True):
    return {"video": video, "audio": audio, "hevc": hevc, "ok": ok}


EXPECTED_MP4 = {
    "video/" + MOIRA + ".mp4": {"tracks": _tracks(True, True, False), "kind": "video", "notices": []},
    "video/Audio Only - Track.mp4": {
        "tracks": _tracks(False, True, False), "kind": "audio",
        "notices": [_note("Audio Only - Track.mp4", sf.NOTICE_NO_PICTURE)]},
    "video/Hevc Artist - Clip.mov": {
        "tracks": _tracks(True, True, True), "kind": "video",
        "notices": [_note("Hevc Artist - Clip.mov", sf.NOTICE_HEVC)]},
    "video/Hev1 Artist - Clip.m4v": {
        "tracks": _tracks(True, False, True), "kind": "video",
        "notices": [_note("Hev1 Artist - Clip.m4v", sf.NOTICE_HEVC)]},
    "video/Broken - Clip.mp4": {"tracks": _tracks(False, False, False, ok=False), "kind": "video", "notices": []},
}

EXPECTED_SKIPPED = ["._311 - Amber.mp3", ".DS_Store", "Thumbs.db", "desktop.ini"]

EXPECTED_COLLISIONS = [
    {"kind": "audio", "norm_name": "Dup - Song.mp3",
     "paths": ["audio/sub1/Dup - Song.mp3", "audio/sub2/Dup - Song.mp3"]},
]


def _join(folder: str, name: str) -> str:
    return folder + "/" + name if folder else name


def build(root: str) -> dict:
    """Write the sample library under `root` and return the expected results (see the module
    docstring). Every call returns fresh copies, so a caller may change what it gets."""
    files = []
    for folder, entries in LIBRARY.items():
        folder_dir = os.path.join(root, *folder.split("/")) if folder else root
        os.makedirs(folder_dir, exist_ok=True)
        for name, data in entries:
            with open(os.path.join(folder_dir, name), "wb") as fh:
                fh.write(data)
            files.append(_join(folder, name))

    def copy(value):
        if isinstance(value, dict):
            return {k: copy(v) for k, v in value.items()}
        if isinstance(value, list):
            return [copy(v) for v in value]
        return value

    return {
        "folders": copy(EXPECTED_FOLDERS),
        "names": copy(EXPECTED_NAMES),
        "mp4": copy(EXPECTED_MP4),
        "skipped": list(EXPECTED_SKIPPED),
        "collisions": copy(EXPECTED_COLLISIONS),
        "files": sorted(files),
    }


def folder_files(root: str) -> dict:
    """{folder: sorted filenames} for every folder under `root` that holds files; folder keys
    as in build() ("" for root, POSIX paths below it)."""
    out = {}
    for dirpath, _dirs, filenames in os.walk(root):
        if not filenames:
            continue
        rel = os.path.relpath(dirpath, root)
        out["" if rel == os.curdir else rel.replace(os.sep, "/")] = sorted(filenames)
    return out


# ---------------------------------------------------------------- a data directory (M3)
#
# build_data_dir(root) lays a made-up library out the way the server reads one:
#
#     root/songs/...                       your own files, with sub-folders
#     root/song_packs/2026-11-28-midi.zip  the older pack: MIDI songs, deflated, plus a manifest
#     root/song_packs/2026-11-29-audio.zip the newer pack: sub-folders, stored MP3 and MP4,
#                                          deflated lyrics and MIDI, Finder litter
#
# and returns what song_index.SongIndex(root).scan() should see (keys documented on the function).
# MIDI and lyrics are deflated inside packs; audio and video are stored. Contents are tiny except
# one stored MP4 of ~320 KB, big enough for byte ranges that span several 64 KB chunks.

PACK_DATE = (2026, 11, 28, 12, 0, 0)                       # every entry's zip timestamp
MIDI_PACK = "2026-11-28-midi.zip"
AUDIO_PACK = "2026-11-29-audio.zip"
PACK_MTIMES = {MIDI_PACK: 1795867200.0,                    # 2026-11-28T12:00:00Z (older)
               AUDIO_PACK: 1795953600.0}                   # 2026-11-29T12:00:00Z (newer)

SHARED = "Shared Artist - In Songs And A Pack"             # data/songs/ beats a pack
TWIN_PACK = "Twin Pack - Same Name"                        # the newer pack beats the older
NFC_KAR = "00042 - Beyoncé - Halo - SBA.kar"           # NFC inside a pack
NFD_MP3 = NFD_ARTIST + " - " + NFD_TITLE + ".mp3"          # NFD in data/songs/
CTRL_MP3 = CTRL_ARTIST + " - Song.mp3"                     # a C1 control character
BIG_MP4 = "Big Artist - Big Clip.mp4"


def _vlq(n: int) -> bytes:
    """A MIDI variable-length quantity."""
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def midi_with_text(text: str) -> bytes:
    """A minimal valid MIDI (format 0) whose track carries one text meta event: tiny, distinct
    per `text`, and repetitive enough to deflate."""
    raw = text.encode("utf-8")
    events = b"\x00\xff\x01" + _vlq(len(raw)) + raw + b"\x00\xff\x2f\x00"
    return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96)
            + b"MTrk" + struct.pack(">I", len(events)) + events)


def _lyrics(line: str, ext: str) -> bytes:
    """Lyrics of each format, long enough to deflate, with one non-ASCII word (UTF-8)."""
    if ext == ".lrc":
        body = "".join("[00:%02d.00]%s café\n" % (i, line) for i in range(40))
    elif ext == ".vtt":
        body = "WEBVTT\n\n" + "".join("00:%02d.000 --> 00:%02d.500\n%s café\n\n" % (i, i, line)
                                      for i in range(40))
    elif ext == ".srt":
        body = "".join("%d\n00:00:%02d,000 --> 00:00:%02d,500\n%s café\n\n" % (i + 1, i, i, line)
                       for i in range(40))
    else:
        body = "".join("%s café\n" % line for _ in range(40))
    return body.encode("utf-8")


BIG_MP4_BYTES = mp4_file(VIDEO_TRACKS, mdat=bytes(range(256)) * 1280)    # ~320 KB, not all zeros

PACK_MANIFEST_DOC = {"format": 1, "name": "Sample MIDI pack", "built": "2026-11-28",
                     "files": [{"folder": "", "filename": "05973 - Police - Roxanne - SBA.kar",
                                "length_s": 195.6, "lyric_lines": 64, "health": "ok",
                                "content_hash": "a35b61d0c0de"}]}

# data/songs/: (folder, filename, contents)
DATA_SONGS = [
    ("", "Ben&Ben - Leaves.mp3", MP3_BYTES),
    ("", "Ben&Ben - Leaves.lrc", _lyrics("leaves", ".lrc")),
    ("", SHARED + ".kar", midi_with_text("the data/songs copy")),
    ("", NFD_MP3, MP3_BYTES + b"nfd"),
    ("", CTRL_MP3, MP3_BYTES + b"ctrl"),
    ("", "Old Song - Tape.wma", WMA_BYTES),                 # indexed; judging formats is the catalog's job
    ("", ".DS_Store", b"\x00\x00\x00\x01Bud1"),             # hidden: skipped silently
    ("", "Thumbs.db", b"\xd0\xcf\x11\xe0"),                  # IGNORE_NAMES: skipped silently
    ("sub1", "Dup - Song.mp3", MP3_BYTES + b"sub1"),         # one name in two sub-folders:
    ("sub1", "Dup - Song.lrc", _lyrics("dup", ".lrc")),     # sub1 wins (path order)
    ("sub2", "Dup - Song.mp3", MP3_BYTES + b"sub2"),
    ("sub2/deeper", "Deep Artist - Deep Song.mp3", MP3_BYTES + b"deep"),
]

# Packs: name -> [(entry name, contents, deflated)]; contents None = a directory entry.
DATA_PACKS = {
    MIDI_PACK: [
        ("karaeoke-pack.json", None, True),                 # filled in by build_data_dir
        ("05973 - Police - Roxanne - SBA.kar", midi_with_text("Roxanne " * 6), True),
        (NFC_KAR, midi_with_text("Halo " * 6), True),
        ("28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid",
         midi_with_text("Copacabana " * 6), True),
        (SHARED + ".kar", midi_with_text("the older pack copy"), True),       # loses to data/songs/
        (TWIN_PACK + ".kar", midi_with_text("the older pack twin"), True),    # loses to the newer pack
    ],
    AUDIO_PACK: [
        ("disc1/", None, False),                            # a directory entry: skipped silently
        ("disc1/" + WHITNEY + ".mp3", MP3_BYTES + b"whitney", False),
        ("disc1/" + WHITNEY + ".mid", midi_with_text("I Wanna Dance " * 4), True),
        ("disc1/Clash Artist - Lyric Song.mp3", MP3_BYTES + b"clash", False),
        ("disc1/Clash Artist - Lyric Song.lrc", _lyrics("clash", ".lrc"), True),
        ("disc1/.DS_Store", b"\x00\x00\x00\x01Bud1", True),                     # hidden
        ("__MACOSX/disc1/._Clash Artist - Lyric Song.mp3", b"\x00\x05\x16\x07", True),   # Finder litter
        ("disc2/Vtt Artist - Song.mp3", MP3_BYTES + b"vtt", False),
        ("disc2/Vtt Artist - Song.vtt", _lyrics("vtt", ".vtt"), True),
        ("disc2/Srt Artist - Song.mp3", MP3_BYTES + b"srt", False),
        ("disc2/Srt Artist - Song.srt", _lyrics("srt", ".srt"), True),
        ("disc2/Txt Artist - Song.mp3", MP3_BYTES + b"txt", False),
        ("disc2/Txt Artist - Song.txt", _lyrics("txt", ".txt"), True),
        ("video/" + BIG_MP4, BIG_MP4_BYTES, False),
        (TWIN_PACK + ".kar", midi_with_text("the newer pack twin"), True),     # wins over the older pack
        ("Ben&Ben - Leaves.lrc", _lyrics("pack leaves", ".lrc"), True),        # loses to data/songs/
    ],
}

# The copies that lose, and the source path their NOTICE_SHADOWED names.
DATA_SHADOWED = {
    "songs/sub2/Dup - Song.mp3": "songs",
    "song_packs/" + MIDI_PACK + "/" + SHARED + ".kar": "songs",
    "song_packs/" + MIDI_PACK + "/" + TWIN_PACK + ".kar": "song_packs/" + AUDIO_PACK,
    "song_packs/" + AUDIO_PACK + "/Ben&Ben - Leaves.lrc": "songs",
}


def write_pack(path: str, members, mtime=None) -> None:
    """Write a zip at `path`: members [(name, contents, deflated)], contents None for a directory
    entry. Timestamps are PACK_DATE; `mtime` (seconds) is then set on the file with os.utime."""
    import zipfile                                    # local: build() never needs it

    with zipfile.ZipFile(path, "w") as zf:
        for name, data, deflated in members:
            info = zipfile.ZipInfo(name, date_time=PACK_DATE)
            info.external_attr = (0o40755 if data is None else 0o100644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED if (deflated and data is not None) else zipfile.ZIP_STORED
            zf.writestr(info, b"" if data is None else data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def build_data_dir(root: str) -> dict:
    """Write the sample data directory under `root` (an empty temporary directory, used as
    DATA_DIR) and return what a reader should see:

      "data_dir"  root
      "sources"   [{"path", "files"} (+ "modified" for packs)], in winning order
      "files"     {"<source path>/<folder/filename>": bytes} every file the index holds (the
                  winners and the shadowed copies), with its real (uncompressed) contents
      "winners"   {filename: "<source path>/<folder/filename>"} the copy lookup(filename) returns
      "deflated"  ["<source path>/<folder/filename>"] the entries written deflated
      "notices"   what SongIndex.notices should be (sorted by path, then text)
      "skipped"   ["<source path>/<folder/filename>"] files present but never indexed (hidden,
                  IGNORE_NAMES, the manifest, directory entries)
      "manifest"  the karaeoke-pack.json document written into the MIDI pack
      "names"     {"big_mp4", "midi", "lyrics", "nfc", "nfd", "ctrl", "twin", "shared"}: handy
                  filenames for tests (big_mp4 is stored, midi and lyrics are deflated)
    """
    import json

    import song_index as si                           # local: build() and M2's tests never need it

    write_songbooks(root)
    files, deflated, skipped = {}, [], []
    counts = {"songs": 0}
    for folder, name, data in DATA_SONGS:
        folder_dir = os.path.join(root, si.SONGS_DIR, *folder.split("/")) if folder else os.path.join(root, si.SONGS_DIR)
        os.makedirs(folder_dir, exist_ok=True)
        with open(os.path.join(folder_dir, name), "wb") as fh:
            fh.write(data)
        key = "songs/" + _join(folder, name)
        if name.startswith(".") or name.lower() in sf.IGNORE_NAMES:
            skipped.append(key)
            continue
        files[key] = data
        counts["songs"] += 1

    pack_dir = os.path.join(root, si.PACK_DIR)
    os.makedirs(pack_dir, exist_ok=True)
    manifest = json.loads(json.dumps(PACK_MANIFEST_DOC))
    for pack, members in DATA_PACKS.items():
        label = si.PACK_DIR + "/" + pack
        written = []
        counts[label] = 0
        for name, data, is_deflated in members:
            if name == si.PACK_MANIFEST:
                data = json.dumps(manifest).encode("utf-8")
            written.append((name, data, is_deflated))
            key = label + "/" + name
            base = name.rpartition("/")[2]
            if data is None or name == si.PACK_MANIFEST or base.startswith(".") \
                    or base.lower() in sf.IGNORE_NAMES:
                skipped.append(key)
                continue
            files[key] = data
            counts[label] += 1
            if is_deflated:
                deflated.append(key)
        write_pack(os.path.join(pack_dir, pack), written, PACK_MTIMES[pack])

    winners = {}
    for key in files:
        if key not in DATA_SHADOWED:
            winners[key.rpartition("/")[2]] = key
    notices = sorted(({"level": "note", "path": path,
                       "text": si.NOTICE_SHADOWED.format(other=other)}
                      for path, other in DATA_SHADOWED.items()),
                     key=lambda n: (n["path"], n["text"]))
    order = sorted(DATA_PACKS, key=lambda p: (PACK_MTIMES[p], p), reverse=True)
    sources = [{"path": "songs", "files": counts["songs"]}]
    for pack in order:
        label = si.PACK_DIR + "/" + pack
        sources.append({"path": label, "files": counts[label], "modified": PACK_MTIMES[pack]})
    return {
        "data_dir": root,
        "sources": sources,
        "files": files,
        "winners": winners,
        "deflated": sorted(deflated),
        "notices": notices,
        "skipped": sorted(skipped),
        "manifest": manifest,
        "names": {"big_mp4": BIG_MP4, "midi": "05973 - Police - Roxanne - SBA.kar",
                  "lyrics": "Clash Artist - Lyric Song.lrc", "nfc": NFC_KAR, "nfd": NFD_MP3,
                  "ctrl": CTRL_MP3, "twin": TWIN_PACK + ".kar", "shared": SHARED + ".kar"},
    }


# ---------------------------------------------------------------- a folder to pack (M6)
#
# pack_source(folder) writes one folder of song files that tools/pack.py may pack as it is: every
# kind and lyrics format, names in NFD, NFC and with a control character, a raw-deflated MIDI (as
# some of today's .mid files are), an MP4 with no picture (pairs as audio, takes the lyrics), two
# audio files sharing one lyrics file, two MIDI files of one stem — and no refusal: no lone lyrics,
# no format that is not supported, no MIDI song sharing a stem with an audio or video song. Plus
# files a walk must skip silently (hidden, IGNORE_NAMES, a karaeoke-pack.json).

PACK_SOURCE_MTIME = 1795953600.0                     # 2026-11-29T12:00:00Z: an even second
RAW_DEFLATED_MID = "28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid"
NO_PICTURE_MP4 = "Audio Only - Track.mp4"
SHARED_LYRICS = "Shared Stem - Many Audio"


def raw_deflate(data: bytes) -> bytes:
    """A raw DEFLATE stream (no zlib header): how some MIDI files sit on disk today."""
    import zlib                                       # local: the earlier steps never need it

    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def _pack_source_files() -> list:
    return [
        ("05973 - Police - Roxanne - SBA.kar", midi_with_text("Roxanne " * 6)),
        (NFC_KAR, midi_with_text("Halo " * 6)),                          # NFC, non-ASCII
        (TWIN + ".mid", midi_with_text("twin mid " * 4)),                # one stem, two MIDI songs
        (TWIN + ".kar", midi_with_text("twin kar " * 4)),
        (RAW_DEFLATED_MID, raw_deflate(midi_with_text("Copacabana " * 6))),
        ("777 - Midi Ext - Long Name - MIDI.midi", midi_with_text("midi ext " * 4)),
        ("Ben&Ben - Leaves.mp3", MP3_BYTES + b"leaves"),
        ("Ben&Ben - Leaves.lrc", _lyrics("leaves", ".lrc")),
        (WHITNEY + ".mp3", MP3_BYTES + b"whitney"),                      # a .mid sidecar: lyrics
        (WHITNEY + ".mid", midi_with_text("I Wanna Dance " * 4)),
        ("Vtt Artist - Song.mp3", MP3_BYTES + b"vtt"),
        ("Vtt Artist - Song.vtt", _lyrics("vtt", ".vtt")),
        ("Srt Artist - Song.mp3", MP3_BYTES + b"srt"),
        ("Srt Artist - Song.srt", _lyrics("srt", ".srt")),
        ("Txt Artist - Song.mp3", MP3_BYTES + b"txt"),
        ("Txt Artist - Song.txt", _lyrics("txt", ".txt")),
        ("Ogg Artist - No Lyrics.ogg", OGG_BYTES + b"ogg"),
        (NFD_MP3, MP3_BYTES + b"nfd"),                                   # NFD, with NFD lyrics
        (NFD_ARTIST + " - " + NFD_TITLE + ".lrc", _lyrics("nfd", ".lrc")),
        (CTRL_MP3, MP3_BYTES + b"ctrl"),                                 # a C1 control character
        (MOIRA + ".mp4", mp4_file(VIDEO_TRACKS)),
        (NO_PICTURE_MP4, mp4_file([(b"soun", b"mp4a")], moov_at_end=True)),
        ("Audio Only - Track.lrc", _lyrics("audio only", ".lrc")),
        ("Hevc Artist - Clip.mov", mp4_file([(b"vide", b"hvc1"), (b"soun", b"mp4a")],
                                            moov_at_end=True, quicktime=True)),
        ("Web - Clip.webm", EBML_BYTES + b"webm"),
        (SHARED_LYRICS + ".mp3", MP3_BYTES + b"shared mp3"),
        (SHARED_LYRICS + ".ogg", OGG_BYTES + b"shared ogg"),
        (SHARED_LYRICS + ".lrc", _lyrics("shared", ".lrc")),
        ("Upper Case - Ext.MP3", MP3_BYTES + b"upper"),
        ("Upper Case - Ext.LRC", _lyrics("upper", ".lrc")),
    ]


PACK_SOURCE_SKIPPED = [(".DS_Store", b"\x00\x00\x00\x01Bud1"), ("Thumbs.db", b"\xd0\xcf\x11\xe0"),
                       ("._Ben&Ben - Leaves.mp3", b"\x00\x05\x16\x07"),
                       ("karaeoke-pack.json", b'{"format": 1}')]


def pack_source(folder: str, mtime: float = PACK_SOURCE_MTIME) -> dict:
    """Write the folder to pack (created when missing) and return
      "files"    {filename: contents} the song and lyrics files (what a pack of it must hold)
      "skipped"  [filename] the files a walk skips silently
    Every file's modified time is `mtime`."""
    os.makedirs(folder, exist_ok=True)
    files = {}
    for name, data in _pack_source_files() + PACK_SOURCE_SKIPPED:
        path = os.path.join(folder, name)
        with open(path, "wb") as fh:
            fh.write(data)
        os.utime(path, (mtime, mtime))
        files[name] = data
    skipped = [name for name, _ in PACK_SOURCE_SKIPPED]
    for name in skipped:
        del files[name]
    return {"files": files, "skipped": skipped}


# ---------------------------------------------------------------- song files with real facts (M8)
#
# Builders for files whose facts (tools/song_facts.py) are known by construction: MIDI songs with
# notes, a tempo map and lyrics, and MP3s made of real MPEG audio frame headers (silent payloads),
# CBR or with a Xing / Info / VBRI frame count. Everything is computed here, nothing is read.

def midi_meta(kind: int, data: bytes) -> bytes:
    """A meta event (after its delta time): FF kind len data."""
    return b"\xff" + bytes([kind]) + _vlq(len(data)) + data


def midi_track(events) -> bytes:
    """One MTrk chunk from [(delta ticks, event bytes)]; end-of-track is appended."""
    body = b"".join(_vlq(delta) + event for delta, event in events) + b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + body


def midi_bytes(tracks, division: int = 96, fmt: int = 1) -> bytes:
    """A MIDI file from MTrk chunks (midi_track()); division < 0 is SMPTE timing, as written."""
    return b"MThd" + struct.pack(">IHHh", 6, fmt, len(tracks), division) + b"".join(tracks)


def midi_song(seconds: float = 40.0, lyrics=("Hel", "lo ", "world/", "second ", "line"),
              lyric_kind: int = 0x05, tempo_us: int = 500000, division: int = 96,
              channel: int = 0, program: int = 0) -> bytes:
    """A playable song: one tempo, one note held from tick 0 for `seconds`, and lyric events (meta
    `lyric_kind`: 0x05 lyrics, 0x01 KAR text) one tick apart at the start. "/" ends a line."""
    ticks = int(round(seconds * 1e6 / tempo_us * division))
    conductor = midi_track([(0, midi_meta(0x51, tempo_us.to_bytes(3, "big")))])
    events = [(0, bytes([0xC0 | channel, program])), (0, bytes([0x90 | channel, 60, 100]))]
    used = 0
    for piece in lyrics:
        events.append((1, midi_meta(lyric_kind, piece.encode("utf-8"))))
        used += 1
    events.append((ticks - used, bytes([0x80 | channel, 60, 0])))
    return midi_bytes([conductor, midi_track(events)], division)


_MPEG_KBPS = {(1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
              (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
              (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
              (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
              (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
              (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MPEG_RATES = {1: (44100, 48000, 32000), 2: (22050, 24000, 16000), 25: (11025, 12000, 8000)}
_MPEG_VERSION_BITS = {1: 3, 2: 2, 25: 0}


def mpeg_frame(kbps: int = 128, sample_rate: int = 44100, mpeg: int = 1, layer: int = 3,
               padding: int = 0, mono: bool = False, payload: bytes = b"") -> bytes:
    """One MPEG audio frame: a real header, then `payload` and zeros up to the frame's size.
    mpeg 1, 2 or 25 (2.5)."""
    table = (1 if mpeg == 1 else 2, layer)
    header = (0x7FF << 21) | (_MPEG_VERSION_BITS[mpeg] << 19) | ((4 - layer) << 17) | (1 << 16)
    header |= _MPEG_KBPS[table].index(kbps) << 12
    header |= _MPEG_RATES[mpeg].index(sample_rate) << 10
    header |= padding << 9
    header |= (3 if mono else 0) << 6
    if layer == 1:
        size = (kbps * 12000 // sample_rate + padding) * 4
    elif layer == 2 or mpeg == 1:
        size = kbps * 144000 // sample_rate + padding
    else:
        size = kbps * 72000 // sample_rate + padding
    body = struct.pack(">I", header) + payload
    return body + b"\x00" * (size - len(body))


def mp3_samples_per_frame(mpeg: int = 1, layer: int = 3) -> int:
    return 384 if layer == 1 else 1152 if (layer == 2 or mpeg == 1) else 576


def id3v2_tag(body_size: int = 0, footer: bool = False) -> bytes:
    """An ID3v2 tag holding `body_size` zero bytes (v2.4 with a footer when asked)."""
    size = bytes(((body_size >> s) & 0x7F) for s in (21, 14, 7, 0))
    head = b"ID3" + (b"\x04\x00\x10" if footer else b"\x03\x00\x00") + size
    return head + b"\x00" * body_size + ((b"3DI" + head[3:]) if footer else b"")


def mp3_bytes(frames: int, kbps: int = 128, sample_rate: int = 44100, mpeg: int = 1,
              mono: bool = False, tag=None, tag_frames=None, tag_bytes=None,
              id3: bytes = b"", junk: bytes = b"", tail: bytes = b"") -> bytes:
    """An MP3 of `frames` silent frames, after `id3` and `junk`, then `tail` (e.g. an ID3v1 tag).
    tag: None (CBR, no tag frame), "Xing", "Info" or "VBRI" — a first frame carrying that tag with
    tag_frames (default `frames`) and tag_bytes (default the size of the audio from the tag frame
    on; Xing / Info write both)."""
    audio = b"".join(mpeg_frame(kbps, sample_rate, mpeg, mono=mono) for _ in range(frames))
    head = b""
    if tag is not None:
        size = len(mpeg_frame(kbps, sample_rate, mpeg, mono=mono))
        count = frames if tag_frames is None else tag_frames
        total = size + len(audio) if tag_bytes is None else tag_bytes
        if tag == "VBRI":
            payload = b"\x00" * 32 + b"VBRI" + struct.pack(">HHHII", 1, 0, 75, total, count)
        else:
            side = {(1, False): 32, (1, True): 17}.get((mpeg, mono), 9 if mono else 17)
            payload = b"\x00" * side + tag.encode("ascii") + struct.pack(">III", 3, count, total)
        head = mpeg_frame(kbps, sample_rate, mpeg, mono=mono, payload=payload)
    return id3 + junk + head + audio + tail
