"""pack_mysongs.py — my-songs: Pack my songs. Packs the songs of data/songs into a pack, checks
it and moves the originals aside (see pack.py).

Not a command line: tools/pack.py is, and it re-exports these names.
"""

from __future__ import annotations

import datetime
import math
import os
import re
import sys

import song_catalog
import song_facts
import song_index
from song_files import (norm_name)
from pack_build import (MAX_LISTED, R_EMPTY, _HEALTH, _InputError, _VERSION_RE, _checks,
                        _fsync_dir, _library, _n, _of, _read_answers, _songbooks_of, build,
                        default_data_dir)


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


def my_songs(data_dir=None, *, date=None, out_stream=sys.stdout, songbooks=None) -> tuple:
    """PACK MY SONGS: data_dir/songs -> data_dir/song_packs/<date>-my-songs.zip, then the
    originals -> data_dir/.trash/<date>/songs in one rename and an empty songs/ again.
    Returns (exit code, result) — result as GET /api/library/status "pack" shows it:
    {"ok", "pack": file name(s) or None, "songs", "trash": the originals' folder relative to
    data_dir or None, "error", "reasons": [str]}; paths in it are relative to data_dir."""
    data_dir = os.path.abspath(data_dir or default_data_dir())
    if songbooks is None:
        songbooks = _songbooks_of(data_dir)[0]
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
        if not _VERSION_RE.fullmatch(date):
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
    selected, _files, refusals = _checks(lib, None, songbooks)
    if not lib.songs:
        return fail(1, NOTHING_TO_PACK, _reason_lines([c for c in refusals if c[0] != R_EMPTY]))
    if refusals:
        return fail(1, "refused (nothing written, nothing moved)", _reason_lines(refusals))

    # the review answers in the data folder (M9): the pack carries the rows naming its files and
    # every row by names; the file itself is left as it is
    answers = None
    answers_path = os.path.join(data_dir, song_catalog.ANSWERS_NAME)
    if os.path.isfile(answers_path):
        try:
            answers = _read_answers(answers_path)
        except _InputError as exc:
            return fail(1, "%s (nothing written, nothing moved)" % exc)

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
                 result=built, answers=answers, songbooks=songbooks)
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
