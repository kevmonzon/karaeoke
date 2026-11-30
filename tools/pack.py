#!/usr/bin/env python3
"""
pack.py — make song packs, check them byte for byte, and list them as a masterlist-style sheet.

  python3 tools/pack.py build SRC [SRC …] --out DIR/NAME.zip [--songbook SB] [--id ID] [--title T]
                        [--version YYYY-MM-DD] [--facts MASTERLIST.csv] [--split BYTES] [--dry-run]
                        [--answers REVIEW-ANSWERS.csv] [--force]
  python3 tools/pack.py verify ZIP [ZIP …] --against SRC [SRC …] [--songbook SB]
  python3 tools/pack.py export ZIP [ZIP …] --out SHEET.csv
  python3 tools/pack.py add SRC [--data DIR] [--json]          (M8: the add-songs check)
  python3 tools/pack.py my-songs [--data DIR] [--date YYYY-MM-DD]   (M8: Pack my songs)
  python3 tools/pack.py add-answers ZIP [ZIP …] --answers REVIEW-ANSWERS.csv --out DIR [--force]
                                                               (M9: answers into existing packs)

A pack is an ordinary .zip that song_index.SongIndex reads in place (data/song_packs/*.zip): the
song files with their names unchanged and no sub-folders, plus one song list, karaeoke-pack.json,
and (M9) the review answers that concern it, karaeoke-answers.csv (see ANSWERS).

BUILD
  * SRC is a folder (walked, sub-folders included) or a single file. Hidden files (a name starting
    with ".") and song_files.IGNORE_NAMES are skipped silently, as song_index skips them.
  * Pairing is decided PER FOLDER, as song_index + song_catalog decide it today (song_files.
    pair_files over the names of one folder). The pack is flat, so the tool also pairs every
    selected name together and REFUSES (exit 1, nothing written) when:
      - two selected files have the same name after song_files.norm_name (they would be one entry);
      - a MIDI song and an audio or video song share a stem (norm_name of the name without its
        extension) — a .mid in one folder and an .mp3 + .lrc in another would be one stem, and
        one pack would swallow or hide one of them;
      - the flat pairing differs from the per-folder pairing in any song or lyrics file;
      - a selected file would not be used (a song_files "problem" notice: lyrics alone, a format
        not supported), or its name is one song_index would skip as unsafe.
    Every refusal is listed (up to 50 names per reason, then a count), not just the first.
  * --songbook SB keeps only songs whose main file's parse_name()["source"] is SB (one of the
    library's songbooks: MY, MIDI, and those of DATA_DIR/songbooks.json — songbooks.py; DATA_DIR is
    KARAEOKE_DATA_DIR, else <project>/data, as serve.py finds it; any other SB exits 2 with the
    tags listed); a song's lyrics file goes with its song. The manifest's "songbook" is SB (omitted without --songbook).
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
   "answers": int (M9: the rows of karaeoke-answers.csv; only when the part carries some),
   "files": [{"filename": str, "kind": "midi" | "audio" | "video", "lyrics": str (audio only, when
              paired), "content_hash": str, "length_s": float, "lyric_lines": int,
              "health": str, "language": str}]}
  One "files" row per SONG (its main file), in filename order; facts present only when known.
  No "folder" key (a pack has no sub-folders). song_catalog._manifest_facts must accept it.
  Defaults: id = the --out stem (no part suffix); title = id; version = today (local date).

VERIFY  (also run by build on each part before the rename)
  For every entry of every ZIP except the manifest and karaeoke-answers.csv (M9: never a song;
  reported when it cannot be read, is not a review-answers CSV with the four columns, or its
  rows are not the song list's "answers" — a count without the entry, the entry without one): the entry name (song_index._entry_name) is a
  file name found in an SRC folder (exact string match, no normalising), and its bytes — read
  through zipfile, so the CRC is checked too — equal that file's bytes. The manifest parses and
  song_catalog._manifest_facts accepts it; its songs are exactly the zip's songs by pair_files.
  song_index.SongIndex over a folder holding the zips gives no "problem" notices. Every song of
  SRC that --songbook selects (all songs without it) is in exactly one ZIP. Prints a summary and
  each difference (up to 50 per kind). Exit 0 only when nothing differs.

EXPORT
  One CSV row per song of each ZIP (UTF-8 with BOM, like the masterlist; the song list and the
  answers are not songs), columns:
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
    plus its headers and its song-list row (and, with --answers, its answers counted at
    deflate's worst case: the part's rows by names or naming no file, plus every row naming one
    of its files). So a part stays under --split, and "larger than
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
    be one of the library's songbooks; --split a positive int.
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

ANSWERS  karaeoke-answers.csv (song_index.PACK_ANSWERS; M9, contract N1)
  * At the top level of a pack, deflated, right after karaeoke-pack.json, dated like it: a
    review-answers CSV (data/review-answers.csv's format: UTF-8, with the columns "Answer id",
    "Keyed by", "Files A", "Files B" among the others) holding the header and the rows of the
    source exactly as written — every column, the BOM when the source has one, each row's
    record cut from the source text with its quoting and line ends — in source order.
  * The rows a pack (each PART of a split pack) carries: every row by names ("Keyed by" is not
    "files", song_groups.read_review_answers' rule), every row by files whose "Files A" and
    "Files B" name no file at all, and every row by files naming at least one song file or
    lyrics file of THAT zip, compared by song_files.norm_name (the cells hold one filename per
    line, song_groups.ANSWERS_SEP; a trailing \r is dropped). No row chosen: no entry.
  * The song list then has "answers": the number of rows, right after "made_by" (song_catalog.
    _manifest_facts ignores the key). Like the song list, the answers are never a song, never
    served, part of the pack's digest. An answers entry past song_index.INFLATE_CAP (the most the
    library reads) is refused (exit 1).
  * build --answers CSV: each part carries its rows. A CSV that cannot be read (missing, not
    UTF-8, not CSV) or lacks one of those four columns: exit 2, nothing written. The build checks
    the written answers against the rows chosen before the rename. A karaeoke-answers.csv in SRC
    is never a song (skipped silently, like karaeoke-pack.json). The report gives the CSV's rows
    (by names, by files) and each part's.

ADD-ANSWERS  (M9, contract N3)
  * For each ZIP, a NEW pack of the same name in DIR (--out): its new song list (the old one,
    keys and values as they were, with "answers" set — or left out when no row is chosen — after
    "made_by", else before "files"), then karaeoke-answers.csv (ANSWERS, the rows that name the
    zip's own songs and lyrics: a split pack is done part by part), then every other entry of
    the old zip in its order, copied as it is: its local header, its raw (compressed) data and
    its data descriptor byte for byte, its central record with the same fields (only the
    offset is new; ZIP64 records as zipfile writes them). Both new entries take the old song
    list's date. An old karaeoke-answers.csv is replaced by the new selection, so the same CSV
    twice changes nothing, and add-answers on a pack built without --answers gives, byte for
    byte, the pack build --answers would have made.
  * Written as build writes: "." + name + ".part" in DIR, fsync-ed, then CHECKED against the old
    zip — every song entry (each entry but the old song list and answers): the same names
    (song_index._entry_name and as written), order, dates, methods, CRC-32, sizes, flags,
    attributes and extra fields, and the same bytes read back through zipfile on both sides
    (so both CRC-32s are checked too); the new song list and answers exactly the bytes meant,
    readable as a pack's, the count right; song_index no problems. Every new pack is written
    and checked before any is renamed (os.replace); any failure removes the temp files and
    leaves no pack (exit 1). The old zips are only read.
  * Refused (exit 1, nothing written, every reason listed): DIR is a zip's own folder (by real
    path) without --force — with --force the zip is replaced there; an output or a temp file
    that exists, without --force; two ZIPs of one name; a zip that cannot be read; no
    karaeoke-pack.json, or one that song_catalog cannot read (a pack's song list is what
    add-answers adds to); encrypted entries or methods other than stored / deflated; answers
    past INFLATE_CAP. Bad usage (no ZIP, a ZIP that is missing or not a .zip, DIR missing, the
    CSV unusable as for build): exit 2.
  * Report: the CSV's rows; per zip its songs, the entries copied, the size before → after, the
    rows carried (by names, by files) and the rows it carried before; the time.

ADD  (M8, the add-songs check; also POST /api/library/check)  — writes NOTHING, anywhere
  * SRC is one folder, walked as data/songs/ is (the BUILD walk: hidden files and folders,
    IGNORE_NAMES and karaeoke-pack.json skipped silently; a link is a problem, never followed), or
    one .zip read by the pack rules (song_index: entry names are names; an unsafe name, an
    encrypted entry, another method, a name twice are problems; the manifest's "songbook" is the
    songbook of untagged songs). Pairing is per folder (pair_files, MP4s looked inside as the
    catalog does). DIR (--data; default KARAEOKE_DATA_DIR, else <project>/data, as serve.py):
    DIR/song-catalog.json and the review answers the library carries (M9: song_catalog.
    library_answers over a scan of DIR — every pack's karaeoke-answers.csv, then
    DIR/review-answers.csv — passed to song_catalog._group as answers=). Untagged songs of a
    folder read as "MY".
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
  * (M9) When DIR/review-answers.csv is there, the pack carries its rows (ANSWERS: those naming
    the pack's files, every row by names, every row naming no file); the file itself is left as
    it is, where it is. Answers that cannot be read: exit 1, nothing written, nothing moved.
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
import os  # noqa: F401  (tests patch pack.os)
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import song_catalog  # noqa: E402,F401  (tests patch pack.song_catalog)
import songbooks as songbooks_mod  # noqa: E402

# Every name other code uses stays reachable as pack.<name>: serve.py and the tests look them up here.
from pack_build import (ANSWERS, ANSWER_COLUMNS, DEFAULT_SPLIT, DEFLATED_EXTS, DEFLATE_LEVEL,
                        EXPORT_COLUMNS, FORMAT, InputError, MADE_BY, MANIFEST, MAX_ENTRIES,
                        MAX_LISTED, PROGRESS_EVERY, R_ANSWERS_TOO_BIG, R_BAD_PACK,
                        R_CANNOT_CHECK, R_EMPTY, R_EXISTS, R_NO_LIST, R_PAIRING, R_SAME_FOLDER,
                        R_SAME_NAME, R_SAME_OUTPUT, R_SHARED_STEM, R_TEMP, R_TOO_BIG,
                        R_TOO_MANY, R_UNREADABLE, R_UNSAFE, R_UNUSED, V_ANSWERS_WRITTEN,
                        V_BAD_ANSWERS, V_BAD_MANIFEST, V_BAD_ZIP, V_BYTES, V_ENTRY, V_FOLDERS,
                        V_HASH, V_INDEX, V_MANIFEST_EXTRA, V_MANIFEST_MISSING,
                        V_MANIFEST_PAIRING, V_MANIFEST_TWICE, V_NOT_PACKED, V_NOT_SELECTED,
                        V_NO_FILE, V_NO_MANIFEST, V_PACKED_TWICE, V_PAIRING, V_SRC_PAIRING,
                        V_SRC_UNREADABLE, V_TWICE, V_TWO_FILES, V_TWO_ZIPS, _InputError,
                        _ZIP64_LIMIT, _answers_of, _check_zips, _copy_into, _fact_value,
                        _file_hash, _library, _parse_answers, _read_facts, _songbooks_of,
                        _write_part, build, content_hash, default_data_dir, export, read_facts,
                        verify)  # noqa: E402,F401
from pack_answers import (A_BYTES, A_FIELDS, A_NEW, _central, _check_copy, _copy_entry,
                          _has_zip64, _same_bytes, _write_answers_copy, add_answers)  # noqa: E402,F401
from pack_check import (NOTE_GROUPING_FAILED, NOTE_NEW_ARTIST, NOTE_NOT_COMPARED,
                        NOTE_NOT_GROUPED, NOTE_SAME_CONTENTS, NOTE_SAME_NAME, PROBLEM_FOLDER,
                        PROBLEM_TWICE, WHY_BAD_CATALOG, WHY_NO_CATALOG, WHY_PHASE_1, add,
                        check)  # noqa: E402,F401
from pack_mysongs import (MY_SONGBOOK, MY_TITLE, NOTHING_TO_PACK, TRASH_DIR, _free_stem,
                          my_songs, songs_to_pack)  # noqa: E402,F401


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
    sub = parser.add_subparsers(dest="command",
                                metavar="build | verify | export | add | add-answers | my-songs")
    b = sub.add_parser("build", help="make a song pack from SRC folders or files")
    b.add_argument("sources", nargs="+", metavar="SRC")
    b.add_argument("--out", required=True, metavar="DIR/NAME.zip")
    b.add_argument("--songbook", metavar="SB")
    b.add_argument("--id", dest="pack_id", metavar="ID")
    b.add_argument("--title", metavar="T")
    b.add_argument("--version", metavar="YYYY-MM-DD")
    b.add_argument("--facts", metavar="MASTERLIST.csv")
    b.add_argument("--answers", metavar="CSV", help="carry these review answers (M9)")
    b.add_argument("--split", type=_positive_int, default=DEFAULT_SPLIT, metavar="BYTES")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--force", action="store_true", help="replace an existing output")
    v = sub.add_parser("verify", help="check zips byte for byte against SRC")
    v.add_argument("zips", nargs="+", metavar="ZIP")
    v.add_argument("--against", nargs="+", required=True, metavar="SRC")
    v.add_argument("--songbook", metavar="SB")
    e = sub.add_parser("export", help="list zips as a masterlist-style CSV")
    e.add_argument("zips", nargs="+", metavar="ZIP")
    e.add_argument("--out", required=True, metavar="SHEET.csv")
    e.add_argument("--force", action="store_true", help="replace an existing sheet")
    c = sub.add_parser("add", help="check a folder or .zip of songs against the library (writes nothing)")
    c.add_argument("source", metavar="SRC")
    c.add_argument("--data", metavar="DIR", help="the data folder (default: as serve.py)")
    c.add_argument("--json", action="store_true", help="print the REPORT as JSON")
    r = sub.add_parser("add-answers", help="copy song packs with the review answers inside "
                                           "(the song entries as they were)")
    r.add_argument("zips", nargs="+", metavar="ZIP")
    r.add_argument("--answers", required=True, metavar="CSV")
    r.add_argument("--out", required=True, metavar="DIR")
    r.add_argument("--force", action="store_true", help="replace an existing output")
    m = sub.add_parser("my-songs", help="pack data/songs/ into one song pack, then move the "
                                        "originals to data/.trash/<date>/")
    m.add_argument("--data", metavar="DIR", help="the data folder (default: as serve.py)")
    m.add_argument("--date", metavar="YYYY-MM-DD")
    try:
        a = parser.parse_args(argv)
    except SystemExit as exc:                   # argparse: --help (0) or bad usage (2)
        return exc.code if isinstance(exc.code, int) else 2
    out = sys.stdout                            # now, not when the functions were defined
    if a.command in ("add", "my-songs", "build", "verify", "export"):
        # the command's songbooks: add and my-songs read --data DIR, every other command the
        # default data folder; a songbooks.json that cannot be used is said once, on stderr
        songbooks, reason = _songbooks_of(getattr(a, "data", None))
        if reason is not None:
            print(songbooks_mod.NOTICE_BAD_SONGBOOKS.format(reason=reason), file=sys.stderr)
    if a.command == "add":
        return add(a.source, a.data, as_json=a.json, out_stream=out, songbooks=songbooks)
    if a.command == "my-songs":
        return my_songs(a.data, date=a.date, out_stream=out, songbooks=songbooks)[0]
    if a.command == "build":
        return build(a.sources, a.out, songbook=a.songbook, pack_id=a.pack_id, title=a.title,
                     version=a.version, facts=a.facts, split=a.split, dry_run=a.dry_run,
                     force=a.force, out_stream=out, answers=a.answers, songbooks=songbooks)
    if a.command == "add-answers":
        return add_answers(a.zips, a.answers, a.out, force=a.force, out_stream=out)
    if a.command == "verify":
        return verify(a.zips, a.against, songbook=a.songbook, out_stream=out, songbooks=songbooks)
    if a.command == "export":
        return export(a.zips, a.out, force=a.force, out_stream=out, songbooks=songbooks)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
