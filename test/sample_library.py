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
        ("Jay-Z - 99 Problems - sh.mp3", MP3_BYTES),     # "sba" too; Jay-Z keeps its hyphen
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
            _song("audio", "Jay-Z - 99 Problems - sh.mp3"),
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
    "Jay-Z - 99 Problems - sh.mp3": _r(None, "Jay-Z", "99 Problems - sh"),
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
