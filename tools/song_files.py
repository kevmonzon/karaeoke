#!/usr/bin/env python3
"""
song_files.py — how a file name becomes a song, for song packs and data/songs/ alike.

One set of rules, used for every source (a pack's entries or a folder of data/songs/), so a folder
of your own songs behaves the same before and after it is packed. Pure functions: no file system
access here except through the `read` callable handed to mp4_tracks(). Stdlib only, Python 3.7+.

NAMING  [number - ]Artist - Title[ (Version)][ - genre - SONGBOOK].ext
  * The separator is exactly " - " (space, hyphen, space). A hyphen without spaces belongs to the
    name (Jay-Z, Gloc-9, 21-Savage).
  * SONGBOOK is the last field, only in exact capitals, and only a tag the library knows: MY, MIDI
    and every songbook the library declares in DATA_DIR/songbooks.json (songbooks.py). Surrounding
    spaces are ignored. With SBA declared, "x - SBA" ends in a tag; "Midi" or "sba" is part of the
    title, and so is any capitals the library does not declare.
  * A leading all-digit field is the dial number only when at least two more fields follow it in
    the stem (a songbook tag counts as a field): "00099 - Bosom Buddies - SBA" -> number 99;
    "311 - Amber" -> artist 311, title Amber.
  * A songbook with a genre field (MIDI always; a declared one with genre_field) with >= 3 fields
    left: artist - title… - genre (the genre is the last field).
    Any other case with >= 2 fields left: artist - title… (everything after the artist is the title).
    One field left: title only, no artist.

PAIRING  (pair_files, one folder of one source at a time — never across folders or sources)
  Files whose names differ only in the extension belong together.
    .mid .midi .kar alone                    -> a MIDI song
    audio + optional lyrics                  -> an audio song with those lyrics
    video                                    -> a video song; an .mp4/.m4v/.mov the caller found has
                                                no picture track (mp4_tracks) pairs as audio instead
    lyrics alone (.lrc .vtt .srt .txt)       -> not a song: a "problem" notice
    anything else (.wma .avi .mkv .cdg …)    -> not supported: a "problem" notice
  Lyrics priority beside audio: .lrc > .kar/.mid/.midi > .vtt/.srt > .txt (ties by filename).
  A .mid/.kar beside audio with no better lyrics IS that song's lyrics.
  A .mid/.kar not picked as lyrics stays its own MIDI song, with a "note".
  No file is dropped silently: every file becomes a song, the lyrics of a song, or a notice —
  except IGNORE_NAMES and hidden files (a name starting with "."), which are skipped.

Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import os
import struct
import unicodedata

MIDI_EXTS = (".mid", ".midi", ".kar")
AUDIO_EXTS = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".opus", ".weba")
VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mov", ".ogv")
LYRIC_EXTS = (".lrc", ".vtt", ".srt", ".txt")          # lyrics-only formats; MIDI_EXTS can also be lyrics
LYRIC_PRIORITY = {".lrc": 0, ".kar": 1, ".mid": 1, ".midi": 1, ".vtt": 2, ".srt": 2, ".txt": 3}
MP4_FAMILY = (".mp4", ".m4v", ".mov")                  # ISO media files mp4_tracks() can read

IGNORE_NAMES = frozenset(("desktop.ini", "thumbs.db", ".ds_store"))   # compared lower-case

# Notice texts (exact strings: the catalog, the add-songs check and the tests share them).
# {other} is a filename.
NOTICE_LYRICS_ALONE = "lyrics with no song file"
NOTICE_UNSUPPORTED = "format not supported"
NOTICE_MIDI_NOT_LYRICS = "also a MIDI song of its own; {other} uses other lyrics"
NOTICE_LYRICS_NOT_USED = "a second lyrics file; {other} is used"
NOTICE_LYRICS_BESIDE_VIDEO = "lyrics beside a video are not used"
NOTICE_SAME_NAME_MIDI = "two MIDI files share this name; both are songs"
NOTICE_SAME_NAME_AUDIO = "several audio files share this name; each is a song with the same lyrics"
NOTICE_SAME_NAME_VIDEO = "several video files share this name; each is a song"
NOTICE_NO_PICTURE = "no picture track: played as audio"
NOTICE_HEVC = "HEVC video: may not play on this machine"

_SEP = " - "
_MP4_READ_CAP = 64 * 1024 * 1024    # total bytes mp4_tracks() may ask `read` for
_MP4_MAX_TOP_BOXES = 100000         # a wall of tiny top-level boxes is not a real file
_HEVC_ENTRIES = (b"hvc1", b"hev1")


def norm_name(filename: str) -> str:
    """The filename as ids use it: Unicode NFC, with control characters (category Cc) removed.
    Never used to open a file — only to compare and to build ids."""
    # Control characters go first: one sitting between a letter and its combining accent
    # would otherwise block the composition, leaving a result that is not NFC.
    kept = "".join(ch for ch in filename if unicodedata.category(ch) != "Cc")
    return unicodedata.normalize("NFC", kept)


def parse_name(filename: str, songbooks) -> dict:
    """Read one filename (no folder part) by the NAMING rules above. `songbooks` is the library's
    songbooks.Songbooks (songbooks.BUILTIN knows only MY and MIDI); it is required.

    Returns {"code": int | None, "name": str, "artistName": str, "langName": str, "source": str}
      code       the dial number, None when there is none
      name       the title (re-joined with " - " when it had several fields), ends trimmed
      artistName "" when the name has no artist
      langName   the genre field, read only before the tag of a songbook with a genre field, else ""
      source     the songbook tag, or "" when the name carries none (the caller decides what an
                 untagged file in data/songs/ shows as, e.g. "MY")
    Always returns a dict (never None): a name with no number is still a song.
    The extension is removed with os.path.splitext; it is not part of any field."""
    fields = os.path.splitext(filename)[0].split(_SEP)

    code = None
    # "All-digit" is str.isdecimal(): the same characters as the \d today's parser used.
    # A run of more than 18 digits is ordinary text (and int() refuses over 4,300 on 3.11+).
    if len(fields) >= 3 and fields[0].isdecimal() and len(fields[0]) <= 18:
        code = int(fields[0])
        fields = fields[1:]

    source = ""
    # A tag is the LAST field, so a stem needs a second field before one can be popped.
    if len(fields) >= 2 and fields[-1].strip() in songbooks.tags:
        source = fields[-1].strip()
        fields = fields[:-1]

    artist = lang = ""
    if source in songbooks.genre and len(fields) >= 3:
        artist, name, lang = fields[0], _SEP.join(fields[1:-1]), fields[-1]
    elif len(fields) >= 2:
        artist, name = fields[0], _SEP.join(fields[1:])
    else:
        name = fields[0]

    return {
        "code": code,
        "name": name.strip(),
        "artistName": artist.strip(),
        "langName": lang.strip(),
        "source": source,
    }


def pair_files(names: list, audio_mp4=()) -> tuple:
    """Pair the files of ONE folder of ONE source by the PAIRING rules above.

    names    filenames without folder parts, in any order, all from the same folder.
    audio_mp4  names in MP4_FAMILY that the caller looked inside (mp4_tracks: ok, no video track):
             each pairs as an AUDIO file, so it takes the lyrics, and gets a NOTICE_NO_PICTURE note.
    Returns (songs, notices), both sorted by filename (songs by their main file):
      songs    [{"kind": "midi" | "audio" | "video", "filename": str, "lyrics": str | None}]
               "lyrics" is the paired lyrics file's name (audio only; None for midi and video)
      notices  [{"level": "problem" | "note", "name": str, "text": str}]
               "name" is the file the notice is about; "text" is one of the NOTICE_* strings
               (formatted). A problem means the file is not used; a note means it is used but the
               user may want to know.
    Extension matching is case-insensitive (".MP3" is audio). The same name never yields two
    songs of one kind except as listed (NOTICE_SAME_NAME_MIDI / _AUDIO / _VIDEO)."""
    # Files belong together when their stems match after norm_name (an NFD and an NFC
    # spelling of one name are one name); the stem is otherwise compared exactly, case and all.
    audio_mp4 = set(audio_mp4)
    groups = {}
    for fname in names:
        if _is_skipped(fname):
            continue
        stem, ext = os.path.splitext(fname)
        kind = _file_kind(ext.lower())
        if kind == "video" and fname in audio_mp4 and ext.lower() in MP4_FAMILY:
            kind = "audio"                    # looked inside: no picture track, so it is audio
        g = groups.setdefault(norm_name(stem), {"midi": [], "audio": [], "video": [],
                                                "lyrics": [], "other": []})
        g[kind].append(fname)

    songs = []
    notices = []

    def song(kind, fname, lyrics=None):
        songs.append({"kind": kind, "filename": fname, "lyrics": lyrics})

    def notice(level, fname, text):
        notices.append({"level": level, "name": fname, "text": text})

    for key in sorted(groups):
        g = {k: sorted(v) for k, v in groups[key].items()}
        audio, video, midi, lyrics = g["audio"], g["video"], g["midi"], g["lyrics"]

        for fname in g["other"]:
            notice("problem", fname, NOTICE_UNSUPPORTED)

        if audio:
            picked = min(lyrics + midi, key=_lyric_rank) if (lyrics or midi) else None
            for fname in audio:
                song("audio", fname, picked)
                if fname in audio_mp4:
                    notice("note", fname, NOTICE_NO_PICTURE)
                if len(audio) > 1:
                    notice("note", fname, NOTICE_SAME_NAME_AUDIO)
            midi_songs = [m for m in midi if m != picked]
            for fname in midi_songs:
                notice("note", fname, NOTICE_MIDI_NOT_LYRICS.format(other=audio[0]))
            for fname in lyrics:
                if fname != picked:
                    notice("problem", fname, NOTICE_LYRICS_NOT_USED.format(other=picked))
        else:
            midi_songs = midi
            for fname in lyrics:
                if midi:
                    # Not a row of the PAIRING table (lyrics + MIDI, no audio): the MIDI plays
                    # with its own lyrics, so say which file is used rather than "no song file".
                    other = min(midi, key=_lyric_rank)
                    notice("problem", fname, NOTICE_LYRICS_NOT_USED.format(other=other))
                elif video:
                    notice("problem", fname, NOTICE_LYRICS_BESIDE_VIDEO)
                else:
                    notice("problem", fname, NOTICE_LYRICS_ALONE)

        for fname in midi_songs:
            song("midi", fname)
            if len(midi_songs) > 1:
                notice("note", fname, NOTICE_SAME_NAME_MIDI)
        for fname in video:
            song("video", fname)
            if len(video) > 1:
                notice("note", fname, NOTICE_SAME_NAME_VIDEO)

    songs.sort(key=lambda s: s["filename"])
    notices.sort(key=lambda n: (n["name"], n["text"]))
    return songs, notices


def _is_skipped(fname: str) -> bool:
    """IGNORE_NAMES and hidden files (".DS_Store", "._x.mp3") never become songs or notices."""
    return fname.startswith(".") or fname.lower() in IGNORE_NAMES


def _file_kind(ext: str) -> str:
    """The pairing bucket for a lower-case extension."""
    if ext in MIDI_EXTS:
        return "midi"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in LYRIC_EXTS:
        return "lyrics"
    return "other"


def _lyric_rank(fname: str) -> tuple:
    """Sort key for lyrics candidates: LYRIC_PRIORITY, then the filename."""
    return (LYRIC_PRIORITY[os.path.splitext(fname)[1].lower()], fname)


def mp4_tracks(read, size: int) -> dict:
    """Look inside an ISO media file (.mp4 .m4v .mov) without loading it.

    read(offset, length) -> bytes   reads from the file or the stored zip entry
    size                            the file's length in bytes
    Walks the top-level boxes to `moov` (it may sit at the end of the file), then each trak's
    mdia/hdlr handler type and stsd sample entry. Returns
      {"video": bool, "audio": bool, "hevc": bool, "ok": bool}
    video/audio: a 'vide' / 'soun' track exists; hevc: a video sample entry is hvc1 or hev1;
    ok: False when the boxes cannot be walked (truncated or not ISO media) — the caller then
    keeps the file as a video song. Reads only box headers and the moov box, never media data,
    and never more than 64 MB in total."""
    budget = [_MP4_READ_CAP]

    def take(offset, length):
        if length > budget[0]:
            raise _NotIsoMedia("read cap")
        budget[0] -= length
        data = read(offset, length)
        if len(data) != length:
            raise _NotIsoMedia("short read")
        return data

    try:
        offset = 0
        for _ in range(_MP4_MAX_TOP_BOXES):
            if offset + 8 > size:
                break
            box_size, box_type = struct.unpack(">I4s", take(offset, 8))
            header = 8
            if box_size == 1:
                if offset + 16 > size:
                    break
                box_size = struct.unpack(">Q", take(offset + 8, 8))[0]
                header = 16
            elif box_size == 0:
                box_size = size - offset
            if box_size < header or offset + box_size > size or not _is_fourcc(box_type):
                break
            if box_type == b"moov":
                return _moov_tracks(take(offset + header, box_size - header))
            offset += box_size
    except (_NotIsoMedia, struct.error):
        pass
    return {"video": False, "audio": False, "hevc": False, "ok": False}


class _NotIsoMedia(Exception):
    """Raised inside mp4_tracks() when the boxes cannot be walked; never escapes it."""


def _is_fourcc(box_type: bytes) -> bool:
    """A top-level box type is four printable ASCII bytes ('ftyp', 'moov', 'mdat', 'free'…)."""
    return all(0x20 <= b <= 0x7E for b in box_type)


def _child_boxes(buf: bytes, start: int, end: int):
    """Yield (type, payload_start, box_end) for the boxes laid out in buf[start:end].
    Size 1 is a 64-bit largesize, size 0 runs to the end of the parent. Fewer than 8 bytes
    left over (QuickTime's 4-byte terminator) is tolerated; a box that overruns is not."""
    offset = start
    while offset + 8 <= end:
        box_size, box_type = struct.unpack_from(">I4s", buf, offset)
        header = 8
        if box_size == 1:
            if offset + 16 > end:
                raise _NotIsoMedia("truncated largesize")
            box_size = struct.unpack_from(">Q", buf, offset + 8)[0]
            header = 16
        elif box_size == 0:
            box_size = end - offset
        if box_size < header or offset + box_size > end:
            raise _NotIsoMedia("box overruns its parent")
        yield box_type, offset + header, offset + box_size
        offset += box_size


def _first_child(buf: bytes, start: int, end: int, wanted: bytes):
    """(payload_start, box_end) of the first `wanted` box in buf[start:end], or None."""
    for box_type, p_start, p_end in _child_boxes(buf, start, end):
        if box_type == wanted:
            return p_start, p_end
    return None


def _moov_tracks(moov: bytes) -> dict:
    """Read each trak's mdia/hdlr handler and mdia/minf/stbl/stsd first sample entry."""
    found = {"video": False, "audio": False, "hevc": False, "ok": True}
    for box_type, t_start, t_end in _child_boxes(moov, 0, len(moov)):
        if box_type != b"trak":
            continue
        mdia = _first_child(moov, t_start, t_end, b"mdia")
        if mdia is None:
            continue
        handler = None
        entry = None
        for child, c_start, c_end in _child_boxes(moov, mdia[0], mdia[1]):
            if child == b"hdlr" and handler is None and c_start + 12 <= c_end:
                # FullBox (version + flags), pre_defined / QuickTime component type, handler
                handler = moov[c_start + 8:c_start + 12]
            elif child == b"minf" and entry is None:
                stbl = _first_child(moov, c_start, c_end, b"stbl")
                stsd = stbl and _first_child(moov, stbl[0], stbl[1], b"stsd")
                if stsd and stsd[0] + 16 <= stsd[1]:
                    # FullBox (version + flags), entry_count, then entry 1: size, type
                    count = struct.unpack_from(">I", moov, stsd[0] + 4)[0]
                    if count >= 1:
                        entry = moov[stsd[0] + 12:stsd[0] + 16]
        if handler == b"vide":
            found["video"] = True
            if entry in _HEVC_ENTRIES:
                found["hevc"] = True
        elif handler == b"soun":
            found["audio"] = True
    return found
