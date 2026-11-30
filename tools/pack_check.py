"""pack_check.py — add: the add-songs check, a REPORT of one folder or .zip against the library.
Read only: nothing is written anywhere (see pack.py).

Not a command line: tools/pack.py is, and it re-exports these names.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import zipfile
from collections import Counter

import song_catalog
import song_groups
import song_index
from song_files import (AUDIO_EXTS, MP4_FAMILY, NOTICE_HEVC, mp4_tracks, pair_files,
                        parse_name)
from pack_build import (MANIFEST, MAX_LISTED, _CHUNK, _InputError, _READ_ERRORS, _file_hash,
                        _n, _of, _songbooks_of, _walk, content_hash, default_data_dir)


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


def check(src, data_dir=None, *, max_files=None, songbooks=None) -> dict:
    """ADD (the add-songs check): the REPORT of one folder or .zip against the library in
    data_dir (default_data_dir() when None). Reads only: nothing is written anywhere.
    songbooks: the library's songbooks.Songbooks (None: data_dir's songbooks.json).
    max_files: more files than this in SRC -> InputError (the server's bound).
    Raises InputError when SRC is missing, not a folder or a .zip, or cannot be read."""
    given = os.fspath(src)
    if not given:
        raise _InputError("no SRC given")
    top = os.path.abspath(given)
    data_dir = os.path.abspath(data_dir or default_data_dir())
    if songbooks is None:
        songbooks = _songbooks_of(data_dir)[0]
    if os.path.isdir(top):
        found, problems = _check_folder(top, max_files)
        untagged = "MY"                                 # copied into data/songs/: My songs
    elif os.path.isfile(top) and os.path.splitext(top)[1].lower() == ".zip":
        found, problems, untagged = _check_zip(top, max_files, songbooks)
    elif os.path.exists(top):
        raise _InputError("SRC is not a folder or a .zip: %s" % given)
    else:
        raise _InputError("SRC not found: %s" % given)
    found.sort(key=lambda r: (r["folder"], r["name"]))
    problems.sort(key=lambda p: (p["path"], p["text"]))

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
        p = parse_name(r["name"], songbooks)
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
            # the review answers the library carries (M9): its packs' and data_dir's, as the
            # catalog build reads them
            answers = song_catalog.library_answers(song_index.SongIndex(data_dir).scan(), data_dir)
            songs, artists = song_catalog._group(data_dir, rows, song_catalog._Progress(None),
                                                 answers=answers, songbooks=songbooks)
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
        own, repairs = _describe(r, shown, songbooks)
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


def _check_zip(path: str, limit, songbooks) -> tuple:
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
                if isinstance(doc.get("songbook"), str) and doc["songbook"] in songbooks.tags:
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


def _describe(r, shown, songbooks) -> tuple:
    """(own names {title, artist, version}, repairs [str]) of one new file: song_groups' reading
    of its name step by step (song_groups._build, step 1), then where the song's shown names
    (`shown`, None when not grouped) differ from the file's own."""
    p, source, name = r["parsed"], r["songbook"], r["name"]
    repairs = []
    t = p["name"]
    if (os.path.splitext(name)[1].lower() in AUDIO_EXTS and source in songbooks.audio_title_junk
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


def add(src, data_dir=None, *, as_json=False, out_stream=sys.stdout, songbooks=None) -> int:
    """ADD above, for the command line. Returns the exit code (0 ran, 2 bad SRC)."""
    started = time.perf_counter()
    try:
        report = check(src, data_dir, songbooks=songbooks)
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
