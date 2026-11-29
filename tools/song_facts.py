#!/usr/bin/env python3
"""
song_facts.py — the facts of one song file, read from its bytes: length, lyric lines, health and the
content hash (song packs M8). Used for files in data/songs/ (tools/song_catalog.py), for packing
your own songs (tools/pack.py my-songs) and by the add-songs check.

    file_facts(read, size, kind, filename, *, lyrics_read=None, lyrics_size=None, lyrics_name=None)
      -> {"length_s": float, "lyric_lines": int, "health": "ok" | "check" | "broken",
          "content_hash": str}

A key is LEFT OUT when it cannot be known, never None. Keys come in that order.

CONTENT HASH  the first 12 hex digits of SHA-1 over the decoded bytes: a MIDI file that does not
  start with b"MThd" is raw-inflated first (song_index._inflate_raw, as tools/pack.py content_hash()
  does — a test keeps the two equal), anything else is hashed as it is, the whole file. Always there.

MIDI (.mid .midi .kar)  ported from the masterlist builder
  (~/code/2026-11-26-karaeoke-masterlist/2026-11-26-build-masterlist.py: parse_midi, tick_clock,
  build_lyrics, midi_columns, the health block of scan), so the values equal the masterlist's for
  every library file (tools/check-song-facts.py proves it on the real library):
    length_s     the end of the last note, in seconds, rounded to 0.1 (tempo map; SMPTE timing);
                 left out when the file has no notes or cannot be read
    lyric_lines  lines from the lyric (0x05) events, or the text (0x01) events when there are none
                 (KAR), by the app's line rules; left out when the file cannot be read
    health       "broken": not a MIDI and does not inflate, the parser fails, no notes, shorter than
                 5 s, or a data byte with no running status (the app's synth rejects it);
                 "check": shorter than 30 s, longer than 10 min, no lyrics, a silence of 30 s or
                 more, a tail of 60 s or more after the last note, or any other damage (a track cut
                 off, junk between tracks, tracks missing); else "ok"

AUDIO
    length_s     MP3 only: from the frame headers, as ffprobe (the masterlist's reader) gets it —
                 the Xing / Info / VBRI frame count when the first frame carries one, else the
                 bytes from the first frame to the end of the file over the bit rate FFmpeg's
                 probe settles on (a CBR file's own bit rate). Other formats: left out.
    lyric_lines  from the paired lyrics file: .lrc as the masterlist reads it (a line with a
                 [mm:ss] stamp and words), .vtt / .srt as the app reads cues (lyrics-formats.js
                 parseCues), .txt as its plain-text lines, a .mid / .kar sidecar as a MIDI's lyric
                 lines. Left out with no lyrics file, or one that cannot be read.
    health       MP3 only, by the masterlist's rules for an MP3: "broken" when no audio frame can
                 be found or it is shorter than 5 s, or its MIDI sidecar is rejected by the synth;
                 "check" for no lyrics file, no lyric lines, a lyrics file that cannot be read or is
                 damaged, shorter than 30 s, longer than 10 min; else "ok". Other formats: left out
                 (whether the audio plays cannot be told from here).
VIDEO           content_hash only.

Bad bytes never raise: a file that cannot be read as what its name says is health "broken" (a MIDI,
an MP3) and keeps its content_hash. Errors raised by `read` / `lyrics_read` themselves (the file is
gone or changed now) are not facts of the file: they propagate, and the caller decides.

Stdlib only. Python 3.7+.
Author: Elaina, the Ashen Engineer
"""

from __future__ import annotations

import bisect
import hashlib
import os
import re
import struct
from collections import Counter

import song_index

FACT_KEYS = ("length_s", "lyric_lines", "health", "content_hash")

# ---------------------------------------------------------------- private constants

_CHUNK = 1 << 20                            # bytes per read while hashing
_TEXT_CAP = song_index.INFLATE_CAP          # a MIDI or a lyrics file past this is not read whole
_MIDI_EXTS = (".mid", ".midi", ".kar")
_BROKEN_FLAGS = frozenset(("unreadable", "no notes", "stub (< 5 s)", "rejected by synth",
                           "audio unreadable"))


def file_facts(read, size, kind, filename, *, lyrics_read=None, lyrics_size=None, lyrics_name=None) -> dict:
    """The facts of one song file.

    read(offset, length) -> bytes   the file's real bytes (a pack entry inflated; a songs/ file as is)
    size                            its size in bytes
    kind                            "midi" | "audio" | "video"
    filename                        its name (the extension decides the format)
    lyrics_read / lyrics_size / lyrics_name   the paired lyrics file of an audio song, if any

    Returns {"length_s": float, "lyric_lines": int, "health": "ok" | "check" | "broken",
    "content_hash": str}; a key is left out when it cannot be known (never None). Never raises on
    bad bytes: a file that cannot be read is health "broken"."""
    size = max(0, int(size))
    if kind == "midi":
        return _midi_facts(read, size)
    found = {}
    content_hash = _hash_whole(read, size)
    if kind == "audio":
        lines, issues, side_ok = None, [], False
        has_lyrics = lyrics_read is not None and lyrics_name
        if has_lyrics:
            lines, issues, side_ok = _sidecar(lyrics_read, lyrics_size, lyrics_name)
        if os.path.splitext(filename)[1].lower() == ".mp3":
            length, error = _mp3_length(read, size)
            flags = []
            if error is not None:
                flags.append("audio unreadable")
                issues = [error] + issues
            if not has_lyrics:
                flags.append("no lyric file")
            elif not side_ok:
                flags.append("lyric file unreadable")
            if length is not None:
                found["length_s"] = round(length, 1)
            if lines is not None:
                found["lyric_lines"] = lines
            found["health"] = _health(flags, issues, midi=False, length=found.get("length_s"),
                                      lines=lines or 0)
        elif lines is not None:
            found["lyric_lines"] = lines
    found["content_hash"] = content_hash
    return found


# ---------------------------------------------------------------- reading


def _read_upto(read, offset: int, length: int) -> bytes:
    """Up to `length` bytes at `offset` through `read`, in chunks (fewer only when `read` gives
    fewer: a file shorter than its size)."""
    parts = []
    while length > 0:
        want = min(length, _CHUNK)
        chunk = read(offset, want)
        if not chunk:
            break
        chunk = bytes(chunk[:want])
        parts.append(chunk)
        offset += len(chunk)
        length -= len(chunk)
        if len(chunk) < want:
            break
    return b"".join(parts)


def _hash_whole(read, size: int) -> str:
    h = hashlib.sha1()
    offset = 0
    while offset < size:
        want = min(_CHUNK, size - offset)
        chunk = read(offset, want)
        if not chunk:
            break
        chunk = bytes(chunk[:want])
        h.update(chunk)
        offset += len(chunk)
        if len(chunk) < want:
            break
    return h.hexdigest()[:12]


def _decode_midi(raw: bytes):
    """(the decoded MIDI bytes or None, content_hash): tools/pack.py content_hash() exactly — a file
    that does not start with MThd is raw-inflated, and hashed as it is when it does not inflate."""
    data = raw
    if not raw.startswith(b"MThd"):
        try:
            data = song_index._inflate_raw(raw)
        except ValueError:
            data = None
    content_hash = hashlib.sha1(raw if data is None else data).hexdigest()[:12]
    return data, content_hash


# ---------------------------------------------------------------- MIDI songs


def _midi_facts(read, size: int) -> dict:
    """The facts of a MIDI song: the masterlist's scan() for kar_raw/ files."""
    if size > _TEXT_CAP:
        # port: the masterlist read every file whole; a "MIDI" past INFLATE_CAP is not parsed here
        # (song_index refuses to inflate one too), so only its hash is known.
        return {"content_hash": _hash_whole(read, size)}
    raw = _read_upto(read, 0, size)
    data, content_hash = _decode_midi(raw)
    if data is None or data[:4] != b"MThd":
        return {"health": "broken", "content_hash": content_hash}      # "unreadable"
    try:
        cols = _midi_columns(data)
    except Exception:  # noqa: BLE001  — as the masterlist: "parser failed" -> broken
        return {"health": "broken", "content_hash": content_hash}
    found = {}
    if "length_s" in cols:
        found["length_s"] = cols["length_s"]
    found["lyric_lines"] = cols["lines"]
    found["health"] = _health([], cols["issues"], midi=True, length=cols.get("length_s"),
                              lines=cols["lines"], notes=cols["notes"],
                              max_gap=cols.get("max_gap_s"), tail=cols.get("tail_s"))
    found["content_hash"] = content_hash
    return found


def _health(flags, issues, *, midi, length, lines, notes=0, max_gap=None, tail=None) -> str:
    """The health block of the masterlist's scan(), verbatim but for its inputs."""
    if midi and not notes:
        flags.append("no notes")
    if length is not None:
        if length < 5:
            flags.append("stub (< 5 s)")
        elif length < 30:
            flags.append("short (< 30 s)")
        elif length > 600:
            flags.append("very long (> 10 min)")
    if not lines and "audio unreadable" not in flags:
        flags.append("no lyrics")
    if (max_gap or 0) >= 30:
        flags.append("long silence")
    if (tail or 0) >= 60:
        flags.append("long tail")
    if any("running status" in x for x in issues):
        flags.append("rejected by synth")
    elif issues:
        flags.append("damaged")
    return "broken" if _BROKEN_FLAGS & set(flags) else "check" if flags else "ok"


def _midi_columns(b: bytes, sidecar: bool = False) -> dict:
    """The parts of the masterlist's midi_columns() the facts need, in its order, with every step
    that can raise kept (a raise there is "parser failed": broken). Returns {"issues", "lines",
    "notes" (not for a sidecar), and with notes "length_s", "max_gap_s", "tail_s"}."""
    r = {}
    m = parse_midi(b)
    clock = tick_clock(m)
    notes = m.notes
    if notes and not sidecar:
        starts = sorted(notes)
        first, last = starts[0][0], max(e for _, e, _, _ in notes)
        r["length_s"] = round(clock(last), 1)
        round(clock(first), 1)              # intro_s: not a fact, but clock() may raise here
        gap, reach = 0.0, starts[0][1]
        for s, e, _, _ in starts:
            if s > reach:
                g = clock(s) - clock(reach)
                if g > gap:
                    gap = g
            if e > reach:
                reach = e
        r["max_gap_s"] = round(gap, 1)
        r["tail_s"] = round(max(0.0, clock(m.last_tick) - clock(last)), 1)
        chans = sorted(set(ch for _, _, ch, _ in notes))
        for c in chans:                     # port: the instruments column's GM[...] lookup raises
            if c != 9 and m.programs.get(c, (0, 0))[1] >= _GM_NAMES:   # IndexError past 127
                raise IndexError("list index out of range")
        r["notes"] = len(notes)
    elif not sidecar:
        r["notes"] = 0
    lines = build_lyrics(m, clock)[0]
    r["lines"] = len(lines)
    r["issues"] = list(m.issues)
    return r


_GM_NAMES = 128                             # the masterlist's GM table: 128 instrument names

# ---- ported verbatim from the masterlist builder (MIDI parsing, the tempo clock, lyric lines)

_GM_ON = bytes.fromhex("7e7f0901f7")
_GS_ON = bytes.fromhex("4110421240007f0041f7")
_XG_ON = bytes.fromhex("43104c00007e00f7")
_MAJOR_KEYS = ("Cb", "Gb", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#")
_MINOR_KEYS = ("Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#")


def decode_text(b: bytes) -> tuple:
    """The app's rule (src/js/lyrics.js decodeText): UTF-8 unless it needs a replacement char, else cp1252."""
    if b.isascii():                         # port: bytes.isascii() is the same test, faster
        return b.decode("ascii"), "ascii"
    s = b.decode("utf-8", "replace")
    if "\ufffd" not in s:
        return s, "utf-8"
    return b.decode("cp1252", "replace").replace("\ufffd", ""), "cp1252"


# port: the masterlist's patterns, compiled once (the same patterns and flags; it is faster)
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
_SPACES = re.compile(r"\s+")
_LINE_BREAK = re.compile(r"[/\\]")
_SINGER_MARK = re.compile(r"^\s*@([mwc])(?:\s+(.*))?$", re.I | re.S)
_SINGER_PREFIX = re.compile(r"^\s*([MFBD]):\s*(.*)$", re.S)


def clean(s: str, cap: int = 0) -> str:
    s = _CTRL.sub(" ", s)
    s = _SPACES.sub(" ", s).strip()
    return s[:cap] if cap else s


class Midi:
    __slots__ = ("fmt", "ntracks", "tracks_found", "division", "tempos", "notes", "programs", "texts",
                 "timesig", "keysig", "last_tick", "sysex_std", "issues", "lyric05")


def parse_midi(b: bytes) -> Midi:
    m = Midi()
    if b[:4] != b"MThd":
        raise ValueError("not a MIDI file (no MThd)")
    hlen = struct.unpack(">I", b[4:8])[0]
    m.fmt, m.ntracks, m.division = struct.unpack(">HHh", b[8:14])
    m.tempos, m.notes, m.texts, m.issues = [], [], [], []
    m.programs = {}
    m.timesig, m.keysig = [], []
    m.last_tick = 0
    m.sysex_std = set()
    m.lyric05 = 0
    m.tracks_found = 0
    pos, n = 8 + hlen, len(b)
    bad_rs = 0
    for t in range(m.ntracks):
        k = b.find(b"MTrk", pos)
        if k < 0:
            m.issues.append(f"{m.ntracks - t} of {m.ntracks} tracks missing")
            break
        if k != pos:
            m.issues.append("junk between tracks")
        m.tracks_found += 1
        ln = struct.unpack(">I", b[k + 4:k + 8])[0]
        i, end = k + 8, k + 8 + ln
        if end > n:
            m.issues.append(f"track {t + 1} cut off")
            end = n
        tick, rs = 0, 0
        on = {}
        notes = m.notes
        try:
            while i < end:
                d = 0
                while True:
                    c = b[i]; i += 1  # noqa: E702
                    d = (d << 7) | (c & 0x7F)
                    if c < 0x80:
                        break
                tick += d
                s = b[i]
                if s == 0xFF:
                    ty = b[i + 1]; i += 2  # noqa: E702
                    ln2 = 0
                    while True:
                        c = b[i]; i += 1  # noqa: E702
                        ln2 = (ln2 << 7) | (c & 0x7F)
                        if c < 0x80:
                            break
                    data = b[i:i + ln2]; i += ln2  # noqa: E702
                    if ty == 0x51 and ln2 == 3:
                        m.tempos.append((tick, (data[0] << 16) | (data[1] << 8) | data[2]))
                    elif ty == 0x2F:
                        break
                    elif 0x01 <= ty <= 0x07:
                        m.texts.append((tick, ty, t, data))
                        if ty == 0x05:
                            m.lyric05 += 1
                    elif ty == 0x58 and ln2 >= 2 and data[1] < 8:
                        m.timesig.append((tick, f"{data[0]}/{1 << data[1]}"))
                    elif ty == 0x59 and ln2 >= 2:
                        sf = data[0] - 256 if data[0] > 127 else data[0]
                        if -7 <= sf <= 7:
                            m.keysig.append((tick, f"{_MINOR_KEYS[sf + 7]} minor" if data[1]
                                             else f"{_MAJOR_KEYS[sf + 7]} major"))
                    continue
                if s == 0xF0 or s == 0xF7:
                    i += 1
                    ln2 = 0
                    while True:
                        c = b[i]; i += 1  # noqa: E702
                        ln2 = (ln2 << 7) | (c & 0x7F)
                        if c < 0x80:
                            break
                    data = b[i:i + ln2]; i += ln2  # noqa: E702
                    if data.startswith(_GM_ON):
                        m.sysex_std.add("GM")
                    elif data.startswith(_GS_ON):
                        m.sysex_std.add("GS")
                    elif data.startswith(_XG_ON):
                        m.sysex_std.add("XG")
                    continue
                if s & 0x80:
                    rs = s; i += 1  # noqa: E702
                elif not rs:
                    bad_rs += 1
                    i += 1
                    continue
                hi, ch = rs & 0xF0, rs & 0x0F
                if hi == 0x90 or hi == 0x80:
                    p, v = b[i], b[i + 1]; i += 2  # noqa: E702
                    key = (ch << 7) | p
                    if hi == 0x90 and v:
                        if key in on:
                            notes.append((on[key], tick, ch, p))
                        on[key] = tick
                    elif key in on:
                        notes.append((on.pop(key), tick, ch, p))
                elif hi == 0xC0:
                    if ch not in m.programs:
                        m.programs[ch] = (tick, b[i])
                    i += 1
                elif hi == 0xD0:
                    i += 1
                else:
                    i += 2
        except IndexError:
            m.issues.append(f"track {t + 1} ends mid-event")
        for key, st in on.items():
            notes.append((st, tick, key >> 7, key & 0x7F))
        if tick > m.last_tick:
            m.last_tick = tick
        pos = max(end, k + 8)
    if bad_rs:
        m.issues.append(f"data byte with no running status ×{bad_rs} (the app's synth rejects this)")
    return m


def tick_clock(m: Midi):
    if m.division < 0:                                   # SMPTE timing
        fps = -(m.division >> 8)
        fps = 29.97 if fps == 29 else fps
        tpf = m.division & 0xFF
        rate = fps * tpf
        return lambda tk: tk / rate
    ppq = m.division or 120
    segs, last_t, last_s, us = [], 0, 0.0, 500000
    for tk, u in sorted(m.tempos):
        last_s += (tk - last_t) * us / ppq / 1e6
        last_t, us = tk, u
        segs.append((tk, last_s, us))
    ticks = [s[0] for s in segs]

    def f(tk):
        j = bisect.bisect_right(ticks, tk) - 1
        if j < 0:
            return tk * 500000 / ppq / 1e6
        t0, s0, u = segs[j]
        return s0 + (tk - t0) * u / ppq / 1e6
    return f


def build_lyrics(m: Midi, clock):
    """Timed lines from lyric (0x05) events, or text (0x01) events when a file has none (KAR)."""
    use = 0x05 if m.lyric05 else 0x01
    evs = sorted(((tk, data) for tk, ty, _, data in m.texts if ty == use), key=lambda e: e[0])   # stable, like the app
    lines, cur, cue, singers, encs = [], [], 0, set(), Counter()
    first_t = None
    for tk, data in evs:                                 # same order of rules as the app's buildLyrics
        text, enc = decode_text(data)
        text = text.replace("\r\n", "/").replace("\r", "/").replace("\n", "/").replace("^", "")
        lead = len(text) - len(text.lstrip("/\\"))
        if lead and cur:
            lines.append(cur); cur = []  # noqa: E702
        text = text[lead:]
        if text.lstrip().startswith("#"):                # count-in cue, a timing mark
            cue += 1
            if _LINE_BREAK.search(text) and cur:
                lines.append(cur); cur = []  # noqa: E702
            continue
        mt = _SINGER_MARK.match(text)
        if mt:
            singers.add(mt.group(1).lower())
            text = mt.group(2) or ""
            if not text.strip():
                continue
        elif text.startswith("@"):
            continue                                     # KAR header (@T title, @L language…)
        else:
            mp = _SINGER_PREFIX.match(text)
            if mp:
                singers.add({"M": "m", "F": "w", "B": "c", "D": "c"}[mp.group(1)])
                text = mp.group(2)
        encs[enc] += 1
        for k, piece in enumerate(_LINE_BREAK.split(text)):
            if k and cur:
                lines.append(cur); cur = []  # noqa: E702
            if piece:
                if first_t is None and piece.strip():
                    first_t = clock(tk)
                cur.append(piece)
    if cur:
        lines.append(cur)
    lines = [clean("".join(x)) for x in lines]
    lines = [x for x in lines if x]
    return lines, first_t, cue, singers, encs, use


# ---------------------------------------------------------------- lyrics files


def _sidecar(read, size, name) -> tuple:
    """(lyric lines or None, issues, readable) of an audio song's lyrics file: the masterlist's
    sidecar block of scan() (.lrc -> lrc_columns, .mid -> midi_columns(sidecar=True)), plus the
    app's .vtt / .srt / .txt rules. A parse failure is (None, ["lyric file: …"], False)."""
    size = max(0, int(size or 0))
    ext = os.path.splitext(name)[1].lower()
    if size > _TEXT_CAP:
        return None, ["lyric file: larger than %d bytes" % _TEXT_CAP], False
    raw = _read_upto(read, 0, size)
    try:
        if ext in _MIDI_EXTS:
            # port: the masterlist parsed a .mid sidecar as it was; a raw-deflated one is inflated
            # first here, as the app does before it reads one (toMidiBytes).
            data, _ = _decode_midi(raw)
            side = _midi_columns(data if data is not None else raw, sidecar=True)
            return side["lines"], side["issues"], True
        if ext == ".lrc":
            return _lrc_lines(raw), [], True
        text = _text(raw)
        if ext in (".vtt", ".srt"):
            return _cue_lines(text), [], True
        return _plain_lines(text), [], True
    except Exception as exc:  # noqa: BLE001  — as the masterlist: "lyric file unreadable"
        return None, ["lyric file: %s" % exc], False


def _lrc_lines(raw: bytes) -> int:
    """The line count of the masterlist's lrc_columns(), verbatim."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text, _enc = decode_text(raw)
    lines = 0
    for ln in text.splitlines():
        mt = re.match(r"^\[([a-z]+):(.*)\]\s*$", ln.strip(), re.I)
        if mt and not mt.group(1).isdigit():
            continue
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", ln)
        body = clean(re.sub(r"\[\d+:\d+(?:\.\d+)?\]|<\d+:\d+(?:\.\d+)?>", "", ln))
        if stamps and body:
            lines += 1
    return lines


# JavaScript's String.prototype.trim() set: WhiteSpace + LineTerminator (ECMA-262).
_JS_SPACE = ("\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008"
             "\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")
_CUE_TIME = re.compile(r"^(?:([0-9]+):)?([0-9]{1,2}):([0-9]{1,2})(?:[.,]([0-9]{1,3}))?$")


def _text(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return decode_text(raw)[0]


def _cue_lines(text: str) -> int:
    """src/js/lyrics-formats.js parseCues(): one line per cue with a start time and words."""
    count = 0
    for block in re.split(r"\n{2,}", re.sub(r"\r\n|\r", "\n", text)):
        rows = [r.strip(_JS_SPACE) for r in block.split("\n")]
        rows = [r for r in rows if r]
        if not rows:
            continue
        t_idx = next((i for i, r in enumerate(rows) if "-->" in r), -1)
        if t_idx == -1:
            continue                        # the WEBVTT header, or an index-only block
        start = re.sub(r"\s.*$", "", rows[t_idx].split("-->")[0]).strip(_JS_SPACE)
        if not _CUE_TIME.match(start):
            continue
        body = re.sub(r"<[^>]*>", "", " ".join(rows[t_idx + 1:])).strip(_JS_SPACE)
        if body:
            count += 1
    return count


def _plain_lines(text: str) -> int:
    """src/js/lyrics-formats.js parsePlainText(): every non-blank line."""
    return sum(1 for line in re.split(r"\r\n|\r|\n", text) if line.strip(_JS_SPACE))


# ---------------------------------------------------------------- MP3 length (ffprobe's way)
#
# As FFmpeg's mp3 demuxer (libavformat/mp3dec.c) and its duration estimate get it: skip the ID3v2
# tags; if the frame right after them is Layer III and carries a Xing / Info or VBRI frame count,
# duration = frames * samples per frame / sample rate (unless the Xing byte count says the file is
# a concatenation: then by bit rate); else find the first frame followed by a matching one (junk
# skipped, up to 64 KB) and duration = bytes from it to the end of the file * 8 / the bit rate
# FFmpeg's probe settles on (_probed_bit_rate: a CBR file's bit rate).

_BITRATES = {                               # kbit/s by (lsf, layer)
    (0, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (0, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (0, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (1, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (1, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (1, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_FREQS = (44100, 48000, 32000)
_MP3_MASK = 0xFFFE0CCF                      # what two frames of one stream share
_SYNC_SEARCH = 64 * 1024                    # junk FFmpeg skips before the first frame
_MAX_FRAME = 2881 + 4                       # the largest MPEG audio frame, plus a header
_XING_OFFSET = {(0, False): 32, (0, True): 17, (1, False): 17, (1, True): 9}   # (lsf, mono)
_FIRST_FRAME_SEARCH = 4 * 1024 * 1024       # when no frame pair was found in the first 64 KB
_PROBE_FRAMES = 50                          # FFmpeg's max_ts_probe
_PACKET = 1024                              # FFmpeg's MP3_PACKET_SIZE


class _Frame:
    __slots__ = ("header", "lsf", "layer", "sample_rate", "bit_rate", "size", "mono")


def _frame(header: int):
    """An MPEG audio frame header (ff_mpa_check_header + avpriv_mpegaudio_decode_header): a _Frame,
    or None when it is not one or is free-format (no frame size to compute)."""
    if (header & 0xFFE00000) != 0xFFE00000:
        return None
    if (header & (3 << 19)) == 1 << 19:     # reserved version
        return None
    if (header & (3 << 17)) == 0:           # reserved layer
        return None
    if (header & (0xF << 12)) == 0xF << 12:  # bad bit rate
        return None
    if (header & (3 << 10)) == 3 << 10:     # reserved sample rate
        return None
    if header & (1 << 20):
        lsf, mpeg25 = (0 if header & (1 << 19) else 1), 0
    else:
        lsf, mpeg25 = 1, 1
    layer = 4 - ((header >> 17) & 3)
    rate_index = (header >> 12) & 0xF
    if rate_index == 0:
        return None                         # free format: FFmpeg's check() refuses it too
    f = _Frame()
    f.header = header
    f.lsf, f.layer = lsf, layer
    f.sample_rate = _FREQS[(header >> 10) & 3] >> (lsf + mpeg25)
    padding = (header >> 9) & 1
    f.mono = ((header >> 6) & 3) == 3
    kbps = _BITRATES[(lsf, layer)][rate_index]
    f.bit_rate = kbps * 1000
    if layer == 1:
        f.size = ((kbps * 12000) // f.sample_rate + padding) * 4
    elif layer == 2:
        f.size = (kbps * 144000) // f.sample_rate + padding
    else:
        f.size = (kbps * 144000) // (f.sample_rate << lsf) + padding
    return f


def _be32(b: bytes, at: int) -> int:
    if at < 0 or at + 4 > len(b):
        return 0                            # past the end: FFmpeg's avio_rb32 reads 0 there
    return struct.unpack_from(">I", b, at)[0]


def _id3v2_size(head: bytes):
    """The bytes an ID3v2 tag takes (header + body + footer), or None when `head` is not one
    (ff_id3v2_match)."""
    if (len(head) < 10 or head[:3] != b"ID3" or head[3] == 0xFF or head[4] == 0xFF
            or any(x & 0x80 for x in head[6:10])):
        return None
    length = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
    footer = 10 if head[3] == 4 and head[5] & 0x10 else 0
    return 10 + length + footer


def _mp3_length(read, size: int) -> tuple:
    """(seconds or None, None or why there is no audio frame) of an MP3 file."""
    pos = 0
    while pos + 10 <= size:                 # ID3v2 tags, one after another
        tag = _id3v2_size(_read_upto(read, pos, 10))
        if tag is None:
            break
        pos += tag
    if pos + 4 > size:
        return None, "no audio frame after the ID3 tags"
    # Offsets below are into `window`, which starts at file offset pos.
    window = _read_upto(read, pos, min(size - pos, _SYNC_SEARCH + 2 * _MAX_FRAME + 64))
    first = _frame(_be32(window, 0))
    frames = header_size = 0
    spf = 0
    start = 0
    if first is not None and first.layer == 3:          # mp3_parse_vbr_tags
        spf = 576 if first.lsf else 1152
        at = 4 + _XING_OFFSET[(first.lsf, first.mono)]
        if window[at:at + 4] in (b"Xing", b"Info"):     # mp3_parse_info_tag
            fsize = max(0, size - (pos + 4))
            flags = _be32(window, at + 4)
            p = at + 8
            if flags & 1:
                frames = _be32(window, p)
                p += 4
            if flags & 2:
                header_size = _be32(window, p)
            if fsize and header_size:
                low = min(fsize, header_size)
                delta = max(fsize, header_size) - low
                if fsize > header_size and delta > low >> 4:
                    frames = 0              # "invalid concatenated file": by bit rate
        if window[36:40] == b"VBRI" and window[40:42] == b"\x00\x01":   # mp3_parse_vbri_tag
            header_size = _be32(window, 46)
            frames = _be32(window, 50)
        if frames or header_size:
            start = first.size              # the tag frame is not audio: skipped
    found = _sync(window, start, size - pos)
    if found is False:
        return None, "no MPEG audio frame pair before the end of the file"
    if frames:
        return frames * spf / first.sample_rate, None
    data_offset = pos + (start if found is None else found)
    bit_rate = _probed_bit_rate(read, size, data_offset)
    if not bit_rate:
        return None, "no MPEG audio frame"
    return max(0, size - data_offset) * 8 / bit_rate, None


def _probed_bit_rate(read, size: int, offset: int) -> int:
    """The bit rate FFmpeg estimates a duration from, for a file with no frame count: the running
    mean (C integer division) its MPEG audio parser keeps over the frame headers it has seen when
    probing stops — every frame starting in the 1,024-byte packets read until the 50th frame is
    complete (the demuxer reads MP3_PACKET_SIZE bytes per packet; max_ts_probe is 50). For a CBR
    file: its bit rate. 0 when no frame is found."""
    at = _first_frame(read, size, offset)
    if at is None:
        return 0
    buf = _read_upto(read, at, min(max(0, size - at), _PROBE_FRAMES * _MAX_FRAME + 2 * _PACKET))
    lead = at - offset                      # packets are counted from `offset`
    mean = seen = 0
    pos, limit = 0, None
    while pos + 4 <= len(buf) and (limit is None or lead + pos < limit):
        f = _frame(_be32(buf, pos))
        if f is None:
            break                           # junk inside the stream: keep the mean so far
        seen += 1
        delta = f.bit_rate - mean
        mean += abs(delta) // seen if delta >= 0 else -(abs(delta) // seen)
        pos += f.size
        if seen == _PROBE_FRAMES:
            limit = -(-(lead + pos) // _PACKET) * _PACKET
    return mean


def _sync(window: bytes, start: int, remaining: int):
    """FFmpeg's junk skip in mp3_read_header: the offset (into `window`) of the first frame whose
    next frame has a matching header; None when none is found in 64 KB; False when the end of the
    file comes first (FFmpeg then fails to open the file)."""
    limit = min(_SYNC_SEARCH, remaining - start - 3)     # offsets i where 4 bytes can be read
    i = start
    while True:
        i = window.find(b"\xff", i, start + max(0, limit))
        if i < 0:
            break
        f = _frame(_be32(window, i))
        if f is not None:
            j = i + f.size
            if j + 4 > remaining:
                return False                # "Invalid frame size: could not seek"
            g = _frame(_be32(window, j))
            if g is not None and (f.header & _MP3_MASK) == (g.header & _MP3_MASK):
                return i
        i += 1
    if limit < _SYNC_SEARCH:
        return False                        # reached the end of the file inside the search
    return None


def _first_frame(read, size: int, offset: int):
    """The file offset of the first valid frame header at or after `offset` (where the parser
    starts), or None. Read 64 KB at a time, up to _FIRST_FRAME_SEARCH bytes."""
    done = 0
    while done < _FIRST_FRAME_SEARCH and offset + done + 4 <= size:
        data = _read_upto(read, offset + done, min(size - offset - done, _SYNC_SEARCH + 3))
        i = 0
        while True:
            i = data.find(b"\xff", i)
            if i < 0 or i + 4 > len(data):
                break
            if _frame(_be32(data, i)) is not None:
                return offset + done + i
            i += 1
        done += _SYNC_SEARCH
    return None
