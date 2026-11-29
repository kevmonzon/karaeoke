#!/usr/bin/env python3
"""
song_groups.py — which files are copies of one song, and which spellings are one artist. From
FILENAMES ONLY, plus Rae's review answers (keyed by filename; song_catalog.library_answers()
gathers them from the song packs' karaeoke-answers.csv and data/review-answers.csv).

A port of the reviewed masterlist grouping (2026-11-28-build-filename-groups-v2.py, the rules Rae
reviewed in eight answer rounds). The rules are unchanged; only the input changes, from masterlist
rows to the catalog's file list. Never reads file contents, tags or any outside source.

The proof (tools/check-library-groups.py, local only): fed today's library with the masterlist row
numbers as labels, group() reproduces 2026-11-29-karaeoke-song-groups-*.csv exactly (51,469 songs,
12,895 artists: same files per song, same shown title / version / artist, same artist names and
spellings). Fed the app's own labels (positions), any difference is listed and explained.

How the port maps the masterlist onto the file list (everything else in the rules is verbatim):
  * a masterlist row is one entry of `files`; inside the rules it is the entry's index.
  * fn_source / fn_artist / fn_title / fn_genre are source / artistName / name / langName.
  * fn_number is the dial number AS WRITTEN in the filename (leading zeros kept): the rules sort
    copies by that text, and "0099" and "99" sort differently from the int.
  * folder == "audio_lyrics" (the only folder of audio files) is "the file is audio" by extension.
  * where the rules ordered by masterlist row (the anchor tie-break, the song order tie-break, and
    the order files are read in, which breaks ties between equally common spellings), they order by
    rank: the label read as an int when it is all ASCII digits, else the position in `files`.
  * answers name files by filename (compared after song_files.norm_name); a name not in `files`
    is dropped before the rules see it, as the rules dropped rows not in the masterlist.
  * artist ids are ints (the rules' "A00001" text sorts the same below 100,000 artists).
  * the sheets' display-only columns (How grouped, Same title other artists, How merged, the Rulings
    results) are not built: the app shows none of them.

Stdlib only, Python 3.7+. Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import csv
import io
import os
import re
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from difflib import SequenceMatcher

import song_files as sf     # a sibling in tools/, imported the way the catalog builders import it

ANSWERS_SEP = "\n"          # several filenames in one review-answers.csv cell, one per line

# review-answers.csv column -> answer key (the reference reader's COLS, without the ignored ones)
ANSWER_COLS = (("Kind", "kind"), ("Read as", "action"), ("A", "a"), ("B", "b"), ("Artist", "artist"),
               ("How", "how"), ("Check id (28 Nov)", "check_id"), ("Your answer", "answer"),
               ("Your note", "note"), ("Proposal", "proposal"), ("From file", "file"))
ANSWER_ID = "Answer id"     # the column that says which answer a row is (answer key "id")
UNKNOWN_ARTIST = "Unknown Artist"
_DIGITS = re.compile(r"[0-9]+")
_STEPS = 8                  # progress() steps of one group() run


def read_review_answers(path: str) -> list:
    """data/review-answers.csv -> answers, in file order: parse_review_answers() of its text (read
    as UTF-8, a BOM dropped). A missing file -> []. A file that cannot be read raises (OSError,
    UnicodeDecodeError, csv.Error); song_catalog.library_answers() turns that into a notice."""
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return parse_review_answers(fh.read())


def parse_review_answers(text: str) -> list:
    """The text of a review-answers CSV (data/review-answers.csv, or a song pack's
    karaeoke-answers.csv: the same header and columns) -> answers, in row order. Pure: no files.
    Each answer is a dict with the CSV's columns under these keys: kind, action ("Read as"), a, b,
    artist, how, check_id, answer, note, proposal, file ("From file"), plus files_a / files_b:
    lists of filenames when the row's "Keyed by" is "files" (split on ANSWERS_SEP, empty cells ->
    []), else both None, plus id: the "Answer id" cell (surrounding spaces dropped; "" when the
    column or the cell is empty). group() never reads id: it only says which answer a row is, so
    song_catalog can merge the answers of several packs. Extra columns (e.g. "Changed since
    review") are ignored. A leading BOM is dropped. Raises csv.Error on a CSV the csv module
    cannot read."""
    if text.startswith("\ufeff"):
        text = text[1:]
    old_limit = csv.field_size_limit()
    csv.field_size_limit(max(old_limit, 10 ** 8))    # a cell may list hundreds of filenames
    try:
        out = []
        for c in csv.DictReader(io.StringIO(text, newline="")):
            r = {k: (c.get(h) or "") for h, k in ANSWER_COLS}
            if (c.get("Keyed by") or "").strip() == "files":
                r["files_a"] = _split_cell(c.get("Files A"))
                r["files_b"] = _split_cell(c.get("Files B"))
            else:
                r["files_a"] = r["files_b"] = None
            r["id"] = (c.get(ANSWER_ID) or "").strip()
            out.append(r)
        return out
    finally:
        csv.field_size_limit(old_limit)


def _split_cell(cell) -> list:
    """One filenames cell -> its filenames. A spreadsheet that saved the cell with CRLF leaves a
    trailing \\r on each line; no filename ends in one."""
    return [n.rstrip("\r") for n in (cell or "").split(ANSWERS_SEP) if n.rstrip("\r")]


def group(files: list, answers: list, progress=None, *, songbooks) -> dict:
    """Group the catalog's files into songs and artists.

    files     [{"label": str, "filename": str, "source": str, "code": int | None,
                "artistName": str, "name": str, "langName": str}]
              label: unique per file, opaque; ordering and tie-breaks must not depend on it
              except where the reviewed rules ordered by masterlist row (then: by the label read
              as an int when it is all digits, else by position in `files`).
              source: the songbook tag (MY, MIDI, a songbook the library declares, or "").
              Other fields: song_files.parse_name() output.
    answers   read_review_answers() output; files_a / files_b name files by filename. A filename
              not in `files` is ignored (as the reviewed rules ignored rows not in the masterlist).
    progress  optional callable(done: int, total: int, text: str), called now and then.
    songbooks the library's songbooks.Songbooks (required, by keyword): the junk-head repair of an
              audio title applies to the songbooks it lists in audio_title_junk.

    Returns {
      "songs":   [{"key": str, "family": str, "title": str, "version": str, "show": str,
                   "artist": str,            # the shown artist line, e.g. "Idina Menzel & Kristen Bell"
                   "artists": [int], "featured": [int], "also": [int],   # indexes into "artists"
                   "category": str, "genre": str, "other_title": str, "writers": str,
                   "copies": [int],          # indexes into `files`, in `files` order
                   "anchor": int,            # the copy the shown names come from
                   "keywords": [str]}],
      "artists": [{"key": str, "name": str, "spellings": [str]}],
      "checks":  [dict],   # the Check sheet rows (for the local check only; the app ignores them)
      "log":     [str]}
    songs are in the reviewed Songs-sheet order; artists in the reviewed Artists-sheet order.
    key: the song's grouping key as text (main artist key / title key / version key), unique per
    song; family: the same without the version, so versions of one song share it. Keys may shift
    when the library changes (spellings merge by what else is in the library), so nothing saved
    may hang off them.
    keywords: merged once each (first spelling wins, compared case-insensitively) from every copy
    and the song: show, other titles, version, category, genres, also-credited names, writers.
    Values equal to the song's own title or a shown artist name are left out."""
    def tell(step, text):
        if progress:
            progress(step, _STEPS, text)

    tell(0, "reading names")
    rank = [_rank(f.get("label"), i) for i, f in enumerate(files)]
    order = sorted(range(len(files)), key=rank.__getitem__)
    rows = [_row(i, files[i]) for i in order]
    by_name = defaultdict(list)
    for i in order:
        by_name[sf.norm_name(files[i]["filename"])].append(i)
    rulings = [_ruling(a, by_name) for a in answers]
    res = _build(rows, rulings, rank, tell, songbooks)

    tell(7, "describing songs")
    A = res["A"]
    artists = [{"key": A[aid]["canon"], "name": A[aid]["name"],
                "spellings": [s for s, _ in A[aid]["spellings"].most_common()]} for aid in sorted(A)]
    songs, seen_keys = [], Counter()
    for s in res["songs"]:
        family = "+".join(A[a]["canon"] for a in s["mains"]) + "/" + letters(s["title"])
        key = family + "/" + version_key(s["version"])
        seen_keys[key] += 1
        if seen_keys[key] > 1:                       # two songs that read the same (kept apart, or
            key = "%s#%d" % (key, seen_keys[key])    # no-artist songs of two categories)
        copies = sorted(s["files"])
        songs.append({
            "key": key, "family": family, "title": s["title"], "version": s["version"], "show": s["show"],
            "artist": s["artist"], "artists": [a - 1 for a in s["mains"]], "featured": [a - 1 for a in s["feats"]],
            "also": [a - 1 for a in s["also"]], "category": s["category"], "genre": s["genre"],
            "other_title": s["subtitle"], "writers": " | ".join(s["writers"]), "copies": copies,
            "anchor": s["anchor"], "keywords": _keywords(s, copies, res["F"], res["R"], A)})
    checks = []
    for c in res["checks"]:
        c = dict(c)
        if "song_ids" in c:
            c["song_ids"] = sorted(c["song_ids"])
        checks.append(c)
    tell(_STEPS, "done")
    return {"songs": songs, "artists": artists, "checks": checks, "log": res["log"]}


def _rank(label, pos: int) -> tuple:
    """Where the reviewed rules used the masterlist row: the label as an int when it is all ASCII
    digits, else the position. Digit labels come first; the position breaks any tie."""
    label = "" if label is None else str(label)
    return (0, int(label), pos) if _DIGITS.fullmatch(label) else (1, 0, pos)


def _row(i: int, f: dict) -> dict:
    """One file as the rules read a masterlist row (row = the file's index in `files`)."""
    filename = f["filename"]
    number = ""
    if f.get("code") is not None:
        # parse_name read the dial number from the first " - " field; the rules sort by its text
        number = os.path.splitext(filename)[0].split(" - ")[0]
    return {"row": i, "filename": filename, "fn_source": f.get("source") or "", "fn_number": number,
            "fn_artist": f.get("artistName") or "", "fn_title": f.get("name") or "",
            "fn_genre": f.get("langName") or "",
            "audio": os.path.splitext(filename)[1].lower() in sf.AUDIO_EXTS}


def _ruling(answer: dict, by_name: dict) -> dict:
    """A read_review_answers() answer -> a ruling as the rules take it. A copy, so group() never
    changes the caller's answers; files_a / files_b become rows_a / rows_b (file indexes), with
    any filename not in the library dropped."""
    r = {k: answer.get(k) or "" for _, k in ANSWER_COLS}
    if answer.get("files_a") is not None or answer.get("files_b") is not None:
        for side in ("a", "b"):
            rows, seen = [], set()
            for name in answer.get("files_" + side) or ():
                for i in by_name.get(sf.norm_name(name), ()):
                    if i not in seen:
                        seen.add(i)
                        rows.append(i)
            r["rows_" + side] = rows
    return r


def _keywords(s: dict, copies: list, F: dict, R: dict, A: dict) -> list:
    """The song's search words: its shown show / other titles / version / category / genre /
    also-credited names / writers first, then every copy's own, in `files` order. Once each, first
    spelling wins (case-insensitive); the title and the shown artist names are left out."""
    skip = {s["title"].casefold(), s["artist"].casefold()}
    skip |= {A[a]["name"].casefold() for a in s["mains"] + s["feats"]}
    values = [s["show"]] + s["subtitle"].split(" | ") + [s["version"], s["category"], s["genre"]]
    values += [A[a]["name"] for a in s["also"]] + list(s["writers"])
    for i in copies:
        t = F[i]["title"]
        values += [t["show"]] + t["subtitle"].split(" | ") + [t["version"], F[i]["category"], R[i]["fn_genre"]]
        values += F[i]["writers"]
    genres = {s["genre"]} | {R[i]["fn_genre"] for i in copies}
    out, seen = [], set()
    for v in values:
        v = (v or "").strip()
        if v in genres and not _genre_is_a_word(v):
            continue                       # two-character genre codes (AD, G2, AB, "- AD"): not search words
        k = v.casefold()
        if v and k not in seen and k not in skip:
            seen.add(k)
            out.append(v)
    return out


def _genre_is_a_word(genre: str) -> bool:
    """A genre worth searching for has 3 or more letters or digits (OPM, International);
    two-character genre codes (AD, G2, AB, AC) do not."""
    return sum(ch.isalnum() for ch in genre) >= 3


# ============================================================================ the reviewed rules
# Below: 2026-11-28-build-filename-groups-v2.py, verbatim except where a comment says "port:".

# --------------------------------------------------------------------------- text
def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def letters(s: str) -> str:
    """Comparison key: accents, case, punctuation, spacing, '&'/'and' and a leading 'the' ignored."""
    f = fold(s).replace("&", " and ")
    f = re.sub(r"^\W*the\s+", "", f)
    return "".join(c for c in f if c.isalnum())


def tokens(s: str) -> list:
    return [t for t in re.split(r"[^0-9a-z]+", fold(s).replace("&", " and ")) if t and t != "the"]


def tidy(s: str) -> str:
    s = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def strip_joiners(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"^(?:[&,+/\-_]|and|feat\.?|ft\.?|with)\s+|^[&,+/\-_]+", "", s.strip(), flags=re.I)
        s = re.sub(r"\s+(?:[&,+/\-_]|and|feat\.?|ft\.?|with)$|[&,+/\-_]+$", "", s.strip(), flags=re.I)
    return s.strip()


def smart_case(s: str) -> str:
    return re.sub(r"[^\W\d_][^\W\d_']*", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), s)


def all_caps(s: str) -> bool:
    lt = [c for c in s if c.isalpha()]
    return len(lt) > 1 and all(c.isupper() for c in lt)


BACKTICK = {"a": "á", "e": "é", "i": "í", "o": "ó", "u": "ú", "n": "ñ"}


def fix_backticks(s: str) -> str:
    def sub(m):
        ch = BACKTICK[m.group(1).lower()]
        prev = m.string[m.start() - 1] if m.start() else ""
        return ch.upper() if m.group(1).isupper() and not prev.islower() else ch
    return re.sub(r"`([aeiounAEIOUN])", sub, s).replace("`", "'")


def fix_gbk(s: str):
    """MIDI-songbook credits: UTF-8 '∕' read as GBK ('Rios鈭昄. Caminantes'). Returns (text, ok)."""
    if not re.search(r"[一-鿿]", s) or re.search(r"[぀-ヿ가-힯]", s):
        return s, True
    try:
        return s.encode("gbk").decode("utf-8"), True
    except UnicodeError:
        return s, False


def fix_mojibake(s: str) -> str:
    if not re.search(r"Ã|â€|Â|ï¹|êž", s):
        return s
    try:
        return s.encode("cp1252").decode("utf-8")
    except UnicodeError:
        return s


def repair(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "")
    s = fix_mojibake(s)
    s = re.sub(r"\b([A-Z]),\s*(?=[A-Z`])", r"\1. ", s)   # R,Carlos -> R. Carlos (initials)
    s = fix_backticks(s)
    s = re.sub(r"(?<=\w)~(?=\w)", "-", s)                # some songbooks write '~' for '-': Pag~Ibig, Gloc~9
    return tidy(s)


def drop_repeated_tail(t: str) -> str:
    """MIDI-songbook overflow: 'Sail Around the World he World' -> 'Sail Around the World'."""
    for i in range(max(1, len(t) // 2), len(t) - 2):
        tail, head = t[i:].strip(), t[:i].rstrip()
        if t[i - 1] == " " and len(tail) >= 3 and head.lower().endswith(tail.lower()):
            return head
    return t


# --------------------------------------------------------------------------- titles
VERSION_RE = re.compile(r"""^(?:
  live(?:\s+(?:version|at\b.*|in\b.*))?|acoustic(?:\s+version)?|unplugged|.*\bremix(?:ed)?|rmx|.*\bmix|
  radio\s+edit|.*\bedit|extended(?:\s+version)?|piano(?:\s+version)?|sad(?:\s+version)?|slow(?:\s+version)?|
  original(?:\s+version)?|taylor'?s\s+version|.*\bcover|duet(?:\s+version)?|(?:fe)?male(?:\s+(?:key|version))?|
  dirty|clean|explicit|instrumental|demo|.*\bversion|christmas|reggae|jazz|bossa\s*nova|lullaby|orchestral?|
  a\s*cappella|reprise|intro|outro|interlude|prelude|tv\s+size|(?:english|tagalog|filipino|pinoy|bisaya|visayan|cebuano|ilocano|ilokano|kapampangan|korean|
  spanish|japanese|chinese|mandarin|cantonese|thai|french|italian|hindi|ilonggo|waray|indonesian|malay|german|
  portuguese|latin)(?:\s+version)?
)$""", re.I | re.X)
SHOW_RE = re.compile(r"\b(?:ost|o\.s\.t\.?|soundtrack|from|theme)\b", re.I)
PART_RE = re.compile(r"^(?:[a-z0-9]|\d+|part\s*\d+|pt\.?\s*\d+|vol\.?\s*\d+|[ivx]+)$", re.I)
FEAT_IN = re.compile(r"^(?:(?:feat|ft|featuring)\b\.?\s*|(?:with|duet\s+with)\s+)(.+)$", re.I)
BRACKET = re.compile(r"\s*[\(\[]([^\)\]]*)[\)\]]")
MEDLEY = re.compile(r"\bmedley\b|/", re.I)


def version_key(label: str) -> str:
    k = re.sub(r"\bversion\b", "", fold(label))
    return "".join(c for c in k if c.isalnum())


def parse_title(raw: str) -> dict:
    """display (version/show/feat brackets removed), core key (other brackets removed too), full key."""
    t = raw
    version, show, feats, subs = "", "", [], []
    keep = t
    for m in list(BRACKET.finditer(t)):
        inner = m.group(1).strip()
        if not inner:
            keep = keep.replace(m.group(0), "", 1)
            continue
        fm = FEAT_IN.match(inner)
        if PART_RE.match(inner):
            continue                                      # (A) (B) (1) (2): a different song, keep it
        if fm:
            feats.append(fm.group(1))
        elif VERSION_RE.match(inner):
            version = version or (smart_case(inner) if all_caps(inner) else inner)
        elif SHOW_RE.search(inner):
            show = show or tidy(re.sub(r"(?i)\b(?:ost|o\.s\.t\.?|original|soundtrack|from|theme|the movie|movie)\b", " ", inner)).strip(" -:,")
        else:
            subs.append(inner)
            continue                                      # alternate title: compared both with and without it
        keep = keep.replace(m.group(0), "", 1)
    display = tidy(keep)
    core = BRACKET.sub(lambda m: m.group(0) if PART_RE.match(m.group(1).strip()) else " ", display)
    key = letters(core) or letters(display) or fold(raw)
    return {"display": display or tidy(raw), "key": key, "full": letters(display) or key, "version": version,
            "vkey": version_key(version), "show": show, "feats": feats, "subtitle": " | ".join(subs)}


# --------------------------------------------------------------------------- credits
PLACEHOLDER = re.compile(r"""^(?:\.+|-+|\?+|unknown|none|n/?a|various(?:\s+artists?)?|traditional|trad\.?|anonymous|anon|
  composer|singer|artist|vocalist|performer|karaoke|
  gospel|praise|worship|aquarr?ious\s+artists?|awit\s+pambata|children'?s?|kids?|folk|kundiman|
  (?:ilocano|ilokano|visayan?|visayas|bisaya|cebuano|kapampangan|pangasinan|waray(?:\s+waray)?|tagalog|bicolano|
     ilonggo|igorot|tausug|zambales|chavacano|maranao|filipino|pinoy)(?:\s+(?:classics?|music|folk))?|
  (?:[\w'\-]+\s+){0,3}(?:songs?|rhymes?|carols?|hymns?|lullab(?:y|ies)|chants?|themes?))$""", re.I | re.X)
NO_CATEGORY = re.compile(r"^(?:\.+|-+|\?+|unknown|none|n/?a|various(?:\s+artists?)?|anonymous|anon|aquarr?ious\s+artists?|composer|singer|artist|vocalist|performer|karaoke)$", re.I)
FEAT_SPLIT = re.compile(r"\s*[\(\[]?\s*(?:\b|(?<=\d))(?:feat|ft|featuring)\b\.?\s*", re.I)
DUET_SPLIT = re.compile(r"(?:^|\s+)[\(\[]?\s*(?:duet\s+with|duet\s+w/)\s+", re.I)
AMBIG = re.compile(r"\s*&\s*|\s+and\s+|\s*,\s*|\s+x\s+|\s*[×•]\s*|\s+with\s+|\s*\+\s*|\s+vs\.?\s+|\s*/\s*", re.I)
LIST_SEP = re.compile(r"\s*,\s*|\s+x\s+|\s*[×•]\s*|\s+with\s+|\s+vs\.?\s+|\s*/\s*", re.I)   # split first
PAIR_SEP = re.compile(r"\s*&\s*|\s+and\s+|\s*\+\s*", re.I)
JOIN_WORDS = {"and", "x", "with", "vs", "feat", "ft", "featuring", "duet"}
JOINED = re.compile(r"&|,|\+|/|×|•|\s(?:and|x|with|vs\.?|feat\.?|ft\.?|featuring)\s", re.I)


def category_label(s: str) -> str:
    if NO_CATEGORY.match(s.strip()):
        return ""
    words = s.strip().split()
    out = []
    for i, w in enumerate(words):
        lw = w.lower()
        if i and re.match(r"^(?:songs?|rhymes?|carols?|hymns?|lullab(?:y|ies)|chants?|themes?|folk|classics?|music)$", lw):
            out.append(lw)
        else:
            out.append(w[0].upper() + w[1:].lower() if w.isupper() or w.islower() else w)
    return " ".join(out)


def is_placeholder(s: str) -> bool:
    s = s.strip()
    return not s or bool(PLACEHOLDER.match(s)) or not re.search(r"[^\W_]", s)


def stage1(raw: str, source: str) -> dict:
    """Unambiguous splits of the filename's artist field: $-codes, MIDI writer∕singer, feat., duet with,
    placeholders. Returns main/featured segments, writers, category, title overflow, damage flag."""
    out = {"main": [], "feat": [], "writers": [], "category": "", "title_add": "", "damaged": False, "raw_len": len(raw or "")}
    s = unicodedata.normalize("NFC", raw or "")
    s, ok = fix_gbk(s)
    out["damaged"] = not ok
    if not ok:
        s = re.sub(r"[一-鿿]", "∕", s)           # undecodable: keep the part after the last separator
    if re.search(r"\$[123]", s):
        if "$3" in s:
            left, perf = s.split("$3", 1)
            if source == "MIDI":
                s = perf                                  # '<artist> <title tail>$3<artist>'
            elif re.search(r"\$[12]", left):
                s = left                                  # performer$1composer$2lyricist$3performer
            else:
                out["title_add"] = left.strip()           # '<end of title>$3<performer>'
                s = perf
        parts = re.split(r"\$([12])", s)
        s = parts[0]
        for i in range(1, len(parts) - 1, 2):
            if parts[i + 1].strip():
                out["writers"].append(repair(parts[i + 1]))
    s = repair(s)
    if "∕" in s:
        bits = [b.strip() for b in s.split("∕") if b.strip()]
        if bits:
            s = bits[-1]
            out["writers"] += bits[:-1]
    s = re.sub(r"_+\s*([a-z])?", lambda m: " & " + (m.group(1).upper() if m.group(1) else ""), s)
    s = re.sub(r"^\s*[\(\[][^\)\]]*[\)\]]\s*(?=\S)", "", s)   # leading nickname '(JaDine) James Reid & …'
    s = re.sub(r"(?<=\S)\s*[\(\[][^\)\]]*$", "", s)           # bracket cut off by the field limit
    s = re.sub(r"\.(?:mid|kar|mp3)$", "", s, flags=re.I)
    s = strip_joiners(tidy(s))
    if is_placeholder(s):
        out["category"] = category_label(s) if s else ""
        return out
    bits = FEAT_SPLIT.split(s)
    main, feats = bits[0], bits[1:]
    for seg in DUET_SPLIT.split(main):
        seg = strip_joiners(seg.strip(" ()[]"))
        if seg and not is_placeholder(seg):
            out["main"].append(seg)
    for seg in feats:
        for x in DUET_SPLIT.split(seg):
            x = strip_joiners(x.strip(" ()[]"))
            if x and not is_placeholder(x):
                out["feat"].append(x)
    if not out["main"] and out["feat"]:
        out["main"], out["feat"] = out["feat"][:1], out["feat"][1:]
    return out



# --------------------------------------------------------------------------- union-find
class DSU:
    def __init__(self):
        self.p = {}

    def find(self, x):
        p = self.p
        p.setdefault(x, x)
        root = x
        while p[root] != root:
            root = p[root]
        while p[x] != root:
            p[x], x = root, p[x]
        return root

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if rb < ra:
                ra, rb = rb, ra
            self.p[rb] = ra
        return ra


SHORTISH = ("initials or short form", "short or cut-off name", "end of the name")


# --------------------------------------------------------------------------- the build
def _build(rows, rulings, rank, tell, songbooks):
    """port: the v2 build(). rows: one per file, in rank order, row = the file's index; rank: index
    -> sort key, used wherever the rules said int(row); tell(step, text): progress; songbooks: the
    library's songbooks.Songbooks."""
    log = []
    R = {r["row"]: r for r in rows}
    order = [r["row"] for r in rows]

    # ---- 1. what each filename says
    F = {}
    gbk_bad = 0
    for r in rows:
        src = r["fn_source"]
        t = r["fn_title"]
        # port: an audio file (by its extension) of a songbook with audio_title_junk
        if r["audio"] and src in songbooks.audio_title_junk and re.match(r"^[^\x00-\x7f\x20-\x7e]", t):
            t = re.sub(r"^(?:[^\x00-\x7f]|[\x00-\x1f]|\d){1,3}(?=[A-Za-z])", "", t)   # junk bytes before the title
        c = stage1(r["fn_artist"], src)
        gbk_bad += c["damaged"]
        if "$3" in t:
            t = drop_repeated_tail(t.split("$3", 1)[0])
        t = repair(t)
        if c["title_add"] and letters(c["title_add"]) not in letters(t):
            t = f"{t} {repair(c['title_add'])}"
        tp = parse_title(t)
        F[r["row"]] = {"c": c, "title": tp, "keys": {tp["key"], tp["full"]}, "writers": c["writers"],
                       "category": c["category"], "raw_title": r["fn_title"]}
    log.append(f"MIDI-songbook credits that would not decode from GBK (kept the last part): {gbk_bad}")
    credited = 0
    for r in rulings:                                     # Rae's answers on the earlier-guesses sheet
        if r["kind"] != "song: earlier-guess credit":
            continue
        for row in r.get("rows_a", ()):                  # port: an answer keyed by names has none
            if row not in F:
                continue
            if r["action"] == "credit" and r["artist"] and is_placeholder(r["artist"]):
                F[row]["unknown_label"] = r["check_id"]   # the guess is a label ("Children's Song"), not an artist
                F[row]["category"] = F[row]["category"] or category_label(r["artist"])
                r["how"] = (r.get("how") or "") + "; the guess is a label, shown as Unknown Artist"
            elif r["action"] == "credit" and r["artist"]:
                F[row]["c"] = dict(F[row]["c"], main=[r["artist"]], feat=[])
                F[row]["credited"] = r["check_id"]
                credited += 1
            elif r["action"] == "unknown artist":
                F[row]["unknown_label"] = r["check_id"]
        r["applied"] = r["action"] in ("credit", "unknown artist")
    log.append(f"files credited from the earlier lookup by your answers: {credited}")

    # ---- 2. joined credits (& and , x with + vs /): split only on the filenames' own evidence
    tell(1, "splitting joined credits")
    solo, whole = Counter(), Counter()
    seg_names = defaultdict(Counter)
    for f in F.values():
        for seg in f["c"]["main"] + f["c"]["feat"]:
            k = letters(seg)
            if len(AMBIG.split(seg)) > 1:
                whole[k] += 1
            else:
                solo[k] += 1
                seg_names[k][seg] += 1
        for seg in f["title"]["feats"]:
            if len(AMBIG.split(seg)) == 1:
                solo[letters(seg)] += 1
    known_sorted = sorted(k for k, v in solo.items() if v and len(k) >= 3)
    big_known = {k for k, v in solo.items() if v >= 2 and len(k) >= 4}

    def unique_prefix(k, minlen=4):
        if len(k) < minlen:
            return None
        i = bisect_left(known_sorted, k)
        hits = []
        while i < len(known_sorted) and known_sorted[i].startswith(k):
            hits.append(known_sorted[i])
            i += 1
            if len(hits) > 1:
                return None
        return hits[0] if hits else None

    def name_of_key(k):
        return seg_names[k].most_common(1)[0][0] if seg_names.get(k) else k

    def segment(key):
        """'carolekingjamestaylor' -> caroleking + jamestaylor when every piece is an artist the filenames
        credit alone (the last piece may be cut off by the field limit)."""
        n = len(key)
        best = {0: []}
        for i in range(n):
            if i not in best:
                continue
            for j in range(i + 4, n + 1):
                piece = key[i:j]
                if piece in big_known and (j not in best or len(best[j]) > len(best[i]) + 1):
                    best[j] = best[i] + [piece]
        if n in best and len(best[n]) >= 2:
            return best[n]
        for i in sorted(best, reverse=True):
            tail = key[i:]
            if best[i] and len(tail) >= 3 and i < n:
                full = unique_prefix(tail, 3)
                if full and full in big_known:
                    return best[i] + [full]
        return None

    split_memo, split_checks = {}, {}
    forced_credit = {letters(r["a"]): r for r in rulings
                     if r["kind"] == "artist: joined credit" and r["action"] in ("keep as one act", "split")}

    def resolve(seg):
        hit = split_memo.get(seg)
        if hit is not None:
            return hit
        fr = forced_credit.get(letters(seg))
        if fr:
            fr["applied"] = True
            res = [seg] if fr["action"] == "keep as one act" else \
                [p for p in (strip_joiners(x) for x in AMBIG.split(seg)) if p and not is_placeholder(p)]
            split_memo[seg] = res
            return res
        sep = LIST_SEP if len(LIST_SEP.split(seg)) > 1 else PAIR_SEP
        parts = [strip_joiners(p) for p in sep.split(seg)]
        parts = [p for p in parts if p and not is_placeholder(p)]
        if (sep is LIST_SEP and len(parts) > 1 and len(letters(parts[-1])) <= 2
                and all(len(letters(p)) > 2 for p in parts[:-1])):
            parts = parts[:-1]                            # 'Ed Sheeran, F': a cut-off fragment, only last and after a comma
                                                          # ('KC and the Sunshine Band', 'S&H', 'C&C Music Factory' stay whole)
        res = [seg]
        if len(parts) == 1 and len(sep.split(seg)) > 1:
            res = resolve(parts[0]) if parts[0] != seg else parts
        elif len(parts) > 1:
            keys = [letters(p) for p in parts]
            w = whole[letters(seg)]
            if len(set(keys)) == len(keys) and all(keys):
                def known(i, k):
                    if solo[k] or whole[k]:
                        return solo[k] + whole[k]
                    full = unique_prefix(k, 3 if i == len(keys) - 1 else 4)   # the last part may be cut off
                    return solo[full] if full else 0
                sp = [known(i, k) for i, k in enumerate(keys)]
                big = max(sp) > w                         # some part is credited alone more often than together
                unknown = [p for p, x in zip(parts, sp) if not x]
                short_word = [p for p in unknown if len(tokens(p)) == 1 and len(letters(p)) <= 5]
                if big and not unknown:
                    res = [x for p in parts for x in (resolve(p) if sep is LIST_SEP else [p])]
                elif big and not short_word:
                    res = [x for p in parts for x in (resolve(p) if sep is LIST_SEP else [p])]
                    if w >= 3 and any(len(tokens(p)) == 1 for p in unknown):
                        split_checks.setdefault(letters(seg), (seg, parts, sp, w, "split into the parts"))
                elif big and w >= 3:                      # 'Crosby, Stills, Nash & Young', 'VST & Company'
                    split_checks.setdefault(letters(seg), (seg, parts, sp, w, "kept as one credit"))
        if res == [seg] and len(parts) == 1 and solo[letters(seg)] <= 1 and not JOINED.search(seg):
            pieces = segment(letters(seg))
            if pieces:
                res = [name_of_key(k) for k in pieces]
        split_memo[seg] = res
        return res

    # ---- 3. spellings
    tell(2, "collecting spellings")
    spell = defaultdict(Counter)
    files_of_key = defaultdict(set)
    titles_of_key = defaultdict(set)
    for row, f in F.items():
        mains = [p for seg in f["c"]["main"] for p in resolve(seg)]
        feats = [p for seg in f["c"]["feat"] for p in resolve(seg)]
        feats += [p for seg in f["title"]["feats"] for p in resolve(strip_joiners(seg))]
        f["mains"], f["feats"] = mains, feats
        for n in mains + feats:
            k = letters(n)
            if k:
                spell[k][n] += 1
                files_of_key[k].add(row)
                titles_of_key[k].add(f["title"]["key"])

    def name_of(k):
        return spell[k].most_common(1)[0][0] if spell.get(k) else k

    # cut off at the filename field limit: 'Moira Dela Torre x I Belong To T' -> I Belong to the Zoo
    cut_map = {}
    for row, f in F.items():
        if f["c"]["raw_len"] >= 30 and f["mains"] + f["feats"]:
            k = letters((f["mains"] + f["feats"])[-1])
            if solo.get(k, 0) <= 1:
                full = unique_prefix(k)
                if full and full != k and len(files_of_key.get(full, ())) > len(files_of_key.get(k, ())):
                    cut_map[k] = full

    # ---- 4. evidence for one act: titles that two spellings share in the filenames
    tell(3, "merging artist spellings")
    by_title = defaultdict(set)
    for k in sorted(titles_of_key):
        for t in sorted(titles_of_key[k]):
            by_title[t].add(cut_map.get(k, k))
    evidence = Counter()
    for t, ks in sorted(by_title.items()):
        if len(ks) < 2 or len(ks) > 40:
            continue
        ks = sorted(ks)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                evidence[(ks[i], ks[j])] += 1
    # port: ev_example / title_name (the Spellings sheet's Evidence column) are not built

    known_long = {k for k, v in solo.items() if len(k) >= 5 and (v >= 10 or (v >= 2 and len(tokens(name_of(k))) >= 2))}

    def tok_ok(ta, tb):
        return all(x == y or x.startswith(y) or y.startswith(x) or SequenceMatcher(None, x, y).ratio() >= 0.75
                   for x, y in zip(ta, tb))

    def rule_for(ka, kb):
        if ka == kb:
            return "same letters"
        a, b = name_of(ka), name_of(kb)
        ta, tb = tokens(a), tokens(b)
        if len(ta) > 1 and sorted(ta) == sorted(tb):
            return "word order"
        ja, jb = bool(JOINED.search(a)), bool(JOINED.search(b))
        if ja and jb:
            na_ = sorted(t for t in ta if t not in JOIN_WORDS)
            nb_ = sorted(t for t in tb if t not in JOIN_WORDS)
            if len(na_) > 1 and na_ == nb_:
                return "same names, other joiner"
        if ja == jb and min(len(ka), len(kb)) >= 5 and SequenceMatcher(None, ka, kb).ratio() >= 0.85:
            if len(ta) != len(tb) or tok_ok(ta, tb):
                return "spelling"
        if ja or jb:
            return None                                   # a joined credit is not another spelling of its member
        if len(ta) == len(tb) and len(ta) >= 2:
            pre = all(x == y or x.startswith(y) or y.startswith(x) for x, y in zip(ta, tb))
            if pre and ((ta[-1] == tb[-1] and len(ta[-1]) >= 3) or (ta[0] == tb[0] and len(ta[0]) >= 3)):
                return "initials or short form"
        s, l = sorted((ka, kb), key=len)
        tl_, ts_ = (ta, tb) if len(ka) > len(kb) else (tb, ta)
        if len(s) >= 5 and l.startswith(s):
            cut, bounds = 0, []
            for t_ in tl_:
                cut += len(t_)
                bounds.append(cut)
            if any(b_ >= len(s) and l[b_:] in known_long for b_ in [len(s)] + bounds if b_ < len(l)):
                return None                               # 'Yuri Dope Flow G': the rest is another artist
            extra = tl_[len(ts_):]
            if len(extra) >= 2 and len(extra[0]) == 1:
                return None                               # 'Lil Nas X. Jack Harlow'
            return "short or cut-off name"
        if len(s) >= 6 and len(ts_) < len(tl_) and tl_[-len(ts_):] == ts_:
            head, lead = "", []
            for t_ in tl_[:len(tl_) - len(ts_)]:
                head += t_
                lead.append(head)
            if any(h in known_long for h in lead):
                return None                               # 'The Weeknd Jennie Lily-Rose De…': another artist leads
            return "end of the name"                      # surname-only credits: 'Trainor'
        return None

    def needs_two(ka, kb):
        s, l = sorted((ka, kb), key=len)
        ts, tl = tokens(name_of(s)), tokens(name_of(l))
        return len(ts) == 1 and ts[0] in tl

    def mostly_shared(ka, kb, n):
        s = min((ka, kb), key=len)
        return n >= 0.5 * max(1, len(titles_of_key.get(s, ())))

    ad = DSU()
    for k in spell:
        ad.find(k)
    edge_rule = {}
    for k, full in cut_map.items():
        if k in spell and full in spell:
            ad.union(k, full)
            edge_rule[(k, full)] = "cut off at the filename limit"
    short_edges = defaultdict(list)
    partly = []
    apart_pairs = {frozenset((letters(r["a"]), letters(r["b"]))) for r in rulings
                   if r["action"] == "keep apart" and r["kind"].startswith("artist")}
    for (ka, kb), n in sorted(evidence.items()):
        if ka not in spell or kb not in spell or frozenset((ka, kb)) in apart_pairs:
            continue
        rl = rule_for(ka, kb)
        if not rl:
            continue
        if rl in SHORTISH:
            if rl in ("short or cut-off name", "end of the name") and n < 2 and needs_two(ka, kb):
                continue
            if not mostly_shared(ka, kb, n):
                if n >= 3:
                    partly.append((ka, kb, n))
                continue
            s = min((ka, kb), key=len)
            short_edges[s].append((ka, kb, rl, n))
        else:
            ad.union(ka, kb)
            edge_rule[(ka, kb)] = rl
    checks = []
    for s, edges in sorted(short_edges.items()):
        targets = {ad.find(kb if ka == s else ka) for ka, kb, _, _ in edges}
        if len(targets) == 1:
            for ka, kb, rl, n in edges:
                ad.union(ka, kb)
                edge_rule[(ka, kb)] = rl
        else:
            others = sorted({kb if ka == s else ka for ka, kb, _, _ in edges}, key=lambda k: (-len(files_of_key[k]), k))
            checks.append({"kind": "artist: short name fits several", "did": "kept apart", "proposal": "keep apart",
                           "ask": f"Is '{name_of(s)}' one of these?", "a": name_of(s),
                           "b": " | ".join(name_of(k) for k in others[:6]),
                           "evidence": f"shares titles with each ({sum(e[3] for e in edges)} titles)",
                           "files": len(files_of_key[s])})
    # chain guard: every spelling must itself match the group's main spelling
    members = defaultdict(list)
    for k in spell:
        members[ad.find(k)].append(k)
    split_off = []
    for root, ks in members.items():
        canon = max(ks, key=lambda k: (len(files_of_key[k]), -len(k), k))
        for k in ks:
            if k != canon and not rule_for(k, canon) and cut_map.get(k) != canon:
                split_off.append((k, canon))
    split_set = {k for k, _ in split_off}
    ad2 = DSU()
    for k in spell:
        ad2.find(k)
    for (ka, kb), rl in edge_rule.items():
        if ka not in split_set and kb not in split_set:
            ad2.union(ka, kb)
    for r in rulings:
        if not r["kind"].startswith("artist") or r["kind"] == "artist: joined credit":
            continue
        ka, kb = letters(r["a"]), letters(r["b"])
        targets = [letters(x) for x in r["b"].split(" | ")] if r["kind"] == "artist: short name fits several" else [kb]
        if r["action"] == "merge":
            hit = [t for t in targets if t in spell]
            if ka in spell and hit:
                for t in hit:
                    ad2.union(ka, t)
                r["applied"] = True
        elif r["action"] == "keep apart":
            r["applied"] = ka in spell and any(t in spell for t in targets)
    # port: the Rulings sheet's results are not built; a conflict is counted in the log instead
    conflicts = sum(1 for r in rulings if r["action"] == "keep apart" and r.get("applied")
                    and ad2.find(letters(r["a"])) == ad2.find(letters(r["b"])))
    log.append(f"keep-apart answers another answer or spelling joins anyway: {conflicts}")
    groups = defaultdict(list)
    for k in spell:
        groups[ad2.find(k)].append(k)
    art = []
    for root, ks in groups.items():
        fl = set().union(*(files_of_key[k] for k in ks))
        art.append((len(fl), ks, fl))
    art.sort(key=lambda x: (-x[0], min(x[1])))
    aid_of_key, A = {}, {}
    for i, (nf, ks, fl) in enumerate(art, 1):
        aid = i                                           # port: the rules' f"A{i:05d}", as an int
        sp = Counter()
        for k in ks:
            sp.update(spell[k])
            aid_of_key[k] = aid
        partial = {k for k in ks if len(ks) > 1 and any(len(l) > len(k) and rule_for(k, l) in SHORTISH for l in ks if l != k)}
        partial |= {k for k in ks if cut_map.get(k) in ks}
        eligible = [s for s, _ in sp.most_common() if letters(s) not in partial] or [s for s, _ in sp.most_common()]
        nice = [s for s in eligible if not all_caps(s)] or eligible
        name = max(nice, key=lambda s: (sp[s], sum(1 for c in s if not c.isascii()), s))
        nk = letters(name)
        # port: rules (the Spellings sheet's Rule column) are not built
        A[aid] = {"name": name, "keys": ks, "spellings": sp, "files": fl, "canon": nk}
    for k, canon in split_off:
        checks.append({"kind": "artist: linked only through another spelling", "did": "kept apart",
                       "proposal": f"merge into {A[aid_of_key[canon]]['name']}",
                       "ask": f"Same act as '{A[aid_of_key[canon]]['name']}'?", "a": name_of(k), "b": A[aid_of_key[canon]]["name"],
                       "evidence": "each looks like a third spelling, not like each other", "files": len(files_of_key[k])})
    for ka, kb, n in partly:
        s_, l_ = sorted((ka, kb), key=len)
        if aid_of_key[s_] == aid_of_key[l_]:
            continue
        own = len(titles_of_key.get(s_, ()))
        checks.append({"kind": "artist: short name, partly the same act", "did": "kept apart (shared titles joined as songs)",
                       "ask": f"Is every '{name_of(s_)}' song by {A[aid_of_key[l_]]['name']}?", "a": A[aid_of_key[s_]]["name"],
                       "b": A[aid_of_key[l_]]["name"], "evidence": f"{n} of {own} '{name_of(s_)}' titles are also {A[aid_of_key[l_]]['name']} titles",
                       "files": len(A[aid_of_key[s_]]["files"]),
                       "proposal": f"merge into {A[aid_of_key[l_]]['name']}" if n >= 0.3 * own else "keep apart"})
    # look-alike artists one letter apart that share no title
    dels = defaultdict(set)
    for a_ in A.values():
        k = a_["canon"]
        if len(k) >= 6 and not JOINED.search(a_["name"]):
            dels[k].add(k)
            for i in range(len(k)):
                dels[k[:i] + k[i + 1:]].add(k)
    seen_pairs = set()
    for d, ks in sorted(dels.items()):
        if len(ks) < 2:
            continue
        ks = sorted(ks)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                a, b = ks[i], ks[j]
                if aid_of_key[a] == aid_of_key[b] or (a, b) in seen_pairs or re.search(r"\d", a + b):
                    continue
                seen_pairs.add((a, b))
                ta, tb = tokens(A[aid_of_key[a]]["name"]), tokens(A[aid_of_key[b]]["name"])
                if len(ta) == len(tb) and not tok_ok(ta, tb):
                    continue
                if (len(ta) < 2 or len(tb) < 2) and min(len(a), len(b)) < 8:
                    continue                              # Andrea / Andrew, Broods / Brooks: different names
                fa_, fb_ = len(A[aid_of_key[a]]["files"]), len(A[aid_of_key[b]]["files"])
                small, bigk = (a, b) if fa_ < fb_ else (b, a)
                typo = (len(small) >= 10 and len(ta) >= 2 and max(fa_, fb_) >= 20 and max(fa_, fb_) >= 10 * max(1, min(fa_, fb_))
                        and (ta[0] == tb[0] or ta[-1] == tb[-1]))
                checks.append({"kind": "artist: one letter apart", "did": "kept apart",
                               "proposal": f"merge into {A[aid_of_key[bigk]]['name']}" if typo else "keep apart",
                               "ask": "Same act?", "a": A[aid_of_key[a]]["name"], "b": A[aid_of_key[b]]["name"],
                               "evidence": f"{fa_} files vs {fb_} files; no title in common", "files": fa_ + fb_})
    for key, (seg, parts, sp, w, did) in sorted(split_checks.items()):
        checks.append({"kind": "artist: joined credit", "did": did, "ask": "One act, or separate artists?",
                       "proposal": "split into the parts" if did.startswith("split") else "keep as one act",
                       "a": seg, "b": " | ".join(parts),
                       "evidence": f"credited together {w}×; alone " + ", ".join(f"{p} {n}×" for p, n in zip(parts, sp)),
                       "files": w})

    def ids(names):
        out = []
        for n in names:
            k = letters(n)
            if k and k in aid_of_key and aid_of_key[k] not in out:
                out.append(aid_of_key[k])
        return out

    for row, f in F.items():
        f["main_ids"] = ids(f["mains"])
        f["feat_ids"] = [a for a in ids(f["feats"]) if a not in f["main_ids"]]
        f["all"] = set(f["main_ids"] + f["feat_ids"])

    # ---- 5. songs (one file = one unit; nothing but the filename decides)
    tell(4, "joining copies into songs")
    rel_memo = {}

    def related(a, b):
        key = (a, b) if a < b else (b, a)
        if key not in rel_memo:
            rel_memo[key] = rule_for(A[a]["canon"], A[b]["canon"])
        return rel_memo[key]

    sd = DSU()
    for row in F:
        sd.find(row)
    sblocks = defaultdict(list)
    for row, f in F.items():
        for k in f["keys"]:
            sblocks[(k, f["title"]["vkey"])].append(row)
    rel_joins = 0
    for bk, rs in sblocks.items():
        by_art = defaultdict(list)
        for row in rs:
            for a in sorted(F[row]["all"]):
                by_art[a].append(row)
        for a, rl in by_art.items():
            for row in rl[1:]:
                sd.union(rl[0], row)
        arts = sorted(by_art)
        if 1 < len(arts) <= 120:                          # same title, artists that are spellings / short forms
            for i in range(len(arts)):
                for j in range(i + 1, len(arts)):
                    if sd.find(by_art[arts[i]][0]) != sd.find(by_art[arts[j]][0]) and related(arts[i], arts[j]):
                        sd.union(by_art[arts[i]][0], by_art[arts[j]][0])
                        rel_joins += 1
        loose = defaultdict(list)                         # no artist: same title + version + category
        for row in rs:
            if not F[row]["all"]:
                loose[F[row]["category"]].append(row)
        for cat, rl in loose.items():
            for row in rl[1:]:
                sd.union(rl[0], row)
    log.append(f"songs joined because the artists are spellings / short forms of each other: {rel_joins}")

    # title spelled differently or cut off, same artist + version (filename titles only)
    by_artist = defaultdict(lambda: defaultdict(list))
    for row, f in F.items():
        for a in f["all"]:
            by_artist[a][(f["title"]["key"], f["title"]["vkey"])].append(row)
    title_joins, title_checks = Counter(), []
    for a in sorted(by_artist):
        tk = sorted(by_artist[a])
        if len(tk) < 2:
            continue
        for i in range(len(tk)):
            ka, va = tk[i]
            ra = by_artist[a][tk[i]][0]
            for j in range(i + 1, len(tk)):
                kb, vb = tk[j]
                if va != vb:
                    continue
                rb = by_artist[a][tk[j]][0]
                if sd.find(ra) == sd.find(rb):
                    continue
                if re.sub(r"\D", "", ka) != re.sub(r"\D", "", kb):
                    continue                              # Part 1 / Part 2
                s, l = sorted((ka, kb), key=len)
                raw_l = F[ra]["title"]["display"] if len(ka) >= len(kb) else F[rb]["title"]["display"]
                if len(s) >= 12 and l.startswith(s) and not MEDLEY.search(raw_l):
                    sd.union(ra, rb)
                    title_joins["title cut off"] += 1
                    continue
                if len(s) < 10 or len(l) > len(s) * 1.25:
                    continue
                sm = SequenceMatcher(None, ka, kb)
                if sm.real_quick_ratio() < 0.85 or sm.quick_ratio() < 0.85:
                    continue
                r_ = sm.ratio()
                if r_ >= 0.9:
                    sd.union(ra, rb)
                    title_joins["title spelled differently"] += 1
                elif r_ >= 0.85:
                    title_checks.append((a, ra, rb, r_))
    for k, v in title_joins.items():
        log.append(f"{k}, same artist: {v} title pairs joined")

    song_apart = set()                                    # port: song_ruled fed only section 7 (not built)
    for r in rulings:
        if r["kind"] == "song: earlier-guess credit":
            ra_, rb_ = [x for x in r.get("rows_a", ()) if x in F], [x for x in r.get("rows_b", ()) if x in F]
            if r["action"] == "credit" and ra_ and rb_:
                for x in ra_[1:] + rb_:
                    sd.union(ra_[0], x)
            continue
        if not r["kind"].startswith("song:") or "rows_a" not in r:
            continue
        ra_, rb_ = [x for x in r["rows_a"] if x in F], [x for x in r["rows_b"] if x in F]
        if r["action"] == "same song" and ra_ and rb_:
            for x in ra_[1:] + rb_:
                sd.union(ra_[0], x)
            r["applied"] = True
        elif r["action"] == "keep as two songs":
            for x in ra_:
                for y in rb_:
                    song_apart.add(frozenset((x, y)))
            r["applied"] = True
    for kind_ in ("song: lyrics check of near-same titles", "song: no-artist lyrics check", "song: no-artist lyrics check (several artists)"):
        log.append(f"{kind_}: {sum(1 for r in rulings if r['kind'] == kind_ and r.get('applied') and r['action'] == 'same song')} song merges")
    groups_ = defaultdict(list)
    for row in F:
        groups_[sd.find(row)].append(row)

    # ---- 6. describe the songs
    tell(5, "naming songs")
    songs = []
    for root, files in groups_.items():
        votes = Counter()
        for row in files:
            f = F[row]
            if f["main_ids"] or f["feat_ids"]:           # a title '(Feat. Nate Dogg)' with no artist names only a guest
                votes[(tuple(f["main_ids"]), tuple(f["feat_ids"]))] += 1
        support = Counter(a for row in files for a in F[row]["all"])
        if votes:                                         # most files, then the names most copies support
            (mains, feats), _ = max(votes.items(), key=lambda kv: (kv[1], sum(support[a] for a in kv[0][0] + kv[0][1]),
                                                                   -len(kv[0][0]), -len(kv[0][1]), kv[0]))
        else:
            mains, feats = (), ()
        allids = set().union(*(F[row]["all"] for row in files))
        also = sorted(allids - set(mains) - set(feats), key=lambda a: (-len(A[a]["files"]), a))
        titles = Counter(F[row]["title"]["display"] for row in files)
        tkeys = Counter()
        for t, n in titles.items():
            tkeys[letters(t)] += n

        def tscore(t):
            ws = re.findall(r"[^\W\d_]+", t)
            cap = sum(1 for w in ws if w[0].isupper()) / max(1, len(ws))
            return (tkeys[letters(t)], not all_caps(t), cap >= 0.5, titles[t], -len(t), t)
        title = max(titles, key=tscore)
        if all_caps(title) and len(title.split()) >= 2:
            title = smart_case(title)
        vers = Counter(F[row]["title"]["version"] for row in files if F[row]["title"]["version"])
        shows = Counter(F[row]["title"]["show"] for row in files if F[row]["title"]["show"])
        subs = Counter(F[row]["title"]["subtitle"] for row in files if F[row]["title"]["subtitle"])
        cats = Counter(F[row]["category"] for row in files if F[row]["category"])
        genres = Counter(R[row]["fn_genre"] for row in files if R[row]["fn_genre"])
        wr, wseen = [], set()
        for row in files:
            for w in F[row]["writers"]:
                k = letters(w)
                if k and k not in wseen and len(wr) < 6:
                    wseen.add(k)
                    wr.append(w)
        anchor = min(files, key=lambda row: ((tuple(F[row]["main_ids"]), tuple(F[row]["feat_ids"])) != (mains, feats),
                                             F[row]["title"]["display"] != max(titles, key=tscore),
                                             R[row]["fn_source"], R[row]["fn_number"], rank[row]))   # the song's own credit first
        # port: int(row) -> rank[row] here, below and in songs.sort()
        songs.append({"root": root, "files": sorted(files, key=lambda r_: (R[r_]["fn_source"], R[r_]["fn_number"], rank[r_])),
                      "anchor": anchor, "mains": list(mains), "feats": list(feats), "also": also, "title": title,
                      "version": vers.most_common(1)[0][0] if vers else "", "show": shows.most_common(1)[0][0] if shows else "",
                      "subtitle": subs.most_common(1)[0][0] if subs else "", "category": cats.most_common(1)[0][0] if cats else "",
                      "genre": genres.most_common(1)[0][0] if genres else "", "writers": wr})

    def artist_line(mains, feats):
        s = " & ".join(A[a]["name"] for a in mains)
        if feats:
            s = (s + " feat. " if s else "feat. ") + " & ".join(A[a]["name"] for a in feats)
        return s

    for s in songs:
        s["artist"] = artist_line(s["mains"], s["feats"])
        if not s["artist"]:
            s["artist"] = "Unknown Artist"                # display only (Rae, 2026-11-28: "keep them as unknown artist")
            s["unknown_label"] = True
            s["unknown_by_answer"] = any(F[row].get("unknown_label") for row in s["files"])
    songs.sort(key=lambda s: (letters(s["artist"]) or "~", letters(s["title"]), version_key(s["version"]), rank[s["anchor"]]))
    for i, s in enumerate(songs, 1):
        s["id"] = f"S{i:06d}"
    song_of_row = {row: s for s in songs for row in s["files"]}
    # port: same_title (the Songs sheet's 'Same title, other artists' hint) is not built
    seen_tc = set()
    for a, ra, rb, r_ in sorted(title_checks, key=lambda x: -x[3]):
        sa, sb = song_of_row[ra], song_of_row[rb]
        if sa["id"] == sb["id"] or (sa["id"], sb["id"]) in seen_tc or frozenset((ra, rb)) in song_apart:
            continue
        seen_tc.add((sa["id"], sb["id"]))
        checks.append({"kind": "song: title nearly the same, same artist", "did": "kept as two songs", "proposal": "keep as two songs",
                       "ask": "The same song?", "a": f"{sa['id']} {sa['title']}", "b": f"{sb['id']} {sb['title']}",
                       "evidence": f"{A[a]['name']}; titles {r_:.0%} alike", "files": len(sa["files"]) + len(sb["files"]),
                       "song_ids": {sa["id"], sb["id"]}})

    # port: section 7 (the Files sheet's 'How grouped' column) is not built

    # ---- 8. finish the check list
    tell(6, "finishing the check list")
    decided, unsure = {}, {}
    for r in rulings:
        if r["kind"].startswith("song"):
            continue
        pair = frozenset((letters(r["a"]), letters(r["b"]))) if r["b"] and r["kind"] != "artist: joined credit" else frozenset((letters(r["a"]),))
        (unsure if r["action"] == "unsure" else decided)[(r["kind"], pair)] = r
    kept = []
    for c in checks:
        pair = frozenset((letters(c["a"]), letters(c["b"]))) if c["kind"] != "artist: joined credit" else frozenset((letters(c["a"]),))
        if c["kind"].startswith("artist") and aid_of_key.get(letters(c["a"])) and aid_of_key.get(letters(c["a"])) == aid_of_key.get(letters(c["b"])):
            continue                                      # already one artist (a ruling merged them)
        if (c["kind"], pair) in decided:
            continue
        u = unsure.get((c["kind"], pair))
        if u:
            c["evidence"] = f"{c['evidence']} · you marked it unsure on 28 Nov ({u['check_id']})"
        kept.append(c)
    checks[:] = kept
    # port: the Rulings sheet's 'Result in this build' column is not built
    for c in checks:
        f_ = c["files"] or 0
        c["priority"] = "A" if f_ >= 20 else "B" if f_ >= 5 else "C"
    kind_order = {"artist: short name, partly the same act": 0, "artist: short name fits several": 1,
                  "artist: linked only through another spelling": 2, "artist: joined credit": 3,
                  "artist: one letter apart": 4, "song: title nearly the same, same artist": 5}
    checks.sort(key=lambda c: (kind_order.get(c["kind"], 9), -c["files"], c["a"]))
    for i, c in enumerate(checks, 1):
        c["id"] = f"C{i:04d}"
    return {"F": F, "R": R, "order": order, "A": A, "songs": songs, "song_of_row": song_of_row, "checks": checks,
            "log": log}
