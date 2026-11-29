#!/usr/bin/env python3
"""
song_catalog.py — builds data/song-catalog.json: the one catalog of song packs + data/songs/.

Never committed, never edited by hand; rebuilt on first server start when missing and from
Settings → Library. Two phases, each written atomically (temp file + os.replace):
  phase 1  sources, files, notices — seconds; enough to play any song by /song/<filename>
  phase 2  songs and artists from song_groups.group() with data/review-answers.csv — ~15-20 s

DOCUMENT (format 1; compact JSON: no indentation, separators (",", ":"), ensure_ascii=False)
  {"format": 1, "built": "<ISO 8601 local time>", "phase": 1 | 2,
   "sources": SongIndex.sources,
   "files":   [{"kind": "midi" | "audio" | "video", "filename": str, "lyrics": str (only when paired),
                "from": int (index into sources), "folder": str (only when not ""), "rev": str,
                "lyrics_rev": str,          # the paired lyrics file's rev; only with "lyrics" (M5)
                "code": int | null, "name": str, "artistName": str, "langName": str,
                "source": str,              # songbook tag; an untagged file in data/songs/ -> "MY"
                "song": int | null,         # index into songs; null in phase 1
                "length_s": float, "lyric_lines": int, "health": str, "content_hash": str,
                                            # facts: only when the pack's manifest has them
                "flags": [str]}],           # only when set: "no-picture", "hevc"
   "songs":   [{"key", "family", "title", "version", "show", "artist", "artists", "featured",
                "also", "category", "genre", "other_title", "writers", "copies", "keywords",
                "plays_first": int}] | null,   # song_groups.group() fields (minus "anchor");
                                               # copies index "files", ranked by PLAYS FIRST
                                               # (M7): copies[0] == plays_first
   "artists": [{"key", "name", "spellings"}] | null,
   "notices": [{"level": "problem" | "note", "path": str, "text": str}]}  # index + pairing + mp4

FILES come from SongIndex.entries(), paired per (source, folder) with song_files.pair_files();
lyrics files paired to a song are not "files" of their own. MP4_FAMILY entries that are stored are
looked inside with song_files.mp4_tracks() (via SongIndex.read_range); no picture -> pairs as audio
(audio_mp4) and gets flag "no-picture"; HEVC -> flag "hevc" and NOTICE_HEVC. Order: sources order,
then folder, then filename. Pairing notices get path "<source path>/<folder/>name".

PLAYS FIRST (Rae, 28 Nov; the "last chosen copy" part lives in the browser): among a song's copies,
  not broken (health != "broken")  ->  audio/video before MIDI  ->  songbook MY, SBA, MIDI, SBB,
  SBC, then any other  ->  has lyrics (audio: paired lyrics; MIDI: lyric_lines > 0, unknown
  counts as having none; video: always, the words are in the picture)  ->  lowest number (no number last)  ->  files order.

PACK MANIFEST (karaeoke-pack.json at a pack's top level; optional; tools/pack.py writes it, see its
docstring for the whole shape):
  {"format": 1, "id": str, "title": str, "version": str, …,
   "files": [{"filename": str, "length_s": float, "lyric_lines": int,
              "health": "ok" | "check" | "broken", "content_hash": str, …}]}
  Only "format", "files", and these four facts per row are read here; other keys ("kind",
  "lyrics", "language", …) are ignored. A row may carry "folder" (a zip made by hand with
  sub-folders); pack.py writes none. Facts are joined by (folder, filename); an unreadable or
  malformed manifest -> one "problem".

Filled in (M4, lane B):
  * Notices are sorted by path, then text (as SongIndex.notices). The bad-manifest problem's path
    is "<pack path>/karaeoke-pack.json"; an HEVC note's path is the file's, like a pairing notice.
  * The manifest is read whole or not at all: format must be the int 1, "files" (when present) a
    list of objects, each with a string "filename" (folder: a string, "" when absent) and facts of
    the right type (length_s a finite number >= 0, lyric_lines an int >= 0, health one of ok /
    check / broken, content_hash a string). Anything else is malformed: one problem, no facts from
    that pack. Unknown keys are ignored. The first row for a (folder, filename) counts. Rows match
    files by norm_name, so an NFD spelling in a manifest still joins.
  * An MP4 that cannot be read while it is looked inside (gone, changed) stays a video, as one
    mp4_tracks() cannot walk does.
  * "built" is the time phase 1 read the library; phase 2 keeps it.
  * Phase 1 is written before phase 2 starts. A failure in phase 2 (group() raising, a failed
    write) leaves the phase-1 file in place; a failure before phase 1 is written leaves the file
    that was there before. No temp file is left behind either way.
  * A name with a lone surrogate (an undecodable filename on Linux) cannot be UTF-8: the document
    is then written with \\u escapes (ensure_ascii=True) instead of failing.

Stdlib only, Python 3.7+. Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import datetime
import json
import math
import os
import tempfile

import song_groups
import song_index
from song_files import MP4_FAMILY, NOTICE_HEVC, mp4_tracks, norm_name, pair_files, parse_name

CATALOG_NAME = "song-catalog.json"
ANSWERS_NAME = "review-answers.csv"
FORMAT = 1
SONGBOOK_ORDER = ("MY", "SBA", "MIDI", "SBB", "SBC")
NOTICE_BAD_MANIFEST = "the pack's song list cannot be read; facts left out"

# ---------------------------------------------------------------- private constants

_PHASE_TEXT = {1: "Reading files…", 2: "Grouping songs…"}
_PROGRESS_EVERY = 2000                      # phase 1 reports about every this many index entries
_HEALTH = ("ok", "check", "broken")
_SONGBOOK_RANK = {tag: i for i, tag in enumerate(SONGBOOK_ORDER)}


def build(data_dir: str, *, index=None, progress=None, phase2: bool = True) -> dict:
    """Build and write data_dir/song-catalog.json; return the final document.
    index     a scanned song_index.SongIndex (a fresh one when None)
    progress  optional callable(state: dict) with {"phase": 1 | 2, "done": int, "total": int,
              "text": str}, called now and then; never raises into the build
    phase2    False stops after phase 1 (the document then has songs/artists null)."""
    data_dir = os.path.abspath(data_dir)
    path = os.path.join(data_dir, CATALOG_NAME)
    report = _Progress(progress)
    report(1, 0, 0)
    if index is None:
        index = song_index.SongIndex(data_dir).scan()
    built = datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    sources, files, notices = _read_files(index, report)
    doc = _document(built, 1, sources, files, None, None, notices)
    _write_atomic(path, doc)
    if not phase2:
        return doc

    report(2, 0, len(files))                # the phase-1 file is on disk from here on
    songs, artists = _group(data_dir, files, report)
    doc = _document(built, 2, sources, files, songs, artists, notices)
    _write_atomic(path, doc)
    report.finish(2)
    return doc


def plays_first(files: list, copies: list) -> int:
    """The copy (an index into files, one of copies) that plays first by PLAYS FIRST above."""
    if not copies:
        raise ValueError("a song with no copies")
    return min(copies, key=lambda c: _plays_first_rank(files[c]) + (c,))


def ranked_copies(files: list, copies: list) -> list:
    """copies (indexes into files) in PLAYS FIRST order: the first plays first (= plays_first()),
    the song sheet lists the rest in this order (M7)."""
    return sorted(copies, key=lambda c: _plays_first_rank(files[c]) + (c,))


def changed(catalog: dict, index) -> bool:
    """True when the library on disk differs from what the catalog was built from: any source
    added, removed, with another digest, or in another winning order (compare SongIndex.sources
    with catalog["sources"], both in winning order). The order counts because a pack made newer
    (rewritten, touched) wins every name it shares with an older pack, and a pack's digest does
    not hold its modified time."""
    try:
        old = [(row["path"], row["digest"]) for row in catalog["sources"]]
    except (TypeError, KeyError):
        return True                         # not a catalog this module wrote
    return old != [(row["path"], row["digest"]) for row in index.sources]


# ---------------------------------------------------------------- phase 1: the files


def _read_files(index, report) -> tuple:
    """(sources, files, notices) of a scanned index, per the FILES rules above."""
    sources = index.sources
    entries = index.entries()
    notices = list(index.notices)
    facts = {}
    # Manifests first, before any read below can make the index re-scan a pack.
    for i, row in enumerate(sources):
        try:
            doc = index.read_manifest(i)
            if doc is not None:
                facts[i] = _manifest_facts(doc)
        except (OSError, ValueError):
            notices.append(_notice("problem", row["path"] + "/" + song_index.PACK_MANIFEST,
                                   NOTICE_BAD_MANIFEST))

    files = []
    total = len(entries)
    report(1, 0, total)
    next_report = _PROGRESS_EVERY
    start = 0
    while start < total:
        first = entries[start]
        end = start + 1
        while end < total and entries[end].source == first.source \
                and entries[end].folder == first.folder:
            end += 1
        files.extend(_folder_files(index, sources, entries[start:end], facts.get(first.source),
                                   notices))
        start = end
        if start >= next_report:
            report(1, start, total)
            next_report = start + _PROGRESS_EVERY
    report(1, total, total)
    notices.sort(key=lambda n: (n["path"], n["text"], n["level"]))
    return sources, files, notices


def _folder_files(index, sources, group, facts, notices) -> list:
    """The "files" rows of one folder of one source (`group`: its entries, sorted by filename).
    Appends that folder's pairing and HEVC notices to `notices`."""
    src = group[0].source
    folder = group[0].folder
    src_path = sources[src]["path"]
    untagged = "MY" if src_path == song_index.SONGS_DIR else ""
    prefix = src_path + "/" + (folder + "/" if folder else "")
    by_name = {e.filename: e for e in group}

    audio_mp4, flags = [], {}
    for e in group:
        if not e.stored or os.path.splitext(e.filename)[1].lower() not in MP4_FAMILY:
            continue
        tracks = _look_inside(index, e)
        if tracks is None or not tracks["ok"]:
            continue                        # not walkable: stays a video song, no notice
        if not tracks["video"]:
            audio_mp4.append(e.filename)
            flags[e.filename] = ["no-picture"]
        elif tracks["hevc"]:
            flags[e.filename] = ["hevc"]
            notices.append(_notice("note", prefix + e.filename, NOTICE_HEVC))

    songs, pair_notices = pair_files(list(by_name), audio_mp4)
    for n in pair_notices:
        notices.append(_notice(n["level"], prefix + n["name"], n["text"]))

    folder_key = _key(folder)
    out = []
    for song in songs:
        name = song["filename"]
        entry = by_name[name]
        parsed = parse_name(name)
        rec = {"kind": song["kind"], "filename": name}
        if song["lyrics"]:
            rec["lyrics"] = song["lyrics"]
        rec["from"] = src
        if folder:
            rec["folder"] = folder
        rec["rev"] = entry.rev
        if song["lyrics"]:
            rec["lyrics_rev"] = by_name[song["lyrics"]].rev
        rec["code"] = parsed["code"]
        rec["name"] = parsed["name"]
        rec["artistName"] = parsed["artistName"]
        rec["langName"] = parsed["langName"]
        rec["source"] = parsed["source"] or untagged
        rec["song"] = None
        if facts:
            rec.update(facts.get((folder_key, _key(name)), ()))
        if name in flags:
            rec["flags"] = flags[name]
        out.append(rec)
    return out


def _look_inside(index, entry):
    """mp4_tracks() of a stored entry, or None when it cannot be read right now."""
    def read(offset, length):
        return index.read_range(entry, offset, length)
    try:
        return mp4_tracks(read, entry.size)
    except (OSError, ValueError):
        return None


def _manifest_facts(doc) -> dict:
    """{(folder key, filename key): {fact: value}} from a parsed manifest; ValueError when it is
    malformed (see "Filled in" above)."""
    fmt = doc.get("format")
    if type(fmt) is not int or fmt != FORMAT:
        raise ValueError("manifest format %r" % (fmt,))
    rows = doc.get("files", [])
    if not isinstance(rows, list):
        raise ValueError("manifest files is not a list")
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("a manifest row is not an object")
        filename, folder = row.get("filename"), row.get("folder", "")
        if not isinstance(filename, str) or not filename or not isinstance(folder, str):
            raise ValueError("a manifest row without a filename")
        found = {}
        if "length_s" in row:
            v = row["length_s"]
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0:
                raise ValueError("length_s %r" % (v,))
            found["length_s"] = float(v)
        if "lyric_lines" in row:
            v = row["lyric_lines"]
            if type(v) is not int or v < 0:
                raise ValueError("lyric_lines %r" % (v,))
            found["lyric_lines"] = v
        if "health" in row:
            v = row["health"]
            if v not in _HEALTH or not isinstance(v, str):
                raise ValueError("health %r" % (v,))
            found["health"] = v
        if "content_hash" in row:
            v = row["content_hash"]
            if not isinstance(v, str):
                raise ValueError("content_hash %r" % (v,))
            found["content_hash"] = v
        out.setdefault((_key(folder), _key(filename)), found)
    return out


# ---------------------------------------------------------------- phase 2: songs and artists


def _group(data_dir, files, report) -> tuple:
    """(songs, artists) from song_groups.group() over `files`; sets each file's "song"."""
    answers_path = os.path.join(data_dir, ANSWERS_NAME)
    answers = song_groups.read_review_answers(answers_path) if os.path.exists(answers_path) else []
    # The label is the file's place in ONE fixed order, MIDI by filename, then audio, then video,
    # whatever packs or folders hold them. group() reads files in label order and ties between
    # equally common spellings follow it, so shown names never move when packs are rearranged.
    # For today's library it is the masterlist's row order (kar_raw, then audio_lyrics, by name),
    # the order Rae's reviewed groups were built in.
    order = sorted(range(len(files)), key=lambda i: (_KIND_RANK.get(files[i]["kind"], 3), files[i]["filename"], i))
    label = {i: "%07d" % n for n, i in enumerate(order)}
    rows = [{"label": label[i], "filename": f["filename"], "source": f["source"], "code": f["code"],
             "artistName": f["artistName"], "name": f["name"], "langName": f["langName"]}
            for i, f in enumerate(files)]
    result = song_groups.group(rows, answers,
                               progress=lambda done, total, text="": report(2, done, total))
    songs = []
    for s_i, found in enumerate(result["songs"]):
        song = {k: v for k, v in found.items() if k != "anchor"}
        song["copies"] = ranked_copies(files, song["copies"])
        song["plays_first"] = song["copies"][0]
        for c in song["copies"]:
            files[c]["song"] = s_i
        songs.append(song)
    return songs, list(result["artists"])


_KIND_RANK = {"midi": 0, "audio": 1, "video": 2}


def _plays_first_rank(f) -> tuple:
    """The PLAYS FIRST sort key of one file row (lower plays first), before files order."""
    kind = f.get("kind")
    if kind == "audio":
        lyrics = bool(f.get("lyrics"))
    elif kind == "midi":
        n = f.get("lyric_lines")
        lyrics = type(n) is int and n > 0
    else:
        lyrics = kind == "video"            # a karaoke video's words are in the picture
    code = f.get("code")
    numbered = type(code) is int
    return (f.get("health") == "broken",
            kind not in ("audio", "video"),
            _SONGBOOK_RANK.get(f.get("source"), len(SONGBOOK_ORDER)),
            not lyrics,
            not numbered,
            code if numbered else 0)


# ---------------------------------------------------------------- helpers


class _Progress:
    """The build's progress hook, made safe: never raises into the build."""

    def __init__(self, fn):
        self._fn = fn
        self._total = {1: 0, 2: 0}

    def __call__(self, phase, done, total, text=None):
        if self._fn is None:
            return
        try:
            done, total = int(done), int(total)
            self._total[phase] = total
            self._fn({"phase": phase, "done": done, "total": total,
                      "text": text or _PHASE_TEXT[phase]})
        except Exception:  # noqa: BLE001  — a progress display must never stop a build
            pass

    def finish(self, phase):
        total = max(1, self._total.get(phase, 0))
        self(phase, total, total)


def _key(name: str) -> str:
    """norm_name(name), with song_index's fast path: printable ASCII is already NFC, no Cc."""
    if name.isascii() and name.isprintable():
        return name
    return norm_name(name)


def _notice(level: str, path: str, text: str) -> dict:
    return {"level": level, "path": path, "text": text}


def _document(built, phase, sources, files, songs, artists, notices) -> dict:
    return {"format": FORMAT, "built": built, "phase": phase, "sources": sources, "files": files,
            "songs": songs, "artists": artists, "notices": notices}


def _encode(doc) -> bytes:
    try:
        return json.dumps(doc, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except UnicodeEncodeError:              # a lone surrogate in a name: \u escapes instead
        return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("ascii")


def _write_atomic(path: str, doc) -> None:
    """Write `doc` to `path` through a temp file in the same folder and os.replace, so a reader
    sees the old file or the new one, never a part. The temp file never outlives a failure."""
    body = _encode(doc)
    fd, tmp = tempfile.mkstemp(prefix="." + CATALOG_NAME + ".", suffix=".tmp",
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):             # still there only when something above failed
            try:
                os.remove(tmp)
            except OSError:
                pass
