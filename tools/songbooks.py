#!/usr/bin/env python3
"""
songbooks.py — which songbook tags a library's filenames may end in, and how each one reads.

A songbook is a tag at the end of a filename ("05973 - Police - Roxanne - SBA.kar"). Two are
built in: MY (your own songs, shown as "My songs") and MIDI. Every other songbook is declared by
the library itself in DATA_DIR/songbooks.json — the code names none. Without that file only MY
and MIDI are songbooks, and any other last field is part of the title. Stdlib only.

FILE  DATA_DIR/songbooks.json (optional; git-ignored like the rest of the library)
  {"format": 1,
   "songbooks": [{"tag": "SBA", "name": "Songbook A", "number_digits": 5},
                 {"tag": "SBB", "name": "Songbook B", "number_digits": 5, "audio_title_junk": true},
                 {"tag": "SBC", "name": "Songbook C", "number_digits": 6, "genre_field": true}],
   "plays_first":  ["MY", "SBA", "MIDI", "SBB", "SBC"],
   "number_order": ["MY", "SBA", "SBB", "SBC", "MIDI"]}
  tag               required: capitals and digits, a capital first, 1-16 characters
                    (^[A-Z][A-Z0-9]{0,15}$); not MY or MIDI; each tag once
  name              how the screen names it (a copy's line: "Songbook A 05973"); 1-40 characters
                    after trimming; default: the tag
  number_digits     1-9: the phone pads a copy's number to this many digits ("05973"); default none
  genre_field       true: a name with 3 or more fields left after the number and the tag reads
                    artist - title… - genre (MIDI always does); default false
  audio_title_junk  true: an AUDIO file's title that starts with a byte outside printable ASCII
                    loses up to 3 junk characters (non-ASCII, control or digit) before its first
                    letter (song_groups, pack.py add); default false
  plays_first       a song's copies, best first, by songbook (song_catalog PLAYS FIRST)
  number_order      the number search's order of songbooks (the TV's and the phone's number tier)
  Both lists are optional and may name every tag (MY and MIDI too) at most once; a tag they leave
  out follows the ones they name, in the default order: MY, the declared songbooks in file
  order, MIDI. Unknown keys are ignored. Anything else wrong rejects the WHOLE file: load()
  then returns BUILTIN and a reason (the song list shows it as one problem).

Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

FILE_NAME = "songbooks.json"
FORMAT = 1
MY, MIDI = "MY", "MIDI"
BUILTIN_TAGS = (MY, MIDI)
NAME_MAX = 40
NOTICE_BAD_SONGBOOKS = "the songbooks cannot be read ({reason}); only MY and MIDI are songbooks"

_TAG = re.compile(r"[A-Z][A-Z0-9]{0,15}")


@dataclass(frozen=True)
class Songbooks:
    """One library's songbooks (built by parse() or BUILTIN; never mutated)."""
    tags: frozenset          # every tag a filename may end in (MY and MIDI included)
    names: tuple             # ((tag, name), …) in number_order
    digits: tuple            # ((tag, number_digits), …) only the tags that set one
    genre: frozenset         # tags whose names carry a genre field (MIDI always)
    audio_title_junk: frozenset
    plays_first: tuple       # every tag, best first
    number_order: tuple      # every tag, in number-search order

    def name(self, tag: str) -> str:
        """The screen name of a tag; a tag it does not know as itself."""
        return dict(self.names).get(tag, tag)

    def plays_rank(self, tag: str) -> int:
        """0, 1, … in plays_first; a tag it does not know (or "") after all of them."""
        try:
            return self.plays_first.index(tag)
        except ValueError:
            return len(self.plays_first)


BUILTIN = Songbooks(tags=frozenset(BUILTIN_TAGS), names=((MY, "My songs"), (MIDI, MIDI)), digits=(),
                    genre=frozenset((MIDI,)), audio_title_junk=frozenset(),
                    plays_first=BUILTIN_TAGS, number_order=BUILTIN_TAGS)


def parse(doc) -> Songbooks:
    """A songbooks.json document (already JSON-decoded) -> Songbooks. ValueError(reason) when the
    document breaks a rule of FILE above; the reason is short and names the entry."""
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    if doc.get("format") != FORMAT:
        raise ValueError("format must be %d" % FORMAT)
    books = doc.get("songbooks", [])
    if not isinstance(books, list):
        raise ValueError('"songbooks" must be a list')
    declared, names, digits = [], {MY: "My songs", MIDI: MIDI}, {}
    genre, junk = {MIDI}, set()
    for n, b in enumerate(books, 1):
        where = "songbook %d" % n
        if not isinstance(b, dict):
            raise ValueError(where + " is not an object")
        tag = b.get("tag")
        if not isinstance(tag, str) or not _TAG.fullmatch(tag):
            raise ValueError(where + ": a tag is capitals and digits, a capital first, at most 16")
        where = "songbook %s" % tag
        if tag in BUILTIN_TAGS:
            raise ValueError(where + " is built in")
        if tag in declared:
            raise ValueError(where + " is listed twice")
        name = b.get("name", tag)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= NAME_MAX:
            raise ValueError(where + ": a name is 1-%d characters" % NAME_MAX)
        nd = b.get("number_digits")
        if nd is not None and (type(nd) is not int or not 1 <= nd <= 9):
            raise ValueError(where + ": number_digits is 1-9")
        for key in ("genre_field", "audio_title_junk"):
            if key in b and type(b[key]) is not bool:
                raise ValueError(where + ": %s is true or false" % key)
        declared.append(tag)
        names[tag] = name.strip()
        if nd is not None:
            digits[tag] = nd
        if b.get("genre_field") is True:
            genre.add(tag)
        if b.get("audio_title_junk") is True:
            junk.add(tag)
    default = [MY] + declared + [MIDI]
    plays = _order(doc, "plays_first", default)
    numbers = _order(doc, "number_order", default)
    return Songbooks(tags=frozenset(default), names=tuple((t, names[t]) for t in numbers),
                     digits=tuple((t, digits[t]) for t in numbers if t in digits),
                     genre=frozenset(genre), audio_title_junk=frozenset(junk),
                     plays_first=plays, number_order=numbers)


def _order(doc, key, default) -> tuple:
    given = doc.get(key)
    if given is None:
        return tuple(default)
    if not isinstance(given, list) or not all(isinstance(t, str) for t in given):
        raise ValueError('"%s" must be a list of tags' % key)
    for t in given:
        if t not in default:
            raise ValueError('"%s" names %s, which is not a songbook' % (key, t))
    if len(set(given)) != len(given):
        raise ValueError('"%s" names a tag twice' % key)
    return tuple(given) + tuple(t for t in default if t not in given)


def load(data_dir: str) -> tuple:
    """(Songbooks, reason): DATA_DIR/songbooks.json parsed. No file -> (BUILTIN, None). A file
    that cannot be read, is not UTF-8 JSON, or breaks a rule -> (BUILTIN, reason): show it with
    NOTICE_BAD_SONGBOOKS.format(reason=reason)."""
    path = os.path.join(data_dir, FILE_NAME)
    try:
        with open(path, "rb") as fh:
            raw = fh.read(1024 * 1024 + 1)
    except FileNotFoundError:
        return BUILTIN, None
    except OSError as exc:
        return BUILTIN, "cannot open: %s" % (exc.strerror or exc.__class__.__name__)
    if len(raw) > 1024 * 1024:
        return BUILTIN, "larger than 1 MB"
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return BUILTIN, "not UTF-8 JSON"
    try:
        return parse(doc), None
    except (ValueError, RecursionError) as exc:
        return BUILTIN, str(exc)


def catalog_entry(sb: Songbooks) -> dict:
    """What song-catalog.json carries as "songbooks" (both phases), and what changed() compares:
      {"books": [{"tag": str, "name": str, "digits": int (only when set)}],   # number_order
       "plays_first": [str], "genre": [str], "audio_title_junk": [str]}         # sorted sets
    The browser reads only "books" (the names, the digits, and in its order the number search)."""
    digits = dict(sb.digits)
    books = []
    for tag, name in sb.names:
        row = {"tag": tag, "name": name}
        if tag in digits:
            row["digits"] = digits[tag]
        books.append(row)
    return {"books": books, "plays_first": list(sb.plays_first), "genre": sorted(sb.genre),
            "audio_title_junk": sorted(sb.audio_title_junk)}
