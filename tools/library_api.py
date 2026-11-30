"""
library_api.py — the song library behind the HTTP routes: stage backgrounds, the song files
(/song/<filename>), the song catalog and library status / rebuild / add-songs check /
Pack my songs.

Split out of serve.py with the code unchanged; the routes themselves stay in serve.py's Handler.
DATA_DIR is read from serve at call time; the song index (SONG_INDEX) lives here. Stdlib plus the
sibling song_index, song_catalog, songbooks, song_files and pack modules.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import pack
import re
import song_catalog
import song_index
import songbooks
import sys
import threading
import time
import urllib.parse
from song_files import IGNORE_NAMES

_host = None   # the serve module, bound by serve.py at import: the shared settings are read from it
               # at call time, so anything set on serve (DATA_DIR, in the tests) is seen here too.


def bind(host) -> None:
    global _host
    _host = host


# Stage background media, listed by GET /api/backgrounds (see _list_backgrounds): the files
# directly in DATA_DIR/bgv and DATA_DIR/bgphoto, plus one level of sub-folders (= categories).
BG_VIDEO_EXTS = (".mp4", ".webm", ".m4v", ".mov")
BG_PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")
BG_MAX_ITEMS = 2000           # per kind; the scan runs on every request, so it stays bounded

# ---------------------------------------------------------------------------
# Stage backgrounds (M11) — GET /api/backgrounds lists DATA_DIR/bgv and DATA_DIR/bgphoto
# ---------------------------------------------------------------------------
def _bg_name_ok(name: str) -> bool:
    """A listable directory entry: not hidden, not OS litter, and representable in a URL."""
    if not name or name.startswith(".") or name.lower() in IGNORE_NAMES:
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:   # an undecodable byte name (Linux surrogate escape)
        return False
    return True


def _bg_inside(path: str, real_root: str) -> bool:
    """True when path, with every symlink resolved, is real_root or lies under it."""
    try:
        return os.path.commonpath([os.path.realpath(path), real_root]) == real_root
    except ValueError:           # different drives (Windows)
        return False


def _bg_scan_dir(path: str, real_root: str) -> tuple:
    """(file names, sub-folder names) directly in path, each sorted; ([], []) if unreadable.

    A symlink is followed only when its target stays inside real_root (the data dir): the
    listing must not advertise files from elsewhere on the machine. A dangling one is neither.
    """
    try:
        with os.scandir(path) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return [], []
    files, dirs = [], []
    for entry in entries:
        if not _bg_name_ok(entry.name):
            continue
        try:
            if entry.is_symlink() and not _bg_inside(entry.path, real_root):
                continue
            if entry.is_file():
                files.append(entry.name)
            elif entry.is_dir():
                dirs.append(entry.name)
        except OSError:
            continue
    return files, dirs


def _bg_url(folder: str, *segments: str) -> str:
    """'/bgv/<seg>/<seg>' with every segment percent-encoded on its own (UTF-8, nothing safe)."""
    return "/" + folder + "/" + "/".join(urllib.parse.quote(s, safe="") for s in segments)


def _bg_list_kind(base: str, folder: str, exts, real_root: str, cap: int) -> list:
    """The media under base: its own files (category ""), then each sub-folder's files
    (category = the folder name), all in name order, stopping at cap."""
    if cap <= 0 or not os.path.isdir(base) or not _bg_inside(base, real_root):
        return []
    items: list = []

    def take(category, names):
        for name in names:
            if len(items) >= cap:
                return
            if os.path.splitext(name)[1].lower() in exts:
                segments = (category, name) if category else (name,)
                items.append({"url": _bg_url(folder, *segments), "category": category})

    files, dirs = _bg_scan_dir(base, real_root)
    take("", files)
    for sub in dirs:
        if len(items) >= cap:
            break
        take(sub, _bg_scan_dir(os.path.join(base, sub), real_root)[0])   # one level only
    return items


def _bg_categories(items) -> list:
    return sorted({item["category"] for item in items if item["category"]})


def _list_backgrounds(data_dir: str) -> dict:
    """Pure given the directory: the GET /api/backgrounds body without "ok".

    {"videos": [{"url", "category"}], "photos": [...],
     "categories": {"videos": [...], "photos": [...]}}  — a missing folder is an empty list.
    The categories are those of the listed items (an empty sub-folder is not one), sorted.
    """
    real_root = os.path.realpath(data_dir)
    videos = _bg_list_kind(os.path.join(data_dir, "bgv"), "bgv", BG_VIDEO_EXTS, real_root,
                           BG_MAX_ITEMS)
    photos = _bg_list_kind(os.path.join(data_dir, "bgphoto"), "bgphoto", BG_PHOTO_EXTS,
                           real_root, BG_MAX_ITEMS)
    return {"videos": videos, "photos": photos,
            "categories": {"videos": _bg_categories(videos), "photos": _bg_categories(photos)}}




# ---------------------------------------------------------------------------
# Song files (M3) — GET/HEAD /song/<filename>: only what song_index.SongIndex found, by name.
# Never a zip, never a folder listing, never a path: the name is looked up, not joined.
# ---------------------------------------------------------------------------
SONG_INDEX = None                 # a song_index.SongIndex; built on first use (tests set it directly)
_SONG_INDEX_LOCK = threading.Lock()
SONG_CHUNK = 64 * 1024            # stored files stream in chunks of this size
SONG_TYPES = {                    # /song/-only types; everything else comes from Handler.extensions_map
    ".lrc": "text/plain; charset=utf-8",
    ".vtt": "text/vtt; charset=utf-8",
    ".srt": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    # song_files reads .ogg as AUDIO (an Ogg video song is .ogv); the static map's video/ogg
    # stays for /bgv/ clips.
    ".ogg": "audio/ogg",
}
_SONG_RAW_EXTS = (".mid", ".midi", ".kar")   # deflated MIDI goes out raw: the browser inflates it


def _song_index():
    """The SongIndex of DATA_DIR, scanned once on first use (thread-safe)."""
    global SONG_INDEX
    index = SONG_INDEX
    if index is None:
        with _SONG_INDEX_LOCK:
            if SONG_INDEX is None:
                SONG_INDEX = song_index.SongIndex(_host.DATA_DIR).scan()
            index = SONG_INDEX
    return index


_RANGE_RE = re.compile(r"bytes=([0-9]*)-([0-9]*)\s*$")
_RANGE_HUGE = 10 ** 18   # past the end of any file


def _range_number(digits) -> int:
    """One number of a Range header: exact below 10**18, else 10**18. Every file is smaller, so
    each answer is the one an unbounded int() gives, and no int() of thousands of digits is tried
    (Python 3.11+ refuses one of over 4,300 digits with a ValueError: audit A11)."""
    digits = digits.lstrip("0") or "0"
    return int(digits) if len(digits) <= 18 else _RANGE_HUGE


def _song_range(header, size):
    """The Range parsing of /song/ and of _serve_range, for a file of `size` bytes: (start, end)
    inclusive for a satisfiable range, "unsatisfiable" for a 416, or None to send the whole file
    (no header, a form this does not read, or a bare "bytes=-")."""
    m = _RANGE_RE.match((header or "").strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if start_s == "":  # suffix range: last N bytes
        if end_s == "":
            return None
        length = min(_range_number(end_s), size)
        start, end = size - length, size - 1
    else:
        start = _range_number(start_s)
        end = min(_range_number(end_s), size - 1) if end_s else size - 1
    if start > end or start >= size:
        return "unsatisfiable"
    return start, end


# ---------------------------------------------------------------------------
# The song catalog (M4) — DATA_DIR/song-catalog.json, written by song_catalog.build() in a daemon
# thread: at start when it is missing, and from Settings → Library → Rebuild (this computer only,
# the kiosk Exit's check). GET /song-catalog.json serves it gzipped with an ETag; GET
# /api/library/status and /api/library/notices describe it. One build at a time; a build that
# fails keeps what is on disk and reports its error in the status.
# M8, this computer only as Rebuild is: POST /api/library/check runs the add-songs check
# (tools/pack.py add) on a folder or .zip path, synchronously, reading only; POST
# /api/library/pack-my-songs runs pack.my_songs then a rebuild in the background under the same
# lock as a build. The status gains "my_songs" (files the catalog lists from data/songs/) and
# "pack" (the last Pack my songs result).
# ---------------------------------------------------------------------------
LIBRARY_CHANGED_TTL = 15.0        # secs one "your songs changed" answer (a fresh scan) is reused
LIBRARY_NOTICES_MAX = 500         # notices one GET /api/library/notices returns
LIBRARY_CHECK_MAX_FILES = 20_000  # files one POST /api/library/check may look at (it reads them all)
PACK_PROGRESS = {"phase": None, "done": 0, "total": 0, "text": "Packing your songs…"}
_library_build_lock = threading.Lock()   # held while a build or a pack runs: a second POST gets a 409
_library_check_lock = threading.Lock()   # held while an add-songs check runs (one at a time)
_library_state_lock = threading.Lock()   # guards _library_state (the build thread writes it)
# "pack": the last Pack my songs result (pack.my_songs), None until one ran.
_library_state = {"building": False, "progress": None, "error": None, "pack": None}
_catalog_body_lock = threading.Lock()    # one gzip of the catalog at a time
_catalog_body_cache = None               # ((path, size, mtime_ns), gzip body, etag)
_catalog_info_lock = threading.Lock()    # one parse of the catalog at a time
_catalog_info_cache = None               # ((path, size, mtime_ns), summary, notices, sources, songbooks)
_library_changed_lock = threading.Lock() # one fresh scan at a time
_library_changed_cache = None            # (monotonic secs, catalog key, changed?)


def _song_catalog_path() -> str:
    return os.path.join(_host.DATA_DIR, song_catalog.CATALOG_NAME)


def _file_key(path):
    """(path, size, mtime_ns) of a file, or None when there is none."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_size, st.st_mtime_ns)


def _song_catalog_body():
    """(gzip body, etag) of DATA_DIR/song-catalog.json, or None when there is none. Cached until
    the file's size or mtime changes; the ETag hashes the bytes, so it survives a restart (each
    build stamps a new "built", so a rebuild always gives a new one). Only the gzip body is kept:
    a client without gzip (rare) gets it inflated."""
    global _catalog_body_cache
    path = _song_catalog_path()
    key = _file_key(path)
    cached = _catalog_body_cache
    if key is not None and cached is not None and cached[0] == key:
        return cached[1:]
    with _catalog_body_lock:
        key = _file_key(path)              # another thread may have read it meanwhile
        cached = _catalog_body_cache
        if key is not None and cached is not None and cached[0] == key:
            return cached[1:]
        try:
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())  # the key of what is read, not of what was stat-ed
                raw = fh.read()
        except FileNotFoundError:
            return None
        etag = f'"{hashlib.sha1(raw).hexdigest()[:16]}"'
        gz = gzip.compress(raw, compresslevel=6, mtime=0)
        _catalog_body_cache = ((path, st.st_size, st.st_mtime_ns), gz, etag)
        return gz, etag


def _catalog_summary(doc) -> tuple:
    """(summary, notices, sources, songbooks) of a parsed catalog: the counts GET /api/library/status
    shows, the notices with problems first (each level in the catalog's order), the sources list
    and the catalog's "songbooks" entry (None when it has none)."""
    if not isinstance(doc, dict):
        return None, [], None, None

    def count(name):
        value = doc.get(name)
        return len(value) if isinstance(value, list) else None

    listed = doc.get("notices")
    listed = [n for n in listed if isinstance(n, dict)] if isinstance(listed, list) else []
    problems = [n for n in listed if n.get("level") == "problem"]
    notes = [n for n in listed if n.get("level") != "problem"]
    sources = doc.get("sources") if isinstance(doc.get("sources"), list) else []
    # my_songs: the files the catalog lists from data/songs/ (its source "songs"), for Pack my songs
    own = [i for i, s in enumerate(sources) if isinstance(s, dict) and s.get("path") == song_index.SONGS_DIR]
    files = doc.get("files") if isinstance(doc.get("files"), list) else []
    my_songs = sum(1 for f in files if isinstance(f, dict) and f.get("from") in own) if own else 0
    summary = {"phase": doc.get("phase"), "built": doc.get("built"), "files": count("files") or 0,
               "songs": count("songs"), "artists": count("artists"), "sources": len(sources),
               "problems": len(problems), "notes": len(notes), "my_songs": my_songs}
    return summary, problems + notes, sources, doc.get("songbooks")


def _catalog_info() -> tuple:
    """(key, summary, notices, sources, songbooks) of the catalog on disk, cached by size + mtime.
    summary is None (and sources None) when there is no catalog or it cannot be read."""
    global _catalog_info_cache
    path = _song_catalog_path()
    key = _file_key(path)
    if key is None:
        return None, None, [], None, None
    cached = _catalog_info_cache
    if cached is not None and cached[0] == key:
        return cached
    with _catalog_info_lock:
        key = _file_key(path)
        cached = _catalog_info_cache
        if key is None:
            return None, None, [], None, None
        if cached is not None and cached[0] == key:
            return cached
        try:
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())
                key = (path, st.st_size, st.st_mtime_ns)
                doc = json.loads(fh.read())
        except FileNotFoundError:
            return None, None, [], None, None
        except (OSError, ValueError, RecursionError):
            doc = None                        # unreadable: shown as "no song list", cached
        _catalog_info_cache = (key,) + _catalog_summary(doc)
        return _catalog_info_cache


def _library_changed(key, sources, books=None) -> bool:
    """Do the songs on disk differ from what the catalog was built from? A fresh SongIndex scan
    and a fresh read of DATA_DIR/songbooks.json compared by song_catalog.changed() with the
    catalog's sources and "songbooks" entry (`books`), reused for LIBRARY_CHANGED_TTL seconds
    while the catalog file stays the same (an edited songbooks.json shows within that time).
    False without a catalog, and never scanned while a build runs (the build is about to answer
    it)."""
    global _library_changed_cache
    if sources is None:
        return False
    cached = _library_changed_cache
    if cached is not None and cached[1] == key and time.monotonic() - cached[0] < LIBRARY_CHANGED_TTL:
        return cached[2]
    with _library_changed_lock:
        cached = _library_changed_cache
        if cached is not None and cached[1] == key and time.monotonic() - cached[0] < LIBRARY_CHANGED_TTL:
            return cached[2]
        if _library_build_lock.locked():
            return False
        try:
            value = song_catalog.changed({"sources": sources, "songbooks": books},
                                         song_index.SongIndex(_host.DATA_DIR).scan(),
                                         songbooks=songbooks.load(_host.DATA_DIR)[0])
        except OSError:
            value = False                     # data/songs/ unreadable: no hint rather than a wrong one
        _library_changed_cache = (time.monotonic(), key, value)
        return value


def _library_status(local: bool) -> dict:
    """GET /api/library/status. local: this request may rebuild (see _is_local_request)."""
    with _library_state_lock:
        building = _library_state["building"]
        progress = dict(_library_state["progress"]) if building and _library_state["progress"] else None
        error = _library_state["error"]
        last_pack = _library_state.get("pack")
        last_pack = json.loads(json.dumps(last_pack)) if last_pack is not None else None
    key, summary, _notices, sources, books = _catalog_info()
    changed = False if building else _library_changed(key, sources, books)
    s = summary or {}
    return {"ok": True, "exists": summary is not None, "phase": s.get("phase"),
            "built": s.get("built"), "files": s.get("files"), "songs": s.get("songs"),
            "artists": s.get("artists"), "sources": s.get("sources"), "building": building,
            "progress": progress, "changed": changed, "problems": s.get("problems", 0),
            "notes": s.get("notes", 0), "error": error, "canRebuild": local,
            "my_songs": s.get("my_songs", 0), "pack": last_pack}


def _library_notices() -> dict:
    """GET /api/library/notices: the first LIBRARY_NOTICES_MAX, problems first."""
    _key, _summary, notices, _sources, _books = _catalog_info()
    return {"ok": True, "total": len(notices), "notices": notices[:LIBRARY_NOTICES_MAX]}


def _library_progress(state) -> None:
    """song_catalog.build()'s progress hook: keep the latest state for the status."""
    snap = {k: state.get(k) for k in ("phase", "done", "total", "text")}
    with _library_state_lock:
        if _library_state["building"]:
            _library_state["progress"] = snap


def _start_library_build() -> bool:
    """Start song_catalog.build() of DATA_DIR in a daemon thread. False when one is running."""
    if not _library_build_lock.acquire(blocking=False):
        return False
    with _library_state_lock:
        _library_state.update(building=True, error=None,
                              progress={"phase": 1, "done": 0, "total": 0, "text": "Reading files…"})
    try:
        threading.Thread(target=_run_library_build, args=(_host.DATA_DIR,), name="song-catalog",
                         daemon=True).start()
    except Exception:
        with _library_state_lock:
            _library_state.update(building=False, progress=None)
        _library_build_lock.release()
        raise
    return True


def _count(n, word):
    """'1 problem', '2 problems', 'no songs' (n None: the catalog has no such list)."""
    if n is None:
        return "no " + word + "s"
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _build_catalog(data_dir, serve_first=False) -> tuple:
    """A fresh scan, then both phases of the catalog: (the scanned index or None, the error text
    or None). serve_first: SONG_INDEX becomes the scan before the catalog is built (after Pack my
    songs the old index points at files that moved; the pack serves them by the same names)."""
    global SONG_INDEX
    t0 = time.monotonic()
    index = None
    error = None
    try:
        index = song_index.SongIndex(data_dir).scan()
        if serve_first:
            with _SONG_INDEX_LOCK:
                SONG_INDEX = index
        doc = song_catalog.build(data_dir, index=index, progress=_library_progress)
    except Exception as exc:  # noqa: BLE001  — reported in the status; the file on disk stays
        error = (str(exc) or exc.__class__.__name__)[:300]
        sys.stderr.write(f"  ! song catalog: the build failed: {error}\n")
    else:
        songs = doc.get("songs")
        print(f"  song catalog: {_count(len(doc['files']), 'file')}, "
              f"{_count(len(songs) if isinstance(songs, list) else None, 'song')}, "
              f"{_count(sum(1 for n in doc['notices'] if n['level'] == 'problem'), 'problem')} "
              f"({time.monotonic() - t0:.1f} s)")
    return index, error


def _finish_library_job(index, error) -> None:
    """The end of a build or a pack thread: SONG_INDEX becomes the fresh scan so /song/ serves
    what the catalog lists, the status is updated, the lock is released (last)."""
    global SONG_INDEX, _library_changed_cache
    if index is not None:
        with _SONG_INDEX_LOCK:
            SONG_INDEX = index
    _library_changed_cache = None
    with _library_state_lock:
        _library_state.update(building=False, progress=None, error=error)
    _library_build_lock.release()


def _run_library_build(data_dir) -> None:
    """The build thread: a fresh scan, both phases, then SONG_INDEX becomes that scan so /song/
    serves what the catalog lists (new packs, new files in data/songs/)."""
    index = error = None
    try:
        index, error = _build_catalog(data_dir)
    finally:
        _finish_library_job(index, error)
    if error is None:
        try:
            _song_catalog_body()              # gzip it now, not on the first GET
        except OSError:
            pass


def _start_pack_my_songs():
    """Start Pack my songs (pack.my_songs, then a rebuild) of DATA_DIR in a daemon thread, under
    the build lock. None when a build or a pack is running, False when data/songs/ holds no
    song (nothing is started), True when it started."""
    if not _library_build_lock.acquire(blocking=False):
        return None
    try:
        if pack.songs_to_pack(_host.DATA_DIR) == 0:
            _library_build_lock.release()
            return False
        with _library_state_lock:
            _library_state.update(building=True, error=None, progress=dict(PACK_PROGRESS))
        threading.Thread(target=_run_pack_my_songs, args=(_host.DATA_DIR,), name="pack-my-songs",
                         daemon=True).start()
    except Exception:
        with _library_state_lock:
            _library_state.update(building=False, progress=None)
        _library_build_lock.release()
        raise
    return True


def _run_pack_my_songs(data_dir) -> None:
    """The pack thread: pack.my_songs (its result becomes status "pack"), then — when anything
    changed — a rebuild of the catalog, all under the build lock."""
    index = error = None
    rebuild = True
    try:
        try:
            _code, result = pack.my_songs(data_dir, out_stream=io.StringIO())
            rebuild = bool(result.get("ok"))   # a refusal wrote and moved nothing
        except Exception as exc:  # noqa: BLE001  — said in the status; whatever happened, rebuild
            text = (str(exc) or exc.__class__.__name__)[:300]
            result = {"ok": False, "pack": None, "songs": 0, "trash": None, "error": text,
                      "reasons": []}
        with _library_state_lock:
            _library_state["pack"] = result
        if result.get("ok"):
            print(f"  Pack my songs: {result['songs']} songs → song_packs/{result['pack']}; "
                  f"the originals are in {result['trash']}")
        else:
            sys.stderr.write(f"  ! Pack my songs: {result.get('error')}\n")
        if rebuild:
            with _library_state_lock:
                _library_state["progress"] = {"phase": 1, "done": 0, "total": 0, "text": "Reading files…"}
            index, error = _build_catalog(data_dir, serve_first=True)
    finally:
        _finish_library_job(index, error)
    if rebuild and error is None:
        try:
            _song_catalog_body()
        except OSError:
            pass
