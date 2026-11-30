"""pack_build.py — the machinery the pack.py subcommands share: reading a source library,
the facts and review answers a pack carries, the part plan, writing zips, checking them (the
verify rules) and the build, verify and export subcommands themselves.

Not a command line: tools/pack.py is, and it re-exports these names.
"""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import zipfile
import zlib
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import song_catalog  # noqa: E402
import song_groups  # noqa: E402
import song_index  # noqa: E402
import songbooks as songbooks_mod  # noqa: E402
from song_files import (MP4_FAMILY, IGNORE_NAMES, mp4_tracks, norm_name, pair_files,  # noqa: E402
                        parse_name)


MANIFEST = "karaeoke-pack.json"       # == song_index.PACK_MANIFEST
ANSWERS = song_index.PACK_ANSWERS     # "karaeoke-answers.csv" (M9): the review answers a pack carries
ANSWER_COLUMNS = ("Answer id", "Keyed by", "Files A", "Files B")   # an answers CSV must have these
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
R_ANSWERS_TOO_BIG = "answers larger than the library reads (song_index.INFLATE_CAP)"
# add-answers refusals (M9)
R_SAME_FOLDER = "the output folder is the zip's own folder (--force replaces the zip there)"
R_SAME_OUTPUT = "zips with the same name (they would be one output)"
R_BAD_PACK = "zips that cannot be read"
R_NO_LIST = "zips without a song list that can be read (add-answers adds to karaeoke-pack.json)"
R_CANNOT_CHECK = "entries that cannot be checked (encrypted, or neither stored nor deflated)"

# ---------------------------------------------------------------- private constants

_CHUNK = 1 << 20
_DATE_MIN = (1980, 1, 1, 0, 0, 0)
_DATE_MAX = (2107, 12, 31, 23, 59, 58)
_ZIP64_LIMIT = (1 << 31) - 1          # == zipfile.ZIP64_LIMIT
_LOCAL, _CENTRAL, _END = 30, 46, 22   # fixed parts of a local header, a central record, the end
_ZIP64_END = 56 + 20                  # zip64 end record + its locator
_HEALTH = ("ok", "check", "broken")
_VERSION_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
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


def _picked(name: str, songbook, songbooks) -> bool:
    return songbook is None or parse_name(name, songbooks)["source"] == songbook


def _songbooks_of(data_dir=None):
    """(Songbooks, reason) of data_dir/songbooks.json (the default data folder when None)."""
    return songbooks_mod.load(os.path.abspath(data_dir or default_data_dir()))


def _tags_text(songbooks) -> str:
    """The library's tags as an error lists them, in number_order."""
    return ", ".join(songbooks.number_order)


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
                        if _skipped(name) or name in (MANIFEST, ANSWERS) \
                                or not de.is_file(follow_symlinks=False):
                            continue
                        st = de.stat(follow_symlinks=False)
                    except OSError:
                        continue                # vanished while walking
                    add(folder, name, de.path, st)
                stack.extend(reversed(subs))
        elif os.path.isfile(top):
            folder, name = os.path.split(top)
            if _skipped(name) or name in (MANIFEST, ANSWERS):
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


def _checks(lib: _Library, songbook, songbooks) -> tuple:
    """(selected songs, pack files {path: _File}, refusal classes [(reason, [lines])])."""
    selected = [s for s in lib.songs if _picked(s["filename"], songbook, songbooks)]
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

    unused = [p for p in lib.problems if _picked(p["file"].name, songbook, songbooks)]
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
        try:
            return int(raw)
        except ValueError:      # more digits than int() reads (Python 3.11+)
            return None
    if col == "health":
        return raw if raw in _HEALTH else None
    return raw                                  # language_guess, content_hash: any text


# ---------------------------------------------------------------- the review answers (M9)


class _Answers:
    """A review-answers CSV kept as its own text (see ANSWERS): the header record and each row's
    record exactly as written, so a pack carries its rows byte for byte, in file order."""

    def __init__(self, path, bom: str, header: str, records, keys):
        self.path = path
        self.bom = bom                  # "﻿" or ""
        self.header = header            # the header record's text, its line end included
        self.records = records          # [text] one per row
        self.keys = keys                # per row: None (by names) | frozenset(norm_name of its files)
        self.sizes = [len(r.encode("utf-8")) for r in records]
        # carried by every pack: the rows by names, and the rows by files that name no file
        self.always = [i for i, k in enumerate(keys) if not k]
        self.base = len((bom + header).encode("utf-8")) + sum(self.sizes[i] for i in self.always)
        self.by_name = {}               # norm_name -> [row]: the rows by files that name it
        for i, k in enumerate(keys):
            for n in k or ():
                self.by_name.setdefault(n, []).append(i)

    def naming(self, names) -> set:
        """The rows by files that name one of `names` (norm_name keys)."""
        out = set()
        for n in names:
            out.update(self.by_name.get(n, ()))
        return out

    def select(self, names) -> list:
        """The rows a pack holding files of these names (norm_name keys) carries, in file order:
        every row by names, every row by files naming one of them, and every row by files that
        names no file at all (Files A and Files B both empty)."""
        return sorted(set(self.always) | self.naming(names))

    def text(self, rows) -> bytes:
        """karaeoke-answers.csv of these rows: the source's BOM and header, then the rows."""
        return (self.bom + self.header + "".join(self.records[i] for i in rows)).encode("utf-8")

    def split(self, rows) -> tuple:
        """(rows by names, rows by files) among `rows`."""
        by_names = sum(1 for i in rows if self.keys[i] is None)
        return by_names, len(rows) - by_names


def _parse_answers(data: bytes) -> tuple:
    """(BOM, header text, header cells, [(record text, cells)]) of a review-answers CSV. The
    records are cut from the text itself, line ends and quoting as written; a blank line is not
    a row (csv.DictReader skips it too). ValueError when the bytes are not UTF-8 or not CSV, or
    the header lacks one of ANSWER_COLUMNS."""
    text = data.decode("utf-8")                 # UnicodeDecodeError is a ValueError
    bom = ""
    if text.startswith("﻿"):
        bom, text = "﻿", text[1:]
    taken = []

    def lines():
        for line in io.StringIO(text, newline=""):
            taken.append(line)
            yield line

    header, header_cells, records = "", None, []
    old_limit = csv.field_size_limit()
    csv.field_size_limit(max(old_limit, 1 << 30))   # a cell may list hundreds of filenames
    try:
        for cells in csv.reader(lines()):
            raw = "".join(taken)
            del taken[:]
            if header_cells is None:
                header, header_cells = raw, cells
            elif cells:
                records.append((raw, cells))
    except csv.Error as exc:
        raise ValueError("not CSV (%s)" % exc)
    finally:
        csv.field_size_limit(old_limit)
    missing = [c for c in ANSWER_COLUMNS if c not in (header_cells or ())]
    if missing:
        raise ValueError("no %s column" % ", ".join('"%s"' % c for c in missing))
    return bom, header, header_cells, records


def _answers_of(data: bytes, path) -> _Answers:
    """An _Answers from a review-answers CSV's bytes (ValueError as _parse_answers). A row is by
    files when its "Keyed by" is "files" (song_groups.read_review_answers' rule); its files are
    the names in "Files A" and "Files B" (song_groups.ANSWERS_SEP between them)."""
    bom, header, cells, records = _parse_answers(data)
    col = {name: i for i, name in enumerate(cells)}         # a name twice: the last (DictReader)

    def cell(row, name):
        i = col[name]
        return row[i] if i < len(row) else ""

    keys = []
    for _raw, row in records:
        if cell(row, "Keyed by").strip() == "files":
            files = song_groups._split_cell(cell(row, "Files A")) \
                + song_groups._split_cell(cell(row, "Files B"))
            keys.append(frozenset(norm_name(n) for n in files))
        else:
            keys.append(None)
    return _Answers(path, bom, header, [r for r, _ in records], keys)


def _read_answers(path) -> _Answers:
    """The review-answers CSV at `path` (see BUILD --answers). Raises _InputError when it cannot
    be read or lacks one of ANSWER_COLUMNS."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise _InputError("the review answers cannot be read: %s (%s)" % (path, exc.strerror or exc))
    try:
        return _answers_of(data, path)
    except ValueError as exc:
        raise _InputError("the review answers cannot be read: %s (%s)" % (path, exc))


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

    __slots__ = ("key", "songs", "files", "rows", "rows_len", "size", "answer_rows")

    def __init__(self, key, songs, answers=None):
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
        # the answer rows by files naming one of its files (M9)
        self.answer_rows = frozenset(answers.naming({norm_name(f.name) for f in self.files})
                                     if answers is not None else ())


def _row_len(row) -> int:
    probe = dict(row)
    probe["content_hash"] = _PLACEHOLDER_HASH
    return len(json.dumps(probe, ensure_ascii=False, separators=(",", ":"))
               .encode("utf-8", "surrogatepass"))


class _Part:
    def __init__(self, header_len: int, big: bool, answers=None):
        self.header_len = header_len
        self.big = big
        self.answers = answers              # an _Answers (build --answers) or None
        self.units = []
        self.entries = 1 if answers is None else 2      # the manifest (and the answers)
        self.rows = 0
        self.rows_len = 0
        self.fixed = 0                      # song entries whose size is exact
        self.pending = []                   # deflated files counted at their bound
        self.pending_bytes = 0
        self.size = 0                       # files' sizes before compression
        self.answer_rows = set()            # answer rows by files its units name
        self.answers_len = answers.base if answers is not None else 0   # karaeoke-answers.csv

    def cost(self, unit=None) -> int:
        """The zip's bytes (an upper bound while files are pending), with `unit` added at its
        files' sizes before compression."""
        rows, rows_len, body = self.rows, self.rows_len, self.fixed + self.pending_bytes
        answers_len = self.answers_len
        if unit is not None:
            rows += len(unit.rows)
            rows_len += unit.rows_len
            body += sum(_entry_bytes(_name_bytes(f.name), f.size, f.size, self.big)
                        for f in unit.files)
            if self.answers is not None:
                answers_len += sum(self.answers.sizes[i] for i in unit.answer_rows
                                   if i not in self.answer_rows)
        manifest_len = self.header_len + rows_len + max(rows - 1, 0)
        manifest = _entry_bytes(len(MANIFEST), manifest_len, _deflate_bound(manifest_len), self.big)
        if self.answers is not None:
            manifest += _entry_bytes(len(ANSWERS), answers_len, _deflate_bound(answers_len), self.big)
        return manifest + body + _END + (_ZIP64_END if self.big else 0)

    def add(self, unit) -> None:
        self.units.append(unit)
        self.entries += len(unit.files)
        self.rows += len(unit.rows)
        self.rows_len += unit.rows_len
        self.size += unit.size
        if self.answers is not None:
            new = unit.answer_rows - self.answer_rows
            self.answers_len += sum(self.answers.sizes[i] for i in new)
            self.answer_rows |= new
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


def _plan(units, split: int, header_len: int, answers=None) -> tuple:
    """(parts, too big, too many) — see BUILD Parts and "Filled in"."""
    big = split > _ZIP64_LIMIT
    parts, too_big, too_many = [], [], []
    cur = _Part(header_len, big, answers)
    for unit in units:
        if _Part(header_len, big, answers).entries + len(unit.files) > MAX_ENTRIES:
            too_many.append(unit)
            continue
        if _Part(header_len, big, answers).cost(unit) > split:
            too_big.append(unit)
            continue
        if cur.units:
            full = cur.entries + len(unit.files) > MAX_ENTRIES
            if not full and cur.cost(unit) > split:
                cur.settle()
                full = cur.cost(unit) > split
            if full:
                parts.append(cur)
                cur = _Part(header_len, big, answers)
        cur.add(unit)
    if cur.units:
        parts.append(cur)
    return parts, too_big, too_many


# ---------------------------------------------------------------- build: writing


def _manifest_doc(meta: dict, part: int, parts: int, rows, answers=None) -> dict:
    """answers: the rows of the part's karaeoke-answers.csv, None when it carries none (M9)."""
    doc = {"format": FORMAT, "id": meta["id"], "title": meta["title"], "version": meta["version"]}
    if meta["songbook"]:
        doc["songbook"] = meta["songbook"]
    doc["part"] = part
    if parts > 1:
        doc["parts"] = parts
    doc["made_by"] = MADE_BY
    if answers is not None:
        doc["answers"] = answers
    doc["files"] = list(rows)
    return doc


def _with_answers(doc: dict, answers) -> dict:
    """An existing song list with its "answers" set to `answers` (None: left out) — after
    "made_by", else before "files", else last — and every other key as it was, in its order."""
    out = {}
    placed = answers is None
    for key, value in doc.items():
        if key == "answers":
            continue
        if key == "files" and not placed and "made_by" not in doc:
            out["answers"] = answers
            placed = True
        out[key] = value
        if key == "made_by" and not placed:
            out["answers"] = answers
            placed = True
    if not placed:
        out["answers"] = answers
    return out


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
                created: list, answers=None) -> None:
    """Write one part at `tmp`; `tmp` joins `created` once this run has made it (so a temp file
    another run holds is never removed by this one). answers: karaeoke-answers.csv's bytes, written
    right after the manifest (None: no answers entry)."""
    with open(tmp, "wb" if force else "xb") as raw:
        created.append(tmp)
        with zipfile.ZipFile(raw, "w", allowZip64=True) as zf:
            with zf.open(_zipinfo(MANIFEST, version_time, True, len(manifest)), "w") as dst:
                dst.write(manifest)
            if answers is not None:
                with zf.open(_zipinfo(ANSWERS, version_time, True, len(answers)), "w") as dst:
                    dst.write(answers)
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
          pack_songbook=None, result=None, answers=None, songbooks=None) -> int:
    """BUILD above. Returns the exit code.
    songbooks      the library's songbooks.Songbooks (None: DATA_DIR/songbooks.json as read now).
    pack_songbook  (M8, my-songs) the manifest's "songbook" without selecting by it: every song of
                   SRC is packed and untagged ones read as this songbook (song_catalog, C2).
    answers        (M9) a review-answers CSV path (--answers), or an _Answers already read.
    result         a dict filled in for callers that need more than the code: "refusals"
                   [(reason, [lines])], "error" (a failure's text or None), "finals" (the paths
                   written), "songs" (songs selected), "answers" (answer rows per part written)."""
    started = time.perf_counter()
    if result is None:
        result = {}
    result.update(refusals=[], error=None, finals=[], songs=0, answers=[])
    if songbooks is None:
        songbooks = _songbooks_of()[0]
    try:
        out_path, meta = _build_args(sources, out, songbook, pack_id, title, version, split,
                                     songbooks)
        if pack_songbook is not None:
            if pack_songbook not in songbooks.tags:
                raise _InputError("the pack songbook must be one of %s" % _tags_text(songbooks))
            meta["songbook"] = pack_songbook
        table = answers if isinstance(answers, _Answers) or answers is None \
            else _read_answers(answers)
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

    selected, pack_files, refusals = _checks(lib, songbook, songbooks)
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
        units = sorted((_Unit(k, v, table) for k, v in by_stem.items()),
                       key=lambda u: (u.files[0].name, u.key))
        most = max(999999, len(table.records)) if table is not None else None
        header_len = len(_encode(_manifest_doc(meta, 999999, 999999, [], answers=most)))
        try:
            parts, too_big, too_many = _plan(units, split, header_len, table)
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
    # the answer rows of each part (M9): every row by names, the rows by files naming its files
    part_rows = [table.select({norm_name(f.name) for f in part.files()}) if table is not None
                 else [] for part in parts]
    part_answers = [table.text(rows) if rows else None for rows in part_rows]

    names = [out_name] if len(parts) <= 1 else ["%s-%d%s" % (stem, i + 1, ext)
                                                for i in range(len(parts))]
    finals = [os.path.join(out_dir, n) for n in names]
    temps = [os.path.join(out_dir, "." + n + ".part") for n in names]
    too_big_answers = ["%s: %s bytes" % (n, _n(len(a))) for n, a in zip(names, part_answers)
                       if a is not None and len(a) > song_index.INFLATE_CAP]
    if too_big_answers:
        refusals.append((R_ANSWERS_TOO_BIG, too_big_answers))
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
    if table is not None:
        by_names, by_files = table.split(range(len(table.records)))
        print("  answers %s: %s (%s by names · %s by files)" % (
            os.fspath(table.path), _of(len(table.records), "row"), _n(by_names), _n(by_files)),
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
        for name, part, rows in zip(names, parts, part_rows):
            print("    %s  %s · %s · %s bytes before compression · at most %s bytes%s"
                  % (name, _of(len(part.songs()), "song"), _of(_entries(part, rows), "entry"),
                     _n(part.size), _n(part.cost()), _answers_note(table, rows)), file=out_stream)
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
    moved = []              # parts already renamed into place
    renamed = False
    try:
        done = [0, len(pack_files)]
        for i, part in enumerate(parts):
            rows = sorted((s["row"] for s in part.songs()), key=lambda r: r["filename"])
            manifest = _encode(_manifest_doc(meta, i + 1, len(parts), rows,
                                             answers=len(part_rows[i]) if part_rows[i] else None))
            _write_part(temps[i], manifest, version_time, part.files(), force, done, created,
                        answers=part_answers[i])
        classes, stats = _check_zips(list(zip(names, temps)), by_name, expected)
        classes += _check_answers_written(list(zip(names, temps)), part_answers)
        if classes:
            print("FAILED (nothing written): the written zips differ from their files:",
                  file=out_stream)
            _print_classes(out_stream, classes)
            result["refusals"] = classes
            result["error"] = "the written pack differs from its files (nothing written)"
            return 1
        for tmp, final in zip(temps, finals):
            os.replace(tmp, final)
            moved.append(final)
        renamed = True
        _fsync_dir(out_dir or os.curdir)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
        print("FAILED (nothing written): %s" % exc, file=out_stream)
        result["error"] = "%s (nothing written)" % exc
        return 1
    finally:
        if not renamed:
            for tmp in created + moved:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ---- the report, part 2: what was written
    print("  parts (split %s bytes · %s entries):" % (_n(split), _n(MAX_ENTRIES)), file=out_stream)
    zipped = 0
    for name, final, part, rows in zip(names, finals, parts, part_rows):
        size = os.path.getsize(final)
        zipped += size
        print("    %s  %s · %s · %s bytes%s" % (
            name, _of(len(part.songs()), "song"), _of(_entries(part, rows), "entry"), _n(size),
            _answers_note(table, rows)), file=out_stream)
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
    result["answers"] = [len(rows) for rows in part_rows]
    return 0


def _entries(part, rows) -> int:
    """The entries a part's zip holds: the manifest, its files, and its answers when it has rows."""
    return 1 + len(part.files()) + (1 if rows else 0)


def _answers_note(table, rows) -> str:
    """" · 925 answers (922 by names · 3 by files)" for a part's line ("" without --answers)."""
    if table is None:
        return ""
    by_names, by_files = table.split(rows)
    return " · %s (%s by names · %s by files)" % (_of(len(rows), "answer"), _n(by_names),
                                                 _n(by_files))


def _print_warnings(out, warnings: dict) -> None:
    if warnings:
        print("  warnings:", file=out)
        _print_classes(out, sorted(warnings.items()), indent="    ")


def _date_time_from_version(version: str) -> tuple:
    y, m, d = (int(x) for x in version.split("-"))
    t = (y, m, d, 0, 0, 0)
    return max(_DATE_MIN, min(_DATE_MAX, t))


def _build_args(sources, out, songbook, pack_id, title, version, split, songbooks) -> tuple:
    """(absolute out path, manifest meta). Raises _InputError for bad usage or a missing input."""
    if not sources:
        raise _InputError("no SRC given")
    if songbook is not None and songbook not in songbooks.tags:
        raise _InputError("--songbook must be one of %s" % _tags_text(songbooks))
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
    if not _VERSION_RE.fullmatch(version):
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
    {(folder, filename): info}, manifest info or None, folder entries [name], sub-folder names,
    answers info or None) of one zip, paired per folder as song_catalog pairs a pack. The
    manifest and karaeoke-answers.csv are never songs (the first top-level one of each counts)."""
    entries, manifest, answers, dirs, nested = {}, None, None, [], []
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
        if not folder and filename == ANSWERS:
            if answers is None:
                answers = info
            continue
        if _skipped(filename) or filename in (MANIFEST, ANSWERS):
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
    return songs, problems, entries, manifest, dirs, nested, answers


def _answer_rows_in(zf, info) -> int:
    """The rows of a karaeoke-answers.csv entry; ValueError (or a zip error) when it cannot be
    read, passes song_index.INFLATE_CAP, or is not a review-answers CSV (_parse_answers)."""
    if info.file_size > song_index.INFLATE_CAP:
        raise ValueError("larger than %s bytes" % _n(song_index.INFLATE_CAP))
    return len(_parse_answers(zf.read(info))[3])


def _answers_problem(zf, info, doc) -> str:
    """Why a zip's answers are malformed ("" when they are not): the entry (`info`, None when the
    zip has none) cannot be read or is not a review-answers CSV, or the song list's "answers"
    (doc: the parsed song list, None when it cannot be read) is not its number of rows."""
    rows = 0
    if info is not None:
        try:
            rows = _answer_rows_in(zf, info)
        except _READ_ERRORS + (RecursionError,) as exc:
            return "%s: %s" % (ANSWERS, exc)
    if doc is None:
        return ""
    declared = doc.get("answers")
    if declared is None:
        if info is None:
            return ""
        return "%s has %s; the song list gives no \"answers\"" % (ANSWERS, _of(rows, "row"))
    if type(declared) is not int or declared < 0:
        return "the song list's \"answers\" is not a count: %r" % (declared,)
    if declared != rows:
        return "the song list says %s; %s" % (
            _of(declared, "answer"),
            "%s has %s" % (ANSWERS, _of(rows, "row")) if info is not None else "there is no " + ANSWERS)
    return ""


def _check_answers_written(zips, wanted) -> list:
    """[(title, [lines])]: the zips [(label, path)] whose karaeoke-answers.csv is not exactly the
    bytes meant (wanted: bytes or None — no entry — per zip). Build's check before the rename."""
    lines = []
    for (label, path), want in zip(zips, wanted):
        try:
            with zipfile.ZipFile(path) as zf:
                infos = [i for i in zf.infolist() if song_index._entry_name(i) == ANSWERS]
                got = zf.read(infos[0]) if infos else None
        except _READ_ERRORS as exc:
            lines.append("%s: %s" % (label, exc))
            continue
        if got != want:
            lines.append("%s: %s" % (label, "no %s" % ANSWERS if got is None else
                                     "%s is not the rows chosen" % ANSWERS))
    return [(V_ANSWERS_WRITTEN, lines)] if lines else []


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
        except (OSError, zipfile.BadZipFile, ValueError, EOFError, NotImplementedError) as exc:
            add(V_BAD_ZIP, "%s: %s" % (label, exc))
            continue
        with zf:
            infos = zf.infolist()
            src = song_index.SongIndex._pack_source(song_index.PACK_DIR + "/" + label, path, st, infos)
            for n in src.notices:
                if n["level"] == "problem":
                    add(V_INDEX, "%s: %s" % (n["path"], n["text"]))
            songs, problems, entries, manifest, dirs, nested, answers = _zip_songs(zf, infos)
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
            rows = doc = None
            if manifest is None:
                add(V_NO_MANIFEST, label)
            else:
                try:
                    doc = json.loads(zf.read(manifest).decode("utf-8-sig"))
                    if not isinstance(doc, dict):
                        raise ValueError("not a JSON object")
                    song_catalog._manifest_facts(doc)
                    rows = doc.get("files", [])
                except (ValueError, zipfile.BadZipFile, zlib.error, RuntimeError, OSError,
                        NotImplementedError, EOFError, RecursionError) as exc:
                    add(V_BAD_MANIFEST, "%s: %s" % (label, exc))
                    doc = None
            # the review answers (M9): never songs, but they must be readable and counted
            why = _answers_problem(zf, answers, doc)
            if why:
                add(V_BAD_ANSWERS, "%s: %s" % (label, why))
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
V_BAD_ANSWERS = "review answers that cannot be read or are miscounted"
V_ANSWERS_WRITTEN = "review answers written differently from the rows chosen"
_V_ORDER = (V_BAD_ZIP, V_INDEX, V_FOLDERS, V_TWICE, V_NO_FILE, V_TWO_FILES, V_BYTES, V_ENTRY,
            V_SRC_UNREADABLE, V_PAIRING, V_NO_MANIFEST, V_BAD_MANIFEST, V_MANIFEST_TWICE,
            V_MANIFEST_EXTRA, V_MANIFEST_MISSING, V_MANIFEST_PAIRING, V_HASH, V_BAD_ANSWERS,
            V_TWO_ZIPS, V_NOT_PACKED, V_PACKED_TWICE, V_SRC_PAIRING, V_NOT_SELECTED)


def verify(zips, against, *, songbook=None, out_stream=sys.stdout, songbooks=None) -> int:
    """VERIFY above. Returns the exit code. songbooks: the library's songbooks.Songbooks (None:
    DATA_DIR/songbooks.json as read now)."""
    started = time.perf_counter()
    if songbooks is None:
        songbooks = _songbooks_of()[0]
    try:
        if songbook is not None and songbook not in songbooks.tags:
            raise _InputError("--songbook must be one of %s" % _tags_text(songbooks))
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
                for s in lib.songs if _picked(s["filename"], songbook, songbooks)]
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


def export(zips, out, *, force=False, out_stream=sys.stdout, songbooks=None) -> int:
    """EXPORT above. Returns the exit code. songbooks: the library's songbooks.Songbooks (None:
    DATA_DIR/songbooks.json as read now)."""
    started = time.perf_counter()
    if songbooks is None:
        songbooks = _songbooks_of()[0]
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
        except (OSError, zipfile.BadZipFile, ValueError, EOFError, NotImplementedError) as exc:
            failed.append("%s: %s" % (z, exc))
            continue
        with zf:
            songs, _problems, _entries, manifest, _dirs, _nested, _answers = \
                _zip_songs(zf, zf.infolist())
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
                except (ValueError, zipfile.BadZipFile, zlib.error, RuntimeError, OSError,
                        NotImplementedError, EOFError, RecursionError) as exc:
                    warnings.append("%s: the song list cannot be read (%s); exported without facts"
                                    % (label, exc))
                    facts = {}
            for s in songs:
                info = s["info"]
                parsed = parse_name(s["filename"], songbooks)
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


_READ_ERRORS = (OSError, ValueError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError,
                NotImplementedError)
