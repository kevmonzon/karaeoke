#!/usr/bin/env python3
"""
check-library-groups.py — does song_groups.group() reproduce the reviewed song + artist groups on
today's library?

A LOCAL check, never run in CI: it needs the real library, the masterlist and the reviewed build.
Read-only: it reads DATA_DIR (default <project>/data; KARAEOKE_DATA_DIR overrides, as the server
does) the way the app does — the song packs in song_packs/ and your own files in songs/ — plus the
three files named below, and writes nothing (not even song-catalog.json).

  1. lists the library as the app's catalog does: song_index.SongIndex(DATA_DIR).scan(), then
     song_catalog's phase-1 file list (_read_files with DATA_DIR's songbooks.json, songbooks.load:
     per-folder pairing, parse_name, the winning
     copy of a name shadowed elsewhere). One entry per song file (an audio song is its audio file;
     its lyrics are not an entry of their own). Prints the sources and the index's notices;
  2. labels each entry with its masterlist row number (joined by filename) and runs group() with
     the review answers (the rows group() gets are the app's rows, only the labels differ). The
     answers are --answers when given; without it (M9) the ones the app uses:
     song_catalog.library_answers() — every pack's karaeoke-answers.csv merged with
     DATA_DIR/review-answers.csv when there is one — and their problems are printed;
  3. compares the result with the reviewed build (--oracle: 2026-11-29-karaeoke-song-groups-*.csv).
     It must be EXACT: the same files per song; per song the same Title, Version, From show and
     Artist (and the other name columns of the Songs sheet); the same song order; the same artist
     names, spellings and order; the same Check sheet. Prints counts and up to 20 examples per
     class of difference;
  4. runs group() again exactly as the app does (song_catalog._group: its labels — MIDI by
     filename, then audio, then video — and its rows) and prints whether that differs from step 2
     and whether the app's label order is the masterlist row order — information only, never a
     failure. Since M4 both should hold: the masterlist rows are kar_raw/ then audio_lyrics/, each
     by filename;
  5. prints the run times.
Exit 0 only when step 3 finds no difference; 1 otherwise; 2 when an input is missing.

--renamed OLD=NEW (repeatable) is for a song file renamed in the library after the reviewed build
(29 Nov 2026: one SBA name held a backslash, which a pack cannot hold). Steps 2-4 count the one file
named NEW under OLD, its name before the rename, with OLD's name fields, so the reviewed build can
still match exactly. A further run then groups the library as it is named now and prints what the
rename changes — information only, never a failure. NEW must be in the library exactly once, OLD
not at all, and both must have the same extension; otherwise nothing runs (exit 2).

Run:
  KARAEOKE_DATA_DIR=/path/to/data python3 tools/check-library-groups.py \\
      [--answers .../2026-11-29-review-answers.csv] \\
      --masterlist .../2026-11-26-karaeoke-masterlist-songs.csv \\
      --oracle .../2026-11-26-karaeoke-masterlist \\
      [--renamed 'OLD NAME.kar=NEW NAME.kar']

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

HERE = os.path.dirname(os.path.abspath(__file__))   # …/tools
ROOT = os.path.dirname(HERE)                         # project root (parent of tools/)
DATA_DIR = os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(ROOT, "data"))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True                       # leave no __pycache__ behind a read-only check

import song_catalog as sc  # noqa: E402
import song_groups as sg  # noqa: E402
import song_index as si  # noqa: E402
import songbooks as sbk  # noqa: E402
from song_files import parse_name  # noqa: E402

ORACLE_STEM = "2026-11-29-karaeoke-song-groups"
MAX_EXAMPLES = 20
# the Songs sheet's name columns, compared per song (the first four are the ones the app shows)
SONG_FIELDS = ("Title", "Version", "From show", "Artist", "Main artists", "Featured artists",
               "Also credited", "Category", "Genre (filename)", "Other title", "Writers",
               "Names shown from")
CHECK_FIELDS = (("Check id", "id"), ("Priority", "priority"), ("Kind", "kind"), ("What I did", "did"),
                ("Question", "ask"), ("Proposal (Y = do this)", "proposal"), ("A", "a"), ("B", "b"),
                ("Evidence", "evidence"), ("Files", "files"))


def read_csv(path: str) -> list:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


# ---------------------------------------------------------------- the library

def _quiet(*_args, **_kw):
    """song_catalog's progress hook, silenced."""


def library_songbooks():
    """The songbooks of DATA_DIR as the app reads them (songbooks.load; BUILTIN when
    songbooks.json cannot be used, as the app does)."""
    return sbk.load(DATA_DIR)[0]


def list_library(index=None):
    """(sources, files, notices): the app's phase-1 catalog of DATA_DIR, read in place (through
    `index`, a scanned song_index.SongIndex of DATA_DIR; a fresh one when None), with the
    songbooks of DATA_DIR."""
    if index is None:
        index = si.SongIndex(DATA_DIR).scan()
    return sc._read_files(index, _quiet, library_songbooks())


def library_answers(index) -> tuple:
    """(answers, problems): the review answers the app groups DATA_DIR with
    (song_catalog.library_answers over `index`) and the notices it found reading them."""
    problems = []
    return sc.library_answers(index, DATA_DIR, problems.append), problems


def parse_renamed(value: str) -> tuple:
    """(old, new) from one --renamed value "OLD=NEW"; ValueError unless it has exactly one "="
    with a name on each side."""
    if value.count("=") != 1:
        raise ValueError("--renamed takes OLD=NEW with exactly one \"=\": %r" % value)
    old, new = value.split("=")
    if not old or not new:
        raise ValueError("--renamed takes OLD=NEW with a name on each side: %r" % value)
    return old, new


def apply_renames(sources: list, files: list, renames: list, songbooks) -> list:
    """Count each renamed file under its name before the rename. For each (old, new) the one
    catalog file named `new` gets `old` back as its filename, and its name fields (code, name,
    artistName, langName, source) as song_catalog._folder_files parses them from `old`. Returns
    the problems, one line each; `files` is changed in place only when there are none.
    `songbooks` is the library's songbooks.Songbooks (library_songbooks())."""
    problems = []
    have = Counter(f["filename"] for f in files)
    olds = Counter(old for old, _ in renames)
    news = Counter(new for _, new in renames)
    for old, new in renames:
        if old == new:
            problems.append("--renamed %r: the old and new names are the same" % old)
        elif have.get(new, 0) != 1:
            problems.append("--renamed %r: the library has %d song files named %r, not 1"
                            % (old, have.get(new, 0), new))
        elif old in have:
            problems.append("--renamed %r: the library still has a song file of that name" % old)
        elif os.path.splitext(old)[1].lower() != os.path.splitext(new)[1].lower():
            problems.append("--renamed %r: the new name %r has another extension" % (old, new))
        elif olds[old] > 1 or news[new] > 1:
            problems.append("--renamed %r=%r: a name is given more than once" % (old, new))
    if problems:
        return problems
    by_name = {f["filename"]: f for f in files}
    for old, new in renames:
        f = by_name[new]
        parsed = parse_name(old, songbooks)
        untagged = "MY" if sources[f["from"]]["path"] == si.SONGS_DIR else ""
        f["filename"] = old
        for key in ("code", "name", "artistName", "langName"):
            f[key] = parsed[key]
        f["source"] = parsed["source"] or untagged
    return problems


def app_group(files: list, answers: list) -> tuple:
    """(rows, result): group() exactly as song_catalog._group() calls it on these catalog files —
    its rows, its labels — with these review answers (handed to _group, so it reads none).
    result is group()'s own return value, "anchor" included."""
    seen = {}
    real = sg.group
    books = library_songbooks()

    def run(rows, _answers, progress=None, *, songbooks):
        seen["rows"] = rows
        seen["result"] = real(rows, answers, songbooks=songbooks)
        return seen["result"]
    sg.group = run                          # song_catalog calls song_groups.group by module
    try:
        sc._group(DATA_DIR, [dict(f) for f in files], _quiet, answers=answers, songbooks=books)
    finally:
        sg.group = real
    return seen["rows"], seen["result"]


def labelled(rows: list, labels: list) -> list:
    out = []
    for r, label in zip(rows, labels):
        r = dict(r)
        r["label"] = label
        out.append(r)
    return out


# ---------------------------------------------------------------- comparable snapshots

def snapshot_result(res: dict, files: list) -> dict:
    """group() output as the Songs / Artists / Check sheets would print it."""
    names = [a["name"] for a in res["artists"]]
    songs = []
    for s in res["songs"]:
        songs.append({
            "files": frozenset(files[i]["filename"] for i in s["copies"]),
            "Title": s["title"], "Version": s["version"], "From show": s["show"], "Artist": s["artist"],
            "Main artists": " | ".join(names[a] for a in s["artists"]),
            "Featured artists": " | ".join(names[a] for a in s["featured"]),
            "Also credited": " | ".join(names[a] for a in s["also"][:6]),
            "Category": s["category"], "Genre (filename)": s["genre"], "Other title": s["other_title"],
            "Writers": s["writers"], "Names shown from": files[s["anchor"]]["filename"]})
    artists = [(a["name"], frozenset(a["spellings"])) for a in res["artists"]]
    checks = [tuple(str(c.get(k, "")) for _, k in CHECK_FIELDS) for c in res["checks"]]
    return {"songs": songs, "artists": artists, "checks": checks}


def snapshot_oracle(folder: str) -> dict:
    """The reviewed build's CSVs as the same snapshot."""
    def path(sheet):
        return os.path.join(folder, "%s-%s.csv" % (ORACLE_STEM, sheet))
    artist_rows = read_csv(path("artists"))
    name_of = {r["Artist id"]: r["Name"] for r in artist_rows}
    spellings = {}
    for r in read_csv(path("spellings")):
        spellings.setdefault(r["Artist id"], set()).add(r["Spelling"])
    files_of = {}
    for r in read_csv(path("files")):
        files_of.setdefault(r["Song id"], set()).add(r["Filename"])

    def names(ids):
        return " | ".join(name_of[a] for a in ids.split(" | ") if a)
    songs = []
    for r in read_csv(path("songs")):
        songs.append({
            "files": frozenset(files_of.get(r["Song id"], ())),
            "Title": r["Title"], "Version": r["Version"], "From show": r["From show"], "Artist": r["Artist"],
            "Main artists": names(r["Main artist ids"]), "Featured artists": names(r["Featured ids"]),
            "Also credited": r["Also credited"], "Category": r["Category"],
            "Genre (filename)": r["Genre (filename)"], "Other title": r["Other title"],
            "Writers": r["Writers"], "Names shown from": r["Names shown from"]})
    artists = [(r["Name"], frozenset(spellings.get(r["Artist id"], ()))) for r in artist_rows]
    checks = [tuple(r[h] for h, _ in CHECK_FIELDS) for r in read_csv(path("check"))]
    return {"songs": songs, "artists": artists, "checks": checks}


# ---------------------------------------------------------------- comparison

def show_files(fs) -> str:
    names = sorted(fs)
    more = " … +%d" % (len(names) - 3) if len(names) > 3 else ""
    return "[" + " | ".join(names[:3]) + more + "]"


def compare(want: dict, got: dict, want_name: str, got_name: str) -> list:
    """[(class, [example lines])] for every class with a difference, in a fixed order."""
    out = []

    def add(cls, examples):
        if examples:
            out.append((cls, examples))

    ws = {s["files"]: s for s in want["songs"]}
    gs = {s["files"]: s for s in got["songs"]}
    got_song_of = {n: s for s in got["songs"] for n in s["files"]}
    only_w = [s for s in want["songs"] if s["files"] not in gs]
    only_g = [s for s in got["songs"] if s["files"] not in ws]
    add("songs only in %s (by their files)" % want_name,
        ["%s – %s %s -> in %s: %s" % (
            s["Artist"], s["Title"], show_files(s["files"]), got_name,
            "; ".join(sorted({"%s – %s (%d files)" % (g["Artist"], g["Title"], len(g["files"]))
                              for g in (got_song_of.get(n) for n in s["files"]) if g})))
         for s in only_w])
    add("songs only in %s (by their files)" % got_name,
        ["%s – %s %s" % (s["Artist"], s["Title"], show_files(s["files"])) for s in only_g])
    for field in SONG_FIELDS:
        add("same files, other %s" % field,
            ["%s: %r vs %r %s" % (want_name, w[field], gs[w["files"]][field], show_files(w["files"]))
             for w in want["songs"] if w["files"] in gs and w[field] != gs[w["files"]][field]])
    if not only_w and not only_g:
        add("songs in another place in the order",
            ["#%d: %s – %s %s" % (i + 1, w["Artist"], w["Title"], show_files(w["files"]))
             for i, (w, g) in enumerate(zip(want["songs"], got["songs"])) if w["files"] != g["files"]])

    wa, ga = dict(want["artists"]), dict(got["artists"])
    add("artists only in %s" % want_name, [n for n, _ in want["artists"] if n not in ga])
    add("artists only in %s" % got_name, [n for n, _ in got["artists"] if n not in wa])
    add("same artist, other spellings",
        ["%s: only in %s %s · only in %s %s" % (n, want_name, sorted(sp - ga[n]), got_name, sorted(ga[n] - sp))
         for n, sp in want["artists"] if n in ga and sp != ga[n]])
    if set(wa) == set(ga):
        add("artists in another place in the order",
            ["#%d: %s vs %s" % (i + 1, w[0], g[0])
             for i, (w, g) in enumerate(zip(want["artists"], got["artists"])) if w[0] != g[0]])

    gc = set(got["checks"])
    wc = set(want["checks"])
    add("Check rows only in %s" % want_name, [" · ".join(c) for c in want["checks"] if c not in gc])
    add("Check rows only in %s" % got_name, [" · ".join(c) for c in got["checks"] if c not in wc])
    return out


def print_diffs(diffs: list):
    for cls, examples in diffs:
        print("  %-58s %d" % (cls + ":", len(examples)))
        for line in examples[:MAX_EXAMPLES]:
            print("      " + line)
        if len(examples) > MAX_EXAMPLES:
            print("      … and %d more" % (len(examples) - MAX_EXAMPLES))


def counts(snap: dict) -> str:
    return "%s songs · %s artists · %d Check rows" % (
        format(len(snap["songs"]), ","), format(len(snap["artists"]), ","), len(snap["checks"]))


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", help="the review answers, keyed by filename (default: the ones the "
                                      "library carries, as the app reads them: song_catalog.library_answers)")
    ap.add_argument("--masterlist", required=True, help="today's masterlist (columns row, filename)")
    ap.add_argument("--oracle", required=True, help="folder holding %s-*.csv" % ORACLE_STEM)
    ap.add_argument("--renamed", action="append", default=[], metavar="OLD=NEW",
                    help="a song file renamed after the reviewed build: count NEW as OLD (repeatable)")
    a = ap.parse_args(argv)
    try:
        renames = [parse_renamed(v) for v in a.renamed]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    for p in (a.answers, a.masterlist):
        if p is not None and not os.path.isfile(p):
            print("missing input: %s" % p, file=sys.stderr)
            return 2
    if not os.path.isdir(a.oracle):
        print("missing input: %s" % a.oracle, file=sys.stderr)
        return 2
    csv.field_size_limit(10 ** 8)            # this process only: masterlist cells can be long
    t_all = time.perf_counter()

    t = time.perf_counter()
    index = si.SongIndex(DATA_DIR).scan()
    sources, catalog_files, notices = list_library(index)
    print("DATA_DIR %s" % DATA_DIR)
    reason = sbk.load(DATA_DIR)[1]
    if reason is not None:
        print(sbk.NOTICE_BAD_SONGBOOKS.format(reason=reason), file=sys.stderr)
    per_source = Counter(f["from"] for f in catalog_files)
    print("library: %s song files from %d sources · read as the app does in %.1f s" % (
        format(len(catalog_files), ","), len(sources), time.perf_counter() - t))
    for i, row in enumerate(sources):
        print("    %-48s %s song files" % (row["path"], format(per_source.get(i, 0), ",")))
    levels = Counter(n["level"] for n in notices)
    print("  notices: %s problems · %s notes" % (format(levels["problem"], ","),
                                                format(levels["note"], ",")))
    for n in [n for n in notices if n["level"] == "problem"][:MAX_EXAMPLES]:
        print("      problem: %s: %s" % (n["path"], n["text"]))
    as_named = [dict(f) for f in catalog_files]   # the library as it is named now, for run 3
    problems = apply_renames(sources, catalog_files, renames, library_songbooks())
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        return 2
    for old, new in renames:
        print("  renamed: %r is counted as %r, its name before the rename" % (new, old))
    files = catalog_files

    t = time.perf_counter()
    row_of = {}
    for r in read_csv(a.masterlist):
        row_of[r["filename"]] = r["row"]
    listed = Counter(f["filename"] for f in files)
    not_in_ml = [n for n in listed if n not in row_of]
    not_listed = [n for n in row_of if n not in listed]
    twice = [n for n, c in listed.items() if c > 1]
    print("masterlist: %s rows · read in %.1f s" % (format(len(row_of), ","), time.perf_counter() - t))
    join = [("library files not in the masterlist", not_in_ml), ("masterlist rows not in the library", not_listed),
            ("filenames listed more than once", twice)]
    if any(x for _, x in join):
        print("the library and the masterlist do not join one to one:")
        print_diffs([(c, x) for c, x in join if x])
        return 1

    t = time.perf_counter()
    if a.answers is not None:
        answers, answer_problems, came_from = sg.read_review_answers(a.answers), [], a.answers
    else:
        answers, answer_problems = library_answers(index)
        own = os.path.isfile(os.path.join(DATA_DIR, sc.ANSWERS_NAME))
        came_from = "the library, as the app reads them (the song packs%s)" % (
            " + " + sc.ANSWERS_NAME if own else "")
    print("answers: %s (%s keyed by files) from %s · read in %.1f s" % (
        format(len(answers), ","), format(sum(1 for x in answers if x["files_a"] is not None), ","),
        came_from, time.perf_counter() - t))
    for n in answer_problems:
        print("      problem: %s: %s" % (n["path"], n["text"]))

    t = time.perf_counter()
    oracle = snapshot_oracle(a.oracle)
    print("oracle: %s · read in %.1f s" % (counts(oracle), time.perf_counter() - t))

    # ---- the app's own run first: its rows (and labels) are what run 1 relabels
    t = time.perf_counter()
    app_rows, res2 = app_group(files, answers)
    t_run2 = time.perf_counter() - t

    # ---- run 1: masterlist row numbers as labels, compared with the reviewed build
    run1_files = labelled(app_rows, [row_of[r["filename"]] for r in app_rows])
    t = time.perf_counter()
    res1 = sg.group(run1_files, answers, songbooks=library_songbooks())
    t_run1 = time.perf_counter() - t
    snap1 = snapshot_result(res1, run1_files)
    print()
    print("run 1, labels = masterlist rows: %s · group() %.1f s" % (counts(snap1), t_run1))
    for line in res1["log"]:
        print("    " + line)
    diffs1 = compare(oracle, snap1, "the oracle", "run 1")
    if diffs1:
        print("  DIFFERENT from the oracle in %d classes:" % len(diffs1))
        print_diffs(diffs1)
    else:
        print("  EXACT: the same %s songs (files, names, order), %s artists (names, spellings, order) "
              "and %d Check rows as the oracle" % (format(len(oracle["songs"]), ","),
                                                   format(len(oracle["artists"]), ","), len(oracle["checks"])))

    # ---- run 2: the app's own labels (song_catalog._group), compared with run 1 (information only)
    snap2 = snapshot_result(res2, app_rows)
    by_app_label = sorted(app_rows, key=lambda r: r["label"])
    rows = [int(row_of[r["filename"]]) for r in by_app_label]
    print()
    print("run 2, the app's own labels (MIDI by filename, then audio, then video): %s · group() %.1f s"
          % (counts(snap2), t_run2))
    print("  (the app's label order %s the masterlist row order%s)" % (
        ("is", ", so both runs read the files in one order") if rows == sorted(rows) else
        ("is not", ": ties between equally common spellings may fall the other way")))
    diffs2 = compare(snap1, snap2, "run 1", "run 2")
    if diffs2:
        print("  DIFFERS from run 1 in %d classes (information only):" % len(diffs2))
        print_diffs(diffs2)
    else:
        print("  identical to run 1: the app shows the reviewed groups")

    # ---- run 3 (only with --renamed): the library as it is named now (information only)
    if renames:
        t = time.perf_counter()
        rows3, res3 = app_group(as_named, answers)
        snap3 = snapshot_result(res3, rows3)
        print()
        print("run 3, the library as named now (the app's own labels, no --renamed): %s · group() %.1f s"
              % (counts(snap3), time.perf_counter() - t))
        diffs3 = compare(snap2, snap3, "run 2", "run 3")
        if diffs3:
            print("  what the rename changes, against run 2 (information only):")
            print_diffs(diffs3)
        else:
            print("  identical to run 2: the rename changes no group")

    print()
    print("total %.1f s · %s" % (time.perf_counter() - t_all, "FAIL" if diffs1 else "OK"))
    return 1 if diffs1 else 0


if __name__ == "__main__":
    sys.exit(main())
