#!/usr/bin/env python3
"""
pack.py — make song packs, check them byte for byte, and list them as a masterlist-style sheet.

  python3 tools/pack.py build SRC [SRC …] --out DIR/NAME.zip [--songbook SB] [--id ID] [--title T]
                        [--version YYYY-MM-DD] [--facts MASTERLIST.csv] [--split BYTES] [--dry-run]
  python3 tools/pack.py verify ZIP [ZIP …] --against SRC [SRC …] [--songbook SB]
  python3 tools/pack.py export ZIP [ZIP …] --out SHEET.csv
  python3 tools/pack.py add SRC [--data DIR] [--json]          (M8: the add-songs check)
  python3 tools/pack.py my-songs [--data DIR] [--date YYYY-MM-DD]   (M8: Pack my songs)

A pack is an ordinary .zip that song_index.SongIndex reads in place (data/song_packs/*.zip): the
song files with their names unchanged and no sub-folders, plus one song list, karaeoke-pack.json.

BUILD
  * SRC is a folder (walked, sub-folders included) or a single file. Hidden files (a name starting
    with ".") and song_files.IGNORE_NAMES are skipped silently, as song_index skips them.
  * Pairing is decided PER FOLDER, as song_index + song_catalog decide it today (song_files.
    pair_files over the names of one folder). The pack is flat, so the tool also pairs every
    selected name together and REFUSES (exit 1, nothing written) when:
      - two selected files have the same name after song_files.norm_name (they would be one entry);
      - a MIDI song and an audio or video song share a stem (norm_name of the name without its
        extension) — the plan's rule: today 218 SBC stems are a .mid in kar_raw/ AND an
        .mp3 + .lrc in audio_lyrics/, and one pack would swallow or hide one of them;
      - the flat pairing differs from the per-folder pairing in any song or lyrics file;
      - a selected file would not be used (a song_files "problem" notice: lyrics alone, a format
        not supported), or its name is one song_index would skip as unsafe.
    Every refusal is listed (up to 50 names per reason, then a count), not just the first.
  * --songbook SB keeps only songs whose main file's parse_name()["source"] is SB; a song's lyrics
    file goes with its song. The manifest's "songbook" is SB (omitted without --songbook).
  * Compression: MIDI (.mid .midi .kar) and lyrics (.lrc .vtt .srt .txt) are deflated (zlib level
    6); everything else (audio, video) is stored. Entries are written in filename order (sorted by
    the exact name), the manifest first. An entry's date is the source file's modified time
    (local time, clamped to 1980-01-01 … 2107-12-31). Names are written exactly as on disk (no
    normalising; zipfile sets the UTF-8 flag for non-ASCII names).
  * Parts: a new part starts when the zip written so far plus the next song (its files' sizes
    before compression) would pass --split bytes (default 2,000,000,000), or the entries would pass
    65,535 (the manifest counts as one). A song's files never span two parts. With one part the
    pack is written at --out; with several, at NAME-1.zip, NAME-2.zip, … (each with its own
    manifest, "part" and "parts" set). Refuse when any single song is larger than --split.
  * Writing: each part is written to "." + its name + ".part" in the output folder (a hidden name,
    so a running server's index never sees it), flushed and fsync-ed, then VERIFIED (as verify
    does, against the files it was built from), then renamed into place with os.replace. Any
    failure removes the temp file and leaves no pack. Refuse (exit 1) when the output exists,
    unless --force. The output folder must exist.
  * --dry-run: every check and the part plan, printed; nothing written.
  * --facts: a masterlist CSV (UTF-8, BOM allowed) with at least the column "filename"; facts are
    joined by norm_name(filename). Columns read when present: length_s (float), lyric_lines (int),
    health ("ok" | "check" | "broken"), language_guess (written as "language"), content_hash. An
    empty or unreadable value leaves that fact out for that file (and is counted in the report).
  * The tool computes content_hash itself for every song's main file: the first 12 hex digits of
    SHA-1 over the decoded bytes — a MIDI file that does not start with b"MThd" is raw-inflated
    first (as the masterlist builder and the browser do), anything else is hashed as is. When the
    masterlist has a content_hash for the file and it differs, the computed one is written and the
    file is listed as "changed since the masterlist" (a warning, not a refusal).
  * Report (stdout): files and songs per kind, parts with entry counts and bytes, deflate ratio,
    facts joined / missing, warnings, the run time. Progress every 5,000 files on stderr.

MANIFEST  karaeoke-pack.json, deflated, UTF-8 JSON (ensure_ascii=False), keys in this order:
  {"format": 1, "id": str, "title": str, "version": "YYYY-MM-DD", "songbook": str (only with
   --songbook), "part": int, "parts": int (only when split), "made_by": "tools/pack.py",
   "files": [{"filename": str, "kind": "midi" | "audio" | "video", "lyrics": str (audio only, when
              paired), "content_hash": str, "length_s": float, "lyric_lines": int,
              "health": str, "language": str}]}
  One "files" row per SONG (its main file), in filename order; facts present only when known.
  No "folder" key (a pack has no sub-folders). song_catalog._manifest_facts must accept it.
  Defaults: id = the --out stem (no part suffix); title = id; version = today (local date).

VERIFY  (also run by build on each part before the rename)
  For every entry of every ZIP except the manifest: the entry name (song_index._entry_name) is a
  file name found in an SRC folder (exact string match, no normalising), and its bytes — read
  through zipfile, so the CRC is checked too — equal that file's bytes. The manifest parses and
  song_catalog._manifest_facts accepts it; its songs are exactly the zip's songs by pair_files.
  song_index.SongIndex over a folder holding the zips gives no "problem" notices. Every song of
  SRC that --songbook selects (all songs without it) is in exactly one ZIP. Prints a summary and
  each difference (up to 50 per kind). Exit 0 only when nothing differs.

EXPORT
  One CSV row per song of each ZIP (UTF-8 with BOM, like the masterlist), columns:
  pack, part, filename, ext, sidecar, kind, fn_source, fn_number, fn_artist, fn_title, fn_genre,
  size_bytes, stored_bytes, method ("stored" | "deflated"), crc32 (8 hex), content_hash, length_s,
  lyric_lines, health, language_guess. fn_* come from song_files.parse_name (fn_number as written in
  the filename, leading zeros kept); size/stored/method/crc are the main file's zip entry; facts come
  from the manifest when it has them, else empty. Rows in pack order, then filename order.

Filled in (M6, lane A):
  * Walking SRC follows song_index's data/songs/ rules: hidden sub-folders are not walked, a
    karaeoke-pack.json is never a song (skipped silently), links inside a folder are not followed
    (each one is a warning). A SRC named on the command line may itself be a link. A file reached
    twice (overlapping SRCs) counts once. A sub-folder that cannot be read is a refusal.
  * "Selected" means picked by --songbook from its own name (every file without --songbook): a
    song by its main file, a problem file (lyrics alone, a format not supported) by its own name.
    The shared-stem rule holds inside one folder too, as written. A name song_index would skip as
    unsafe includes one that is not valid UTF-8 (zip names are UTF-8). Nothing selected: refused.
  * Parts: the unit that never spans parts is every selected file of one stem, so songs that share
    a lyrics file (two audio files of one name) stay together. "The zip written so far" counts
    what zipfile writes — local headers, data (MIDI and lyrics at their deflated size), the
    central directory, the end record — and the song list at an upper bound (its uncompressed
    JSON plus deflate's worst case); the next song counts its files' sizes before compression
    plus its headers and its song-list row. So a part stays under --split, and "larger than
    --split" means it would not fit in an empty part. Deflated sizes are computed (compressed in
    memory, the same zlib call zipfile makes) only when the upper bound alone would pass --split,
    so a dry run plans exactly as the build does. The dry-run plan prints each part's upper bound.
  * "part" is always written (1 when the pack is not split); "parts" only when split.
  * The manifest entry's date is --version at 00:00; with the same files and --version two builds
    are byte for byte the same. Entries are 0644 regular files.
  * Every part is written and verified before any is renamed, so a failure leaves no part. A
    temp file left by another run is refused (exit 1), unless --force. Other parts of the same
    name in the output folder (NAME.zip or NAME-<n>.zip this build does not write, say from an
    earlier build split differently) are left as they are and listed as a warning.
  * --out must name a .zip whose name does not start with "." (exit 2 otherwise); --songbook must
    be one of song_files.SONGBOOK_TAGS; --split a positive int.
  * content_hash: a MIDI that is neither MThd nor a raw DEFLATE stream (or inflates past
    song_index.INFLATE_CAP) is hashed as is. Facts: the first CSV row of a name counts; values
    left out are counted per column over the joined songs.
  * verify also reports pairing problems inside a zip, entries in a sub-folder, a name in two zips
    or two SRC folders, a song-list content_hash that does not match its entry, zip songs SRC does
    not select, and songs paired differently from SRC.
  * export: "pack" is the zip's file name, "part" the manifest's (empty without one); ext is the
    extension in lower case without the dot. A zip with an unreadable song list is exported
    without facts (a warning). The sheet is written atomically; an existing one is refused
    unless --force (exit 1).

ADD  (M8, the add-songs check; also POST /api/library/check)  — writes NOTHING, anywhere
  * SRC is one folder, walked as data/songs/ is (the BUILD walk: hidden files and folders,
    IGNORE_NAMES and karaeoke-pack.json skipped silently; a link is a problem, never followed), or
    one .zip read by the pack rules (song_index: entry names are names; an unsafe name, an
    encrypted entry, another method, a name twice are problems; the manifest's "songbook" is the
    songbook of untagged songs). Pairing is per folder (pair_files, MP4s looked inside as the
    catalog does). DIR (--data; default KARAEOKE_DATA_DIR, else <project>/data, as serve.py):
    DIR/song-catalog.json and DIR/review-answers.csv. Untagged songs of a folder read as "MY".
  * One song_groups.group() run (song_catalog._group, the catalog's own labels) over the
    library's files plus the new ones says which song each new file joins (song.new: none of its
    copies is a library file, a replaced one counting as the library's) and which credited
    artists are new (no spelling of them is in the catalog's artists). A library file whose name
    (norm_name) a new file has is "replaces" and is left out of the grouping: the index keeps one
    file per name. Without a phase-2 catalog, the new files are grouped alone: "song" and
    "artist_new" are null, every row says why in its notes, new_songs and joins are 0.
  * "shown": the song's shown title / artist / version; "repairs": song_groups' reading of the
    name step by step (repair(): characters, initials, accent, dash, tidied; the brackets: version,
    show, featured artist; capitals; not an artist / no artist), then where the song's names differ
    from the file's own ("title: X → Y (as the song's copies spell it)", "artist: X → Y").
  * Exact copies: content_hash() of each new song's main file against the catalog's content_hash
    (pack files: manifest facts; data/songs/ files: song_facts). Never changes the grouping. Two new
    files with one content say so in their notes.
  * The REPORT (contract C3): {"ok", "source" (SRC as given), "phase" (1 | 2 | null), "summary"
    {files, songs, new_songs, joins, exact_copies, replaces, problems}, "files" [{name, folder,
    kind, lyrics, read {code, artist, title, version, songbook}, shown {title, artist, version},
    repairs, song {title, artist, version, copies, new} | null, artist_new, replaces,
    exact_copy_of, notes}] (by folder, then name), "problems" [{path (relative to SRC), text}]}.
    Exit 0 when it ran (problems are part of the report), 2 for a bad or unreadable SRC.

MY SONGS  (M8, Pack my songs; also POST /api/library/pack-my-songs)
  * BUILD of DIR/songs (every song, none selected away) at DIR/song_packs/<date>-my-songs.zip —
    -2, -3 … when that name, a part of it (NAME-<n>.zip) or its temp file is there — with manifest
    "songbook": "MY" (song_catalog reads untagged packed files as My songs), title "My songs",
    version <date>, and the facts of song_facts.file_facts() for every song (values a manifest
    cannot hold are left out). The build verifies each part byte for byte before its rename.
  * Then ONE os.rename of DIR/songs to DIR/.trash/<date>/songs (songs-2 … when taken; hidden files
    go with it) and an empty DIR/songs. If that rename fails the new pack is removed again.
  * Refusals (BUILD's), a failed write or verify, facts that cannot be read: nothing written,
    nothing moved, exit 1 with the reasons. No song in DIR/songs: exit 1 "no songs to pack". A bad
    --date or DIR: exit 2. my_songs() returns the result GET /api/library/status shows as "pack".

Exit codes: 0 done / all equal · 1 refused or a difference found · 2 bad usage or an input missing.
Stdlib only, Python 3.7+. Imports song_files, song_index, song_catalog, song_groups, song_facts
(siblings in tools/).
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
import zipfile
import zlib
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import song_catalog  # noqa: E402
import song_facts  # noqa: E402
import song_groups  # noqa: E402
import song_index  # noqa: E402
from song_files import (AUDIO_EXTS, MP4_FAMILY, NOTICE_HEVC, SONGBOOK_TAGS, IGNORE_NAMES,  # noqa: E402
                        mp4_tracks, norm_name, pair_files, parse_name)

MANIFEST = "karaeoke-pack.json"       # == song_index.PACK_MANIFEST
FORMAT = 1                            # == song_catalog.FORMAT
DEFAULT_SPLIT = 2_000_000_000         # bytes per part
MAX_ENTRIES = 65_535                  # the standard zip limit; the manifest counts as one
DEFLATE_LEVEL = 6
DEFLATED_EXTS = (".mid", ".midi", ".kar", ".lrc", ".vtt", ".srt", ".txt")
MADE_BY = "tools/pack.py"
MAX_LISTED = 50                       # names printed per reason / kind of difference
PROGRESS_EVERY = 5000                 # files between progress lines on stderr
EXPORT_COLUMNS = ("pack", "part", "filename", "ext", "sidecar", "kind", "fn_source", "fn_number",
                  "fn_artist", "fn_title", "fn_genre", "size_bytes", "stored_bytes", "method",
                  "crc32", "content_hash", "length_s", "lyric_lines", "health", "language_guess")

# Refusal reasons (exact strings: the tests look for them).
R_SAME_NAME = "two selected files with the same name (one entry)"
R_SHARED_STEM = "a MIDI song and an audio or video song share a stem"
R_PAIRING = "paired differently in one flat pack than in their folders"
R_UNUSED = "selected files that would not be used"
R_UNSAFE = "names song_index would skip as unsafe"
R_UNREADABLE = "folders that cannot be read"
R_TOO_BIG = "songs larger than --split"
R_TOO_MANY = "songs with more files than a part may hold"
R_EXISTS = "the output exists (--force replaces it)"
R_TEMP = "a temp file from another build exists (--force replaces it)"
R_EMPTY = "no songs selected"

# ---------------------------------------------------------------- private constants

_CHUNK = 1 << 20
_DATE_MIN = (1980, 1, 1, 0, 0, 0)
_DATE_MAX = (2107, 12, 31, 23, 59, 58)
_ZIP64_LIMIT = (1 << 31) - 1          # == zipfile.ZIP64_LIMIT
_LOCAL, _CENTRAL, _END = 30, 46, 22   # fixed parts of a local header, a central record, the end
_ZIP64_END = 56 + 20                  # zip64 end record + its locator
_HEALTH = ("ok", "check", "broken")
_VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FACT_COLUMNS = ("length_s", "lyric_lines", "health", "language_guess", "content_hash")
_PLACEHOLDER_HASH = "0" * 12          # a content_hash's length, for sizing the song list


class _InputError(Exception):
    """An input is missing or cannot be read, or the usage is wrong: exit 2."""


# ---------------------------------------------------------------- public helpers


def content_hash(data: bytes, kind: str) -> str:
    """First 12 hex digits of SHA-1 of the decoded bytes (see BUILD). kind: "midi" | "audio" | "video"."""
    if kind == "midi" and not data.startswith(b"MThd"):
        try:
            data = song_index._inflate_raw(data)
        except ValueError:
            pass                        # not a DEFLATE stream either: hashed as it is
    return hashlib.sha1(data).hexdigest()[:12]


def read_facts(path: str) -> dict:
    """{norm_name(filename): {"length_s": float, "lyric_lines": int, "health": str, "language": str,
    "content_hash": str}} (only the facts present), from a masterlist CSV (see BUILD --facts)."""
    return _read_facts(path)[0]


# ---------------------------------------------------------------- small helpers


def _n(count) -> str:
    return format(count, ",")


def _of(count, word: str) -> str:
    """"1 song", "2 songs", "7,623 songs", "1 entry", "2 entries"."""
    if count == 1:
        return "1 " + word
    return "%s %s" % (_n(count), word[:-1] + "ies" if word.endswith("y") else word + "s")


def _skipped(name: str) -> bool:
    """Hidden files and IGNORE_NAMES: song_files' and song_index's skip rule."""
    return name.startswith(".") or name.lower() in IGNORE_NAMES


def _picked(name: str, songbook) -> bool:
    return songbook is None or parse_name(name)["source"] == songbook


def _stem_key(name: str) -> str:
    return norm_name(os.path.splitext(name)[0])


def _deflated(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in DEFLATED_EXTS


def _name_bytes(name: str) -> int:
    return len(name.encode("utf-8", "surrogatepass"))


def _utf8(name: str) -> bool:
    try:
        name.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _deflate_bound(n: int) -> int:
    """More than DEFLATE can ever write for n input bytes (zlib's own bound is ~n + n/4096 + 7)."""
    return n + (n >> 3) + (n >> 6) + 64


def _progress(done: int, total, what: str) -> None:
    """A line on stderr every PROGRESS_EVERY files; total None when it is not known yet."""
    if done and done % PROGRESS_EVERY == 0:
        of = " / %s" % _n(total) if total is not None else ""
        print("  … %s%s %s" % (_n(done), of, what), file=sys.stderr, flush=True)


def _print_classes(out, classes, indent="  ") -> None:
    """[(title, [lines])]: each title with its count, then up to MAX_LISTED lines, then a count."""
    for title, lines in classes:
        print("%s%s: %s" % (indent, title, _n(len(lines))), file=out)
        for line in lines[:MAX_LISTED]:
            print("%s    %s" % (indent, line), file=out)
        if len(lines) > MAX_LISTED:
            print("%s    … and %s more" % (indent, _n(len(lines) - MAX_LISTED)), file=out)


def _date_time(mtime: float) -> tuple:
    """A zip timestamp: local time, clamped to what a zip can hold."""
    try:
        t = time.localtime(mtime)[:6]
    except (OverflowError, OSError, ValueError):
        return _DATE_MIN if mtime < 0 else _DATE_MAX
    t = t[:5] + (min(t[5], 59),)
    if t < _DATE_MIN:
        return _DATE_MIN
    if t > _DATE_MAX:
        return _DATE_MAX
    return t


# ---------------------------------------------------------------- the source library


class _File:
    """One file of SRC."""

    __slots__ = ("name", "path", "folder", "size", "mtime", "csize")

    def __init__(self, name, path, folder, size, mtime):
        self.name = name            # exactly as on disk
        self.path = path            # absolute
        self.folder = folder        # absolute path of the folder it was listed in
        self.size = size
        self.mtime = mtime
        self.csize = None           # deflated size, once computed


class _Library:
    """SRC walked and paired per folder."""

    def __init__(self):
        self.folders = {}           # folder -> {name: _File}
        self.warnings = []          # (title, line)
        self.unreadable = []        # folders that cannot be read
        self.unreadable_dirs = []   # the same as (folder, reason)
        self.songs = []           # {"kind", "filename", "lyrics", "main": _File, "lyrics_file"}
        self.problems = []          # {"file": _File, "text": str}
        self.audio_mp4 = set()      # paths of MP4_FAMILY files with no picture track
        self.count = 0

    def by_name(self) -> dict:
        out = {}
        for files in self.folders.values():
            for f in files.values():
                out.setdefault(f.name, []).append(f.path)
        return out


def _walk(sources, limit=None) -> _Library:
    """limit (the add-songs check from the server): more files than this listed -> _InputError,
    raised as soon as the walk passes it."""
    lib = _Library()
    seen = set()

    def add(folder, name, path, st):
        key = (st.st_dev, st.st_ino, name)
        if key in seen:
            return
        seen.add(key)
        lib.folders.setdefault(folder, {})[name] = _File(name, path, folder, st.st_size, st.st_mtime)
        lib.count += 1
        if limit is not None and lib.count > limit:
            raise _InputError("more than %s to check; check a smaller folder" % _of(limit, "file"))
        _progress(lib.count, None, "files listed")

    for src in sources:
        src = os.fspath(src)
        if not os.path.exists(src):
            raise _InputError("SRC not found: %s" % src)
        top = os.path.abspath(src)
        if os.path.isdir(top):
            stack = [top]
            while stack:
                folder = stack.pop()
                try:
                    with os.scandir(folder) as it:
                        items = sorted(it, key=lambda e: e.name)
                except OSError as exc:
                    if folder == top:
                        raise _InputError("SRC cannot be read: %s (%s)" % (src, exc))
                    lib.unreadable.append("%s (%s)" % (folder, exc.strerror or exc))
                    lib.unreadable_dirs.append((folder, str(exc.strerror or exc)))
                    continue
                subs = []
                for de in items:
                    name = de.name
                    try:
                        if de.is_symlink():
                            if not _skipped(name):
                                lib.warnings.append(("links not followed", de.path))
                            continue
                        if de.is_dir(follow_symlinks=False):
                            if not name.startswith("."):
                                subs.append(de.path)
                            continue
                        if _skipped(name) or name == MANIFEST or not de.is_file(follow_symlinks=False):
                            continue
                        st = de.stat(follow_symlinks=False)
                    except OSError:
                        continue                # vanished while walking
                    add(folder, name, de.path, st)
                stack.extend(reversed(subs))
        elif os.path.isfile(top):
            folder, name = os.path.split(top)
            if _skipped(name) or name == MANIFEST:
                continue
            add(folder, name, top, os.stat(top))
        else:
            raise _InputError("SRC is not a file or a folder: %s" % src)
    return lib


def _mp4_is_audio(path: str, size: int) -> bool:
    """mp4_tracks() on a file: walkable, with no picture track (pairs as audio)."""
    try:
        with open(path, "rb") as fh:
            def read(offset, length):
                fh.seek(offset)
                return fh.read(length)
            tracks = mp4_tracks(read, size)
    except OSError:
        return False
    return tracks["ok"] and not tracks["video"]


def _pair(lib: _Library) -> None:
    """Per-folder pairing, as song_catalog pairs one folder of one source."""
    for folder in sorted(lib.folders):
        files = lib.folders[folder]
        no_picture = []
        for name, f in files.items():
            if os.path.splitext(name)[1].lower() in MP4_FAMILY and _mp4_is_audio(f.path, f.size):
                no_picture.append(name)
                lib.audio_mp4.add(f.path)
        songs, notices = pair_files(list(files), no_picture)
        for s in songs:
            lib.songs.append({"kind": s["kind"], "filename": s["filename"], "lyrics": s["lyrics"],
                              "main": files[s["filename"]],
                              "lyrics_file": files[s["lyrics"]] if s["lyrics"] else None})
        for n in notices:
            if n["level"] == "problem":
                lib.problems.append({"file": files[n["name"]], "text": n["text"]})


def _library(sources) -> _Library:
    lib = _walk(sources)
    _pair(lib)
    return lib


# ---------------------------------------------------------------- build: the checks


def _song_line(s) -> str:
    return "%s %s%s" % (s["kind"], s["filename"], " + " + s["lyrics"] if s["lyrics"] else "")


def _checks(lib: _Library, songbook) -> tuple:
    """(selected songs, pack files {path: _File}, refusal classes [(reason, [lines])])."""
    selected = [s for s in lib.songs if _picked(s["filename"], songbook)]
    files = {}
    for s in selected:
        files[s["main"].path] = s["main"]
        if s["lyrics_file"] is not None:
            files[s["lyrics_file"].path] = s["lyrics_file"]
    refusals = []

    if lib.unreadable:
        refusals.append((R_UNREADABLE, list(lib.unreadable)))

    same = {}
    for f in files.values():
        same.setdefault(norm_name(f.name), []).append(f)
    refusals.append((R_SAME_NAME, ["%s: %s" % (key, " | ".join(sorted(f.path for f in group)))
                                   for key, group in sorted(same.items()) if len(group) > 1]))

    stems = {}
    for s in selected:
        stems.setdefault(_stem_key(s["filename"]), []).append(s)
    lines = []
    for key in sorted(stems):
        kinds = {s["kind"] for s in stems[key]}
        if "midi" in kinds and kinds & {"audio", "video"}:
            lines.append("%s: %s" % (key, " | ".join(
                "%s (%s)" % (s["main"].path, s["kind"])
                for s in sorted(stems[key], key=lambda s: s["main"].path))))
    refusals.append((R_SHARED_STEM, lines))

    flat_names = [f.name for f in files.values()]
    flat_audio = [f.name for f in files.values() if f.path in lib.audio_mp4]
    flat_songs, flat_notices = pair_files(flat_names, flat_audio)
    want = Counter((s["kind"], s["filename"], s["lyrics"]) for s in selected)
    got = Counter((s["kind"], s["filename"], s["lyrics"]) for s in flat_songs)
    differ = {}
    for t in (want - got):
        differ.setdefault(t[1], [[], []])[0].append(t)
    for t in (got - want):
        differ.setdefault(t[1], [[], []])[1].append(t)
    lines = []
    for name in sorted(differ):
        folder_side, flat_side = differ[name]
        lines.append("%s — in its folder: %s · in one pack: %s" % (
            name,
            "; ".join(_song_line(dict(zip(("kind", "filename", "lyrics"), t))) for t in folder_side)
            or "not a song",
            "; ".join(_song_line(dict(zip(("kind", "filename", "lyrics"), t))) for t in flat_side)
            or "not a song"))
    for n in flat_notices:
        if n["level"] == "problem":
            lines.append("%s — in one pack: %s" % (n["name"], n["text"]))
    refusals.append((R_PAIRING, lines))

    unused = [p for p in lib.problems if _picked(p["file"].name, songbook)]
    refusals.append((R_UNUSED, ["%s: %s" % (p["file"].path, p["text"])
                                for p in sorted(unused, key=lambda p: p["file"].path)]))

    unsafe = []
    for f in list(files.values()) + [p["file"] for p in unused]:
        if not _utf8(f.name):
            unsafe.append("%s: not valid UTF-8" % f.path.encode("utf-8", "replace").decode("utf-8"))
        elif song_index._unsafe_name(f.name):
            unsafe.append("%s: %s" % (f.path, song_index.NOTICE_UNSAFE_NAME))
    refusals.append((R_UNSAFE, sorted(set(unsafe))))

    if not selected:
        refusals.append((R_EMPTY, ["songbook %s" % songbook if songbook else "SRC holds no songs"]))
    return selected, files, [(r, x) for r, x in refusals if x]


# ---------------------------------------------------------------- build: facts


def _read_facts(path) -> tuple:
    """(facts {norm_name: {fact: value}}, left_out {norm_name: [(column, "empty" | "unreadable")]},
    rows read). Raises _InputError when the file cannot be read or has no "filename" column."""
    facts, left_out, rows = {}, {}, 0
    old_limit = csv.field_size_limit()
    csv.field_size_limit(max(old_limit, 1 << 30))   # masterlist cells can be long
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames or "filename" not in reader.fieldnames:
                raise _InputError("the facts file has no \"filename\" column: %s" % path)
            columns = [c for c in _FACT_COLUMNS if c in reader.fieldnames]
            for row in reader:
                rows += 1
                filename = row.get("filename") or ""
                if not filename:
                    continue
                key = norm_name(filename)
                if key in facts:
                    continue                    # the first row of a name counts
                found, missing = {}, []
                for col in columns:
                    raw = (row.get(col) or "").strip()
                    if not raw:
                        missing.append((col, "empty"))
                        continue
                    value = _fact_value(col, raw)
                    if value is None:
                        missing.append((col, "unreadable"))
                    else:
                        found["language" if col == "language_guess" else col] = value
                facts[key] = found
                if missing:
                    left_out[key] = missing
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise _InputError("the facts file cannot be read: %s (%s)" % (path, exc))
    finally:
        csv.field_size_limit(old_limit)
    return facts, left_out, rows


def _fact_value(col: str, raw: str):
    """A masterlist cell as the manifest writes it, or None when it is not readable."""
    if col == "length_s":
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if math.isfinite(v) and v >= 0 else None
    if col == "lyric_lines":
        if not raw.isdigit() or not raw.isascii():
            return None
        return int(raw)
    if col == "health":
        return raw if raw in _HEALTH else None
    return raw                                  # language_guess, content_hash: any text


# ---------------------------------------------------------------- build: the part plan


def _entry_bytes(name_len: int, size: int, data_len: int, big: bool) -> int:
    """Local header + data + central record of one entry, as zipfile writes it. big: the split
    passes ZIP64_LIMIT, so header offsets may need a zip64 field (counted for every entry)."""
    local = _LOCAL + name_len + (20 if size * 1.05 > _ZIP64_LIMIT else 0)
    n64 = (2 if size > _ZIP64_LIMIT or data_len > _ZIP64_LIMIT else 0) + (1 if big else 0)
    central = _CENTRAL + name_len + (4 + 8 * n64 if n64 else 0)
    return local + data_len + central


def _deflated_size(f: _File) -> int:
    """The exact deflated size of a file: the same zlib call zipfile makes for it."""
    if f.csize is None:
        with open(f.path, "rb") as fh:
            data = fh.read()
        c = zlib.compressobj(DEFLATE_LEVEL, zlib.DEFLATED, -15)
        f.csize = len(c.compress(data)) + len(c.flush())
    return f.csize


class _Unit:
    """Every selected file of one stem: the songs, their files, their song-list rows."""

    __slots__ = ("key", "songs", "files", "rows", "rows_len", "size")

    def __init__(self, key, songs):
        self.key = key
        self.songs = sorted(songs, key=lambda s: s["filename"])
        files = {}
        for s in self.songs:
            files[s["main"].path] = s["main"]
            if s["lyrics_file"] is not None:
                files[s["lyrics_file"].path] = s["lyrics_file"]
        self.files = sorted(files.values(), key=lambda f: f.name)
        self.rows = [s["row"] for s in self.songs]
        self.rows_len = sum(_row_len(r) for r in self.rows)
        self.size = sum(f.size for f in self.files)


def _row_len(row) -> int:
    probe = dict(row)
    probe["content_hash"] = _PLACEHOLDER_HASH
    return len(json.dumps(probe, ensure_ascii=False, separators=(",", ":"))
               .encode("utf-8", "surrogatepass"))


class _Part:
    def __init__(self, header_len: int, big: bool):
        self.header_len = header_len
        self.big = big
        self.units = []
        self.entries = 1                    # the manifest
        self.rows = 0
        self.rows_len = 0
        self.fixed = 0                      # song entries whose size is exact
        self.pending = []                   # deflated files counted at their bound
        self.pending_bytes = 0
        self.size = 0                       # files' sizes before compression

    def cost(self, unit=None) -> int:
        """The zip's bytes (an upper bound while files are pending), with `unit` added at its
        files' sizes before compression."""
        rows, rows_len, body = self.rows, self.rows_len, self.fixed + self.pending_bytes
        if unit is not None:
            rows += len(unit.rows)
            rows_len += unit.rows_len
            body += sum(_entry_bytes(_name_bytes(f.name), f.size, f.size, self.big)
                        for f in unit.files)
        manifest_len = self.header_len + rows_len + max(rows - 1, 0)
        manifest = _entry_bytes(len(MANIFEST), manifest_len, _deflate_bound(manifest_len), self.big)
        return manifest + body + _END + (_ZIP64_END if self.big else 0)

    def add(self, unit) -> None:
        self.units.append(unit)
        self.entries += len(unit.files)
        self.rows += len(unit.rows)
        self.rows_len += unit.rows_len
        self.size += unit.size
        for f in unit.files:
            nl = _name_bytes(f.name)
            if not _deflated(f.name):
                self.fixed += _entry_bytes(nl, f.size, f.size, self.big)
            elif f.csize is not None:
                self.fixed += _entry_bytes(nl, f.size, f.csize, self.big)
            else:
                self.pending.append(f)
                self.pending_bytes += _entry_bytes(nl, f.size, _deflate_bound(f.size), self.big)

    def settle(self) -> None:
        """Compute the deflated size of every pending file: the cost becomes exact (but for the
        song list, still counted at its bound)."""
        for f in self.pending:
            self.fixed += _entry_bytes(_name_bytes(f.name), f.size, _deflated_size(f), self.big)
        self.pending, self.pending_bytes = [], 0

    def songs(self) -> list:
        return [s for u in self.units for s in u.songs]

    def files(self) -> list:
        return sorted((f for u in self.units for f in u.files), key=lambda f: f.name)


def _plan(units, split: int, header_len: int) -> tuple:
    """(parts, too big, too many) — see BUILD Parts and "Filled in"."""
    big = split > _ZIP64_LIMIT
    parts, too_big, too_many = [], [], []
    cur = _Part(header_len, big)
    for unit in units:
        if 1 + len(unit.files) > MAX_ENTRIES:
            too_many.append(unit)
            continue
        if _Part(header_len, big).cost(unit) > split:
            too_big.append(unit)
            continue
        if cur.units:
            full = cur.entries + len(unit.files) > MAX_ENTRIES
            if not full and cur.cost(unit) > split:
                cur.settle()
                full = cur.cost(unit) > split
            if full:
                parts.append(cur)
                cur = _Part(header_len, big)
        cur.add(unit)
    if cur.units:
        parts.append(cur)
    return parts, too_big, too_many


# ---------------------------------------------------------------- build: writing


def _manifest_doc(meta: dict, part: int, parts: int, rows) -> dict:
    doc = {"format": FORMAT, "id": meta["id"], "title": meta["title"], "version": meta["version"]}
    if meta["songbook"]:
        doc["songbook"] = meta["songbook"]
    doc["part"] = part
    if parts > 1:
        doc["parts"] = parts
    doc["made_by"] = MADE_BY
    doc["files"] = list(rows)
    return doc


def _encode(doc) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _zipinfo(name: str, date_time: tuple, deflate: bool, size: int):
    info = zipfile.ZipInfo(name, date_time=date_time)
    info.compress_type = zipfile.ZIP_DEFLATED if deflate else zipfile.ZIP_STORED
    info.external_attr = 0o100644 << 16
    info.file_size = size
    if deflate:
        try:
            info.compress_level = DEFLATE_LEVEL     # Python 3.13+
        except AttributeError:
            info._compresslevel = DEFLATE_LEVEL     # Python 3.7 – 3.12
    return info


def _copy_into(zf, f: _File) -> None:
    """One source file as one entry. A deflated file goes in with one write() — the same single
    zlib call _deflated_size() makes, so the plan's sizes are what is written."""
    deflate = _deflated(f.name)
    info = _zipinfo(f.name, _date_time(f.mtime), deflate, f.size)
    written = 0
    with open(f.path, "rb") as src, zf.open(info, "w") as dst:
        if deflate:
            data = src.read()
            dst.write(data)
            written = len(data)
        else:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                dst.write(chunk)
                written += len(chunk)
    if written != f.size:
        raise OSError("%s changed size while it was packed (%d bytes, %d when listed)"
                      % (f.path, written, f.size))


def _write_part(tmp: str, manifest: bytes, version_time: tuple, files, force: bool, done,
                created: list) -> None:
    """Write one part at `tmp`; `tmp` joins `created` once this run has made it (so a temp file
    another run holds is never removed by this one)."""
    with open(tmp, "wb" if force else "xb") as raw:
        created.append(tmp)
        with zipfile.ZipFile(raw, "w", allowZip64=True) as zf:
            with zf.open(_zipinfo(MANIFEST, version_time, True, len(manifest)), "w") as dst:
                dst.write(manifest)
            for f in files:
                _copy_into(zf, f)
                done[0] += 1
                _progress(done[0], done[1], "files written")
        raw.flush()
        os.fsync(raw.fileno())


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _file_hash(f: _File, kind: str) -> str:
    with open(f.path, "rb") as fh:
        if kind == "midi":
            return content_hash(fh.read(), kind)
        h = hashlib.sha1()
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:12]


# ---------------------------------------------------------------- build


def build(sources, out, *, songbook=None, pack_id=None, title=None, version=None, facts=None,
          split=DEFAULT_SPLIT, dry_run=False, force=False, out_stream=sys.stdout,
          pack_songbook=None, result=None) -> int:
    """BUILD above. Returns the exit code.
    pack_songbook  (M8, my-songs) the manifest's "songbook" without selecting by it: every song of
                   SRC is packed and untagged ones read as this songbook (song_catalog, C2).
    result         a dict filled in for callers that need more than the code: "refusals"
                   [(reason, [lines])], "error" (a failure's text or None), "finals" (the paths
                   written), "songs" (songs selected)."""
    started = time.perf_counter()
    if result is None:
        result = {}
    result.update(refusals=[], error=None, finals=[], songs=0)
    try:
        out_path, meta = _build_args(sources, out, songbook, pack_id, title, version, split)
        if pack_songbook is not None:
            if pack_songbook not in SONGBOOK_TAGS:
                raise _InputError("the pack songbook must be one of %s" % ", ".join(SONGBOOK_TAGS))
            meta["songbook"] = pack_songbook
        lib = _library(sources)
        fact_rows, left_out, fact_count = ({}, {}, 0)
        if isinstance(facts, dict):
            fact_rows = facts
        elif facts is not None:
            fact_rows, left_out, fact_count = _read_facts(facts)
    except _InputError as exc:
        print("pack.py build: %s" % exc, file=out_stream)
        result["error"] = str(exc)
        return 2
    out_dir, out_name = os.path.split(out_path)
    stem, ext = os.path.splitext(out_name)

    selected, pack_files, refusals = _checks(lib, songbook)
    result["songs"] = len(selected)

    # facts and song-list rows (content_hash placeholder until the build computes it)
    joined, not_joined, left = 0, 0, Counter()
    for s in selected:
        key = norm_name(s["filename"])
        found = fact_rows.get(key)
        if found is not None:
            joined += 1
            for col, why in left_out.get(key, ()):
                left[(col, why)] += 1
        elif facts is not None:
            not_joined += 1
        s["facts"] = found or {}
        row = {"filename": s["filename"], "kind": s["kind"]}
        if s["lyrics"]:
            row["lyrics"] = s["lyrics"]
        row["content_hash"] = _PLACEHOLDER_HASH
        for k in ("length_s", "lyric_lines", "health", "language"):
            if k in s["facts"]:
                row[k] = s["facts"][k]
        s["row"] = row

    parts, too_big, too_many = ([], [], [])
    if not refusals:
        by_stem = {}
        for s in selected:
            by_stem.setdefault(_stem_key(s["filename"]), []).append(s)
        units = sorted((_Unit(k, v) for k, v in by_stem.items()),
                       key=lambda u: (u.files[0].name, u.key))
        header_len = len(_encode(_manifest_doc(meta, 999999, 999999, [])))
        try:
            parts, too_big, too_many = _plan(units, split, header_len)
        except OSError as exc:
            print("pack.py build: a file cannot be read: %s" % exc, file=out_stream)
            result["error"] = "a file cannot be read: %s" % exc
            return 1
    if too_big:
        refusals.append((R_TOO_BIG, ["%s (%s bytes before compression)" % (
            " | ".join(f.path for f in u.files), _n(u.size)) for u in too_big]))
    if too_many:
        refusals.append((R_TOO_MANY, ["%s (%d files)" % (u.files[0].path, len(u.files))
                                      for u in too_many]))

    names = [out_name] if len(parts) <= 1 else ["%s-%d%s" % (stem, i + 1, ext)
                                                for i in range(len(parts))]
    finals = [os.path.join(out_dir, n) for n in names]
    temps = [os.path.join(out_dir, "." + n + ".part") for n in names]
    if not force:
        exists = [p for p in finals if os.path.lexists(p)]
        if exists:
            refusals.append((R_EXISTS, exists))
        stale = [p for p in temps if os.path.lexists(p)]
        if stale:
            refusals.append((R_TEMP, stale))
    part_name = re.compile(re.escape(stem) + r"(-\d+)?" + re.escape(ext) + r"\Z")
    try:
        siblings = sorted(n for n in os.listdir(out_dir) if part_name.match(n) and n not in names)
    except OSError:
        siblings = []

    # ---- the report, part 1: what was found
    print("pack.py build%s → %s" % (" (dry run: nothing is written)" if dry_run else "", out_path),
          file=out_stream)
    print("  id %s · title %s · version %s%s" % (
        meta["id"], meta["title"], meta["version"],
        " · songbook " + songbook if songbook else
        " · songbook %s (untagged songs)" % meta["songbook"] if meta["songbook"] else ""),
        file=out_stream)
    for src in sources:
        print("  SRC %s" % os.path.abspath(os.fspath(src)), file=out_stream)
    print("  listed: %s in %s" % (_of(lib.count, "file"), _of(len(lib.folders), "folder")),
          file=out_stream)
    kinds = Counter(s["kind"] for s in selected)
    print("  selected: %s (midi %s · audio %s · video %s) · %s (%s lyrics) · %s bytes"
          % (_of(len(selected), "song"), _n(kinds["midi"]), _n(kinds["audio"]), _n(kinds["video"]),
             _of(len(pack_files), "file"), _n(len({s["lyrics_file"].path for s in selected
                                                   if s["lyrics_file"] is not None})),
             _n(sum(f.size for f in pack_files.values()))), file=out_stream)
    if isinstance(facts, dict):            # my-songs: read from the files themselves (song_facts)
        print("  facts: read from the files for %s" % _of(joined, "song"), file=out_stream)
    elif facts is not None:
        print("  facts %s: %s rows · joined %s songs · not in the masterlist %s" % (
            os.fspath(facts), _n(fact_count), _n(joined), _n(not_joined)), file=out_stream)
        if left:
            print("    values left out (joined songs): %s" % " · ".join(
                "%s %s %s" % (col, why, _n(c)) for (col, why), c in sorted(left.items())),
                file=out_stream)

    warnings = {}
    for title_, line in lib.warnings:
        warnings.setdefault(title_, []).append(line)
    if siblings:
        warnings["other parts of this pack in the output folder, left as they are (a server "
                 "would read them too)"] = [os.path.join(out_dir, n) for n in siblings]

    if refusals:
        print("REFUSED (nothing written):", file=out_stream)
        _print_classes(out_stream, refusals)
        _print_warnings(out_stream, warnings)
        print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
        result["refusals"] = refusals
        result["error"] = "refused (nothing written)"
        return 1

    if dry_run:
        print("  parts (split %s bytes · %s entries):" % (_n(split), _n(MAX_ENTRIES)),
              file=out_stream)
        for name, part in zip(names, parts):
            print("    %s  %s · %s · %s bytes before compression · at most %s bytes"
                  % (name, _of(len(part.songs()), "song"), _of(part.entries, "entry"),
                     _n(part.size), _n(part.cost())), file=out_stream)
        if any(part.pending for part in parts):
            print("    (\"at most\": a dry run deflates only what a part boundary needs, so MIDI "
                  "and lyrics it did not deflate count at DEFLATE's worst case)", file=out_stream)
        print("  content_hash: computed at build time", file=out_stream)
        _print_warnings(out_stream, warnings)
        print("  checks passed · nothing written · time %.1f s"
              % (time.perf_counter() - started), file=out_stream)
        return 0

    # ---- content_hash of every song's main file
    changed = []
    try:
        for i, s in enumerate(selected):
            h = _file_hash(s["main"], s["kind"])
            s["row"]["content_hash"] = h
            want = s["facts"].get("content_hash")
            if want is not None and want != h:
                changed.append("%s: masterlist %s, now %s" % (s["filename"], want, h))
            _progress(i + 1, len(selected), "songs hashed")
    except OSError as exc:
        print("FAILED (nothing written): a file cannot be read: %s" % exc, file=out_stream)
        result["error"] = "a file cannot be read: %s" % exc
        return 1
    if changed:
        warnings["changed since the masterlist"] = changed

    # ---- write every part, verify them all, then rename
    version_time = _date_time_from_version(meta["version"])
    expected = [{"kind": s["kind"], "filename": s["filename"], "lyrics": s["lyrics"]}
                for s in selected]
    by_name = {}
    for f in pack_files.values():
        by_name.setdefault(f.name, []).append(f.path)
    created = []
    renamed = False
    try:
        done = [0, len(pack_files)]
        for i, part in enumerate(parts):
            rows = sorted((s["row"] for s in part.songs()), key=lambda r: r["filename"])
            manifest = _encode(_manifest_doc(meta, i + 1, len(parts), rows))
            _write_part(temps[i], manifest, version_time, part.files(), force, done, created)
        classes, stats = _check_zips(list(zip(names, temps)), by_name, expected)
        if classes:
            print("FAILED (nothing written): the written zips differ from their files:",
                  file=out_stream)
            _print_classes(out_stream, classes)
            result["refusals"] = classes
            result["error"] = "the written pack differs from its files (nothing written)"
            return 1
        for tmp, final in zip(temps, finals):
            os.replace(tmp, final)
        renamed = True
        _fsync_dir(out_dir or os.curdir)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
        print("FAILED (nothing written): %s" % exc, file=out_stream)
        result["error"] = "%s (nothing written)" % exc
        return 1
    finally:
        if not renamed:
            for tmp in created:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ---- the report, part 2: what was written
    print("  parts (split %s bytes · %s entries):" % (_n(split), _n(MAX_ENTRIES)), file=out_stream)
    zipped = 0
    for name, final, part in zip(names, finals, parts):
        size = os.path.getsize(final)
        zipped += size
        print("    %s  %s · %s · %s bytes" % (
            name, _of(len(part.songs()), "song"), _of(part.entries, "entry"), _n(size)),
            file=out_stream)
    before = sum(f.size for f in pack_files.values())
    print("  bytes: %s before compression → %s in the zip%s (%.1f%%)" % (
        _n(before), _n(zipped), "s" if len(parts) > 1 else "", 100.0 * zipped / max(before, 1)),
        file=out_stream)
    print("  deflated: %s files · %s → %s bytes (%.1f%%) · stored: %s files · %s bytes" % (
        _n(stats["deflated"]), _n(stats["deflated_in"]), _n(stats["deflated_out"]),
        100.0 * stats["deflated_out"] / max(stats["deflated_in"], 1), _n(stats["stored"]),
        _n(stats["stored_bytes"])), file=out_stream)
    if isinstance(facts, dict):
        print("  content_hash: %s computed" % _n(len(selected)), file=out_stream)
    else:
        print("  content_hash: %s computed · %s changed since the masterlist" % (
            _n(len(selected)), _n(len(changed))), file=out_stream)
    _print_warnings(out_stream, warnings)
    print("  verified: %s equal their source files, every song in exactly one zip"
          % _of(stats["entries"], "entry"), file=out_stream)
    for final in finals:
        print("  wrote %s" % final, file=out_stream)
    print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
    result["finals"] = list(finals)
    return 0


def _print_warnings(out, warnings: dict) -> None:
    if warnings:
        print("  warnings:", file=out)
        _print_classes(out, sorted(warnings.items()), indent="    ")


def _date_time_from_version(version: str) -> tuple:
    y, m, d = (int(x) for x in version.split("-"))
    t = (y, m, d, 0, 0, 0)
    return max(_DATE_MIN, min(_DATE_MAX, t))


def _build_args(sources, out, songbook, pack_id, title, version, split) -> tuple:
    """(absolute out path, manifest meta). Raises _InputError for bad usage or a missing input."""
    if not sources:
        raise _InputError("no SRC given")
    if songbook is not None and songbook not in SONGBOOK_TAGS:
        raise _InputError("--songbook must be one of %s" % ", ".join(SONGBOOK_TAGS))
    if type(split) is not int or split <= 0:
        raise _InputError("--split must be a positive number of bytes")
    out_path = os.path.abspath(os.fspath(out))
    out_dir, out_name = os.path.split(out_path)
    stem, ext = os.path.splitext(out_name)
    if ext.lower() != ".zip" or not stem:
        raise _InputError("--out must name a .zip file: %s" % out)
    if out_name.startswith("."):
        raise _InputError("--out must not be a hidden name (the server would skip it): %s" % out)
    if not os.path.isdir(out_dir):
        raise _InputError("the output folder does not exist: %s" % out_dir)
    if version is None:
        version = datetime.date.today().isoformat()
    if not _VERSION_RE.match(version):
        raise _InputError("--version must be YYYY-MM-DD: %s" % version)
    try:
        datetime.date(*(int(x) for x in version.split("-")))
    except ValueError:
        raise _InputError("--version is not a date: %s" % version)
    pack_id = stem if pack_id is None else pack_id
    meta = {"id": pack_id, "title": pack_id if title is None else title, "version": version,
            "songbook": songbook}
    return out_path, meta


# ---------------------------------------------------------------- verify


def _zip_mp4_is_audio(zf, info) -> bool:
    """mp4_tracks() on a stored entry (song_catalog looks inside stored MP4s only)."""
    if info.compress_type != zipfile.ZIP_STORED:
        return False
    try:
        with zf.open(info) as fh:
            def read(offset, length):
                fh.seek(offset)
                return fh.read(length)
            tracks = mp4_tracks(read, info.file_size)
    except (OSError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError):
        return False
    return tracks["ok"] and not tracks["video"]


def _zip_songs(zf, infos) -> tuple:
    """(songs [{kind, filename, lyrics, folder, info}], problems [(name, text)], entries
    {(folder, filename): info}, manifest info or None, folder entries [name], sub-folder names)
    of one zip, paired per folder as song_catalog pairs a pack."""
    entries, manifest, dirs, nested = {}, None, [], []
    folders = {}
    for info in infos:
        name = song_index._entry_name(info)
        if name.endswith("/"):
            dirs.append(name)
            continue
        folder, _, filename = name.rpartition("/")
        if folder:
            nested.append(name)
        if not folder and filename == MANIFEST:
            if manifest is None:
                manifest = info
            continue
        if _skipped(filename) or filename == MANIFEST:
            continue
        entries.setdefault((folder, filename), info)
        folders.setdefault(folder, []).append(filename)
    songs, problems = [], []
    for folder in sorted(folders):
        names = sorted(set(folders[folder]))
        audio_mp4 = [n for n in names if os.path.splitext(n)[1].lower() in MP4_FAMILY
                     and _zip_mp4_is_audio(zf, entries[(folder, n)])]
        found, notices = pair_files(names, audio_mp4)
        for s in found:
            songs.append({"kind": s["kind"], "filename": s["filename"], "lyrics": s["lyrics"],
                          "folder": folder, "info": entries[(folder, s["filename"])]})
        for n in notices:
            if n["level"] == "problem":
                problems.append((folder + "/" + n["name"] if folder else n["name"], n["text"]))
    songs.sort(key=lambda s: (s["filename"], s["folder"]))
    return songs, problems, entries, manifest, dirs, nested


def _compare_entry(zf, info, path: str, kind) -> tuple:
    """("equal" | "differs" | "entry" | "file", content_hash of the entry or None). "entry": the
    entry cannot be read (CRC, data); "file": the source file cannot be read."""
    try:
        ref = open(path, "rb")
    except OSError:
        return "file", None
    with ref:
        try:
            with zf.open(info) as src:
                if kind == "midi":
                    data = src.read()
                    try:
                        same = data == ref.read()
                    except OSError:
                        return "file", None
                    return ("equal" if same else "differs"), content_hash(data, kind)
                h = hashlib.sha1() if kind else None
                same = True
                while True:
                    chunk = src.read(_CHUNK)
                    if h is not None:
                        h.update(chunk)
                    if same:
                        try:
                            other = ref.read(len(chunk)) if chunk else ref.read(1)
                        except OSError:
                            return "file", None
                        same = other == chunk
                    if not chunk:
                        break
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError,
                ValueError, OSError):
            return "entry", None
    return ("equal" if same else "differs"), (h.hexdigest()[:12] if h is not None else None)


def _check_zips(zips, by_name: dict, expected) -> tuple:
    """VERIFY over zips [(label, path)] against SRC files by name {exact name: [paths]} and the
    SRC songs a pack must hold, expected [{kind, filename, lyrics}].
    Returns (classes [(title, [lines])] — only the non-empty ones, in a fixed order —, stats)."""
    c = {}

    def add(title, line):
        c.setdefault(title, []).append(line)

    stats = {"entries": 0, "songs": 0, "deflated": 0, "deflated_in": 0, "deflated_out": 0,
             "stored": 0, "stored_bytes": 0}
    name_zips = {}                      # entry name -> [labels]
    song_at = {}                        # main filename -> [(label, kind, lyrics)]
    for label, path in zips:
        try:
            st = os.stat(path)
            zf = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile, ValueError, EOFError) as exc:
            add(V_BAD_ZIP, "%s: %s" % (label, exc))
            continue
        with zf:
            infos = zf.infolist()
            src = song_index.SongIndex._pack_source(song_index.PACK_DIR + "/" + label, path, st, infos)
            for n in src.notices:
                if n["level"] == "problem":
                    add(V_INDEX, "%s: %s" % (n["path"], n["text"]))
            songs, problems, entries, manifest, dirs, nested = _zip_songs(zf, infos)
            for name in dirs:
                add(V_FOLDERS, "%s: %s" % (label, name))
            for name in nested:
                add(V_FOLDERS, "%s: %s" % (label, name))
            names = Counter(song_index._entry_name(i) for i in infos)
            for name, count in sorted(names.items()):
                if count > 1:
                    add(V_TWICE, "%s: %s (%d entries)" % (label, name, count))
            for name, text in problems:
                add(V_PAIRING, "%s: %s: %s" % (label, name, text))

            main_kind = {(s["folder"], s["filename"]): s["kind"] for s in songs}
            entry_hash = {}
            for (folder, filename), info in sorted(entries.items()):
                shown = "%s: %s" % (label, folder + "/" + filename if folder else filename)
                name_zips.setdefault(filename, []).append(label)
                stats["entries"] += 1
                _progress(stats["entries"], None, "entries verified")
                if info.compress_type == zipfile.ZIP_DEFLATED:
                    stats["deflated"] += 1
                    stats["deflated_in"] += info.file_size
                    stats["deflated_out"] += info.compress_size
                else:
                    stats["stored"] += 1
                    stats["stored_bytes"] += info.file_size
                paths = by_name.get(filename)
                if not paths:
                    add(V_NO_FILE, shown)
                    continue
                if len(paths) > 1:
                    add(V_TWO_FILES, "%s ← %s" % (shown, " | ".join(sorted(paths))))
                    continue
                result, h = _compare_entry(zf, info, paths[0], main_kind.get((folder, filename)))
                if result == "differs":
                    add(V_BYTES, "%s ≠ %s" % (shown, paths[0]))
                elif result == "entry":
                    add(V_ENTRY, shown)
                elif result == "file":
                    add(V_SRC_UNREADABLE, paths[0])
                if h is not None:
                    entry_hash[(folder, filename)] = h

            # the song list
            rows = None
            if manifest is None:
                add(V_NO_MANIFEST, label)
            else:
                try:
                    doc = json.loads(zf.read(manifest).decode("utf-8-sig"))
                    if not isinstance(doc, dict):
                        raise ValueError("not a JSON object")
                    song_catalog._manifest_facts(doc)
                    rows = doc.get("files", [])
                except (ValueError, zipfile.BadZipFile, zlib.error, RuntimeError,
                        NotImplementedError, EOFError, RecursionError) as exc:
                    add(V_BAD_MANIFEST, "%s: %s" % (label, exc))
            if rows is not None:
                listed = {}
                for row in rows:
                    key = (row.get("folder", ""), row["filename"])
                    if key in listed:
                        add(V_MANIFEST_TWICE, "%s: %s" % (label, row["filename"]))
                        continue
                    listed[key] = row
                in_zip = {(s["folder"], s["filename"]): s for s in songs}
                for key, row in sorted(listed.items()):
                    s = in_zip.get(key)
                    if s is None:
                        add(V_MANIFEST_EXTRA, "%s: %s" % (label, row["filename"]))
                        continue
                    if (row.get("kind"), row.get("lyrics")) != (s["kind"], s["lyrics"]):
                        add(V_MANIFEST_PAIRING, "%s: %s — song list %s %s · zip %s %s" % (
                            label, row["filename"], row.get("kind"), row.get("lyrics"),
                            s["kind"], s["lyrics"]))
                    h = entry_hash.get(key)
                    if h is not None and row.get("content_hash") != h:
                        add(V_HASH, "%s: %s — song list %s · entry %s" % (
                            label, row["filename"], row.get("content_hash"), h))
                for key, s in sorted(in_zip.items()):
                    if key not in listed:
                        add(V_MANIFEST_MISSING, "%s: %s" % (label, s["filename"]))

            for s in songs:
                stats["songs"] += 1
                song_at.setdefault(s["filename"], []).append((label, s["kind"], s["lyrics"]))

    for name, labels in sorted(name_zips.items()):
        if len(labels) > 1:
            add(V_TWO_ZIPS, "%s: %s" % (name, " | ".join(labels)))
    wanted = {}
    for s in expected:
        wanted.setdefault(s["filename"], s)
    for name, s in sorted(wanted.items()):
        where = song_at.get(name)
        if not where:
            add(V_NOT_PACKED, name)
            continue
        if len(where) > 1:
            add(V_PACKED_TWICE, "%s: %s" % (name, " | ".join(w[0] for w in where)))
        label, kind, lyrics = where[0]
        if (kind, lyrics) != (s["kind"], s["lyrics"]):
            add(V_SRC_PAIRING, "%s — SRC %s · %s %s" % (
                name, _song_line(s), label, _song_line({"kind": kind, "filename": name,
                                                        "lyrics": lyrics})))
    for name in sorted(song_at):
        if name not in wanted:
            add(V_NOT_SELECTED, "%s: %s" % (name, " | ".join(w[0] for w in song_at[name])))
    return [(title, c[title]) for title in _V_ORDER if title in c], stats


V_BAD_ZIP = "zips that cannot be read"
V_INDEX = "song_index problems"
V_FOLDERS = "folders inside a zip (a pack has none)"
V_TWICE = "entry names found twice in one zip"
V_NO_FILE = "entries with no file of that name in SRC"
V_TWO_FILES = "entries whose name is in more than one SRC folder"
V_BYTES = "entries whose bytes differ from their file"
V_ENTRY = "entries that cannot be read (CRC or data error)"
V_SRC_UNREADABLE = "SRC files that cannot be read"
V_PAIRING = "pairing problems inside a zip"
V_NO_MANIFEST = "zips without a karaeoke-pack.json"
V_BAD_MANIFEST = "song lists that cannot be read"
V_MANIFEST_TWICE = "song-list rows found twice"
V_MANIFEST_EXTRA = "song-list rows that are not songs of the zip"
V_MANIFEST_MISSING = "songs of the zip missing from its song list"
V_MANIFEST_PAIRING = "songs whose kind or lyrics differ from the song list"
V_HASH = "song-list content_hash that does not match the entry"
V_TWO_ZIPS = "names in more than one zip"
V_NOT_PACKED = "SRC songs in no zip"
V_PACKED_TWICE = "SRC songs in more than one zip"
V_SRC_PAIRING = "songs paired differently from SRC"
V_NOT_SELECTED = "zip songs SRC does not select"
_V_ORDER = (V_BAD_ZIP, V_INDEX, V_FOLDERS, V_TWICE, V_NO_FILE, V_TWO_FILES, V_BYTES, V_ENTRY,
            V_SRC_UNREADABLE, V_PAIRING, V_NO_MANIFEST, V_BAD_MANIFEST, V_MANIFEST_TWICE,
            V_MANIFEST_EXTRA, V_MANIFEST_MISSING, V_MANIFEST_PAIRING, V_HASH, V_TWO_ZIPS,
            V_NOT_PACKED, V_PACKED_TWICE, V_SRC_PAIRING, V_NOT_SELECTED)


def verify(zips, against, *, songbook=None, out_stream=sys.stdout) -> int:
    """VERIFY above. Returns the exit code."""
    started = time.perf_counter()
    try:
        if songbook is not None and songbook not in SONGBOOK_TAGS:
            raise _InputError("--songbook must be one of %s" % ", ".join(SONGBOOK_TAGS))
        if not zips or not against:
            raise _InputError("give at least one ZIP and one SRC")
        for z in zips:
            if not os.path.isfile(z):
                raise _InputError("ZIP not found: %s" % z)
        lib = _library(against)
    except _InputError as exc:
        print("pack.py verify: %s" % exc, file=out_stream)
        return 2
    expected = [{"kind": s["kind"], "filename": s["filename"], "lyrics": s["lyrics"]}
                for s in lib.songs if _picked(s["filename"], songbook)]
    labels = [os.path.basename(os.fspath(z)) for z in zips]
    if len(set(labels)) != len(labels):
        labels = [os.path.abspath(os.fspath(z)) for z in zips]
    classes, stats = _check_zips(list(zip(labels, [os.fspath(z) for z in zips])), lib.by_name(),
                                 expected)
    if lib.unreadable:
        classes.append((R_UNREADABLE, list(lib.unreadable)))
    print("pack.py verify · %s against %s SRC (%s in %s)%s" % (
        _of(len(zips), "zip"), _n(len(against)), _of(lib.count, "file"),
        _of(len(lib.folders), "folder"), " · songbook " + songbook if songbook else ""),
        file=out_stream)
    print("  entries checked: %s · zip songs: %s · SRC songs selected: %s" % (
        _n(stats["entries"]), _n(stats["songs"]), _n(len(expected))), file=out_stream)
    if classes:
        print("DIFFERENT in %d kinds:" % len(classes), file=out_stream)
        _print_classes(out_stream, classes)
    else:
        print("  EQUAL: every entry equals its SRC file, every selected SRC song is in exactly "
              "one zip, the song lists match", file=out_stream)
    print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
    return 1 if classes else 0


# ---------------------------------------------------------------- export


def _fn_number(filename: str, parsed: dict) -> str:
    if parsed["code"] is None:
        return ""
    return os.path.splitext(filename)[0].split(" - ", 1)[0]


def _cell(value) -> str:
    return "" if value is None else str(value)


def export(zips, out, *, force=False, out_stream=sys.stdout) -> int:
    """EXPORT above. Returns the exit code."""
    started = time.perf_counter()
    out_path = os.path.abspath(os.fspath(out))
    out_dir, out_name = os.path.split(out_path)
    if not zips:
        print("pack.py export: give at least one ZIP", file=out_stream)
        return 2
    for z in zips:
        if not os.path.isfile(z):
            print("pack.py export: ZIP not found: %s" % z, file=out_stream)
            return 2
    if not os.path.isdir(out_dir):
        print("pack.py export: the output folder does not exist: %s" % out_dir, file=out_stream)
        return 2
    if os.path.lexists(out_path) and not force:
        print("pack.py export: REFUSED: %s exists (--force replaces it)" % out_path,
              file=out_stream)
        return 1

    rows, warnings, failed = [], [], []
    for z in zips:
        label = os.path.basename(os.fspath(z))
        try:
            zf = zipfile.ZipFile(z)
        except (OSError, zipfile.BadZipFile, ValueError, EOFError) as exc:
            failed.append("%s: %s" % (z, exc))
            continue
        with zf:
            songs, _problems, _entries, manifest, _dirs, _nested = _zip_songs(zf, zf.infolist())
            facts, part = {}, ""
            if manifest is not None:
                try:
                    doc = json.loads(zf.read(manifest).decode("utf-8-sig"))
                    if not isinstance(doc, dict):
                        raise ValueError("not a JSON object")
                    song_catalog._manifest_facts(doc)
                    if type(doc.get("part")) is int:
                        part = doc["part"]
                    for row in doc.get("files", []):
                        facts.setdefault((norm_name(row.get("folder", "")),
                                          norm_name(row["filename"])), row)
                except (ValueError, zipfile.BadZipFile, zlib.error, RuntimeError,
                        NotImplementedError, EOFError, RecursionError) as exc:
                    warnings.append("%s: the song list cannot be read (%s); exported without facts"
                                    % (label, exc))
                    facts = {}
            for s in songs:
                info = s["info"]
                parsed = parse_name(s["filename"])
                fact = facts.get((norm_name(s["folder"]), norm_name(s["filename"])), {})
                language = fact.get("language")
                rows.append({
                    "pack": label, "part": part, "filename": s["filename"],
                    "ext": os.path.splitext(s["filename"])[1][1:].lower(),
                    "sidecar": s["lyrics"] or "", "kind": s["kind"],
                    "fn_source": parsed["source"], "fn_number": _fn_number(s["filename"], parsed),
                    "fn_artist": parsed["artistName"], "fn_title": parsed["name"],
                    "fn_genre": parsed["langName"], "size_bytes": info.file_size,
                    "stored_bytes": info.compress_size,
                    "method": "deflated" if info.compress_type == zipfile.ZIP_DEFLATED else "stored",
                    "crc32": "%08x" % info.CRC, "content_hash": fact.get("content_hash"),
                    "length_s": fact.get("length_s"), "lyric_lines": fact.get("lyric_lines"),
                    "health": fact.get("health"),
                    "language_guess": language if isinstance(language, str) else None})
    if failed:
        print("pack.py export: REFUSED (nothing written): zips that cannot be read:",
              file=out_stream)
        for line in failed:
            print("    " + line, file=out_stream)
        return 1

    tmp = os.path.join(out_dir, "." + out_name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(EXPORT_COLUMNS)
            for row in rows:
                writer.writerow([_cell(row[col]) for col in EXPORT_COLUMNS])
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out_path)
    except OSError as exc:
        print("pack.py export: FAILED: %s" % exc, file=out_stream)
        return 1
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    print("pack.py export · %s zip%s → %s" % (_n(len(zips)), "" if len(zips) == 1 else "s",
                                              out_path), file=out_stream)
    print("  rows: %s" % _of(len(rows), "song"), file=out_stream)
    for line in warnings:
        print("  warning: " + line, file=out_stream)
    print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
    return 0


# ---------------------------------------------------------------- the data folder


def default_data_dir() -> str:
    """KARAEOKE_DATA_DIR, else <project>/data — the project being KARAEOKE_APP_DIR or the folder
    above tools/ — as serve.py finds it."""
    app = os.path.abspath(os.environ.get("KARAEOKE_APP_DIR") or os.path.dirname(_HERE))
    return os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(app, "data"))


InputError = _InputError        # public: serve.py tells a bad SRC (400) from a failure (500)


# ---------------------------------------------------------------- add: the add-songs check (M8)

# Notes and problems of the REPORT (exact strings: the tests look for them).
NOTE_NOT_GROUPED = ("which song or artist this joins is left out: {why}; the shown names come "
                    "from the files of this check alone")
WHY_NO_CATALOG = "the library has no song list yet (rebuild first)"
WHY_BAD_CATALOG = "the library's song list cannot be read (rebuild first)"
WHY_PHASE_1 = "the library's song list is not grouped yet (phase 1; rebuild first)"
NOTE_GROUPING_FAILED = "the grouping failed ({why}); which song this joins is left out"
NOTE_NEW_ARTIST = "new artist: {name}"
NOTE_SAME_CONTENTS = "the same contents as {other}, also in this check"
NOTE_SAME_NAME = "the same name as {other}, also in this check: the library keeps one of them"
NOTE_NOT_COMPARED = "its contents cannot be read, so it is not compared ({why})"
PROBLEM_TWICE = "an entry name found twice in the zip; the first is used"
PROBLEM_FOLDER = "a folder that cannot be read ({why})"

_INITIALS = re.compile(r"\b([A-Z]),\s*(?=[A-Z`])")          # song_groups.repair: R,Carlos -> R. Carlos
_TILDE = re.compile(r"(?<=\w)~(?=\w)")                      # song_groups.repair: Pag~Ibig -> Pag-Ibig
_JUNK_HEAD = re.compile(r"^(?:[^\x00-\x7f]|[\x00-\x1f]|\d){1,3}(?=[A-Za-z])")   # song_groups _build
_REPAIR_STEPS = (                                           # song_groups.repair(), one step at a time
    ("characters", song_groups.fix_mojibake),
    ("initials", lambda s: _INITIALS.sub(r"\1. ", s)),
    ("accent", song_groups.fix_backticks),
    ("dash", lambda s: _TILDE.sub("-", s)),
    ("tidied", song_groups.tidy),
)
_READ_ERRORS = (OSError, ValueError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError,
                NotImplementedError)


def check(src, data_dir=None, *, max_files=None) -> dict:
    """ADD (the add-songs check): the REPORT of one folder or .zip against the library in
    data_dir (default_data_dir() when None). Reads only: nothing is written anywhere.
    max_files: more files than this in SRC -> InputError (the server's bound).
    Raises InputError when SRC is missing, not a folder or a .zip, or cannot be read."""
    given = os.fspath(src)
    if not given:
        raise _InputError("no SRC given")
    top = os.path.abspath(given)
    if os.path.isdir(top):
        found, problems = _check_folder(top, max_files)
        untagged = "MY"                                 # copied into data/songs/: My songs
    elif os.path.isfile(top) and os.path.splitext(top)[1].lower() == ".zip":
        found, problems, untagged = _check_zip(top, max_files)
    elif os.path.exists(top):
        raise _InputError("SRC is not a folder or a .zip: %s" % given)
    else:
        raise _InputError("SRC not found: %s" % given)
    found.sort(key=lambda r: (r["folder"], r["name"]))
    problems.sort(key=lambda p: (p["path"], p["text"]))

    data_dir = os.path.abspath(data_dir or default_data_dir())
    doc, why = _load_catalog(data_dir)
    phase = doc["phase"] if doc is not None and type(doc.get("phase")) is int \
        and doc["phase"] in (1, 2) else None
    if doc is not None and phase is None:
        doc, why = None, WHY_BAD_CATALOG
    lib_files = []
    if doc is not None:
        lib_files = [f for f in doc["files"] if isinstance(f, dict)
                     and isinstance(f.get("filename"), str) and isinstance(f.get("kind"), str)]
    by_name, by_hash = {}, {}
    for f in lib_files:
        by_name.setdefault(song_catalog._key(f["filename"]), f["filename"])
        h = f.get("content_hash")
        if isinstance(h, str) and h:
            by_hash.setdefault(h, []).append(f["filename"])

    for r in found:
        p = parse_name(r["name"])
        r["parsed"] = p
        r["songbook"] = p["source"] or untagged
    new_rows = [_group_row(r) for r in found]
    grouped = phase == 2
    replacing = set()                   # rows of new files that take a library file's place
    if grouped:
        # A library file a new file replaces leaves the library (one file per name), so it is
        # not grouped; the new file stands for it, so its song is not a new one.
        new_keys = {song_catalog._key(r["name"]) for r in found}
        rows = [f for f in lib_files if song_catalog._key(f["filename"]) not in new_keys]
        n_lib = len(rows)
        replacing = {n_lib + j for j, r in enumerate(found)
                     if song_catalog._key(r["name"]) in by_name}
        rows += new_rows
        not_grouped = None
    else:
        rows, n_lib = list(new_rows), 0
        not_grouped = NOTE_NOT_GROUPED.format(why=why or WHY_PHASE_1)
    songs = artists = None
    failed = None
    if rows:
        try:
            songs, artists = song_catalog._group(data_dir, rows, song_catalog._Progress(None))
        except Exception as exc:  # noqa: BLE001  — a library the rules cannot read: say so per file
            failed = NOTE_GROUPING_FAILED.format(why=str(exc)[:200] or exc.__class__.__name__)
    known = set()
    if grouped and doc is not None and isinstance(doc.get("artists"), list):
        for a in doc["artists"]:
            if isinstance(a, dict) and isinstance(a.get("spellings"), list):
                known.update(s for s in a["spellings"] if isinstance(s, str))

    same_contents, same_name = {}, {}
    for r in found:
        if r["content_hash"]:
            same_contents.setdefault(r["content_hash"], []).append(r)
        same_name.setdefault(song_catalog._key(r["name"]), []).append(r)
    files_out, song_ids, new_ids = [], set(), set()
    for r, row in zip(found, new_rows):
        notes = list(r["notes"])
        song_out, artist_new = None, None
        if songs is not None:
            s_i = row["song"]
            song = songs[s_i]
            shown = {"title": song["title"], "artist": song["artist"], "version": song["version"]}
            song_ids.add(s_i)
            if grouped:
                new = not any(c < n_lib or c in replacing for c in song["copies"])
                song_out = {"title": song["title"], "artist": song["artist"],
                            "version": song["version"], "copies": len(song["copies"]), "new": new}
                if new:
                    new_ids.add(s_i)
                credited = list(song["artists"]) + [a for a in song["featured"]
                                                    if a not in song["artists"]]
                fresh = [artists[a]["name"] for a in credited
                         if not known.intersection(artists[a]["spellings"])]
                artist_new = bool(fresh)
                notes.extend(NOTE_NEW_ARTIST.format(name=n) for n in fresh)
        else:
            shown = None
        own, repairs = _describe(r, shown)
        if shown is None:
            shown = own
        if failed:
            notes.append(failed)
        elif not_grouped:
            notes.append(not_grouped)
        for other in same_name[song_catalog._key(r["name"])]:
            if other is not r:
                notes.append(NOTE_SAME_NAME.format(other=_join(other["folder"], other["name"])))
        if r["content_hash"]:
            for other in same_contents[r["content_hash"]]:
                if other is not r:
                    notes.append(NOTE_SAME_CONTENTS.format(other=_join(other["folder"], other["name"])))
        files_out.append({
            "name": r["name"], "folder": r["folder"], "kind": r["kind"], "lyrics": r["lyrics"],
            "read": {"code": r["parsed"]["code"], "artist": r["parsed"]["artistName"],
                     "title": r["parsed"]["name"], "version": _read_version(r["parsed"]["name"]),
                     "songbook": r["songbook"]},
            "shown": shown, "repairs": repairs, "song": song_out, "artist_new": artist_new,
            "replaces": by_name.get(song_catalog._key(r["name"])),
            "exact_copy_of": sorted(set(by_hash.get(r["content_hash"], ()))) if r["content_hash"] else [],
            "notes": notes})
    summary = {"files": len(files_out),
               "songs": len(song_ids) if songs is not None else len(files_out),
               "new_songs": len(new_ids),
               "joins": sum(1 for f in files_out if f["song"] is not None and not f["song"]["new"]),
               "exact_copies": sum(1 for f in files_out if f["exact_copy_of"]),
               "replaces": sum(1 for f in files_out if f["replaces"] is not None),
               "problems": len(problems)}
    return {"ok": True, "source": given, "phase": phase, "summary": summary, "files": files_out,
            "problems": problems}


def _join(folder: str, name: str) -> str:
    return folder + "/" + name if folder else name


def _load_catalog(data_dir: str) -> tuple:
    """(the catalog document or None, why there is none)."""
    path = os.path.join(data_dir, song_catalog.CATALOG_NAME)
    try:
        with open(path, "rb") as fh:
            doc = json.loads(fh.read())
    except FileNotFoundError:
        return None, WHY_NO_CATALOG
    except (OSError, ValueError, RecursionError):
        return None, WHY_BAD_CATALOG
    if not isinstance(doc, dict) or not isinstance(doc.get("files"), list):
        return None, WHY_BAD_CATALOG
    return doc, None


def _group_row(r) -> dict:
    """A new file as song_catalog._group() reads a "files" row."""
    p = r["parsed"]
    row = {"kind": r["kind"], "filename": r["name"]}
    if r["lyrics"]:
        row["lyrics"] = r["lyrics"]
    row.update(code=p["code"], name=p["name"], artistName=p["artistName"], langName=p["langName"],
               source=r["songbook"], song=None)
    return row


def _candidates(folder: str, songs, notices, hevc, problems, hasher) -> list:
    """The REPORT rows (before the library is asked) of one folder of SRC, paired; its pairing
    problems go to `problems`, its notes to the songs they are about."""
    notes = {}
    for n in notices:
        if n["level"] == "problem":
            problems.append({"path": _join(folder, n["name"]), "text": n["text"]})
        else:
            notes.setdefault(n["name"], []).append(n["text"])
    out = []
    for s in songs:
        row = {"name": s["filename"], "folder": folder, "kind": s["kind"], "lyrics": s["lyrics"],
               "notes": list(notes.get(s["filename"], ())), "content_hash": None}
        if s["kind"] == "video" and s["filename"] in hevc:
            row["notes"].append(NOTICE_HEVC)
        try:
            row["content_hash"] = hasher(s)
        except _READ_ERRORS as exc:
            row["notes"].append(NOTE_NOT_COMPARED.format(why=exc))
        out.append(row)
    return out


def _file_tracks(path: str, size: int):
    try:
        with open(path, "rb") as fh:
            def read(offset, length):
                fh.seek(offset)
                return fh.read(length)
            return mp4_tracks(read, size)
    except OSError:
        return None


def _check_folder(top: str, limit) -> tuple:
    """(rows, problems) of a folder SRC, walked and paired by the data/songs/ rules."""
    lib = _walk([top], limit=limit)
    problems = []

    def rel(path):
        r = os.path.relpath(path, top)
        return "" if r == os.curdir else r.replace(os.sep, "/")

    for _title, path in lib.warnings:                 # links are not followed, never songs
        problems.append({"path": rel(path), "text": song_index.NOTICE_SYMLINK})
    for folder, why in lib.unreadable_dirs:
        problems.append({"path": rel(folder), "text": PROBLEM_FOLDER.format(why=why)})
    found = []
    for folder in sorted(lib.folders):
        files = lib.folders[folder]
        looked = {name: _file_tracks(f.path, f.size) for name, f in files.items()
                  if os.path.splitext(name)[1].lower() in MP4_FAMILY}
        no_picture = [n for n, t in looked.items() if t and t["ok"] and not t["video"]]
        hevc = {n for n, t in looked.items() if t and t["ok"] and t["video"] and t["hevc"]}
        songs, notices = pair_files(list(files), no_picture)
        found.extend(_candidates(rel(folder), songs, notices, hevc, problems,
                                 lambda s, files=files: _file_hash(files[s["filename"]], s["kind"])))
    return found, problems


def _zip_tracks(zf, info):
    """mp4_tracks() of a stored entry (the catalog looks inside stored MP4s only), or None."""
    if info.compress_type != zipfile.ZIP_STORED:
        return None
    try:
        with zf.open(info) as fh:
            def read(offset, length):
                fh.seek(offset)
                return fh.read(length)
            return mp4_tracks(read, info.file_size)
    except _READ_ERRORS:
        return None


def _zip_hash(zf, info, kind: str) -> str:
    """content_hash() of an entry's real bytes, read through zipfile (the CRC is checked)."""
    if kind == "midi":
        if info.file_size > song_index.INFLATE_CAP:
            raise ValueError("larger than %s bytes" % _n(song_index.INFLATE_CAP))
        return content_hash(zf.read(info), kind)
    h = hashlib.sha1()
    with zf.open(info) as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:12]


def _check_zip(path: str, limit) -> tuple:
    """(rows, problems, songbook of untagged songs) of a .zip SRC, read by the pack rules: entry
    names are names (song_index._pack_source: unsafe names, encrypted entries and other methods
    are problems), paired per folder, the manifest's "songbook" for untagged songs."""
    try:
        st = os.stat(path)
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile, ValueError, EOFError, RuntimeError) as exc:
        raise _InputError("SRC is not a readable zip: %s (%s)" % (path, exc))
    with zf:
        infos = zf.infolist()
        if limit is not None and len(infos) > limit:
            raise _InputError("more than %s to check; check a smaller zip" % _of(limit, "file"))
        source = song_index.SongIndex._pack_source("", path, st, infos)
        problems = [{"path": n["path"][1:], "text": n["text"]} for n in source.notices]
        info_of = {}
        for info in infos:
            info_of.setdefault(song_index._entry_name(info), info)     # the first counts
        for rel, count in sorted(Counter(e._rel for e in source.candidates).items()):
            if count > 1:
                problems.append({"path": rel, "text": PROBLEM_TWICE})
        untagged = ""
        manifest = info_of.get(MANIFEST)
        if manifest is not None:
            try:
                if manifest.file_size > song_index.INFLATE_CAP:
                    raise ValueError("too large")
                doc = json.loads(zf.read(manifest).decode("utf-8-sig"))
                if not isinstance(doc, dict):
                    raise ValueError("not a JSON object")
                song_catalog._manifest_facts(doc)
                if isinstance(doc.get("songbook"), str) and doc["songbook"] in SONGBOOK_TAGS:
                    untagged = doc["songbook"]
            except (_READ_ERRORS + (RecursionError,)):
                problems.append({"path": MANIFEST, "text": song_catalog.NOTICE_BAD_MANIFEST})
        folders = {}
        for rel, e in source.by_rel.items():
            folders.setdefault(e.folder, {})[e.filename] = info_of[rel]
        found = []
        for folder in sorted(folders):
            entries = folders[folder]
            looked = {name: _zip_tracks(zf, info) for name, info in entries.items()
                      if os.path.splitext(name)[1].lower() in MP4_FAMILY}
            no_picture = [n for n, t in looked.items() if t and t["ok"] and not t["video"]]
            hevc = {n for n, t in looked.items() if t and t["ok"] and t["video"] and t["hevc"]}
            songs, notices = pair_files(list(entries), no_picture)
            found.extend(_candidates(folder, songs, notices, hevc, problems,
                                     lambda s, entries=entries: _zip_hash(zf, entries[s["filename"]],
                                                                          s["kind"])))
    return found, problems, untagged


def _read_version(title: str) -> str:
    """The version as written in the title's brackets: the first one song_groups.parse_title()
    takes as the version ("" when there is none)."""
    for m in song_groups.BRACKET.finditer(title):
        inner = m.group(1).strip()
        if not inner or song_groups.PART_RE.match(inner) or song_groups.FEAT_IN.match(inner):
            continue
        if song_groups.VERSION_RE.match(inner):
            return inner
    return ""


def _repair_steps(label: str, text: str) -> tuple:
    """(text after song_groups.repair(), [one sentence per step that changed it]). Should the
    rules ever change under these steps, one sentence says what repair() made of it."""
    s = unicodedata.normalize("NFC", text or "")
    out = []
    for what, fn in _REPAIR_STEPS:
        after = fn(s)
        if after != s:
            out.append("%s: %s → %s" % (what, s, after))
        s = after
    want = song_groups.repair(text)
    if s != want:
        return want, ["%s repaired: %s → %s" % (label, text, want)]
    return s, out


def _describe(r, shown) -> tuple:
    """(own names {title, artist, version}, repairs [str]) of one new file: song_groups' reading
    of its name step by step (song_groups._build, step 1), then where the song's shown names
    (`shown`, None when not grouped) differ from the file's own."""
    p, source, name = r["parsed"], r["songbook"], r["name"]
    repairs = []
    t = p["name"]
    if (os.path.splitext(name)[1].lower() in AUDIO_EXTS and source == "SBB"
            and re.match(r"^[^\x00-\x7f\x20-\x7e]", t)):
        cut = _JUNK_HEAD.sub("", t)
        if cut != t:
            repairs.append("junk before the title: %s → %s" % (t, cut))
            t = cut
    credit = song_groups.stage1(p["artistName"], source)
    if "$3" in t:
        cut = song_groups.drop_repeated_tail(t.split("$3", 1)[0])
        repairs.append("title cut at $3: %s → %s" % (t, cut))
        t = cut
    t, steps = _repair_steps("title", t)
    repairs += steps
    if credit["title_add"] and song_groups.letters(credit["title_add"]) not in song_groups.letters(t):
        tail = song_groups.repair(credit["title_add"])
        repairs.append("end of the title from the artist field: %s → %s %s" % (t, t, tail))
        t = "%s %s" % (t, tail)
    tp = song_groups.parse_title(t)
    taken = {"version": False, "show": False}
    for m in song_groups.BRACKET.finditer(t):
        inner = m.group(1).strip()
        if not inner:
            repairs.append("empty brackets: %s → removed" % m.group(0).strip())
        elif song_groups.PART_RE.match(inner):
            continue
        elif song_groups.FEAT_IN.match(inner):
            repairs.append("featured artist: %s → %s" % (m.group(0).strip(),
                                                         song_groups.FEAT_IN.match(inner).group(1)))
        elif song_groups.VERSION_RE.match(inner):
            repairs.append("version: %s → %s" % (m.group(0).strip(), tp["version"]) if not taken["version"]
                           else "a second version: %s → left out" % m.group(0).strip())
            taken["version"] = True
        elif song_groups.SHOW_RE.search(inner):
            repairs.append("show: %s → %s" % (m.group(0).strip(), tp["show"]) if not taken["show"]
                           else "a second show: %s → left out" % m.group(0).strip())
            taken["show"] = True
    title = tp["display"]
    if song_groups.all_caps(title) and len(title.split()) >= 2:
        own_title = song_groups.smart_case(title)
    else:
        own_title = title

    raw = unicodedata.normalize("NFC", p["artistName"] or "")
    artist_text = raw
    fixed, _ok = song_groups.fix_gbk(raw)
    if fixed != raw:
        repairs.append("characters: %s → %s" % (raw, fixed))
        artist_text = fixed
    if credit["writers"]:
        repairs.append("writers: %s (not the singer)" % ", ".join(credit["writers"]))
    if not re.search(r"\$[123]|∕", artist_text):
        artist_text, steps = _repair_steps("artist", artist_text)
        repairs += steps
    line = " & ".join(credit["main"])
    if credit["feat"]:
        line = (line + " feat. " if line else "feat. ") + " & ".join(credit["feat"])
    own = {"title": own_title, "artist": line or song_groups.UNKNOWN_ARTIST,
           "version": tp["version"]}

    target = shown or own
    if target["title"] != title:
        if song_groups.all_caps(title) and song_groups.smart_case(title) == target["title"]:
            repairs.append("capitals: %s → %s" % (title, target["title"]))
        else:
            repairs.append("title: %s → %s (as the song's copies spell it)" % (title, target["title"]))
    shown_artist = target["artist"]
    if shown_artist == song_groups.UNKNOWN_ARTIST and not (credit["main"] or credit["feat"]):
        if not raw.strip():
            repairs.append("no artist in the name → %s" % song_groups.UNKNOWN_ARTIST)
        elif credit["category"]:
            repairs.append("not an artist: %s → %s, category %s" % (
                raw, song_groups.UNKNOWN_ARTIST, credit["category"]))
        else:
            repairs.append("not an artist: %s → %s" % (raw, song_groups.UNKNOWN_ARTIST))
    elif not raw.strip():
        repairs.append("artist from the song's other copies: %s" % shown_artist)
    elif artist_text != shown_artist:
        repairs.append("artist: %s → %s" % (artist_text, shown_artist))
    if target["version"] != tp["version"]:
        repairs.append("version: %s → %s (the song's)" % (tp["version"] or "none", target["version"]))
    return own, repairs


def _print_check(report: dict, out) -> None:
    """The add-songs check for people (pack.py add without --json)."""
    s = report["summary"]
    phase = report["phase"]
    print("pack.py add · %s" % report["source"], file=out)
    if phase == 2:
        print("  library: grouped (phase 2): each file is matched to the song it joins", file=out)
    else:
        print("  library: %s — which song or artist each file joins is left out" % (
            "not grouped yet (phase 1; rebuild first)" if phase == 1 else
            "no song list that can be read (rebuild first)"), file=out)
    print("  %s · %s (%s new, %s joining a song already there) · %s · %s · %s" % (
        _of(s["files"], "file"), _of(s["songs"], "song"), _n(s["new_songs"]), _of(s["joins"], "file"),
        _of(s["exact_copies"], "exact copy"), "%s replacing a library file" % _n(s["replaces"]),
        _of(s["problems"], "problem")), file=out)
    for f in report["files"]:
        print("  %s  (%s%s)" % (_join(f["folder"], f["name"]), f["kind"],
                                " + " + f["lyrics"] if f["lyrics"] else ""), file=out)
        r, sh = f["read"], f["shown"]
        print("      read:  %s%s – %s%s · %s" % (
            "%s · " % r["code"] if r["code"] is not None else "", r["artist"] or "(no artist)",
            r["title"], " [%s]" % r["version"] if r["version"] else "", r["songbook"] or "no songbook"),
            file=out)
        print("      shown: %s – %s%s" % (sh["artist"], sh["title"],
                                         " (%s)" % sh["version"] if sh["version"] else ""), file=out)
        if f["song"] is not None:
            if f["song"]["new"]:
                print("      a new song%s" % (" by a new artist" if f["artist_new"] else ""), file=out)
            else:
                print("      joins: %s – %s (%s)" % (f["song"]["artist"], f["song"]["title"],
                                                     _of(f["song"]["copies"], "copy")), file=out)
        if f["replaces"]:
            print("      replaces: %s" % f["replaces"], file=out)
        for name in f["exact_copy_of"][:MAX_LISTED]:
            print("      exact copy of: %s" % name, file=out)
        for line in f["repairs"]:
            print("      repair: %s" % line, file=out)
        for line in f["notes"]:
            print("      note: %s" % line, file=out)
    if report["problems"]:
        print("  problems (not added as songs):", file=out)
        for p in report["problems"]:
            print("    %s: %s" % (p["path"] or ".", p["text"]), file=out)


def add(src, data_dir=None, *, as_json=False, out_stream=sys.stdout) -> int:
    """ADD above, for the command line. Returns the exit code (0 ran, 2 bad SRC)."""
    started = time.perf_counter()
    try:
        report = check(src, data_dir)
    except _InputError as exc:
        print("pack.py add: %s" % exc, file=out_stream)
        return 2
    if as_json:
        try:
            text = json.dumps(report, ensure_ascii=False)
            text.encode(getattr(out_stream, "encoding", None) or "utf-8")
        except UnicodeError:                    # a name that is not valid UTF-8: \u escapes
            text = json.dumps(report)
        print(text, file=out_stream)
    else:
        _print_check(report, out_stream)
        print("  time %.1f s · nothing written" % (time.perf_counter() - started), file=out_stream)
    return 0


# ---------------------------------------------------------------- my-songs: Pack my songs (M8)

NOTHING_TO_PACK = "no songs to pack"
MY_SONGBOOK = "MY"
MY_TITLE = "My songs"
TRASH_DIR = ".trash"


def songs_to_pack(data_dir) -> int:
    """How many songs data_dir/songs holds, walked and paired as my-songs reads it (0 when the
    folder is missing or cannot be read)."""
    songs_dir = os.path.join(os.path.abspath(data_dir), song_index.SONGS_DIR)
    if not os.path.isdir(songs_dir):
        return 0
    try:
        return len(_library([songs_dir]).songs)
    except _InputError:
        return 0


def _reader(fh):
    def read(offset, length):
        fh.seek(offset)
        return fh.read(length)
    return read


def _clean_facts(found) -> dict:
    """song_facts.file_facts()'s answer, keeping only values a manifest may hold (song_catalog.
    _manifest_facts); anything else is left out rather than written."""
    out = {}
    if not isinstance(found, dict):
        return out
    v = found.get("length_s")
    if type(v) in (int, float) and math.isfinite(v) and v >= 0:
        out["length_s"] = float(v)
    v = found.get("lyric_lines")
    if type(v) is int and v >= 0:
        out["lyric_lines"] = v
    v = found.get("health")
    if isinstance(v, str) and v in _HEALTH:
        out["health"] = v
    v = found.get("content_hash")
    if isinstance(v, str) and v:
        out["content_hash"] = v
    return out


def _song_file_facts(s) -> dict:
    """The facts of one song of data/songs/ (song_facts.file_facts on its bytes and its lyrics)."""
    main, lyrics = s["main"], s["lyrics_file"]
    with open(main.path, "rb") as fh:
        kwargs = {}
        lh = open(lyrics.path, "rb") if lyrics is not None else None
        try:
            if lh is not None:
                kwargs = {"lyrics_read": _reader(lh), "lyrics_size": lyrics.size,
                          "lyrics_name": lyrics.name}
            return _clean_facts(song_facts.file_facts(_reader(fh), main.size, s["kind"], main.name,
                                                      **kwargs))
        finally:
            if lh is not None:
                lh.close()


def _taken(names, stem: str) -> bool:
    """A pack stem is taken when any NAME.zip or NAME-<n>.zip (a part) of it, or a temp file of
    one, is in the output folder: so a new pack and its parts never meet an older one."""
    pattern = re.compile(r"\.?" + re.escape(stem) + r"(-\d+)?\.zip(\.part)?\Z", re.I)
    return any(pattern.match(n) for n in names)


def _free_stem(pack_dir: str, date: str) -> str:
    base = "%s-my-songs" % date
    try:
        names = os.listdir(pack_dir)
    except OSError:
        names = []
    stem, n = base, 1
    while _taken(names, stem):
        n += 1
        stem = "%s-%d" % (base, n)
    return stem


def _free_trash(day_dir: str) -> str:
    target, n = os.path.join(day_dir, song_index.SONGS_DIR), 1
    while os.path.lexists(target):
        n += 1
        target = os.path.join(day_dir, "%s-%d" % (song_index.SONGS_DIR, n))
    return target


def _reason_lines(classes) -> list:
    """[(reason, [lines])] -> ["reason: line", …], MAX_LISTED lines per reason, then a count."""
    out = []
    for title, lines in classes:
        out.extend("%s: %s" % (title, line) for line in lines[:MAX_LISTED])
        if len(lines) > MAX_LISTED:
            out.append("%s: … and %s more" % (title, _n(len(lines) - MAX_LISTED)))
    return out


def my_songs(data_dir=None, *, date=None, out_stream=sys.stdout) -> tuple:
    """PACK MY SONGS: data_dir/songs -> data_dir/song_packs/<date>-my-songs.zip, then the
    originals -> data_dir/.trash/<date>/songs in one rename and an empty songs/ again.
    Returns (exit code, result) — result as GET /api/library/status "pack" shows it:
    {"ok", "pack": file name(s) or None, "songs", "trash": the originals' folder relative to
    data_dir or None, "error", "reasons": [str]}; paths in it are relative to data_dir."""
    data_dir = os.path.abspath(data_dir or default_data_dir())
    result = {"ok": False, "pack": None, "songs": 0, "trash": None, "error": None, "reasons": []}

    def rel(text):
        return str(text).replace(data_dir + os.sep, "")

    def fail(code, error, reasons=()):
        result["error"] = rel(error)
        result["reasons"] = [rel(r) for r in reasons]
        print("pack.py my-songs: %s" % error, file=out_stream)
        for line in reasons:
            print("    %s" % line, file=out_stream)
        return code, result

    if not os.path.isdir(data_dir):
        return fail(2, "the data folder does not exist: %s" % data_dir)
    if date is None:
        date = datetime.date.today().isoformat()
    try:
        if not _VERSION_RE.match(date):
            raise ValueError(date)
        datetime.date(*(int(x) for x in date.split("-")))
    except ValueError:
        return fail(2, "--date must be a date, YYYY-MM-DD: %s" % date)
    songs_dir = os.path.join(data_dir, song_index.SONGS_DIR)
    pack_dir = os.path.join(data_dir, song_index.PACK_DIR)
    if not os.path.isdir(songs_dir):
        return fail(1, NOTHING_TO_PACK)
    try:
        lib = _library([songs_dir])
    except _InputError as exc:
        return fail(2, str(exc))
    selected, _files, refusals = _checks(lib, None)
    if not lib.songs:
        return fail(1, NOTHING_TO_PACK, _reason_lines([c for c in refusals if c[0] != R_EMPTY]))
    if refusals:
        return fail(1, "refused (nothing written, nothing moved)", _reason_lines(refusals))

    facts = {}
    for s in selected:
        try:
            facts[norm_name(s["filename"])] = _song_file_facts(s)
        except OSError as exc:
            return fail(1, "a file cannot be read (nothing written, nothing moved): %s" % exc)

    stem = _free_stem(pack_dir, date)
    try:
        os.makedirs(pack_dir, exist_ok=True)
    except OSError as exc:
        return fail(1, "the pack folder cannot be made: %s" % exc)
    built = {}
    code = build([songs_dir], os.path.join(pack_dir, stem + ".zip"), pack_id=stem, title=MY_TITLE,
                 version=date, facts=facts, pack_songbook=MY_SONGBOOK, out_stream=out_stream,
                 result=built)
    if code != 0:
        return fail(1, "%s; nothing moved" % (built.get("error") or "the pack was not written"),
                    _reason_lines(built.get("refusals") or []))
    finals = built["finals"]

    # ---- one rename of the whole folder; undone (the pack removed) when it cannot happen
    day_dir = os.path.join(data_dir, TRASH_DIR, date)
    made = [d for d in (os.path.join(data_dir, TRASH_DIR), day_dir) if not os.path.isdir(d)]
    try:
        os.makedirs(day_dir, exist_ok=True)
        target = _free_trash(day_dir)
        os.rename(songs_dir, target)
    except OSError as exc:
        for path in finals:
            try:
                os.remove(path)
            except OSError:
                pass
        for d in reversed(made):
            try:
                os.rmdir(d)
            except OSError:
                pass
        return fail(1, "your songs could not be moved to %s (%s); the pack was removed, nothing "
                       "changed" % (day_dir, exc.strerror or exc))
    _fsync_dir(day_dir)
    try:
        os.mkdir(songs_dir)
    except OSError as exc:              # the server makes it again at start; the pack is in place
        print("  warning: an empty songs folder could not be made: %s" % exc, file=out_stream)
    _fsync_dir(data_dir)
    result.update(ok=True, pack=", ".join(os.path.basename(p) for p in finals),
                  songs=len(selected), trash=rel(target))
    print("pack.py my-songs: packed %s into %s; the originals are in %s (empty it when you like)"
          % (_of(len(selected), "song"), ", ".join(finals), target), file=out_stream)
    return 0, result


# ---------------------------------------------------------------- the command line


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("not a whole number: %r" % text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be more than 0: %r" % text)
    return value


def main(argv=None) -> int:
    """The command line above (argparse). Returns the exit code."""
    parser = argparse.ArgumentParser(prog="pack.py", description=__doc__.split("\n\n")[0].strip(),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", metavar="build | verify | export | add | my-songs")
    b = sub.add_parser("build", help="make a song pack from SRC folders or files")
    b.add_argument("sources", nargs="+", metavar="SRC")
    b.add_argument("--out", required=True, metavar="DIR/NAME.zip")
    b.add_argument("--songbook", choices=SONGBOOK_TAGS, metavar="SB")
    b.add_argument("--id", dest="pack_id", metavar="ID")
    b.add_argument("--title", metavar="T")
    b.add_argument("--version", metavar="YYYY-MM-DD")
    b.add_argument("--facts", metavar="MASTERLIST.csv")
    b.add_argument("--split", type=_positive_int, default=DEFAULT_SPLIT, metavar="BYTES")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--force", action="store_true", help="replace an existing output")
    v = sub.add_parser("verify", help="check zips byte for byte against SRC")
    v.add_argument("zips", nargs="+", metavar="ZIP")
    v.add_argument("--against", nargs="+", required=True, metavar="SRC")
    v.add_argument("--songbook", choices=SONGBOOK_TAGS, metavar="SB")
    e = sub.add_parser("export", help="list zips as a masterlist-style CSV")
    e.add_argument("zips", nargs="+", metavar="ZIP")
    e.add_argument("--out", required=True, metavar="SHEET.csv")
    e.add_argument("--force", action="store_true", help="replace an existing sheet")
    c = sub.add_parser("add", help="check a folder or .zip of songs against the library (writes nothing)")
    c.add_argument("source", metavar="SRC")
    c.add_argument("--data", metavar="DIR", help="the data folder (default: as serve.py)")
    c.add_argument("--json", action="store_true", help="print the REPORT as JSON")
    m = sub.add_parser("my-songs", help="pack data/songs/ into one song pack, then move the "
                                        "originals to data/.trash/<date>/")
    m.add_argument("--data", metavar="DIR", help="the data folder (default: as serve.py)")
    m.add_argument("--date", metavar="YYYY-MM-DD")
    try:
        a = parser.parse_args(argv)
    except SystemExit as exc:                   # argparse: --help (0) or bad usage (2)
        return exc.code if isinstance(exc.code, int) else 2
    out = sys.stdout                            # now, not when the functions were defined
    if a.command == "add":
        return add(a.source, a.data, as_json=a.json, out_stream=out)
    if a.command == "my-songs":
        return my_songs(a.data, date=a.date, out_stream=out)[0]
    if a.command == "build":
        return build(a.sources, a.out, songbook=a.songbook, pack_id=a.pack_id, title=a.title,
                     version=a.version, facts=a.facts, split=a.split, dry_run=a.dry_run,
                     force=a.force, out_stream=out)
    if a.command == "verify":
        return verify(a.zips, a.against, songbook=a.songbook, out_stream=out)
    if a.command == "export":
        return export(a.zips, a.out, force=a.force, out_stream=out)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
