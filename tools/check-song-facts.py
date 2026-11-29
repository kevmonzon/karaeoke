#!/usr/bin/env python3
"""
check-song-facts.py — does song_facts.file_facts() give the masterlist's facts for every song file
of today's library?

A LOCAL check, never run in CI: it needs the real library and the masterlist. Read-only: it reads
DATA_DIR (default <project>/data; KARAEOKE_DATA_DIR overrides, as the server does) the way the app
does — the song packs in song_packs/ and your own files in songs/ — plus the masterlist CSV, and
writes nothing (not even song-catalog.json).

  1. lists the library as the app's catalog does: song_index.SongIndex(DATA_DIR).scan(), then
     song_catalog's phase-1 file list (_read_files with DATA_DIR's songbooks.json, songbooks.load:
     per-folder pairing, the winning copy of a
     name shadowed elsewhere). One entry per song file, with its paired lyrics file;
  2. reads every song file through the index as the catalog does (song_catalog.entry_reader: a
     stored entry by range, a deflated pack entry inflated — so no pack is ever extracted) and
     computes file_facts() with its lyrics file, in --jobs worker processes;
  3. joins the masterlist (columns filename, length_s, lyric_lines, health, content_hash) by
     filename and compares: content_hash, lyric_lines and health EXACT for every file, length_s
     exact (one decimal) for MIDI; an MP3's length_s within 0.5 s (the masterlist read MP3s with
     ffprobe), on at least 99 % of the MP3s. An empty masterlist cell must be a fact left out.
     Prints, per kind (MIDI / MP3 / other) and fact, how many are equal and how many differ, and
     up to 20 examples per kind of difference (every MP3 past 0.5 s is counted and listed up to 20);
  4. prints the run times.
Exit 0 only when every exact fact is equal, the MP3 lengths are within those bounds, every file
could be read and the library and the masterlist join one to one; 1 otherwise; 2 when an input is
missing or --renamed does not fit.

--renamed OLD=NEW (repeatable) is for a song file renamed in the library after the masterlist was
built (29 Nov 2026: `41711 - Mac Man\\001nA - Paraiso - SBA.kar` became
`41711 - Jamir Garcia - Paraiso - SBA.kar`, a backslash a pack cannot hold): the file NEW is compared
with the masterlist row of OLD. NEW must be in the library exactly once, OLD not at all, OLD in the
masterlist and NEW not, and both must have the same extension; otherwise nothing runs (exit 2).

Run:
  KARAEOKE_DATA_DIR=/path/to/data python3 tools/check-song-facts.py \\
      --masterlist .../2026-11-26-karaeoke-masterlist-songs.csv \\
      [--renamed 'OLD NAME.kar=NEW NAME.kar'] [--jobs N]

Stdlib only. Python 3.7+.
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))   # …/tools
ROOT = os.path.dirname(HERE)                         # project root (parent of tools/)
DATA_DIR = os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(ROOT, "data"))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True                       # leave no __pycache__ behind a read-only check

import song_catalog as sc  # noqa: E402
import song_facts as sfa  # noqa: E402
import song_index as si  # noqa: E402
import songbooks as sbk  # noqa: E402

MAX_EXAMPLES = 20
MP3_TOLERANCE = 0.5                                  # seconds
MP3_SHARE = 0.99                                     # of the MP3s within MP3_TOLERANCE
FACTS = ("length_s", "lyric_lines", "health", "content_hash")
CHUNK = 64                                           # files per task sent to a worker


def read_csv(path: str) -> list:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _quiet(*_args, **_kw):
    """song_catalog's progress hook, silenced."""


def parse_renamed(value: str) -> tuple:
    """(old, new) from one --renamed value "OLD=NEW"; ValueError unless it has exactly one "="
    with a name on each side."""
    if value.count("=") != 1:
        raise ValueError("--renamed takes OLD=NEW with exactly one \"=\": %r" % value)
    old, new = value.split("=")
    if not old or not new:
        raise ValueError("--renamed takes OLD=NEW with a name on each side: %r" % value)
    return old, new


def check_renames(renames: list, library: Counter, masterlist) -> list:
    """The problems with the --renamed pairs (one line each); [] when they fit."""
    problems = []
    olds = Counter(old for old, _ in renames)
    news = Counter(new for _, new in renames)
    for old, new in renames:
        if old == new:
            problems.append("--renamed %r: the old and new names are the same" % old)
        elif library.get(new, 0) != 1:
            problems.append("--renamed %r: the library has %d song files named %r, not 1"
                            % (old, library.get(new, 0), new))
        elif old in library:
            problems.append("--renamed %r: the library still has a song file of that name" % old)
        elif old not in masterlist:
            problems.append("--renamed %r: no masterlist row of that name" % old)
        elif new in masterlist:
            problems.append("--renamed %r: the masterlist already has a row named %r" % (old, new))
        elif os.path.splitext(old)[1].lower() != os.path.splitext(new)[1].lower():
            problems.append("--renamed %r: the new name %r has another extension" % (old, new))
        elif olds[old] > 1 or news[new] > 1:
            problems.append("--renamed %r=%r: a name is given more than once" % (old, new))
    return problems


# ---------------------------------------------------------------- the workers

_INDEX = None


def _start_worker(data_dir: str) -> None:
    global _INDEX
    _INDEX = si.SongIndex(data_dir).scan()


def _entry(index, name: str, source: int, folder: str):
    """The index's winning entry for `name`, which must be the one the catalog listed."""
    e = index.lookup(name)
    if e is None or e.source != source or e.folder != folder or e.filename != name:
        raise LookupError("not the catalog's entry: %r" % name)
    return e


def facts_of(index, task) -> tuple:
    """(i, facts or None, error or None) of one catalog file, read through `index`."""
    i, kind, name, source, folder, lyrics = task
    try:
        e = _entry(index, name, source, folder)
        read = sc.entry_reader(index, e)
        if lyrics is None:
            return i, sfa.file_facts(read, e.size, kind, name), None
        le = _entry(index, lyrics, source, folder)
        return i, sfa.file_facts(read, e.size, kind, name, lyrics_read=sc.entry_reader(index, le),
                                 lyrics_size=le.size, lyrics_name=lyrics), None
    except (OSError, ValueError, LookupError) as exc:
        return i, None, "%s: %s" % (type(exc).__name__, exc)


def _work(tasks: list) -> list:
    return [facts_of(_INDEX, t) for t in tasks]


def compute(files: list, jobs: int, index=None) -> list:
    """[(facts or None, error or None)] for every catalog file, in files order."""
    tasks = [(i, f["kind"], f["filename"], f["from"], f.get("folder", ""), f.get("lyrics"))
             for i, f in enumerate(files)]
    out = [None] * len(tasks)
    chunks = [tasks[k:k + CHUNK] for k in range(0, len(tasks), CHUNK)]
    if jobs <= 1:
        index = index or si.SongIndex(DATA_DIR).scan()
        results = (facts_of(index, t) for t in tasks)
    else:
        pool = ProcessPoolExecutor(jobs, initializer=_start_worker, initargs=(DATA_DIR,))
        results = (r for batch in pool.map(_work, chunks) for r in batch)
    done = 0
    for i, facts, error in results:
        out[i] = (facts, error)
        done += 1
        if done % 20000 == 0:
            print("  … %s / %s files" % (format(done, ","), format(len(tasks), ",")), flush=True)
    if jobs > 1:
        pool.shutdown()
    return out


# ---------------------------------------------------------------- comparison


def want_of(row: dict) -> dict:
    """The masterlist's facts of one row, as file_facts() would hold them (an empty cell: left
    out); a cell that does not parse is kept as its text, so it differs."""
    out = {}
    for key in FACTS:
        text = (row.get(key) or "").strip()
        if not text:
            continue
        if key == "length_s":
            try:
                out[key] = float(text)
            except ValueError:
                out[key] = text
        elif key == "lyric_lines":
            try:
                out[key] = int(text)
            except ValueError:
                out[key] = text
        else:
            out[key] = text
    return out


def kind_of(f: dict) -> str:
    if f["kind"] == "midi":
        return "MIDI"
    return "MP3" if f["filename"].lower().endswith(".mp3") else "other"


def compare(files, computed, masterlist, renames) -> tuple:
    """(table, diffs, mp3_far, join): table {(kind, fact): [equal, differ]}; diffs [(class,
    [example lines])]; mp3_far: MP3s whose length is past MP3_TOLERANCE; join: [(class, names)]."""
    old_of = {new: old for old, new in renames}
    table, diffs, mp3 = {}, {}, {"total": 0, "exact": 0, "within": 0, "far": []}
    listed = set()
    unreadable = []
    for f, (got, error) in zip(files, computed):
        name = old_of.get(f["filename"], f["filename"])
        listed.add(name)
        row = masterlist.get(name)
        if row is None:
            continue
        if got is None:
            unreadable.append("%s: %s" % (f["filename"], error))
            continue
        want = want_of(row)
        kind = kind_of(f)
        for fact in FACTS:
            w, g = want.get(fact), got.get(fact)
            if kind == "MP3" and fact == "length_s":
                mp3["total"] += 1
                if w is not None and g is not None and not isinstance(w, str):
                    if abs(w - g) <= MP3_TOLERANCE + 1e-9:
                        mp3["within"] += 1
                        mp3["exact"] += w == g
                        ok = True
                    else:
                        mp3["far"].append("%s: masterlist %s s, file_facts %s s (%+.1f)"
                                          % (f["filename"], w, g, g - w))
                        ok = False
                else:
                    ok = w is None and g is None
                    if ok:
                        mp3["within"] += 1
                        mp3["exact"] += 1
                    else:
                        mp3["far"].append("%s: masterlist %r, file_facts %r" % (f["filename"], w, g))
            else:
                ok = w == g             # length_s: both rounded to one decimal, so exact
                if not ok:
                    diffs.setdefault("%s %s" % (kind, fact), []).append(
                        "%s: masterlist %r, file_facts %r" % (f["filename"], w, g))
            counts = table.setdefault((kind, fact), [0, 0])
            counts[0 if ok else 1] += 1
    join = [("library files not in the masterlist",
             sorted(f["filename"] for f in files if old_of.get(f["filename"], f["filename"]) not in masterlist)),
            ("masterlist rows not in the library", sorted(n for n in masterlist if n not in listed)),
            ("library files that could not be read", unreadable)]
    return table, sorted(diffs.items()), mp3, [(c, x) for c, x in join if x]


def print_classes(classes) -> None:
    for cls, examples in classes:
        print("  %-52s %s" % (cls + ":", format(len(examples), ",")))
        for line in examples[:MAX_EXAMPLES]:
            print("      " + line)
        if len(examples) > MAX_EXAMPLES:
            print("      … and %s more" % format(len(examples) - MAX_EXAMPLES, ","))


# ---------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--masterlist", required=True,
                    help="the masterlist CSV (columns filename, length_s, lyric_lines, health, content_hash)")
    ap.add_argument("--renamed", action="append", default=[], metavar="OLD=NEW",
                    help="a song file renamed after the masterlist: compare NEW with OLD's row (repeatable)")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                    help="worker processes (default: the CPU count; 1 runs in this process)")
    a = ap.parse_args(argv)
    try:
        renames = [parse_renamed(v) for v in a.renamed]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not os.path.isfile(a.masterlist):
        print("missing input: %s" % a.masterlist, file=sys.stderr)
        return 2
    if a.jobs < 1:
        print("--jobs must be at least 1", file=sys.stderr)
        return 2
    csv.field_size_limit(10 ** 8)            # this process only: masterlist cells can be long
    t_all = time.perf_counter()

    t = time.perf_counter()
    index = si.SongIndex(DATA_DIR).scan()
    books, reason = sbk.load(DATA_DIR)
    sources, files, notices = sc._read_files(index, _quiet, books)
    print("DATA_DIR %s" % DATA_DIR)
    if reason is not None:
        print(sbk.NOTICE_BAD_SONGBOOKS.format(reason=reason), file=sys.stderr)
    per_source = Counter(f["from"] for f in files)
    print("library: %s song files from %d sources · read as the app does in %.1f s" % (
        format(len(files), ","), len(sources), time.perf_counter() - t))
    for i, row in enumerate(sources):
        print("    %-48s %s song files" % (row["path"], format(per_source.get(i, 0), ",")))
    kinds = Counter(kind_of(f) for f in files)
    print("  kinds: " + " · ".join("%s %s" % (format(n, ","), k) for k, n in sorted(kinds.items())))

    t = time.perf_counter()
    masterlist = {}
    for r in read_csv(a.masterlist):
        masterlist.setdefault(r["filename"], r)
    print("masterlist: %s rows · read in %.1f s" % (format(len(masterlist), ","), time.perf_counter() - t))
    problems = check_renames(renames, Counter(f["filename"] for f in files), masterlist)
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        return 2
    for old, new in renames:
        print("  renamed: %r is compared with the masterlist row of %r" % (new, old))

    t = time.perf_counter()
    computed = compute(files, a.jobs, index)
    t_facts = time.perf_counter() - t
    print("facts: %s files read and computed in %.1f s (%d process%s)" % (
        format(len(files), ","), t_facts, a.jobs, "" if a.jobs == 1 else "es"))

    table, diffs, mp3, join = compare(files, computed, masterlist, renames)
    print()
    print("  %-26s %12s %10s" % ("kind / fact", "equal", "differ"))
    for (kind, fact), (eq, ne) in sorted(table.items(), key=lambda kv: (["MIDI", "MP3", "other"].index(kv[0][0]),
                                                                         FACTS.index(kv[0][1]))):
        label = "%s %s" % (kind, fact) + (" (±%.1f s)" % MP3_TOLERANCE if (kind, fact) == ("MP3", "length_s") else "")
        print("  %-26s %12s %10s" % (label, format(eq, ","), format(ne, ",")))
    share = mp3["within"] / mp3["total"] if mp3["total"] else 1.0
    if mp3["total"]:
        print("  MP3 length_s: %s of %s within %.1f s (%.2f %%), %s exactly equal at one decimal" % (
            format(mp3["within"], ","), format(mp3["total"], ","), MP3_TOLERANCE, 100 * share,
            format(mp3["exact"], ",")))
    classes = list(diffs)
    if mp3["far"]:
        classes.append(("MP3 length_s past %.1f s" % MP3_TOLERANCE, mp3["far"]))
    if classes:
        print()
        print("differences:")
        print_classes(classes)
    if join:
        print()
        print("the library and the masterlist do not join one to one:")
        print_classes(join)
    ok = not diffs and not join and share >= MP3_SHARE
    print()
    print("total %.1f s · %s" % (time.perf_counter() - t_all, "OK" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
