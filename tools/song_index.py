#!/usr/bin/env python3
"""
song_index.py — every song file the server may serve, found by filename, read in place.

Two kinds of source, both under DATA_DIR:
  data/songs/            your own files, any sub-folders; walked, never changed
  data/song_packs/*.zip  ordinary zips (song files + an optional karaeoke-pack.json and
                         karaeoke-answers.csv); NEVER extracted

The index maps a filename (compared by song_files.norm_name) to exactly one Entry. The same name in
several places follows one order: data/songs/ first, then the packs newest first (by modified time,
then by pack filename, descending). Inside data/songs/, two sub-folders holding one name keep the
first in path order. Every name that loses gets a "note" notice; nothing is dropped silently.

Safety (the server relies on these):
  * Zip entry names are NAMES, never paths: nothing is ever joined to a disk path from an entry name.
    An entry whose name is absolute ("/x", "C:x"), has a ".." segment or a backslash is skipped
    with a "problem" notice. Directory entries are skipped silently.
  * Encrypted entries and compression methods other than stored (0) and deflated (8) are skipped with
    a "problem" notice. A file in data/song_packs/ that is not a readable zip gives one "problem".
  * Symbolic links under data/songs/ are not followed (a "note" notice). Hidden files, hidden
    sub-folders (".git", ".Trashes") and song_files.IGNORE_NAMES are skipped silently, as
    pair_files() skips them.
  * Before bytes are read from a pack, the pack is stat()-ed again; if its size or mtime changed
    since the scan, that pack is re-scanned first (another process may have replaced it). A file in
    data/songs/ that vanished or changed is re-stat-ed the same way. Reads go by offset (os.pread or
    seek+read on a file opened per request); no zip member is ever written to disk.
  * Inflating is capped: inflate() refuses an entry whose declared or actual size passes INFLATE_CAP.
  * karaeoke-pack.json and karaeoke-answers.csv (PACK_MANIFEST, PACK_ANSWERS) are never entries,
    in any folder of a pack or of data/songs/, so they are never served and never a notice; they
    count in their source's digest. read_manifest() / read_answers() read a pack's top-level ones.

Stdlib only, Python 3.7+. Pure logic: no HTTP here (serve.py owns /song/<filename>).
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import struct
import threading
import zipfile
import zlib

from song_files import IGNORE_NAMES, norm_name

PACK_DIR = "song_packs"
SONGS_DIR = "songs"
PACK_MANIFEST = "karaeoke-pack.json"     # read by later steps; never served, never a song
PACK_ANSWERS = "karaeoke-answers.csv"    # M9: the review answers a pack carries; never served, never a song
_NOT_SONGS = frozenset((PACK_MANIFEST, PACK_ANSWERS))   # never entries, yet digest lines (Safety)
INFLATE_CAP = 32 * 1024 * 1024            # bytes; lyrics and MIDI are far smaller

# Notice texts (exact strings, shared with the catalog and the tests). {other} is a source path.
NOTICE_SHADOWED = "the same name in {other} is used instead"
NOTICE_UNSAFE_NAME = "an entry name that is not a plain name; skipped"
NOTICE_ENCRYPTED = "encrypted entry; skipped"
NOTICE_METHOD = "compression method not supported; skipped"
NOTICE_BAD_ZIP = "not a readable zip"
NOTICE_SYMLINK = "a link; not followed"

# ---------------------------------------------------------------- private constants

_STORED, _DEFLATED = 0, 8
_LOCAL_HEADER = 30                          # fixed part of a zip local file header
_LOCAL_SIGNATURE = b"PK\x03\x04"
_FLAG_ENCRYPTED = 0x0001
_FLAG_UTF8 = 0x0800                         # general purpose bit 11: the name is UTF-8
_EXTRA_UNICODE_PATH = 0x7075                # Info-ZIP Unicode Path extra field
_DRIVE = re.compile(r"[A-Za-z]:")           # "C:x" — a drive-relative Windows path
# Opened per read, never kept: O_NOFOLLOW so a file swapped for a link after the scan is refused,
# O_NONBLOCK so a file swapped for a FIFO cannot park the thread (no effect on regular files).
_OPEN_FLAGS = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
               | getattr(os, "O_NONBLOCK", 0))
_GONE_ERRNOS = frozenset((errno.ENOENT, errno.ENOTDIR, errno.ELOOP))
_TRIES = 3                                  # re-stat / re-scan rounds before a read gives up
_HAS_PREAD = hasattr(os, "pread")


def _is_skipped(name: str) -> bool:
    """Hidden files and IGNORE_NAMES: the same test as song_files._is_skipped (pair_files)."""
    return name.startswith(".") or name.lower() in IGNORE_NAMES


def _name_key(name: str) -> str:
    """norm_name(name), with a fast path: printable ASCII is already NFC and has no Cc."""
    if name.isascii() and name.isprintable():
        return name
    return norm_name(name)


def _notice(level: str, path: str, text: str) -> dict:
    return {"level": level, "path": path, "text": text}


def _digest_line(rel: str, size: int, tag) -> str:
    return "%s\0%d\0%s\n" % (rel, size, tag)


def _digest(lines) -> str:
    h = hashlib.sha1()
    for line in sorted(lines):
        h.update(line.encode("utf-8", "surrogatepass"))
    return h.hexdigest()[:12]


def _unsafe_name(name: str) -> bool:
    """Not a plain name: absolute ("/x", "C:x"), a ".." segment, a backslash — or a NUL, which
    zipfile would silently cut the name at."""
    return ("\\" in name or "\x00" in name or name.startswith("/")
            or _DRIVE.match(name) is not None or ".." in name.split("/"))


def _unicode_path(extra: bytes, name_crc: int):
    """The UTF-8 name of an Info-ZIP Unicode Path extra field (0x7075) that still matches the
    header name's CRC, else None. Parsed here so every Python version reads names alike (3.12+
    zipfile applies it to ZipInfo.filename, 3.7 does not)."""
    pos = 0
    while pos + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, pos)
        data = extra[pos + 4:pos + 4 + length]
        pos += 4 + length
        if kind != _EXTRA_UNICODE_PATH or len(data) < 5 or data[0] != 1:
            continue
        if struct.unpack_from("<I", data, 1)[0] != name_crc:
            continue
        try:
            name = data[5:].decode("utf-8")
        except UnicodeDecodeError:
            return None
        return name or None
    return None


def _entry_name(info) -> str:
    """The entry name exactly as the central directory holds it (ZipInfo.orig_filename: before
    zipfile cuts it at a NUL or turns os.sep into "/"). A name without the UTF-8 flag that is
    valid UTF-8 is read as UTF-8 (macOS Finder / ditto zips write UTF-8 without the flag);
    anything else stays cp437, as the zip format says."""
    name = info.orig_filename
    utf8 = bool(info.flag_bits & _FLAG_UTF8)
    try:
        raw = name.encode("utf-8" if utf8 else "cp437")
    except UnicodeEncodeError:              # not decoded the way this function expects
        return name
    unicode_name = _unicode_path(info.extra, zlib.crc32(raw) & 0xFFFFFFFF)
    if unicode_name is not None:
        return unicode_name
    if not utf8:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return name


def _open_regular(path: str):
    """(fd, fstat) of a regular file opened for reading, or (None, None) when it is gone (or is
    now a link or not a regular file). Other errors (permissions) propagate."""
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError as exc:
        if exc.errno in _GONE_ERRNOS:
            return None, None
        raise
    try:
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return None, None
    return fd, st


def _pread(fd: int, offset: int, length: int) -> bytes:
    """Up to `length` bytes at `offset` (fewer only at end of file)."""
    parts = []
    while length > 0:
        if _HAS_PREAD:
            chunk = os.pread(fd, length, offset)
        else:                                   # Windows: the fd is ours alone, so seek is safe
            os.lseek(fd, offset, os.SEEK_SET)
            chunk = os.read(fd, length)
        if not chunk:
            break
        parts.append(chunk)
        offset += len(chunk)
        length -= len(chunk)
    return b"".join(parts)


def _data_offset(fd: int, entry) -> int:
    """Where a zip entry's bytes start: after the LOCAL header, whose name and extra lengths may
    differ from the central directory's. Read on first use and cached on the entry."""
    offset = entry._data
    if offset is None:
        if entry.method == _STORED and entry._csize != entry.size:
            raise ValueError("stored zip entry whose two sizes disagree")
        head = _pread(fd, entry._offset, _LOCAL_HEADER)
        if len(head) != _LOCAL_HEADER or head[:4] != _LOCAL_SIGNATURE:
            raise ValueError("no zip local header at offset %d" % entry._offset)
        name_len, extra_len = struct.unpack_from("<HH", head, 26)
        offset = entry._offset + _LOCAL_HEADER + name_len + extra_len
        if offset + entry._csize > entry._pack_size:
            raise ValueError("zip entry runs past the end of the pack")
        entry._data = offset
    return offset


def _inflate_raw(raw: bytes) -> bytes:
    """Inflate a raw DEFLATE stream, refusing output past INFLATE_CAP or a truncated stream."""
    cap = INFLATE_CAP
    d = zlib.decompressobj(-15)
    try:
        out = d.decompress(raw, cap + 1)
        if len(out) > cap:
            raise ValueError("inflates past INFLATE_CAP (%d bytes)" % cap)
        out += d.flush()
    except zlib.error as exc:
        raise ValueError("bad deflate stream: %s" % exc) from exc
    if len(out) > cap:
        raise ValueError("inflates past INFLATE_CAP (%d bytes)" % cap)
    if not d.eof:
        raise ValueError("truncated deflate stream")
    return out


def _gone(entry):
    return FileNotFoundError(errno.ENOENT, "song file gone or changed since the scan", entry._rel)


# ---------------------------------------------------------------- the tables


class Entry:
    """One servable file. Attributes (read-only by convention):
      filename   the name as stored (no folder part)            e.g. "05973 - Police - Roxanne - SBA.kar"
      folder     its folder inside the source, "/"-separated, "" at the top
      source     index into SongIndex.sources
      path       absolute path of the zip, or of the file in data/songs/
      size       uncompressed size in bytes
      stored     True when the bytes on disk ARE the file (data/songs/ files and stored zip entries)
      method     0 (stored) or 8 (deflated); 0 for data/songs/ files
      rev        zip CRC-32 as 8 lower-case hex digits, or "<size>-<mtime in whole seconds>" for a
                 data/songs/ file; changes whenever the file's bytes do
    plus private fields the reader needs (the zip local-header offset, compressed size, the pack's
    scanned size and mtime_ns)."""

    __slots__ = ("filename", "folder", "source", "path", "size", "stored", "method", "rev",
                 "_key", "_rel", "_zip", "_mtime_ns", "_offset", "_csize", "_crc",
                 "_pack_size", "_pack_mtime_ns", "_data")

    def __init__(self, filename, folder, path, size, method, rev, mtime_ns=0, zip_fields=None):
        self.filename = filename
        self.folder = folder
        self.source = -1                        # set when the tables are merged
        self.path = path
        self.size = size
        self.method = method
        self.stored = method == _STORED
        self.rev = rev
        self._key = _name_key(filename)
        self._rel = folder + "/" + filename if folder else filename
        self._mtime_ns = mtime_ns               # data/songs/ files: what the re-stat compares
        if zip_fields is None:
            self._zip = False
            self._offset, self._csize, self._crc = 0, size, None
            self._pack_size = self._pack_mtime_ns = 0
            self._data = 0
        else:
            self._zip = True
            (self._offset, self._csize, self._crc,
             self._pack_size, self._pack_mtime_ns) = zip_fields
            self._data = None                   # the local header is read on first use

    def _copy(self, source: int) -> "Entry":
        twin = Entry.__new__(Entry)
        for slot in Entry.__slots__:
            setattr(twin, slot, getattr(self, slot))
        twin.source = source
        return twin

    def __repr__(self):
        return "Entry(%r, folder=%r, source=%d, rev=%s)" % (self.filename, self.folder,
                                                            self.source, self.rev)


class _Source:
    """One source (data/songs/ or one pack) as scanned: never changed once readers can see it."""

    __slots__ = ("label", "path", "pack", "size", "mtime_ns", "mtime", "index", "candidates",
                 "by_rel", "notices", "digest", "tops")

    def __init__(self, label, path, pack, st, candidates, notices, lines, tops=None):
        self.label = label                      # "songs" or "song_packs/<name>.zip"
        self.path = path
        self.pack = pack
        self.size = st.st_size if st is not None else 0
        self.mtime_ns = st.st_mtime_ns if st is not None else 0
        self.mtime = st.st_mtime if st is not None else 0.0
        self.index = -1
        # Path order: the "folder/filename" strings, sorted; equal names keep zip order.
        self.candidates = tuple(sorted(candidates, key=lambda e: e._rel))
        self.by_rel = {}
        for e in self.candidates:
            self.by_rel.setdefault(e._rel, e)
        self.notices = tuple(notices)
        self.digest = _digest(lines)
        # A pack's first top-level PACK_MANIFEST / PACK_ANSWERS as the scan read them from its
        # central directory: name -> (flag_bits, method, size, crc, header offset, compressed size)
        self.tops = dict(tops or {})

    def _indexed(self, index: int) -> "_Source":
        """This source numbered `index`. A fresh source is numbered in place (no reader has it
        yet); a published one is copied, so tables a reader already holds never change."""
        if self.index == index:
            return self
        if self.index == -1:
            self.index = index
            for e in self.candidates:
                e.source = index
            return self
        twin = _Source.__new__(_Source)
        for slot in _Source.__slots__:
            setattr(twin, slot, getattr(self, slot))
        twin.index = index
        twin.candidates = tuple(e._copy(index) for e in self.candidates)
        twin.by_rel = {}
        for e in twin.candidates:
            twin.by_rel.setdefault(e._rel, e)
        return twin


class _State:
    """Everything one scan produced. Swapped whole; never mutated after publication."""

    __slots__ = ("sources", "songs", "packs", "by_name", "notices", "dir_notices", "ordered")

    def __init__(self, sources=(), by_name=None, notices=(), dir_notices=()):
        self.sources = tuple(sources)
        self.songs = self.sources[0] if self.sources else None
        self.packs = {s.path: s for s in self.sources[1:]}
        self.by_name = by_name or {}
        self.notices = tuple(notices)
        self.dir_notices = tuple(dir_notices)   # song_packs/ items that are not packs
        self.ordered = None                     # entries(), sorted on first use


def _merge(songs, packs, dir_notices) -> _State:
    """Apply the winning order: data/songs/ first, then packs newest first (mtime, then pack
    filename, descending); inside a source, path order. Every loser gets a NOTICE_SHADOWED."""
    ordered = sorted(packs, key=lambda s: (s.mtime_ns, s.label), reverse=True)
    sources = [s._indexed(i) for i, s in enumerate([songs] + ordered)]
    by_name = {}
    notices = list(dir_notices)
    for src in sources:
        notices.extend(src.notices)
        for e in src.candidates:
            winner = by_name.get(e._key)
            if winner is None:
                by_name[e._key] = e
            else:
                notices.append(_notice("note", src.label + "/" + e._rel,
                                       NOTICE_SHADOWED.format(other=sources[winner.source].label)))
    notices.sort(key=lambda n: (n["path"], n["text"]))
    return _State(sources, by_name, notices, dir_notices)


class SongIndex:
    """Build with SongIndex(data_dir).scan(); thread-safe for concurrent lookups and reads while a
    scan() or a pack re-scan replaces the tables (build new tables, then swap under a lock)."""

    def __init__(self, data_dir: str):
        self._data_dir = os.path.abspath(data_dir)
        self._songs_dir = os.path.join(self._data_dir, SONGS_DIR)
        self._pack_dir = os.path.join(self._data_dir, PACK_DIR)
        self._lock = threading.Lock()           # one writer at a time; readers never wait on it
        self._state = _State()

    def scan(self) -> "SongIndex":
        """(Re)build everything from disk. Returns self. A missing data/songs/ or data/song_packs/
        is simply empty. Fast: zip central directories only, no member data."""
        with self._lock:
            songs = self._scan_songs()
            packs, dir_notices = [], []
            for name in self._pack_names():
                src, notes = self._scan_pack(name)
                if src is not None:
                    packs.append(src)
                dir_notices.extend(notes)
            self._state = _merge(songs, packs, dir_notices)
        return self

    @property
    def sources(self) -> list:
        """[{"path": "songs" | "song_packs/<name>.zip", "files": int, "size": int (packs only),
             "modified": float (packs only, seconds), "digest": str}] — data/songs/ first, then the
        packs in winning order. digest = first 12 hex digits of SHA-1 over the sorted
        "folder/filename\\0size\\0mtime_or_crc\\n" lines of that source; any rename, edit, add or
        remove changes it."""
        out = []
        for s in self._state.sources:
            row = {"path": s.label, "files": len(s.candidates)}
            if s.pack:
                row["size"] = s.size
                row["modified"] = s.mtime
            row["digest"] = s.digest
            out.append(row)
        return out

    @property
    def notices(self) -> list:
        """[{"level": "problem" | "note", "path": "<source path>/<folder/filename>", "text": str}],
        sorted by path then text. The texts are the NOTICE_* strings above (formatted)."""
        return [dict(n) for n in self._state.notices]

    def entries(self) -> list:
        """Every winning Entry, sorted by (source, folder, filename)."""
        state = self._state
        if state.ordered is None:
            state.ordered = tuple(sorted(state.by_name.values(),
                                         key=lambda e: (e.source, e.folder, e.filename)))
        return list(state.ordered)

    def lookup(self, filename: str):
        """The winning Entry for this filename (compared by norm_name), or None."""
        return self._state.by_name.get(_name_key(filename))

    def read_range(self, entry, start: int, length: int) -> bytes:
        """Bytes [start, start+length) of a STORED entry (entry.stored is True), read in place.
        Raises ValueError for a deflated entry or a range outside the file; re-stats first (see
        Safety) and raises FileNotFoundError when the entry is gone after a re-scan.
        ("Gone" includes changed: the same source no longer holds this name with this rev, size
        and method. A zero-length read is a cheap freshness check.)"""
        if not entry.stored:
            raise ValueError("a deflated entry has no byte ranges; use read_raw() or inflate()")
        if start < 0 or length < 0 or start + length > entry.size:
            raise ValueError("range %d+%d outside a %d-byte file" % (start, length, entry.size))
        fd, cur = self._open_current(entry)
        try:
            base = _data_offset(fd, cur) if cur._zip else 0
            data = _pread(fd, base + start, length)
        finally:
            os.close(fd)
        if len(data) != length:
            raise ValueError("short read: the file is shorter than its scan")
        return data

    def read_raw(self, entry) -> bytes:
        """The entry's bytes exactly as on disk: the raw DEFLATE stream of a deflated entry (no zlib
        header), or the file itself when stored. Used to pass compressed MIDI to the browser, whose
        toMidiBytes() inflates anything that does not start with MThd.
        (A deflated entry whose raw stream passes INFLATE_CAP is refused with ValueError: it would
        inflate past the cap anyway. Re-stats first, like read_range.)"""
        if not entry.stored and entry._csize > INFLATE_CAP:
            raise ValueError("compressed entry past INFLATE_CAP (%d bytes)" % INFLATE_CAP)
        return self._read_whole(entry)[1]

    def inflate(self, entry) -> bytes:
        """The entry's real bytes (inflated when deflated), checked against the zip CRC-32. Raises
        ValueError past INFLATE_CAP or on a CRC mismatch."""
        if entry.size > INFLATE_CAP or (not entry.stored and entry._csize > INFLATE_CAP):
            raise ValueError("entry declares more than INFLATE_CAP (%d bytes)" % INFLATE_CAP)
        cur, raw = self._read_whole(entry)
        data = _inflate_raw(raw) if cur.method == _DEFLATED else raw
        if len(data) != cur.size:
            raise ValueError("entry is %d bytes, its zip entry says %d" % (len(data), cur.size))
        if cur._zip and (zlib.crc32(data) & 0xFFFFFFFF) != cur._crc:
            raise ValueError("CRC-32 mismatch")
        return data

    def read_manifest(self, source: int):
        """The PACK_MANIFEST at the top level of pack `source` (an index into sources), parsed:
        a dict, or None for data/songs/ and for a pack without one (as scanned: such a pack is not
        opened). Read in place with the same checks as a song entry (not encrypted, stored or
        deflated, the local header, INFLATE_CAP, the zip CRC-32), from the pack exactly as
        scanned, where the scan found it: one whose size or mtime changed since the scan is not
        read (scan again). The first top-level entry of that name counts, as for songs. Raises
        ValueError when it cannot be read (any of those checks, the pack gone or changed, text
        that is not UTF-8 JSON, JSON that is not an object) and IndexError for a source that does
        not exist. Shape checks are the caller's (song_catalog.py)."""
        data = self._read_top(source, PACK_MANIFEST, "the song list")
        if data is None:
            return None
        try:
            doc = json.loads(data.decode("utf-8-sig"))
        except RecursionError as exc:          # "[[[[…" nested past the parser's limit
            raise ValueError("the song list nests too deeply") from exc
        if not isinstance(doc, dict):
            raise ValueError("the song list is not a JSON object")
        return doc

    def read_answers(self, source: int):
        """The PACK_ANSWERS at the top level of pack `source` (an index into sources): its bytes
        exactly as packed (a UTF-8 review-answers CSV, BOM and all), or None for data/songs/ and
        for a pack without one. Read in place with read_manifest()'s checks (the first top-level
        entry of that name; not encrypted, stored or deflated, the local header, INFLATE_CAP, the
        zip CRC-32; the pack exactly as scanned). Raises ValueError when it cannot be read and
        IndexError for a source that does not exist. Decoding and parsing are the caller's
        (song_catalog.library_answers)."""
        return self._read_top(source, PACK_ANSWERS, "the review answers")

    def _read_top(self, source: int, name: str, what: str):
        """The bytes of the first top-level entry `name` of pack `source`, checked as read_manifest
        says; None for data/songs/ and for a pack whose scan found none (then the pack is not even
        opened). Where the entry sits comes from the scan (_Source.tops), so the central directory
        is not read again: the pack must still be exactly as scanned (size + mtime_ns), the same
        check every song read makes. `what` names the entry in errors."""
        state = self._state
        if not 0 <= source < len(state.sources):
            raise IndexError("no source %d" % source)
        src = state.sources[source]
        top = src.tops.get(name) if src.pack else None
        if top is None:
            return None
        flags, method, size, crc, offset, csize = top
        try:
            fd, st = _open_regular(src.path)
        except OSError as exc:
            raise ValueError("the pack cannot be opened: %s" % exc) from exc
        if fd is None:
            raise ValueError("the pack is gone since the scan")
        try:
            if (st.st_size, st.st_mtime_ns) != (src.size, src.mtime_ns):
                raise ValueError("the pack changed since the scan")
            if flags & _FLAG_ENCRYPTED:
                raise ValueError("%s is encrypted" % what)
            if method not in (_STORED, _DEFLATED):
                raise ValueError("%s uses an unsupported compression method" % what)
            entry = Entry(name, "", src.path, size, method, "%08x" % crc,
                          zip_fields=(offset, csize, crc, st.st_size, st.st_mtime_ns))
            if entry.size > INFLATE_CAP or entry._csize > INFLATE_CAP:
                raise ValueError("%s declares more than INFLATE_CAP (%d bytes)"
                                 % (what, INFLATE_CAP))
            raw = _pread(fd, _data_offset(fd, entry), entry._csize)
        finally:
            os.close(fd)
        if len(raw) != entry._csize:
            raise ValueError("short read: the pack is shorter than its scan")
        data = _inflate_raw(raw) if entry.method == _DEFLATED else raw
        if len(data) != entry.size:
            raise ValueError("%s is %d bytes, its zip entry says %d"
                             % (what, len(data), entry.size))
        if (zlib.crc32(data) & 0xFFFFFFFF) != entry._crc:
            raise ValueError("CRC-32 mismatch")
        return data

    # ------------------------------------------------------------ reading

    def _read_whole(self, entry):
        """(current entry, its bytes as on disk), after the re-stat."""
        fd, cur = self._open_current(entry)
        try:
            if cur._zip:
                want = cur._csize
                if cur.method == _DEFLATED and want > INFLATE_CAP:
                    raise ValueError("compressed entry past INFLATE_CAP (%d bytes)" % INFLATE_CAP)
                data = _pread(fd, _data_offset(fd, cur), want)
            else:
                want = cur.size
                data = _pread(fd, 0, want)
        finally:
            os.close(fd)
        if len(data) != want:
            raise ValueError("short read: the file is shorter than its scan")
        return cur, data

    def _open_current(self, entry):
        """Open the file behind `entry` and make sure the tables describe exactly what was opened:
        the fstat of the open file must match the current scan (pack size + mtime_ns, or the
        data/songs/ file's size + mtime_ns), else that source is re-scanned and checked again.
        Returns (fd, current Entry); the caller closes fd. The current entry must still be the
        same file (rev, size, method) or this raises FileNotFoundError."""
        for _ in range(_TRIES):
            state = self._state
            src = state.packs.get(entry.path) if entry._zip else state.songs
            cur = src.by_rel.get(entry._rel) if src is not None else None
            fd, st = _open_regular(entry.path)
            if st is not None:
                seen = (st.st_size, st.st_mtime_ns)
                if entry._zip:
                    fresh = src is not None and (src.size, src.mtime_ns) == seen
                else:
                    fresh = cur is not None and (cur.size, cur._mtime_ns) == seen
                if fresh:
                    same = (cur is not None
                            and (cur.rev, cur.size, cur.method) == (entry.rev, entry.size, entry.method))
                    if same:
                        return fd, cur
                    os.close(fd)
                    raise _gone(entry)
                os.close(fd)
            elif (src if entry._zip else cur) is None:
                raise _gone(entry)              # gone, and the tables already say so
            if entry._zip:
                self._refresh_pack(entry.path, src)
            else:
                self._refresh_songs(src)
        raise _gone(entry)

    def _refresh_pack(self, path: str, seen) -> None:
        """Re-scan one pack and swap the tables, unless another thread already replaced `seen`."""
        with self._lock:
            state = self._state
            if state.songs is None or state.packs.get(path) is not seen:
                return
            name = os.path.basename(path)
            label = PACK_DIR + "/" + name
            src, notes = self._scan_pack(name)
            packs = [s for p, s in state.packs.items() if p != path]
            if src is not None:
                packs.append(src)
            dir_notices = [n for n in state.dir_notices if n["path"] != label] + notes
            self._state = _merge(state.songs, packs, dir_notices)

    def _refresh_songs(self, seen) -> None:
        """Re-walk data/songs/ and swap the tables, unless another thread already did."""
        with self._lock:
            state = self._state
            if state.songs is None or state.songs is not seen:
                return
            self._state = _merge(self._scan_songs(), list(state.packs.values()), state.dir_notices)

    # ------------------------------------------------------------ scanning

    def _scan_songs(self) -> _Source:
        """Walk data/songs/ without following links."""
        found, notices, lines = [], [], []
        stack = [(self._songs_dir, "")]
        while stack:
            abs_dir, folder = stack.pop()
            try:
                with os.scandir(abs_dir) as it:
                    items = list(it)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                if not folder:
                    raise                       # data/songs/ itself unreadable: say so
                continue                        # an unreadable sub-folder holds nothing we can serve
            for de in items:
                name = de.name
                rel = folder + "/" + name if folder else name
                try:
                    if de.is_symlink():
                        if not _is_skipped(name):
                            lst = de.stat(follow_symlinks=False)
                            notices.append(_notice("note", SONGS_DIR + "/" + rel, NOTICE_SYMLINK))
                            lines.append(_digest_line(rel, lst.st_size, lst.st_mtime_ns))
                        continue
                    if de.is_dir(follow_symlinks=False):
                        if not name.startswith("."):   # .git, .Trashes, .Spotlight-V100: never songs
                            stack.append((de.path, rel))
                        continue
                    if _is_skipped(name) or not de.is_file(follow_symlinks=False):
                        continue
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue                    # vanished while walking
                lines.append(_digest_line(rel, st.st_size, st.st_mtime_ns))
                if name in _NOT_SONGS:
                    continue
                found.append(Entry(name, folder, de.path, st.st_size, _STORED,
                                   "%d-%d" % (st.st_size, st.st_mtime_ns // 1000000000),
                                   mtime_ns=st.st_mtime_ns))
        return _Source(SONGS_DIR, self._songs_dir, False, None, found, notices, lines)

    def _pack_names(self) -> list:
        try:
            names = os.listdir(self._pack_dir)
        except (FileNotFoundError, NotADirectoryError):
            return []
        return sorted(n for n in names if not _is_skipped(n))

    def _scan_pack(self, name: str):
        """(_Source or None, notices about this song_packs/ item). Reads the central directory
        through one open file, so the size and mtime it records are those of what it read."""
        path = os.path.join(self._pack_dir, name)
        label = PACK_DIR + "/" + name
        try:
            lst = os.lstat(path)
        except FileNotFoundError:
            return None, []
        except OSError:
            return None, [_notice("problem", label, NOTICE_BAD_ZIP)]
        if stat.S_ISLNK(lst.st_mode):
            return None, [_notice("note", label, NOTICE_SYMLINK)]
        if stat.S_ISDIR(lst.st_mode):
            return None, []
        if not stat.S_ISREG(lst.st_mode):
            return None, [_notice("problem", label, NOTICE_BAD_ZIP)]
        try:
            fd, st = _open_regular(path)
        except OSError:
            return None, [_notice("problem", label, NOTICE_BAD_ZIP)]
        if fd is None:
            if os.path.islink(path):
                return None, [_notice("note", label, NOTICE_SYMLINK)]
            return None, []                     # gone since the lstat
        try:
            fh = os.fdopen(fd, "rb")
        except Exception:  # noqa: BLE001
            os.close(fd)
            return None, [_notice("problem", label, NOTICE_BAD_ZIP)]
        try:
            with fh:
                with zipfile.ZipFile(fh) as zf:
                    infos = zf.infolist()
        except Exception:  # noqa: BLE001  — any failure to read the directory is one problem
            return None, [_notice("problem", label, NOTICE_BAD_ZIP)]
        return self._pack_source(label, path, st, infos), []

    @staticmethod
    def _pack_source(label: str, path: str, st, infos) -> _Source:
        found, notices, lines, tops = [], [], [], {}
        for info in infos:
            name = _entry_name(info)
            if name.endswith("/"):
                continue                        # a directory entry
            crc = "%08x" % info.CRC
            if _unsafe_name(name):
                notices.append(_notice("problem", label + "/" + name, NOTICE_UNSAFE_NAME))
                lines.append(_digest_line(name, info.file_size, crc))
                continue
            folder, _, filename = name.rpartition("/")
            if _is_skipped(filename):
                continue
            lines.append(_digest_line(name, info.file_size, crc))
            if filename in _NOT_SONGS:
                if not folder:                  # the one read_manifest / read_answers read: the first
                    tops.setdefault(filename, (info.flag_bits, info.compress_type, info.file_size,
                                               info.CRC, info.header_offset, info.compress_size))
                continue
            if info.flag_bits & _FLAG_ENCRYPTED:
                notices.append(_notice("problem", label + "/" + name, NOTICE_ENCRYPTED))
                continue
            if info.compress_type not in (_STORED, _DEFLATED):
                notices.append(_notice("problem", label + "/" + name, NOTICE_METHOD))
                continue
            found.append(Entry(filename, folder, path, info.file_size, info.compress_type, crc,
                               zip_fields=(info.header_offset, info.compress_size, info.CRC,
                                           st.st_size, st.st_mtime_ns)))
        return _Source(label, path, True, st, found, notices, lines, tops)
