"""pack_answers.py — add-answers: put review answers into existing packs by writing the zip
itself, so every song entry is copied as it is (see pack.py).

Not a command line: tools/pack.py is, and it re-exports these names.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import time
import zipfile
import zlib
from collections import Counter

import song_catalog
import song_index
from song_files import (norm_name)
from pack_build import (ANSWERS, DEFLATE_LEVEL, MANIFEST, MAX_LISTED, R_ANSWERS_TOO_BIG,
                        R_BAD_PACK, R_CANNOT_CHECK, R_EXISTS, R_NO_LIST, R_SAME_FOLDER,
                        R_SAME_OUTPUT, R_TEMP, V_INDEX, _Answers, _CHUNK, _InputError,
                        _READ_ERRORS, _ZIP64_LIMIT, _answer_rows_in, _answers_problem, _encode,
                        _fsync_dir, _n, _of, _print_classes, _progress, _read_answers,
                        _with_answers, _zip_songs)


# ---------------------------------------------------------------- add-answers (M9)

# The zip records add-answers writes itself (== zipfile's structFileHeader, structCentralDir,
# structEndArchive, structEndArchive64, structEndArchive64Locator): it copies each song entry's
# local header and data as they are, so it writes the zip around them.
_LOCAL_FMT = "<4s2B4HL2L2H"
_CENTRAL_FMT = "<4s4B4HL2L5H2L"
_END_FMT = "<4s4H2LH"
_END64_FMT = "<4sQ2H2L4Q"
_LOCATOR64_FMT = "<4sLQL"
_SIG_LOCAL, _SIG_CENTRAL, _SIG_END = b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06"
_SIG_END64, _SIG_LOCATOR64, _SIG_DESCRIPTOR = b"PK\x06\x06", b"PK\x06\x07", b"PK\x07\x08"
_FLAG_DESCRIPTOR, _FLAG_UTF8, _FLAG_ENCRYPTED = 0x08, 0x800, 0x01
_ZIP64_VERSION, _DEFAULT_VERSION, _UNIX = 45, 20, 3
_COUNT_LIMIT = 0xFFFF
A_FIELDS = "song entries whose name, order, date, method, CRC-32, sizes or attributes differ"
A_BYTES = "song entries whose bytes differ from the old pack's"
A_NEW = "a new song list or answers that differ from what was meant"


def _dos(date_time) -> tuple:
    """(dos time, dos date) of a zip date_time tuple (as zipfile writes them)."""
    y, mo, d, h, mi, s = date_time
    return h << 11 | mi << 5 | s // 2, (y - 1980) << 9 | mo << 5 | d


def _strip_zip64(extra: bytes) -> bytes:
    """An extra field without its ZIP64 records (as zipfile's _Extra.strip(extra, (1,)))."""
    out, i = [], 0
    while i + 4 <= len(extra):
        xid, xlen = struct.unpack_from("<HH", extra, i)
        j = i + 4 + xlen
        if xid != 1:
            out.append(extra[i:j])
        i = j
    out.append(extra[i:])
    return b"".join(out)


def _has_zip64(extra: bytes) -> bool:
    i = 0
    while i + 4 <= len(extra):
        xid, xlen = struct.unpack_from("<HH", extra, i)
        if xid == 1:
            return True
        i += 4 + xlen
    return False


def _raw_name(info) -> bytes:
    """The entry name's bytes as the central directory holds them (zipfile decoded them from
    UTF-8 when the flag says so, else from cp437 — both decodings give the bytes back)."""
    return info.orig_filename.encode("utf-8" if info.flag_bits & _FLAG_UTF8 else "cp437")


def _central(info, offset: int, name: bytes = None) -> bytes:
    """One central-directory record of `info` at local-header `offset`, as zipfile writes it
    (ZIP64 values when a size or the offset passes ZIP64_LIMIT; any old ZIP64 record dropped)."""
    name = _raw_name(info) if name is None else name
    wide = []
    usize, csize = info.file_size, info.compress_size
    if usize > _ZIP64_LIMIT or csize > _ZIP64_LIMIT:
        wide += [usize, csize]
        usize = csize = 0xFFFFFFFF
    at = offset
    if offset > _ZIP64_LIMIT:
        wide.append(offset)
        at = 0xFFFFFFFF
    extra = _strip_zip64(info.extra)
    floor = 0
    if wide:
        extra = struct.pack("<HH" + "Q" * len(wide), 1, 8 * len(wide), *wide) + extra
        floor = _ZIP64_VERSION
    dostime, dosdate = _dos(info.date_time)
    return struct.pack(_CENTRAL_FMT, _SIG_CENTRAL, max(floor, info.create_version),
                       info.create_system, max(floor, info.extract_version), info.reserved,
                       info.flag_bits, info.compress_type, dostime, dosdate, info.CRC, csize, usize,
                       len(name), len(extra), len(info.comment), 0, info.internal_attr,
                       info.external_attr, at) + name + extra + info.comment


def _new_entry(name: str, data: bytes, date_time) -> tuple:
    """(local header + deflated data, a ZipInfo for its central record) of a small new entry
    (the song list, the answers), written as pack.py's zipfile entries are: deflated at
    DEFLATE_LEVEL, 0644, made on Unix, version 2.0, no extra field."""
    c = zlib.compressobj(DEFLATE_LEVEL, zlib.DEFLATED, -15)
    body = c.compress(data) + c.flush()
    info = zipfile.ZipInfo(name, date_time=date_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    info.create_system, info.create_version, info.extract_version = _UNIX, _DEFAULT_VERSION, \
        _DEFAULT_VERSION
    info.flag_bits = 0 if name.isascii() else _FLAG_UTF8
    info.file_size, info.compress_size = len(data), len(body)
    info.CRC = zlib.crc32(data) & 0xFFFFFFFF
    raw = name.encode("utf-8")
    dostime, dosdate = _dos(date_time)
    local = struct.pack(_LOCAL_FMT, _SIG_LOCAL, _DEFAULT_VERSION, 0, info.flag_bits,
                        zipfile.ZIP_DEFLATED, dostime, dosdate, info.CRC, len(body), len(data),
                        len(raw), 0) + raw
    return local + body, info


def _copy_entry(old, info, dst) -> None:
    """Copy one entry as it is — its local header, its data (compressed or not), its data
    descriptor when it has one — from the old zip's file to dst."""
    old.seek(info.header_offset)
    head = old.read(30)
    if len(head) != 30 or head[:4] != _SIG_LOCAL:
        raise ValueError("%s: no local header where the zip's directory says"
                         % song_index._entry_name(info))
    n, m = struct.unpack_from("<HH", head, 26)
    length = 30 + n + m + info.compress_size
    if info.flag_bits & _FLAG_DESCRIPTOR:
        old.seek(info.header_offset + 30 + n)
        wide = _has_zip64(old.read(m))
        old.seek(info.header_offset + length)
        length += (20 if wide else 12) + (4 if old.read(4) == _SIG_DESCRIPTOR else 0)
    old.seek(info.header_offset)
    left = length
    while left:
        chunk = old.read(min(_CHUNK, left))
        if not chunk:
            raise ValueError("%s: the zip is shorter than its directory says"
                             % song_index._entry_name(info))
        dst.write(chunk)
        left -= len(chunk)


def _write_answers_copy(src: str, kept, tmp: str, manifest: bytes, answers, date_time,
                        comment: bytes, force: bool, created: list, done) -> None:
    """The new pack at `tmp`: the new song list, the answers (None: none), then every kept entry
    of the old zip `src` copied as it is, in its order; then the central directory and the end
    records, as zipfile writes them."""
    records = []
    with open(src, "rb") as old, open(tmp, "wb" if force else "xb") as raw:
        created.append(tmp)
        for name, data in ((MANIFEST, manifest), (ANSWERS, answers)):
            if data is not None:
                offset = raw.tell()
                body, info = _new_entry(name, data, date_time)
                raw.write(body)
                records.append(_central(info, offset))
        for info in kept:
            offset = raw.tell()
            _copy_entry(old, info, raw)
            records.append(_central(info, offset))
            done[0] += 1
            _progress(done[0], done[1], "entries copied")
        start = raw.tell()
        for record in records:
            raw.write(record)
        end = raw.tell()
        count, size, at = len(records), end - start, start
        if count > _COUNT_LIMIT or start > _ZIP64_LIMIT or size > _ZIP64_LIMIT:
            raw.write(struct.pack(_END64_FMT, _SIG_END64, struct.calcsize(_END64_FMT) - 12, 45, 45,
                                  0, 0, count, count, size, start))
            raw.write(struct.pack(_LOCATOR64_FMT, _SIG_LOCATOR64, 0, end, 1))
            count, size, at = min(count, _COUNT_LIMIT), min(size, 0xFFFFFFFF), min(at, 0xFFFFFFFF)
        raw.write(struct.pack(_END_FMT, _SIG_END, 0, 0, count, count, size, at, len(comment)))
        raw.write(comment)
        raw.flush()
        os.fsync(raw.fileno())


def _fields(info) -> tuple:
    """What must stay equal of a copied entry (the version fields may grow for ZIP64 alone)."""
    return (song_index._entry_name(info), info.orig_filename, info.flag_bits, info.compress_type,
            info.date_time, info.CRC, info.file_size, info.compress_size, info.external_attr,
            info.internal_attr, info.create_system, info.comment, _strip_zip64(info.extra))


_FIELD_NAMES = ("name", "name as written", "flags", "method", "date", "CRC-32", "size",
                "compressed size", "attributes", "internal attributes", "made on", "comment",
                "extra field")


def _same_bytes(za, ia, zb, ib) -> str:
    """"equal" | "differs" | "unreadable": two entries' decoded bytes, read through zipfile (each
    CRC-32 is checked as it is read)."""
    try:
        with za.open(ia) as a, zb.open(ib) as b:
            while True:
                x = a.read(_CHUNK)
                if x != b.read(len(x) if x else 1):
                    return "differs"
                if not x:
                    return "equal"
    except _READ_ERRORS:
        return "unreadable"


def _check_copy(src: str, new: str, label: str, manifest: bytes, answers, done) -> list:
    """[(title, [lines])]: every way the new pack at `new` is not the old pack `src` with this
    song list and these answers (None: no answers entry). The song entries — every entry but the
    old song list and answers — must be the old ones, in their order, with the same names, dates,
    methods, CRC-32, sizes and attributes, and the same bytes read back; the new song list and
    answers exactly the bytes meant, readable as a pack's; song_index no problems."""
    c = {}

    def add(title, line):
        c.setdefault(title, []).append(line)

    with zipfile.ZipFile(src) as zo, zipfile.ZipFile(new) as zn:
        old = [i for i in zo.infolist() if song_index._entry_name(i) not in (MANIFEST, ANSWERS)]
        infos = zn.infolist()
        head = [MANIFEST] + ([ANSWERS] if answers is not None else [])
        names = [song_index._entry_name(i) for i in infos]
        if names[:len(head)] != head:
            add(A_NEW, "%s: the zip starts %s, not %s" % (label, names[:len(head)], head))
        copied = infos[len(head):]
        if len(copied) != len(old):
            add(A_FIELDS, "%s: %s, the old pack has %s" % (
                label, _of(len(copied), "song entry"), _of(len(old), "song entry")))
        for a, b in zip(old, copied):
            fa, fb = _fields(a), _fields(b)
            if fa != fb:
                add(A_FIELDS, "%s: %s — %s" % (label, fa[0], ", ".join(
                    n for n, x, y in zip(_FIELD_NAMES, fa, fb) if x != y)))
        for a, b in zip(old, copied):
            same = _same_bytes(zo, a, zn, b)
            if same != "equal":
                add(A_BYTES, "%s: %s (%s)" % (label, song_index._entry_name(b), same))
            done[0] += 1
            _progress(done[0], done[1], "entries checked")
        try:
            got = zn.read(infos[0]) if infos else None
            if got != manifest:
                raise ValueError("%s is not the song list meant" % MANIFEST)
            doc = json.loads(got.decode("utf-8"))
            song_catalog._manifest_facts(doc)
            got = zn.read(infos[1]) if answers is not None and len(infos) > 1 else None
            if got != answers:
                raise ValueError("%s is not the rows chosen" % ANSWERS)
            why = _answers_problem(zn, infos[1] if answers is not None else None, doc)
            if why:
                raise ValueError(why)
        except (_READ_ERRORS + (RecursionError,)) as exc:
            add(A_NEW, "%s: %s" % (label, exc))
        source = song_index.SongIndex._pack_source(song_index.PACK_DIR + "/" + label, new,
                                                   os.stat(new), infos)
        for n in source.notices:
            if n["level"] == "problem":
                add(V_INDEX, "%s: %s" % (n["path"], n["text"]))
    return [(title, c[title]) for title in (A_NEW, A_FIELDS, A_BYTES, V_INDEX) if title in c]


def _plan_answers(src: str, table: _Answers) -> dict:
    """What add-answers writes for one zip: {"kept": the entries copied, "manifest": bytes,
    "answers": bytes or None, "rows", "date_time", "comment", "old_rows": rows of the answers it
    carried (None: none, "unreadable")} — or {"refusal": (reason, line)}."""
    try:
        zf = zipfile.ZipFile(src)
    except (OSError, zipfile.BadZipFile, ValueError, EOFError, RuntimeError) as exc:
        return {"refusal": (R_BAD_PACK, "%s: %s" % (src, exc))}
    with zf:
        infos = zf.infolist()
        manifest = next((i for i in infos if song_index._entry_name(i) == MANIFEST), None)
        if manifest is None:
            return {"refusal": (R_NO_LIST, "%s: no %s" % (src, MANIFEST))}
        try:
            if manifest.file_size > song_index.INFLATE_CAP:
                raise ValueError("larger than %s bytes" % _n(song_index.INFLATE_CAP))
            doc = json.loads(zf.read(manifest).decode("utf-8-sig"))
            if not isinstance(doc, dict):
                raise ValueError("not a JSON object")
            song_catalog._manifest_facts(doc)
        except (_READ_ERRORS + (RecursionError,)) as exc:
            return {"refusal": (R_NO_LIST, "%s: %s" % (src, exc))}
        kept = [i for i in infos if song_index._entry_name(i) not in (MANIFEST, ANSWERS)]
        bad = [song_index._entry_name(i) for i in kept if i.flag_bits & _FLAG_ENCRYPTED
               or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)]
        if bad:
            return {"refusal": (R_CANNOT_CHECK, "%s: %s" % (src, " | ".join(bad[:MAX_LISTED])))}
        old_answers = next((i for i in infos if song_index._entry_name(i) == ANSWERS), None)
        old_rows = None
        if old_answers is not None:
            try:
                old_rows = _answer_rows_in(zf, old_answers)
            except (_READ_ERRORS + (RecursionError,)):
                old_rows = "unreadable"
        songs = _zip_songs(zf, infos)[0]
        rows = table.select({norm_name(s["filename"]) for s in songs}
                            | {norm_name(s["lyrics"]) for s in songs if s["lyrics"]})
        answers = table.text(rows) if rows else None
        if answers is not None and len(answers) > song_index.INFLATE_CAP:
            return {"refusal": (R_ANSWERS_TOO_BIG, "%s: %s bytes" % (src, _n(len(answers))))}
        try:
            body = _encode(_with_answers(doc, len(rows) if rows else None))
        except ValueError as exc:                   # a value JSON cannot hold again (NaN)
            return {"refusal": (R_NO_LIST, "%s: %s" % (src, exc))}
        return {"kept": kept, "manifest": body, "answers": answers, "rows": rows,
                "date_time": manifest.date_time, "comment": zf.comment, "old_rows": old_rows,
                "songs": len(songs)}


def add_answers(zips, answers, out, *, force=False, out_stream=sys.stdout, result=None) -> int:
    """ADD-ANSWERS above. Returns the exit code.
    result  a dict filled in for callers: "refusals" [(reason, [lines])], "error" (a failure's
            text or None), "finals" (the paths written), "rows" {final path: answer rows}."""
    started = time.perf_counter()
    if result is None:
        result = {}
    result.update(refusals=[], error=None, finals=[], rows={})
    try:
        if not zips:
            raise _InputError("give at least one ZIP")
        srcs = [os.path.abspath(os.fspath(z)) for z in zips]
        for z, src in zip(zips, srcs):
            if not os.path.isfile(src):
                raise _InputError("ZIP not found: %s" % z)
            if os.path.splitext(src)[1].lower() != ".zip":
                raise _InputError("ZIP must name a .zip file: %s" % z)
        if out is None:
            raise _InputError("--out must name the output folder")
        out_dir = os.path.abspath(os.fspath(out))
        if not os.path.isdir(out_dir):
            raise _InputError("the output folder does not exist: %s" % out_dir)
        table = answers if isinstance(answers, _Answers) else _read_answers(answers)
    except _InputError as exc:
        print("pack.py add-answers: %s" % exc, file=out_stream)
        result["error"] = str(exc)
        return 2

    by_names, by_files = table.split(range(len(table.records)))
    print("pack.py add-answers · %s → %s" % (_of(len(srcs), "zip"), out_dir), file=out_stream)
    print("  answers %s: %s (%s by names · %s by files)" % (
        os.fspath(table.path), _of(len(table.records), "row"), _n(by_names), _n(by_files)),
        file=out_stream)
    refusals = {}

    def refuse(reason, line):
        refusals.setdefault(reason, []).append(line)

    names = Counter(os.path.basename(s) for s in srcs)
    real_out = os.path.realpath(out_dir)
    jobs = []
    for src in srcs:
        name = os.path.basename(src)
        final = os.path.join(out_dir, name)
        temp = os.path.join(out_dir, "." + name + ".part")
        if names[name] > 1:
            refuse(R_SAME_OUTPUT, src)
            continue
        if os.path.realpath(os.path.dirname(src)) == real_out:
            if not force:
                refuse(R_SAME_FOLDER, src)
        elif not force and os.path.lexists(final):
            refuse(R_EXISTS, final)
        if not force and os.path.lexists(temp):
            refuse(R_TEMP, temp)
        job = _plan_answers(src, table)
        if "refusal" in job:
            refuse(*job["refusal"])
            continue
        job.update(src=src, name=name, final=final, temp=temp, before=os.path.getsize(src))
        jobs.append(job)
    order = (R_SAME_OUTPUT, R_SAME_FOLDER, R_EXISTS, R_TEMP, R_BAD_PACK, R_NO_LIST, R_CANNOT_CHECK,
             R_ANSWERS_TOO_BIG)
    classes = [(r, refusals[r]) for r in order if r in refusals]
    if classes:
        print("REFUSED (nothing written):", file=out_stream)
        _print_classes(out_stream, classes)
        print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
        result["refusals"] = classes
        result["error"] = "refused (nothing written)"
        return 1

    # ---- write every new pack, check each against its old one, then rename them all
    created = []
    renamed = False
    total = sum(len(j["kept"]) for j in jobs)
    try:
        done = [0, total]
        for j in jobs:
            _write_answers_copy(j["src"], j["kept"], j["temp"], j["manifest"], j["answers"],
                                j["date_time"], j["comment"], force, created, done)
        done = [0, total]
        failed = []
        for j in jobs:
            failed += _check_copy(j["src"], j["temp"], j["name"], j["manifest"], j["answers"], done)
        if failed:
            print("FAILED (nothing written): a new pack is not its old one with the answers:",
                  file=out_stream)
            _print_classes(out_stream, failed)
            result["refusals"] = failed
            result["error"] = "a new pack differs from its old one (nothing written)"
            return 1
        for j in jobs:
            os.replace(j["temp"], j["final"])
        renamed = True
        _fsync_dir(out_dir)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, EOFError, struct.error,
            zlib.error) as exc:
        print("FAILED (nothing written): %s" % exc, file=out_stream)
        result["error"] = "%s (nothing written)" % exc
        return 1
    finally:
        if not renamed:
            for tmp in created:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    for j in jobs:
        rows = j["rows"]
        n_names, n_files = table.split(rows)
        was = j["old_rows"]
        print("  %s  %s · %s copied as they were · %s → %s bytes" % (
            j["name"], _of(j["songs"], "song"), _of(len(j["kept"]), "entry"), _n(j["before"]),
            _n(os.path.getsize(j["final"]))), file=out_stream)
        print("    answers: %s (%s by names · %s by files)%s" % (
            _of(len(rows), "row"), _n(n_names), _n(n_files),
            "" if was is None else " · replacing the %s it carried" % (
                "unreadable answers" if was == "unreadable" else _of(was, "row"))),
            file=out_stream)
        result["rows"][j["final"]] = len(rows)
    print("  verified: %s equal the old packs' (names, order, dates, methods, CRC-32, sizes, "
          "bytes)" % _of(total, "song entry"), file=out_stream)
    for j in jobs:
        print("  wrote %s" % j["final"], file=out_stream)
    print("  time %.1f s" % (time.perf_counter() - started), file=out_stream)
    result["finals"] = [j["final"] for j in jobs]
    return 0
