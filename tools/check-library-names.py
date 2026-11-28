#!/usr/bin/env python3
"""
check-library-names.py — does song_files.py read today's library exactly as today's builders do?

A LOCAL check, never run in CI: it needs the real library. It reads DATA_DIR (default
<project>/data; KARAEOKE_DATA_DIR overrides, as the builders do), folders kar_raw/,
audio_lyrics/ and videos/, and never writes anything.

For every file, folder by folder, it compares
  today  the three builders' index functions, run in memory (index_downloads, index_audio,
         index_videos): which files are songs, how each name reads, which lyrics pair up
  new    song_files.parse_name() and song_files.pair_files()
and prints
  * counts per folder
  * mismatches by class, up to 20 examples each
  * expected differences: places where the new PAIRING rules change the outcome on purpose
    (for example a .mid that today's audio builder ignores because an .lrc won, which now
    becomes its own MIDI song with a note) — listed, never counted as mismatches
  * notice counts by text
  * norm_name collisions: two songs anywhere in the library with the same kind + norm_name,
    as future ids will be

Exit 0 only when there are zero mismatches.

Run:  KARAEOKE_DATA_DIR=/path/to/data python3 tools/check-library-names.py

Stdlib only. Python 3.7+.
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import collections
import importlib.util
import os
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))   # …/tools
ROOT = os.path.dirname(HERE)                         # project root (parent of tools/)
DATA_DIR = os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(ROOT, "data"))
sys.path.insert(0, HERE)

import song_files as sf  # noqa: E402
from catalog_common import parse_filename  # noqa: E402

FOLDERS = ("kar_raw", "audio_lyrics", "videos")
FIELDS = ("code", "name", "artistName", "langName", "source")
MAX_EXAMPLES = 20

# Why today's builder did not use a file (the "unused" outcome's reason).
R_IGNORED = "IGNORE_NAMES"
R_FAILURE_LOG = "downloader failure log"
R_FORMAT = "format this folder's builder ignores"
R_NO_CODE = "no dial code"
R_LYRICS_ONLY = "lyrics-only stem"
R_SECOND_AUDIO = "second audio file of a stem"
R_UNPICKED = "sidecar not picked"

NOTICE_NAMES = [n for n in dir(sf) if n.startswith("NOTICE_")]


def _load(modname: str, filename: str):
    """Import a hyphenated builder (build-catalog.py…) without running its main()."""
    spec = importlib.util.spec_from_file_location(modname, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _base(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def _reading(rec: dict) -> dict:
    """Today's record cut down to parse_name's fields (a blank code means no code)."""
    out = {f: rec[f] for f in FIELDS}
    if out["code"] == "":
        out["code"] = None
    return out


def _files(folder_dir: str) -> list:
    if not os.path.isdir(folder_dir):
        return []
    return sorted(n for n in os.listdir(folder_dir) if os.path.isfile(os.path.join(folder_dir, n)))


# ---------------------------------------------------------------- today: the three builders

def today_kar_raw(builder, folder_dir: str, names: list) -> dict:
    """filename -> outcome, from build-catalog.py's index_downloads()."""
    out = {}
    if not os.path.isdir(folder_dir):
        return out
    records, unparsed, _dups = builder.index_downloads(folder_dir, "kar_raw")
    for rec in records:
        out[_base(rec["file"])] = ("song", "midi", _reading(rec), None)
    for fname in unparsed:
        out[fname] = ("unused", R_NO_CODE)
    for fname in names:
        if fname in out:
            continue
        if fname.lower() in builder.IGNORE_NAMES:
            out[fname] = ("unused", R_IGNORED)
        elif fname.startswith("_failures-"):
            out[fname] = ("unused", R_FAILURE_LOG)
        else:
            out[fname] = ("unused", R_FORMAT)
    return out


def today_audio(builder, folder_dir: str, names: list) -> dict:
    """filename -> outcome, from build-audio-catalog.py's index_audio()."""
    out = {}
    if not os.path.isdir(folder_dir):
        return out
    coded, no_code, _dups, lyric_only = builder.index_audio(folder_dir, "audio_lyrics")
    for rec in coded + no_code:
        audio = _base(rec["file"])
        lyrics = _base(rec["lyrics"]) if rec.get("lyrics") else None
        out[audio] = ("song", "audio", _reading(rec), lyrics)
        if lyrics:
            out[lyrics] = ("lyrics", audio)
    lyric_only = set(lyric_only)
    for fname in names:
        if fname in out:
            continue
        stem, ext = os.path.splitext(fname)
        ext = ext.lower()
        if fname.lower() in builder.IGNORE_NAMES:
            out[fname] = ("unused", R_IGNORED)
        elif ext not in builder.AUDIO_EXTS and ext not in builder.LYRIC_EXTS:
            out[fname] = ("unused", R_FORMAT)
        elif stem in lyric_only:
            out[fname] = ("unused", R_LYRICS_ONLY)
        elif ext in builder.AUDIO_EXTS:
            out[fname] = ("unused", R_SECOND_AUDIO)
        else:
            out[fname] = ("unused", R_UNPICKED)
    return out


def today_videos(builder, folder_dir: str, names: list) -> dict:
    """filename -> outcome, from build-video-catalog.py's index_videos()."""
    out = {}
    if not os.path.isdir(folder_dir):
        return out
    coded, no_code, _dups = builder.index_videos(folder_dir, "videos")
    for rec in coded + no_code:
        out[_base(rec["file"])] = ("song", "video", _reading(rec), None)
    for fname in names:
        if fname not in out:
            reason = R_IGNORED if fname.lower() in builder.IGNORE_NAMES else R_FORMAT
            out[fname] = ("unused", reason)
    return out


# ---------------------------------------------------------------- new: song_files

def new_outcomes(names: list):
    """(filename -> outcome, songs, notices) from pair_files() + parse_name()."""
    songs, notices = sf.pair_files(names)
    out = {}
    for s in songs:
        out[s["filename"]] = ("song", s["kind"], sf.parse_name(s["filename"]), s["lyrics"])
    for s in songs:
        if s["lyrics"] and s["lyrics"] not in out:
            out[s["lyrics"]] = ("lyrics", s["filename"])
    for n in notices:
        if n["name"] not in out:
            out[n["name"]] = ("notice", n["level"], n["text"])
    for fname in names:
        if fname not in out:
            out[fname] = ("skipped",)
    return out, songs, notices


def notice_template(text: str) -> str:
    """The NOTICE_* constant a formatted notice text came from."""
    for name in NOTICE_NAMES:
        tpl = getattr(sf, name)
        if "{other}" in tpl:
            head, tail = tpl.split("{other}")
            if text.startswith(head) and text.endswith(tail) and len(text) > len(head) + len(tail):
                return name
        elif text == tpl:
            return name
    return "(unknown notice text)"


# ---------------------------------------------------------------- comparison

def compare(folder: str, today: dict, new: dict, report):
    """Classify every file of one folder as agreement, expected difference or mismatch."""
    for fname in sorted(set(today) | set(new)):
        t = today.get(fname, ("unused", "not seen by today's builder"))
        n = new.get(fname, ("skipped",))
        where = "%s/%s" % (folder, fname)
        hidden = fname.startswith(".")

        if t[0] == "song" and n[0] == "song":
            if t[1] != n[1]:
                ext = os.path.splitext(fname)[1].lower()
                if (folder, ext) in (("audio_lyrics", ".mp4"), ("videos", ".ogg")):
                    report.expected("%s: today %s, now %s (one extension list for every folder)"
                                    % (ext, t[1], n[1]), where)
                else:
                    report.mismatch("kind differs (today %s, now %s)" % (t[1], n[1]), where)
                continue
            diff = [f for f in FIELDS if t[2][f] != n[2][f]]
            if diff:
                detail = ", ".join("%s %r -> %r" % (f, t[2][f], n[2][f]) for f in diff)
                report.mismatch("reading differs: " + "+".join(diff), "%s  (%s)" % (where, detail))
            if t[3] != n[3]:
                report.mismatch("paired lyrics differ", "%s  (today %r, now %r)" % (where, t[3], n[3]))
            continue

        if t[0] == "lyrics":
            if n[0] == "lyrics" and n[1] == t[1]:
                continue
            report.mismatch("today the lyrics of an audio song, now %s" % " ".join(n[:2]), where)
            continue

        if t[0] == "song":
            if n[0] == "skipped" and hidden:
                report.expected("hidden file: today a song, now skipped", where)
            else:
                report.mismatch("today a song, now %s" % n[0], where)
            continue

        # today: unused
        reason = t[1]
        if n[0] == "skipped":
            continue                                    # neither uses it
        if n[0] == "notice":
            report.expected("today ignored silently, now a %s: %s"
                            % (n[1], notice_template(n[2])), where)
            continue
        if reason == R_FORMAT:
            report.expected("a format %s/'s builder ignores: now %s %s"
                            % (folder, n[0], n[1] if n[0] == "song" else ""), where)
            continue
        if n[0] == "song":
            if n[1] == "midi":
                old = parse_filename(fname)
                if old is not None:
                    diff = [f for f in FIELDS if old[f] != n[2][f]]
                    if diff:
                        report.mismatch("reading differs from parse_filename (MIDI not cataloged "
                                        "today): " + "+".join(diff), where)
            if n[1] == "midi" and reason == R_UNPICKED:
                report.expected("a .mid/.kar that lost to a better lyrics file: today ignored, "
                                "now its own MIDI song with a note", where)
            elif n[1] == "midi" and reason == R_LYRICS_ONLY:
                report.expected("a .mid/.kar with no audio: today skipped as lyrics-only, "
                                "now its own MIDI song", where)
            elif n[1] == "audio" and reason == R_SECOND_AUDIO:
                report.expected("a second audio file of one stem: today dropped, now a song "
                                "with a note", where)
            elif reason == R_NO_CODE:
                report.expected("no dial code: today skipped by the MIDI builder, now a song", where)
            else:
                report.mismatch("today unused (%s), now a %s song" % (reason, n[1]), where)
            continue
        report.mismatch("today unused (%s), now %s" % (reason, n[0]), where)


class Report:
    def __init__(self):
        self.mismatches = collections.OrderedDict()
        self.expecteds = collections.OrderedDict()

    @staticmethod
    def _add(table, cls, example):
        entry = table.setdefault(cls, [0, []])
        entry[0] += 1
        if len(entry[1]) < MAX_EXAMPLES:
            entry[1].append(example)

    def mismatch(self, cls, example):
        self._add(self.mismatches, cls, example)

    def expected(self, cls, example):
        self._add(self.expecteds, cls, example)


def print_table(title: str, table) -> None:
    total = sum(count for count, _ in table.values())
    print("\n== %s: %d ==" % (title, total))
    for cls, (count, examples) in table.items():
        print("  %7d  %s" % (count, cls))
        for ex in examples:
            print("             %s" % ascii(ex)[1:-1])


def main() -> int:
    started = time.time()
    builders = {
        "kar_raw": (_load("_build_catalog", "build-catalog.py"), today_kar_raw),
        "audio_lyrics": (_load("_build_audio_catalog", "build-audio-catalog.py"), today_audio),
        "videos": (_load("_build_video_catalog", "build-video-catalog.py"), today_videos),
    }
    print("Library: %s" % DATA_DIR)
    report = Report()
    notice_counts = collections.Counter()
    ids = collections.defaultdict(list)        # (kind, norm_name) -> ["folder/filename"]

    print("\n== Counts per folder ==")
    for folder in FOLDERS:
        folder_dir = os.path.join(DATA_DIR, folder)
        names = _files(folder_dir)
        builder, today_fn = builders[folder]
        today = today_fn(builder, folder_dir, names)
        new, songs, notices = new_outcomes(names)
        compare(folder, today, new, report)

        t_kinds = collections.Counter(o[1] for o in today.values() if o[0] == "song")
        n_kinds = collections.Counter(s["kind"] for s in songs)
        t_lyr = sum(1 for o in today.values() if o[0] == "song" and o[3])
        n_lyr = sum(1 for s in songs if s["lyrics"])
        exts = collections.Counter(os.path.splitext(f)[1].lower() or "(none)" for f in names)
        skipped = sum(1 for o in new.values() if o[0] == "skipped")
        not_nfc = sum(1 for f in names if unicodedata.normalize("NFC", f) != f)
        controls = sum(1 for f in names if any(unicodedata.category(c) == "Cc" for c in f))
        print("  %s/%s" % (folder, "" if os.path.isdir(folder_dir) else "  (missing)"))
        print("    files            %7d  %s" % (len(names), ", ".join(
            "%s %d" % (e, c) for e, c in sorted(exts.items()))))
        print("    today songs      %7d  %s  (with lyrics %d)" % (
            sum(t_kinds.values()), dict(sorted(t_kinds.items())), t_lyr))
        print("    new songs        %7d  %s  (with lyrics %d)" % (
            len(songs), dict(sorted(n_kinds.items())), n_lyr))
        print("    new notices      %7d    skipped (hidden / IGNORE_NAMES) %d" % (len(notices), skipped))
        print("    norm_name changes %6d  (not NFC %d, control characters %d)" % (
            sum(1 for f in names if sf.norm_name(f) != f), not_nfc, controls))

        for n in notices:
            notice_counts[(folder, n["level"], notice_template(n["text"]))] += 1
        for s in songs:
            ids[(s["kind"], sf.norm_name(s["filename"]))].append("%s/%s" % (folder, s["filename"]))

    print_table("Mismatches", report.mismatches)
    print_table("Expected differences (on purpose, not mismatches)", report.expecteds)

    print("\n== Notice counts by text ==")
    if not notice_counts:
        print("  (none)")
    for (folder, level, name), count in sorted(notice_counts.items()):
        print("  %7d  %-12s %-8s %s: %r" % (count, folder, level, name, getattr(sf, name, name)))

    collisions = {k: v for k, v in ids.items() if len(v) > 1}
    by_cause = collections.OrderedDict()
    for (kind, norm), paths in sorted(collisions.items()):
        bases = set(_base(p) for p in paths)
        cause = ("same filename in different folders" if len(bases) == 1
                 else "filenames differ only by normalisation / control characters")
        Report._add(by_cause, "%s (%s)" % (cause, kind), "%s:%s  <-  %s" % (kind, norm, " | ".join(paths)))
    print_table("norm_name collisions (kind + norm_name)", by_cause)

    # Not a collision (the kinds differ), but the case the "never pair across folders" rule is for.
    stems = collections.defaultdict(set)
    for (kind, norm), paths in ids.items():
        for p in paths:
            stems[os.path.splitext(norm)[0]].add((kind, p.split("/", 1)[0]))
    clash = sorted(s for s, ks in stems.items()
                   if {k for k, _ in ks} >= {"midi", "audio"} and len({f for _, f in ks}) > 1)
    print("\n(info) one stem as a MIDI song and an audio song in different folders: %d" % len(clash))
    for s in clash[:5]:
        print("             %s" % ascii(s)[1:-1])

    mismatches = sum(count for count, _ in report.mismatches.values())
    print("\nResult: %d mismatches, %d expected differences, %d collisions  (%.1f s)" % (
        mismatches, sum(c for c, _ in report.expecteds.values()), len(collisions),
        time.time() - started))
    return 0 if mismatches == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
