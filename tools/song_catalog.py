#!/usr/bin/env python3
"""
song_catalog.py — builds data/song-catalog.json: the one catalog of song packs + data/songs/.

Never committed, never edited by hand; rebuilt on first server start when missing and from
Settings → Library. Two phases, each written atomically (temp file + os.replace):
  phase 1  sources, files, notices — seconds; enough to play any song by /song/<filename>
  phase 2  songs and artists from song_groups.group() with the review answers — ~15-20 s

DOCUMENT (format 1; compact JSON: no indentation, separators (",", ":"), ensure_ascii=False)
  {"format": 1, "built": "<ISO 8601 local time>", "phase": 1 | 2,
   "songbooks": songbooks.catalog_entry(): the library's songbooks (songbooks.py, DATA_DIR/
                songbooks.json) — their names, digits, orders and rules; both phases,
   "sources": SongIndex.sources,
   "files":   [{"kind": "midi" | "audio" | "video", "filename": str, "lyrics": str (only when paired),
                "from": int (index into sources), "folder": str (only when not ""), "rev": str,
                "lyrics_rev": str,          # the paired lyrics file's rev; only with "lyrics" (M5)
                "code": int | null, "name": str, "artistName": str, "langName": str,
                "source": str,              # songbook tag; an untagged file: "MY" in data/songs/,
                                            # the manifest's "songbook" in a pack (M8), else ""
                "song": int | null,         # index into songs; null in phase 1
                "length_s": float, "lyric_lines": int, "health": str, "content_hash": str,
                                            # facts (FACTS below): data/songs/ files read them from
                                            # their bytes; a pack's only when its manifest has them
                "flags": [str]}],           # only when set: "no-picture", "hevc"
   "songs":   [{"key", "family", "title", "version", "show", "artist", "artists", "featured",
                "also", "category", "genre", "other_title", "writers", "copies", "keywords",
                "plays_first": int}] | null,   # song_groups.group() fields (minus "anchor");
                                               # copies index "files", ranked by PLAYS FIRST
                                               # (M7): copies[0] == plays_first
   "artists": [{"key", "name", "spellings"}] | null,
   "notices": [{"level": "problem" | "note", "path": str, "text": str}]}  # index + pairing + mp4
                                                                           # + answers (M9)
                                                                           # + songbooks.json

FILES come from SongIndex.entries(), paired per (source, folder) with song_files.pair_files();
lyrics files paired to a song are not "files" of their own. MP4_FAMILY entries that are stored are
looked inside with song_files.mp4_tracks() (via SongIndex.read_range); no picture -> pairs as audio
(audio_mp4) and gets flag "no-picture"; HEVC -> flag "hevc" and NOTICE_HEVC. Order: sources order,
then folder, then filename. Pairing notices get path "<source path>/<folder/>name".

FACTS (M8) of a file in data/songs/: song_facts.file_facts() over its bytes (read through the index,
SongIndex.read_range) and its paired lyrics file's, so they are what a pack of it would carry. A
rebuild reads only new or changed files: a file whose (folder, filename, kind, rev, lyrics,
lyrics_rev) equal those of a data/songs/ row in the song-catalog.json this build replaces (read
only when data/songs/ holds files; unreadable -> no reuse) reuses that row's facts when it has a
content_hash and its facts are well-formed; anything else is read. A file that cannot be read
during the build (gone, changed) gets no facts, so it is read again next time.
Pack files never read their bytes here: their facts come from the manifest (PACK MANIFEST).

PLAYS FIRST (Rae, 28 Nov; the "last chosen copy" part lives in the browser): among a song's copies,
  not broken (health != "broken")  ->  audio/video before MIDI  ->  songbook in the library's
  plays_first order (songbooks.py), then any other  ->  has lyrics (audio: paired lyrics; MIDI: lyric_lines > 0, unknown
  counts as having none; video: always, the words are in the picture)  ->  lowest number (no number last)  ->  files order.

PACK MANIFEST (karaeoke-pack.json at a pack's top level; optional; tools/pack.py writes it, see its
docstring for the whole shape):
  {"format": 1, "id": str, "title": str, "version": str, "songbook": str (optional), …,
   "files": [{"filename": str, "length_s": float, "lyric_lines": int,
              "health": "ok" | "check" | "broken", "content_hash": str, …}]}
  Only "format", "songbook", "files", and these four facts per row are read here; other keys
  ("kind", "lyrics", "language", …) are ignored. A row may carry "folder" (a zip made by hand with
  sub-folders); pack.py writes none. Facts are joined by (folder, filename); an unreadable or
  malformed manifest -> one "problem".
  "songbook" (M8) is the source of the pack's UNTAGGED files: a packed "My songs" file
  (tools/pack.py my-songs writes "MY") keeps source "MY". A songbook tag in a filename still wins.
  A string that is one of the library's songbooks is that songbook ("" or absent: none). Any
  other string is not malformed: the pack's untagged files have none, and the pack gets ONE "note"
  (NOTICE_UNKNOWN_SONGBOOK) at its source path. A value that is not a string is malformed.
  "answers" (M9: how many rows the pack's karaeoke-answers.csv holds) is one of the keys ignored
  here; the answers themselves are read from that file (REVIEW ANSWERS).

SONGBOOKS: build() reads songbooks.load(data_dir) once. A songbooks.json that cannot be used is one
"problem" at path "songbooks.json" (NOTICE_BAD_SONGBOOKS), in both phases, and the build goes on
with songbooks.BUILTIN (only MY and MIDI). changed() also compares the catalog's "songbooks" entry.

REVIEW ANSWERS (M9): the rows song_groups.group() gets are library_answers(): the answers every
pack carries (karaeoke-answers.csv at its top level, written by tools/pack.py) merged with
data/review-answers.csv when there is one (your own later fixes: its row wins over a pack's with
the same Answer id; new ids are added). build() reads them once, before phase 1, with its own
index; a pack's malformed answers (or a data file that cannot be read) -> one problem at that
file's path, NOTICE_BAD_ANSWERS, in both phases, and the build goes on without those rows.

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

import csv
import datetime
import io
import json
import math
import os
import re
import tempfile

import song_facts
import song_groups
import song_index
import songbooks as songbooks_mod
from song_files import MP4_FAMILY, NOTICE_HEVC, mp4_tracks, norm_name, pair_files, parse_name
from songbooks import NOTICE_BAD_SONGBOOKS

CATALOG_NAME = "song-catalog.json"
ANSWERS_NAME = "review-answers.csv"
FORMAT = 1
NOTICE_BAD_MANIFEST = "the pack's song list cannot be read; facts left out"
NOTICE_BAD_ANSWERS = "the review answers cannot be read; not used for grouping"   # M9
NOTICE_UNKNOWN_SONGBOOK = ("the pack's songbook {tag} is not one of this library's songbooks; "
                           "its untagged files have none")
# M9: a pack's karaeoke-answers.csv must have these columns (tools/pack.py writes the review file's
# whole header); without one the pack's answers are malformed (library_answers).
PACK_ANSWER_COLUMNS = (song_groups.ANSWER_ID, "Keyed by", "Files A", "Files B")

# ---------------------------------------------------------------- private constants

_PHASE_TEXT = {1: "Reading files…", 2: "Grouping songs…"}
_PROGRESS_EVERY = 2000                      # phase 1 reports about every this many index entries
_FACTS_PROGRESS_EVERY = 100                 # … and every this many data/songs/ files it reads (M8)
_HEALTH = ("ok", "check", "broken")
_DIGIT_RUN = re.compile(r"([0-9]+)")


def library_answers(index, data_dir: str, report=None) -> list:
    """The review answers the library carries, as song_groups.read_review_answers() rows (plus
    "id": the "Answer id" cell): every pack's karaeoke-answers.csv (song_index.PACK_ANSWERS), then
    data_dir/review-answers.csv when present; ONE row per Answer id — the data file's row wins
    over a pack's, among packs the first in the index's winning order wins; rows without an id are
    all kept; the result ordered by Answer id (natural order: RA00002 < RA00010), rows without an
    id after them in the order read. Unreadable or malformed answers are a "problem" notice
    through report(notice) (when given), never an exception. Grouping with these rows reproduces
    the review exactly.
    (M9, lane B.) `index` is a scanned song_index.SongIndex, read in place
    (SongIndex.read_answers). Inside one file the first row of an id counts. A pack's answers are
    read whole or not at all: bytes that cannot be read, text that is not UTF-8, a CSV the csv
    module cannot read, or a header without PACK_ANSWER_COLUMNS -> one notice at
    "<pack path>/karaeoke-answers.csv" and none of that pack's rows. The data file is your own and
    may be shorter (ADDING-SONGS.md: no "Answer id" column at all is fine); only one that cannot be
    read is a notice, at "review-answers.csv". Notices: {"level": "problem", "path": str,
    "text": NOTICE_BAD_ANSWERS}."""
    def problem(path):
        if report is not None:
            report(_notice("problem", path, NOTICE_BAD_ANSWERS))

    packs = []                              # each pack's rows, in the index's winning order
    for i, row in enumerate(index.sources):
        try:
            raw = index.read_answers(i)
            if raw is not None:
                packs.append(_pack_answers(raw))
        except (OSError, ValueError, IndexError, csv.Error):
            problem(row["path"] + "/" + song_index.PACK_ANSWERS)
    own = []
    path = os.path.join(os.path.abspath(data_dir), ANSWERS_NAME)
    if os.path.isfile(path):
        try:
            own = song_groups.read_review_answers(path)
        except (OSError, ValueError, csv.Error):
            problem(ANSWERS_NAME)
    by_id = {}
    for rows in [own] + packs:              # who wins an id: the data file, then the packs in order
        for r in rows:
            if r.get("id"):
                by_id.setdefault(r["id"], r)
    loose = [r for rows in packs + [own] for r in rows if not r.get("id")]   # the order read
    return sorted(by_id.values(), key=lambda r: _natural(r["id"])) + loose


def _pack_answers(raw: bytes) -> list:
    """A pack's karaeoke-answers.csv bytes -> song_groups.parse_review_answers() rows; ValueError
    (or csv.Error) when it is not UTF-8 or its header lacks one of PACK_ANSWER_COLUMNS."""
    text = raw.decode("utf-8-sig")
    header = next(csv.reader(io.StringIO(text, newline="")), None)
    missing = [c for c in PACK_ANSWER_COLUMNS if header is None or c not in header]
    if missing:
        raise ValueError("pack answers without the column(s) %s" % ", ".join(missing))
    return song_groups.parse_review_answers(text)


def _natural(answer_id: str) -> tuple:
    """Natural order of Answer ids: digit runs compare as numbers (RA00002 < RA9 < RA00010), the
    text itself breaks a tie (RA2 / RA02)."""
    parts = _DIGIT_RUN.split(answer_id)
    # A digit run compares as a number WITHOUT int() (which refuses over 4,300 digits on
    # Python 3.11+): without leading zeros, the longer run is the bigger number.
    key = []
    for i, p in enumerate(parts):
        if i % 2:
            q = p.lstrip("0")
            key.append((len(q), q))
        else:
            key.append(p)
    return tuple(key), answer_id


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

    own = any(row["path"] == song_index.SONGS_DIR and row["files"] for row in index.sources)
    cache = _previous_facts(path) if own else {}        # the facts of data/songs/ files, by file
    # The answers first, like the manifests, before any read below can make the index re-scan a
    # pack; their notices are the library's, so both phases list them.
    answer_notices = []
    answers = library_answers(index, data_dir, answer_notices.append)
    sb, reason = songbooks_mod.load(data_dir)       # once: both phases and the manifests use it
    if reason is not None:
        answer_notices.append(_notice("problem", songbooks_mod.FILE_NAME,
                                      NOTICE_BAD_SONGBOOKS.format(reason=reason)))
    sources, files, notices = _read_files(index, report, sb, cache=cache)
    if answer_notices:
        notices = sorted(notices + answer_notices, key=lambda n: (n["path"], n["text"], n["level"]))
    doc = _document(built, 1, sb, sources, files, None, None, notices)
    _write_atomic(path, doc)
    if not phase2:
        return doc

    report(2, 0, len(files))                # the phase-1 file is on disk from here on
    songs, artists = _group(data_dir, files, report, answers=answers, songbooks=sb)
    doc = _document(built, 2, sb, sources, files, songs, artists, notices)
    _write_atomic(path, doc)
    report.finish(2)
    return doc


def plays_first(files: list, copies: list, songbooks) -> int:
    """The copy (an index into files, one of copies) that plays first by PLAYS FIRST above.
    `songbooks` is the library's songbooks.Songbooks (its plays_first order)."""
    if not copies:
        raise ValueError("a song with no copies")
    return min(copies, key=lambda c: _plays_first_rank(files[c], songbooks) + (c,))


def ranked_copies(files: list, copies: list, songbooks) -> list:
    """copies (indexes into files) in PLAYS FIRST order: the first plays first (= plays_first()),
    the song sheet lists the rest in this order (M7)."""
    return sorted(copies, key=lambda c: _plays_first_rank(files[c], songbooks) + (c,))


def changed(catalog: dict, index, songbooks=None) -> bool:
    """True when the library on disk differs from what the catalog was built from: any source
    added, removed, with another digest, or in another winning order (compare SongIndex.sources
    with catalog["sources"], both in winning order). The order counts because a pack made newer
    (rewritten, touched) wins every name it shares with an older pack, and a pack's digest does
    not hold its modified time. With `songbooks` (the library's songbooks.Songbooks) the catalog's
    "songbooks" entry must also equal songbooks.catalog_entry(songbooks)."""
    try:
        old = [(row["path"], row["digest"]) for row in catalog["sources"]]
    except (TypeError, KeyError):
        return True                         # not a catalog this module wrote
    if songbooks is not None and catalog.get("songbooks") != songbooks_mod.catalog_entry(songbooks):
        return True
    return old != [(row["path"], row["digest"]) for row in index.sources]


# ---------------------------------------------------------------- phase 1: the files


def _read_files(index, report, songbooks, cache=None) -> tuple:
    """(sources, files, notices) of a scanned index, per the FILES rules above. `songbooks` is the
    library's songbooks.Songbooks. `cache` is _previous_facts() (FACTS); None or {} reads every
    data/songs/ file."""
    sources = index.sources
    entries = index.entries()
    notices = list(index.notices)
    facts, pack_books = {}, {}
    # Manifests first, before any read below can make the index re-scan a pack.
    for i, row in enumerate(sources):
        try:
            doc = index.read_manifest(i)
            if doc is not None:
                facts[i] = _manifest_facts(doc)
                pack_books[i], unknown = _manifest_songbook(doc, songbooks)
                if unknown is not None:
                    notices.append(_notice("note", row["path"],
                                           NOTICE_UNKNOWN_SONGBOOK.format(tag=unknown)))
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

        def read_one(k, base=start):        # the k-th file of this folder read for its facts
            if k % _FACTS_PROGRESS_EVERY == 0:
                report(1, base + k, total)

        files.extend(_folder_files(index, sources, entries[start:end], facts.get(first.source),
                                   notices, songbooks,
                                   songbook=pack_books.get(first.source, ""), cache=cache, read_one=read_one))
        start = end
        if start >= next_report:
            report(1, start, total)
            next_report = start + _PROGRESS_EVERY
    report(1, total, total)
    notices.sort(key=lambda n: (n["path"], n["text"], n["level"]))
    return sources, files, notices


def _folder_files(index, sources, group, facts, notices, songbooks, *, songbook="", cache=None,
                  read_one=None) -> list:
    """The "files" rows of one folder of one source (`group`: its entries, sorted by filename).
    Appends that folder's pairing and HEVC notices to `notices`. `facts`: the pack manifest's
    (_manifest_facts) or None; `songbooks`: the library's songbooks.Songbooks; `songbook`: the
    manifest's (the source of untagged pack files);
    `cache`: _previous_facts(), for data/songs/ files (FACTS); read_one(k) is called after the
    k-th file whose facts were read from its bytes (progress: a big folder takes seconds)."""
    src = group[0].source
    folder = group[0].folder
    src_path = sources[src]["path"]
    own = src_path == song_index.SONGS_DIR
    untagged = "MY" if own else songbook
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
    read = 0
    for song in songs:
        name = song["filename"]
        entry = by_name[name]
        parsed = parse_name(name, songbooks)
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
        if own:
            found, was_read = _own_facts(index, entry, by_name.get(song["lyrics"]), song["kind"], cache)
            rec.update(found)
            if was_read and read_one is not None:
                read += 1
                read_one(read)
        elif facts:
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


def entry_reader(index, entry):
    """read(offset, length) -> bytes over an index entry's real bytes, as song_facts.file_facts()
    takes it: a stored entry (every data/songs/ file) is read in place by range; a deflated pack
    entry is inflated once (SongIndex.inflate: INFLATE_CAP, CRC-32). Raises as those do."""
    if entry.stored:
        def read(offset, length):
            return index.read_range(entry, offset, length)
        return read
    data = index.inflate(entry)

    def read_inflated(offset, length):
        return data[offset:offset + length]
    return read_inflated


def _own_facts(index, entry, lyrics, kind, cache) -> tuple:
    """(facts, read from the bytes) of one data/songs/ file (FACTS): the previous catalog's when
    it is unchanged, else song_facts.file_facts() over its bytes; {} when it cannot be read now."""
    key = _cache_key(entry.folder, entry.filename, kind, entry.rev,
                     lyrics.filename if lyrics is not None else None,
                     lyrics.rev if lyrics is not None else None)
    if cache:
        hit = cache.get(key)
        if hit is not None:
            return dict(hit), False
    try:
        read = entry_reader(index, entry)
        if lyrics is None:
            return song_facts.file_facts(read, entry.size, kind, entry.filename), True
        return song_facts.file_facts(read, entry.size, kind, entry.filename,
                                     lyrics_read=entry_reader(index, lyrics),
                                     lyrics_size=lyrics.size, lyrics_name=lyrics.filename), True
    except (OSError, ValueError):           # gone or changed since the scan: no facts this time
        return {}, True


def _cache_key(folder, filename, kind, rev, lyrics, lyrics_rev) -> tuple:
    return (folder, filename, kind, rev, lyrics, lyrics_rev)


def _previous_facts(path) -> dict:
    """{_cache_key(...): facts} of the data/songs/ rows of the catalog at `path` that carry a
    content_hash and well-formed facts (FACTS); {} when it is missing or not a catalog."""
    try:
        with open(path, "rb") as fh:
            doc = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or type(doc.get("format")) is not int:
        return {}
    sources, rows = doc.get("sources"), doc.get("files")
    if not isinstance(sources, list) or not isinstance(rows, list):
        return {}
    own = {i for i, s in enumerate(sources)
           if isinstance(s, dict) and s.get("path") == song_index.SONGS_DIR}
    out = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("from")) is not int or row["from"] not in own:
            continue
        if not isinstance(row.get("content_hash"), str):
            continue
        key = _cache_key(row.get("folder", ""), row.get("filename"), row.get("kind"),
                         row.get("rev"), row.get("lyrics"), row.get("lyrics_rev"))
        if not all(isinstance(v, str) for v in key[:4]) \
                or not all(v is None or isinstance(v, str) for v in key[4:]):
            continue
        try:
            out[key] = _facts_of(row)
        except ValueError:
            continue
    return out


def _manifest_songbook(doc, songbooks) -> tuple:
    """(songbook, unknown): the manifest's "songbook" (the source of the pack's untagged files) and
    the string it named that is not one of the library's songbooks (else None). "" or absent ->
    ("", None); a songbook of the library -> (it, None); any other string -> ("", that string).
    ValueError when it is not a string (see PACK MANIFEST above)."""
    songbook = doc.get("songbook", "")
    if not isinstance(songbook, str):
        raise ValueError("manifest songbook %r" % (songbook,))
    if not songbook or songbook in songbooks.tags:
        return songbook, None
    return "", songbook


def _manifest_facts(doc) -> dict:
    """{(folder key, filename key): {fact: value}} from a parsed manifest; ValueError when it is
    malformed (see "Filled in" above; a "songbook" that is not a string too)."""
    fmt = doc.get("format")
    if type(fmt) is not int or fmt != FORMAT:
        raise ValueError("manifest format %r" % (fmt,))
    if not isinstance(doc.get("songbook", ""), str):
        raise ValueError("manifest songbook %r" % (doc.get("songbook"),))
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
        out.setdefault((_key(folder), _key(filename)), _facts_of(row))
    return out


def _facts_of(row) -> dict:
    """The four facts a row carries, in FACT order, checked (see "Filled in" above); ValueError
    when one has the wrong type or value."""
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
    return found


# ---------------------------------------------------------------- phase 2: songs and artists


def _group(data_dir, files, report, answers=None, songbooks=None) -> tuple:
    """(songs, artists) from song_groups.group() over `files`; sets each file's "song".
    answers: the review answers to group with, used exactly as given (nothing is read); None reads
    the library's own: library_answers(song_index.SongIndex(data_dir).scan(), data_dir), its
    notices dropped (build() reads them once, with its own index, and keeps the notices).
    songbooks: the library's songbooks.Songbooks; None reads songbooks.load(data_dir)."""
    if songbooks is None:
        songbooks = songbooks_mod.load(data_dir)[0]
    if answers is None:
        answers = library_answers(song_index.SongIndex(data_dir).scan(), data_dir)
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
                               progress=lambda done, total, text="": report(2, done, total),
                               songbooks=songbooks)
    songs = []
    for s_i, found in enumerate(result["songs"]):
        song = {k: v for k, v in found.items() if k != "anchor"}
        song["copies"] = ranked_copies(files, song["copies"], songbooks)
        song["plays_first"] = song["copies"][0]
        for c in song["copies"]:
            files[c]["song"] = s_i
        songs.append(song)
    return songs, list(result["artists"])


_KIND_RANK = {"midi": 0, "audio": 1, "video": 2}


def _plays_first_rank(f, songbooks) -> tuple:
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
            songbooks.plays_rank(f.get("source")),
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


def _document(built, phase, songbooks, sources, files, songs, artists, notices) -> dict:
    return {"format": FORMAT, "built": built, "phase": phase,
            "songbooks": songbooks_mod.catalog_entry(songbooks), "sources": sources,
            "files": files, "songs": songs, "artists": artists, "notices": notices}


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
