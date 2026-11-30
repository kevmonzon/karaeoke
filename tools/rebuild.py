#!/usr/bin/env python3
"""
rebuild.py — rebuild the song catalog from the command line, with the server stopped or not.

    python3 tools/rebuild.py [--data DIR]

Does what the server's Rebuild button does: scans DATA_DIR (song_index) and writes
DATA_DIR/song-catalog.json (song_catalog.build). DATA_DIR is resolved as serve.py does it:
--data, else KARAEOKE_DATA_DIR, else <project>/data. In Docker:

    docker compose exec karaeoke python3 tools/rebuild.py

Prints a progress line while it works and a summary at the end. Exit status: 0 when the catalog
was written, 1 when the build failed, 2 for a bad --data directory.

Stdlib only, plus the sibling modules song_index and song_catalog. Python 3.8+.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import song_catalog  # noqa: E402
import song_index  # noqa: E402


def default_data_dir() -> str:
    """KARAEOKE_DATA_DIR, else <project>/data (serve.py's rule)."""
    app_dir = os.path.abspath(os.environ.get("KARAEOKE_APP_DIR") or os.path.dirname(HERE))
    return os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(app_dir, "data"))


def _count(n, word: str) -> str:
    """'1 problem', '2 problems', 'no songs' (n None: the catalog has no such list)."""
    if n is None:
        return "no " + word + "s"
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def summary_line(doc: dict, seconds: float) -> str:
    """The server's summary: files / songs / artists / problems."""
    songs = doc.get("songs")
    artists = doc.get("artists")
    problems = sum(1 for n in doc.get("notices") or [] if n.get("level") == "problem")
    return (f"song catalog: {_count(len(doc.get('files') or []), 'file')}, "
            f"{_count(len(songs) if isinstance(songs, list) else None, 'song')}, "
            f"{_count(len(artists) if isinstance(artists, list) else None, 'artist')}, "
            f"{_count(problems, 'problem')} ({seconds:.1f} s)")


def run(data_dir: str, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    if not os.path.isdir(data_dir):
        err.write(f"rebuild: not a directory: {data_dir}\n")
        return 2
    shown = []

    def progress(state):
        line = f"  {state.get('text') or 'Working…'}"
        if state.get("total"):
            line += f" {state.get('done')}/{state.get('total')}"
        # one line per phase text, then at most one a second
        now = time.monotonic()
        if not shown or shown[-1][0] != state.get("text") or now - shown[-1][1] > 1.0:
            shown[:] = [(state.get("text"), now)]
            out.write(line + "\n")
            out.flush()

    t0 = time.monotonic()
    out.write(f"Rebuilding the song catalog in {data_dir}\n")
    try:
        index = song_index.SongIndex(data_dir).scan()
        doc = song_catalog.build(data_dir, index=index, progress=progress)
    except Exception as exc:  # noqa: BLE001  — reported; the file on disk stays
        err.write(f"  ! song catalog: the build failed: {(str(exc) or exc.__class__.__name__)[:300]}\n")
        return 1
    out.write("  " + summary_line(doc, time.monotonic() - t0) + "\n")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild data/song-catalog.json (the server's Rebuild, offline).")
    ap.add_argument("--data", metavar="DIR", help="the data directory (default: KARAEOKE_DATA_DIR, else <project>/data)")
    args = ap.parse_args(argv)
    return run(os.path.abspath(args.data) if args.data else default_data_dir())


if __name__ == "__main__":
    sys.exit(main())
