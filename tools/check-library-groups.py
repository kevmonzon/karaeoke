#!/usr/bin/env python3
"""
check-library-groups.py — does song_groups.group() reproduce the reviewed song + artist groups on
today's library?

A LOCAL check, never run in CI: it needs the real library, the masterlist and the reviewed build.
Read-only: it opens DATA_DIR (default <project>/data; KARAEOKE_DATA_DIR overrides, as the builders
do) folders kar_raw/ and audio_lyrics/, the three files named below, and writes nothing.

  1. lists kar_raw/ and audio_lyrics/ by the song_files rules (pair_files + parse_name): one entry
     per song file (an audio song is its audio file; its lyrics are not an entry of their own);
  2. labels each entry with its masterlist row number (joined by filename) and runs group() with
     the review answers;
  3. compares the result with the reviewed build (--oracle: 2026-11-29-karaeoke-song-groups-*.csv).
     It must be EXACT: the same files per song; per song the same Title, Version, From show and
     Artist (and the other name columns of the Songs sheet); the same song order; the same artist
     names, spellings and order; the same Check sheet. Prints counts and up to 20 examples per
     class of difference;
  4. runs group() again with positional labels ("%07d" % position, as the app labels files) and
     prints how that differs from step 2 — information only, never a failure;
  5. prints the run times.
Exit 0 only when step 3 finds no difference; 1 otherwise; 2 when an input is missing.

Run:
  KARAEOKE_DATA_DIR=/path/to/data python3 tools/check-library-groups.py \\
      --answers .../2026-11-29-review-answers.csv \\
      --masterlist .../2026-11-26-karaeoke-masterlist-songs.csv \\
      --oracle .../2026-11-26-karaeoke-masterlist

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

import song_files as sf  # noqa: E402
import song_groups as sg  # noqa: E402

FOLDERS = ("kar_raw", "audio_lyrics")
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

def list_library():
    """(files, folders): group()'s file entries in listing order (folder by folder, filename
    order), labels left blank; folders[i] is entry i's folder."""
    files, folders = [], []
    for folder in FOLDERS:
        d = os.path.join(DATA_DIR, folder)
        if not os.path.isdir(d):
            continue
        names = sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n)))
        songs, _notices = sf.pair_files(names)
        for s in songs:
            entry = {"label": "", "filename": s["filename"]}
            entry.update(sf.parse_name(s["filename"]))
            files.append(entry)
            folders.append(folder)
    return files, folders


def labelled(files: list, labels: list) -> list:
    out = []
    for f, label in zip(files, labels):
        f = dict(f)
        f["label"] = label
        out.append(f)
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

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", required=True, help="the review answers, keyed by filename")
    ap.add_argument("--masterlist", required=True, help="today's masterlist (columns row, filename)")
    ap.add_argument("--oracle", required=True, help="folder holding %s-*.csv" % ORACLE_STEM)
    a = ap.parse_args()
    for p in (a.answers, a.masterlist):
        if not os.path.isfile(p):
            print("missing input: %s" % p, file=sys.stderr)
            return 2
    if not os.path.isdir(a.oracle):
        print("missing input: %s" % a.oracle, file=sys.stderr)
        return 2
    csv.field_size_limit(10 ** 8)            # this process only: masterlist cells can be long
    t_all = time.perf_counter()

    t = time.perf_counter()
    files, folders = list_library()
    print("DATA_DIR %s" % DATA_DIR)
    print("library: %s song files (%s) · listed in %.1f s" % (
        format(len(files), ","), " · ".join("%s %s" % (f, format(n, ",")) for f, n in
                                            sorted(Counter(folders).items())), time.perf_counter() - t))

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
    answers = sg.read_review_answers(a.answers)
    print("answers: %s (%s keyed by files) · read in %.1f s" % (
        format(len(answers), ","), format(sum(1 for x in answers if x["files_a"] is not None), ","),
        time.perf_counter() - t))

    t = time.perf_counter()
    oracle = snapshot_oracle(a.oracle)
    print("oracle: %s · read in %.1f s" % (counts(oracle), time.perf_counter() - t))

    # ---- run 1: masterlist row numbers as labels, compared with the reviewed build
    run1_files = labelled(files, [row_of[f["filename"]] for f in files])
    t = time.perf_counter()
    res1 = sg.group(run1_files, answers)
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

    # ---- run 2: positional labels, compared with run 1 (information only)
    run2_files = labelled(files, ["%07d" % i for i in range(len(files))])
    t = time.perf_counter()
    res2 = sg.group(run2_files, answers)
    t_run2 = time.perf_counter() - t
    snap2 = snapshot_result(res2, run2_files)
    rows = [int(row_of[f["filename"]]) for f in files]
    print()
    print("run 2, labels = positions: %s · group() %.1f s" % (counts(snap2), t_run2))
    print("  (the listing order %s the masterlist row order%s)" % (
        ("is", ", so both runs read the files in one order") if rows == sorted(rows) else
        ("is not", ": ties between equally common spellings may fall the other way")))
    diffs2 = compare(snap1, snap2, "run 1", "run 2")
    if diffs2:
        print("  differs from run 1 in %d classes (information only):" % len(diffs2))
        print_diffs(diffs2)
    else:
        print("  identical to run 1")

    print()
    print("total %.1f s · %s" % (time.perf_counter() - t_all, "FAIL" if diffs1 else "OK"))
    return 1 if diffs1 else 0


if __name__ == "__main__":
    sys.exit(main())
