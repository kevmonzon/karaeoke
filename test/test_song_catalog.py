#!/usr/bin/env python3
"""
test_song_catalog.py — tools/song_catalog.py (step M4 of song packs): data/song-catalog.json, and
SongIndex.read_manifest() (tools/song_index.py), the one reader it added.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

On sample_library.build_data_dir() libraries in temporary DATA_DIRs. song_groups.group() (lane A)
is replaced by fake_group() below, which honours its documented return shape, so these tests
prove the catalog, not the grouping:

  * the document: its keys and their order, positional refs (from, copies, song, plays_first),
    compact UTF-8 JSON on disk, files in sources / folder / filename order;
  * phase 1 written before phase 2 (caught on disk by a progress hook), phase2=False, progress;
  * "MY" only for untagged data/songs/ files; paired lyrics never files of their own;
  * an MP4 with no picture -> audio + "no-picture"; HEVC -> "hevc" + NOTICE_HEVC;
  * manifest facts joined by (folder, filename); each malformed manifest -> one problem;
  * every PLAYS FIRST rung, each case isolated;
  * changed() on add / edit / rename / remove, for data/songs/ and for packs;
  * atomic writes: no temp file left, the old file intact after a failure;
  * read_manifest(): None / dict / ValueError / IndexError.
"""

import datetime
import hashlib
import json
import os
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))

import sample_library as sl  # noqa: E402
import song_catalog as sc  # noqa: E402
import song_files as sf  # noqa: E402
import songbooks  # noqa: E402
import song_index as si  # noqa: E402
from test_song_index import Lib, member, raw_zip  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks

DOC_KEYS = ["format", "built", "phase", "songbooks", "sources", "files", "songs", "artists", "notices"]
FILE_KEYS = ["kind", "filename", "lyrics", "from", "folder", "rev", "lyrics_rev", "code", "name",
             "artistName", "langName", "source", "song", "length_s", "lyric_lines", "health",
             "content_hash", "flags"]
SONG_KEYS = ["key", "family", "title", "version", "show", "artist", "artists", "featured", "also",
             "category", "genre", "other_title", "writers", "copies", "keywords", "plays_first"]
LYRIC_EXTS = (".lrc", ".vtt", ".srt", ".txt")
FACTS = ("length_s", "lyric_lines", "health", "content_hash")


def sha12(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


def fake_group(files, answers, progress=None, *, songbooks=None):
    """A stand-in for song_groups.group(): one song per (artist, title), case-folded; one artist
    per spelling. Exactly the documented return shape, anchor and checks included."""
    if progress:
        progress(0, len(files), "start")
    songs, by_key, artists, by_artist = [], {}, [], {}
    for i, f in enumerate(files):
        artist = f["artistName"] or "Unknown Artist"
        if artist.lower() not in by_artist:
            by_artist[artist.lower()] = len(artists)
            artists.append({"key": artist.lower(), "name": artist, "spellings": [artist]})
        key = artist.lower() + "/" + f["name"].lower()
        if key not in by_key:
            by_key[key] = len(songs)
            songs.append({"key": key, "family": key, "title": f["name"], "version": "",
                          "show": "", "artist": artist, "artists": [by_artist[artist.lower()]],
                          "featured": [], "also": [], "category": "", "genre": f["langName"],
                          "other_title": "", "writers": "", "copies": [], "anchor": i,
                          "keywords": []})
        songs[by_key[key]]["copies"].append(i)
        if progress and i % 3 == 0:
            progress(i + 1, len(files), "grouping")
    if progress:
        progress(len(files), len(files), "done")
    return {"songs": songs, "artists": artists, "checks": [], "log": ["fake"]}


def patch_group(test, fn=fake_group):
    """song_catalog calls song_groups.group through its module; replace it for this test."""
    p = mock.patch.object(sc.song_groups, "group", side_effect=fn)
    found = p.start()
    test.addCleanup(p.stop)
    return found


def temp_dir(test) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


def sample_dir(test) -> str:
    root = temp_dir(test)
    sl.build_data_dir(root)
    return root


def temp_files(root):
    return sorted(n for n in os.listdir(root) if n.endswith(".tmp"))


def read_catalog(root):
    with open(os.path.join(root, sc.CATALOG_NAME), "rb") as fh:
        return fh.read()


def by_filename(doc) -> dict:
    return {f["filename"]: f for f in doc["files"]}


def contract_manifest(rows) -> bytes:
    return json.dumps({"format": 1, "name": "test pack", "built": "2026-11-29",
                       "files": rows}).encode("utf-8")


def rewrite_midi_pack(root, manifest_bytes, manifest_deflated=True):
    """The sample's MIDI pack again, with `manifest_bytes` as its karaeoke-pack.json (None: none)."""
    members = []
    for name, data, deflated in sl.DATA_PACKS[sl.MIDI_PACK]:
        if name == si.PACK_MANIFEST:
            if manifest_bytes is None:
                continue
            data, deflated = manifest_bytes, manifest_deflated
        members.append((name, data, deflated))
    sl.write_pack(os.path.join(root, si.PACK_DIR, sl.MIDI_PACK), members,
                  sl.PACK_MTIMES[sl.MIDI_PACK])


def bad_manifest_notices(doc):
    return [n for n in doc["notices"] if n["text"] == sc.NOTICE_BAD_MANIFEST]


# ---------------------------------------------------------------- the document


class TestDocument(unittest.TestCase):
    def setUp(self):
        self.root = sample_dir(self)
        self.group = patch_group(self)
        self.doc = sc.build(self.root)

    def test_top_level_shape(self):
        doc = self.doc
        self.assertEqual(list(doc), DOC_KEYS)
        self.assertEqual((doc["format"], doc["phase"]), (1, 2))
        built = datetime.datetime.strptime(doc["built"], "%Y-%m-%dT%H:%M:%S%z")
        self.assertIsNotNone(built.tzinfo, "local time with its offset")
        self.assertEqual(doc["sources"], si.SongIndex(self.root).scan().sources)

    def test_the_file_on_disk_is_the_document_compact_and_utf8(self):
        raw = read_catalog(self.root)
        self.assertEqual(json.loads(raw.decode("utf-8")), self.doc)
        self.assertEqual(raw, json.dumps(self.doc, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8"))
        self.assertNotIn(b"\n", raw)
        self.assertIn(sl.NFC_KAR.encode("utf-8"), raw, "accents as UTF-8, not \\u escapes")
        self.assertEqual(temp_files(self.root), [])

    def test_file_rows(self):
        sources = self.doc["sources"]
        index = si.SongIndex(self.root).scan()
        for f in self.doc["files"]:
            keys = [k for k in FILE_KEYS if k in f]
            self.assertEqual(list(f), keys, f["filename"])
            for k in ("kind", "filename", "from", "rev", "code", "name", "artistName",
                      "langName", "source", "song"):
                self.assertIn(k, f, f["filename"])
            self.assertIn(f["kind"], ("midi", "audio", "video"))
            self.assertTrue(0 <= f["from"] < len(sources))
            self.assertNotEqual(f.get("folder"), "", "folder only when not empty")
            self.assertNotEqual(f.get("flags"), [], "flags only when set")
            entry = index.lookup(f["filename"])
            self.assertEqual((entry.source, entry.folder, entry.rev),
                             (f["from"], f.get("folder", ""), f["rev"]), f["filename"])
            self.assertEqual("lyrics_rev" in f, "lyrics" in f, "lyrics_rev only with lyrics")
            if "lyrics" in f:
                lyrics = index.lookup(f["lyrics"])
                self.assertEqual((lyrics.source, lyrics.folder, lyrics.rev),
                                 (f["from"], f.get("folder", ""), f["lyrics_rev"]), f["lyrics"])
            parsed = sf.parse_name(f["filename"], SB)
            for k in ("code", "name", "artistName", "langName"):
                self.assertEqual(f[k], parsed[k], (f["filename"], k))

    def test_files_in_sources_then_folder_then_filename_order(self):
        order = [(f["from"], f.get("folder", ""), f["filename"]) for f in self.doc["files"]]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(self.doc["files"]), len(set(f["filename"] for f in self.doc["files"])))

    def test_songs_point_at_files_by_position(self):
        files, songs = self.doc["files"], self.doc["songs"]
        self.assertTrue(songs)
        seen = []
        for s_i, song in enumerate(songs):
            self.assertEqual(list(song), SONG_KEYS)
            self.assertNotIn("anchor", song)
            self.assertIn(song["plays_first"], song["copies"])
            self.assertEqual(song["plays_first"], sc.plays_first(files, song["copies"], SB))
            self.assertEqual(song["copies"], sc.ranked_copies(files, song["copies"], SB),
                             "copies are ranked by PLAYS FIRST (M7)")
            self.assertEqual(song["copies"][0], song["plays_first"])
            for c in song["copies"]:
                self.assertEqual(files[c]["song"], s_i)
                seen.append(c)
            for a in song["artists"]:
                self.assertTrue(0 <= a < len(self.doc["artists"]))
        self.assertEqual(sorted(seen), list(range(len(files))), "every file in exactly one song")
        self.assertEqual(list(self.doc["artists"][0]), ["key", "name", "spellings"])

    def test_group_gets_the_files_labelled_in_one_fixed_order(self):
        # labels follow MIDI by filename, then audio, then video, whatever source holds a file, so
        # group()'s tie-breaks (shown spellings) never move when packs are rearranged
        (rows, answers), kwargs = self.group.call_args
        self.assertEqual(answers, [], "no review-answers.csv: no answers")
        self.assertTrue(callable(kwargs["progress"]))
        files = self.doc["files"]
        self.assertEqual(len(rows), len(files))
        rank = {"midi": 0, "audio": 1, "video": 2}
        order = sorted(range(len(files)), key=lambda i: (rank[files[i]["kind"]], files[i]["filename"], i))
        self.assertEqual(sorted(rows, key=lambda r: r["label"]), [rows[i] for i in order])
        self.assertEqual(sorted(r["label"] for r in rows), ["%07d" % n for n in range(len(files))])
        self.assertNotEqual([r["label"] for r in rows], sorted(r["label"] for r in rows),
                            "the sample's files order differs from the fixed order, so this test bites")
        for row, f in zip(rows, files):
            self.assertEqual({k: v for k, v in row.items() if k != "label"},
                             {"filename": f["filename"], "source": f["source"], "code": f["code"],
                              "artistName": f["artistName"], "name": f["name"], "langName": f["langName"]})

    def test_my_only_for_untagged_files_in_data_songs(self):
        files = by_filename(self.doc)
        for f in files.values():
            tagged = sf.parse_name(f["filename"], SB)["source"]
            if tagged:
                self.assertEqual(f["source"], tagged)
            elif f["from"] == 0:
                self.assertEqual(f["source"], "MY", f["filename"])
            else:
                self.assertEqual(f["source"], "", f["filename"])
        self.assertEqual(files["Ben&Ben - Leaves.mp3"]["source"], "MY")
        self.assertEqual(files[sl.TWIN_PACK + ".kar"]["source"], "", "untagged in a pack")
        self.assertEqual(files["05973 - Police - Roxanne - SBA.kar"]["source"], "SBA")

    def test_a_tagged_file_in_data_songs_keeps_its_tag(self):
        lib = Lib(self)
        lib.song("Gloc-9 - Upuan - SBA.mp3", sl.MP3_BYTES)
        lib.song("Gloc-9 - Upuan.mp3", sl.MP3_BYTES + b"2")
        files = by_filename(sc.build(lib.root, phase2=False))
        self.assertEqual(files["Gloc-9 - Upuan - SBA.mp3"]["source"], "SBA")
        self.assertEqual(files["Gloc-9 - Upuan.mp3"]["source"], "MY")

    def test_paired_lyrics_are_not_files(self):
        files = by_filename(self.doc)
        for name in files:
            self.assertFalse(name.lower().endswith(LYRIC_EXTS), name)
        self.assertEqual(files["Ben&Ben - Leaves.mp3"]["lyrics"], "Ben&Ben - Leaves.lrc")
        whitney = files[sl.WHITNEY + ".mp3"]
        self.assertEqual((whitney["kind"], whitney["lyrics"], whitney["folder"]),
                         ("audio", sl.WHITNEY + ".mid", "disc1"))
        self.assertNotIn(sl.WHITNEY + ".mid", files, "the .mid beside the .mp3 is its lyrics")
        self.assertEqual(files["Vtt Artist - Song.mp3"]["lyrics"], "Vtt Artist - Song.vtt")
        self.assertNotIn("lyrics", files["05973 - Police - Roxanne - SBA.kar"])
        self.assertNotIn("lyrics", files[sl.BIG_MP4])

    def test_lyrics_rev_is_the_lyrics_files_rev(self):
        # M5: the app adds ?rev= to a sidecar's URL, so an edited .lrc must change lyrics_rev while
        # the song's own rev stays
        lib = Lib(self)
        lib.song("Gloc-9 - Upuan.mp3", sl.MP3_BYTES, mtime=1_700_000_000)
        lrc = lib.song("Gloc-9 - Upuan.lrc", b"[00:01.00]one\n", mtime=1_700_000_000)
        lib.song("Gloc-9 - Walang Lyrics.mp3", sl.MP3_BYTES + b"2", mtime=1_700_000_000)
        before = by_filename(sc.build(lib.root, phase2=False))
        song = before["Gloc-9 - Upuan.mp3"]
        index = si.SongIndex(lib.root).scan()
        self.assertEqual(song["lyrics_rev"], index.lookup("Gloc-9 - Upuan.lrc").rev)
        self.assertNotEqual(song["lyrics_rev"], song["rev"])
        self.assertNotIn("lyrics_rev", before["Gloc-9 - Walang Lyrics.mp3"])
        self.assertEqual(list(song)[list(song).index("rev") + 1], "lyrics_rev", "right after rev")
        with open(lrc, "wb") as fh:
            fh.write(b"[00:01.00]one, edited\n")
        os.utime(lrc, (1_700_000_100, 1_700_000_100))
        after = by_filename(sc.build(lib.root, phase2=False))["Gloc-9 - Upuan.mp3"]
        self.assertEqual(after["rev"], song["rev"])
        self.assertNotEqual(after["lyrics_rev"], song["lyrics_rev"])

    def test_notices_are_index_plus_pairing_sorted(self):
        notices = self.doc["notices"]
        self.assertEqual(notices, sorted(notices, key=lambda n: (n["path"], n["text"], n["level"])))
        index_notices = si.SongIndex(self.root).scan().notices
        for n in index_notices:
            self.assertIn(n, notices)
        self.assertIn({"level": "problem", "path": "songs/Old Song - Tape.wma",
                       "text": sf.NOTICE_UNSUPPORTED}, notices)
        for n in notices:
            self.assertEqual(list(n), ["level", "path", "text"])


class TestPhases(unittest.TestCase):
    def test_phase_1_is_on_disk_before_phase_2_starts(self):
        root = sample_dir(self)
        caught = []

        def hook(state):
            if state["phase"] == 2 and not caught:
                caught.append(json.loads(read_catalog(root).decode("utf-8")))

        def group(files, answers, progress=None, *, songbooks=None):
            self.assertTrue(caught, "phase 1 was written before group() ran")
            return fake_group(files, answers, progress)

        patch_group(self, group)
        final = sc.build(root, progress=hook)
        phase1 = caught[0]
        self.assertEqual(list(phase1), DOC_KEYS)
        self.assertEqual((phase1["phase"], phase1["songs"], phase1["artists"]), (1, None, None))
        self.assertTrue(all(f["song"] is None for f in phase1["files"]))
        self.assertEqual([dict(f, song=None) for f in final["files"]], phase1["files"])
        self.assertEqual((phase1["built"], phase1["sources"], phase1["notices"]),
                         (final["built"], final["sources"], final["notices"]))
        self.assertEqual(json.loads(read_catalog(root).decode("utf-8")), final)

    def test_phase2_false_stops_after_phase_1(self):
        root = sample_dir(self)
        group = patch_group(self)
        doc = sc.build(root, phase2=False)
        group.assert_not_called()
        self.assertEqual((doc["phase"], doc["songs"], doc["artists"]), (1, None, None))
        self.assertEqual(json.loads(read_catalog(root).decode("utf-8")), doc)

    def test_progress_states(self):
        root = sample_dir(self)
        patch_group(self)
        states = []
        sc.build(root, progress=states.append)
        self.assertTrue(states)
        for s in states:
            self.assertEqual(sorted(s), ["done", "phase", "text", "total"])
            self.assertTrue(0 <= s["done"] <= max(s["total"], 0) or s["total"] == 0, s)
        phases = [s["phase"] for s in states]
        self.assertEqual(phases, sorted(phases), "phase 1, then phase 2")
        self.assertEqual({s["text"] for s in states if s["phase"] == 1}, {"Reading files…"})
        self.assertEqual({s["text"] for s in states if s["phase"] == 2}, {"Grouping songs…"})
        two = [s for s in states if s["phase"] == 2]
        self.assertIn((4, 16), [(s["done"], s["total"]) for s in two],
                      "group()'s own progress comes through")
        self.assertEqual(two[-1]["done"], two[-1]["total"])
        self.assertEqual(states[-1]["phase"], 2)

    def test_a_progress_hook_that_raises_never_stops_the_build(self):
        root = sample_dir(self)
        patch_group(self)

        def bad(state):
            raise RuntimeError("display broke")

        self.assertEqual(sc.build(root, progress=bad)["phase"], 2)

    def test_review_answers_are_read_when_present(self):
        root = sample_dir(self)
        group = patch_group(self)
        answers = [{"kind": "same", "files_a": ["x.kar"], "files_b": ["y.kar"]}]
        with mock.patch.object(sc.song_groups, "read_review_answers", return_value=answers) as read:
            sc.build(root)
            read.assert_not_called()                     # no file: no answers, no read
            self.assertEqual(group.call_args[0][1], [])
            with open(os.path.join(root, sc.ANSWERS_NAME), "w", encoding="utf-8") as fh:
                fh.write("Kind,Read as\n")
            sc.build(root)
            read.assert_called_once_with(os.path.join(root, sc.ANSWERS_NAME))
            self.assertEqual(group.call_args[0][1], answers)

    def test_an_index_can_be_handed_in(self):
        root = sample_dir(self)
        patch_group(self)
        index = si.SongIndex(root).scan()
        with mock.patch.object(sc.song_index, "SongIndex", side_effect=AssertionError("scanned")):
            doc = sc.build(root, index=index)
        self.assertEqual(doc["sources"], index.sources)

    def test_an_empty_library(self):
        root = temp_dir(self)
        patch_group(self)
        doc = sc.build(root)
        self.assertEqual((doc["files"], doc["songs"], doc["artists"], doc["notices"]), ([], [], [], []))
        self.assertEqual([s["path"] for s in doc["sources"]], ["songs"])


# ---------------------------------------------------------------- MP4s looked inside


class TestMp4(unittest.TestCase):
    def setUp(self):
        self.lib = Lib(self)
        video = dict(sl.LIBRARY["video"])
        for name, data in video.items():
            self.lib.song("video/" + name, data)
        audio_only = video["Audio Only - Track.mp4"]
        hevc = video["Hevc Artist - Clip.mov"]
        self.lib.pack("v.zip", [
            ("clips/Pack Audio - Only.mp4", audio_only, False),      # stored: looked inside
            ("clips/Pack Audio - Only.lrc", sl.LRC_BYTES, True),
            ("clips/Pack Hevc - Clip.mov", hevc, False),
            ("Deflated Audio - Only.mp4", audio_only, True),          # deflated: never looked inside
        ])
        self.doc = sc.build(self.lib.root, phase2=False)
        self.files = by_filename(self.doc)

    def notices_for(self, path):
        return [(n["level"], n["text"]) for n in self.doc["notices"] if n["path"] == path]

    def test_no_picture_is_audio_with_a_flag(self):
        f = self.files["Audio Only - Track.mp4"]
        self.assertEqual((f["kind"], f["flags"]), ("audio", ["no-picture"]))
        self.assertEqual(self.notices_for("songs/video/Audio Only - Track.mp4"),
                         [("note", sf.NOTICE_NO_PICTURE)])
        packed = self.files["Pack Audio - Only.mp4"]
        self.assertEqual((packed["kind"], packed["flags"], packed["lyrics"], packed["folder"]),
                         ("audio", ["no-picture"], "Pack Audio - Only.lrc", "clips"),
                         "as audio it takes the lyrics beside it")
        self.assertEqual(self.notices_for("song_packs/v.zip/clips/Pack Audio - Only.mp4"),
                         [("note", sf.NOTICE_NO_PICTURE)])

    def test_hevc_is_flagged_with_a_note(self):
        for name, path in (("Hevc Artist - Clip.mov", "songs/video/Hevc Artist - Clip.mov"),
                           ("Hev1 Artist - Clip.m4v", "songs/video/Hev1 Artist - Clip.m4v"),
                           ("Pack Hevc - Clip.mov", "song_packs/v.zip/clips/Pack Hevc - Clip.mov")):
            f = self.files[name]
            self.assertEqual((f["kind"], f["flags"]), ("video", ["hevc"]), name)
            self.assertEqual(self.notices_for(path), [("note", sf.NOTICE_HEVC)], name)

    def test_ordinary_broken_and_deflated_videos_stay_videos_without_flags(self):
        for name in (sl.MOIRA + ".mp4", "Broken - Clip.mp4", "Web - Clip.webm", "Ogv - Clip.ogv",
                     "Deflated Audio - Only.mp4"):
            f = self.files[name]
            self.assertEqual(f["kind"], "video", name)
            self.assertNotIn("flags", f, name)
        self.assertEqual(self.notices_for("songs/video/Broken - Clip.mp4"), [])
        self.assertEqual(self.notices_for("songs/video/" + sl.MOIRA + ".lrc"),
                         [("problem", sf.NOTICE_LYRICS_BESIDE_VIDEO)])
        self.assertEqual(self.notices_for("songs/video/Matroska - Clip.mkv"),
                         [("problem", sf.NOTICE_UNSUPPORTED)])

    def test_an_mp4_that_cannot_be_read_now_stays_a_video(self):
        index = si.SongIndex(self.lib.root).scan()
        with mock.patch.object(index, "read_range", side_effect=FileNotFoundError("gone")):
            files = by_filename(sc.build(self.lib.root, index=index, phase2=False))
        f = files["Audio Only - Track.mp4"]
        self.assertEqual(f["kind"], "video")
        self.assertNotIn("flags", f)


# ---------------------------------------------------------------- pack manifests


class TestManifest(unittest.TestCase):
    ROXANNE = "05973 - Police - Roxanne - SBA.kar"
    PATH = "song_packs/" + sl.MIDI_PACK + "/" + si.PACK_MANIFEST

    def build(self, manifest_bytes, deflated=True):
        root = sample_dir(self)
        rewrite_midi_pack(root, manifest_bytes, deflated)
        return sc.build(root, phase2=False)

    def test_facts_are_joined_by_folder_and_filename(self):
        nfd_halo = unicodedata.normalize("NFD", sl.NFC_KAR)
        self.assertNotEqual(nfd_halo, sl.NFC_KAR)
        doc = self.build(contract_manifest([
            {"folder": "", "filename": self.ROXANNE, "length_s": 195.6, "lyric_lines": 64,
             "health": "ok", "content_hash": "sha1:abc", "language": "English"},
            {"filename": nfd_halo, "health": "check"},                # no folder key: the top level
            {"folder": "", "filename": sl.SHARED + ".kar", "health": "broken"},   # shadowed copy
            {"folder": "sub", "filename": "28744 - Barry Manilow - Copacabana (Spanish Version)"
                                          " - International - MIDI.mid", "health": "broken"},
            {"folder": "", "filename": "not in this pack.kar", "length_s": 1},
            {"folder": "", "filename": self.ROXANNE, "length_s": 1.0},        # a second row: ignored
        ]))
        files = by_filename(doc)
        roxanne = files[self.ROXANNE]
        self.assertEqual({k: roxanne[k] for k in ("length_s", "lyric_lines", "health", "content_hash")},
                         {"length_s": 195.6, "lyric_lines": 64, "health": "ok",
                          "content_hash": "sha1:abc"})
        self.assertEqual(list(roxanne), [k for k in FILE_KEYS if k in roxanne])
        self.assertNotIn("language", roxanne, "only the documented facts")
        halo = files[sl.NFC_KAR]
        self.assertEqual(halo["health"], "check")
        self.assertNotIn("length_s", halo, "only the facts the manifest has")
        copa = files["28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid"]
        self.assertNotIn("health", copa, "another folder is another file")
        shared = files[sl.SHARED + ".kar"]
        self.assertEqual(shared["from"], 0, "the winner is the data/songs/ copy")
        self.assertEqual(shared["content_hash"], sha12(sl.midi_with_text("the data/songs copy")),
                         "with its own facts (M8), not the shadowed pack copy's")
        for f in doc["files"]:
            if f["from"] == 1:                                    # the audio pack: no manifest
                self.assertFalse(set(FACTS) & set(f), f["filename"])
            elif f["from"] == 0:
                self.assertIn("content_hash", f, "data/songs/ files read their facts (M8)")
        self.assertEqual(bad_manifest_notices(doc), [])

    def test_facts_inside_sub_folders(self):
        root = sample_dir(self)
        members = [(n, d, z) for n, d, z in sl.DATA_PACKS[sl.AUDIO_PACK]]
        members.append((si.PACK_MANIFEST, contract_manifest([
            {"folder": "disc1", "filename": sl.WHITNEY + ".mp3", "length_s": 295},
            {"folder": "", "filename": "Vtt Artist - Song.mp3", "length_s": 10},
        ]), False))
        sl.write_pack(os.path.join(root, si.PACK_DIR, sl.AUDIO_PACK), members,
                      sl.PACK_MTIMES[sl.AUDIO_PACK])
        files = by_filename(sc.build(root, phase2=False))
        self.assertEqual(files[sl.WHITNEY + ".mp3"]["length_s"], 295.0)
        self.assertIsInstance(files[sl.WHITNEY + ".mp3"]["length_s"], float)
        self.assertNotIn("length_s", files["Vtt Artist - Song.mp3"], "it sits in disc2/")

    def test_a_stored_manifest_reads_too(self):
        doc = self.build(contract_manifest([{"filename": self.ROXANNE, "health": "check"}]),
                         deflated=False)
        self.assertEqual(by_filename(doc)[self.ROXANNE]["health"], "check")

    def test_no_manifest_no_facts_no_notice(self):
        doc = self.build(None)
        self.assertEqual(bad_manifest_notices(doc), [])
        self.assertNotIn("health", by_filename(doc)[self.ROXANNE])

    def test_each_malformed_manifest_is_one_problem_and_no_facts(self):
        good = {"filename": self.ROXANNE, "health": "ok"}
        cases = {
            "not json": b"{not json",
            "not utf-8": b'{"format": 1, "files": [], "name": "\xff"}',
            "an array": b"[]",
            "no format": json.dumps({"files": [good]}).encode(),
            "format 2": json.dumps({"format": 2, "files": [good]}).encode(),
            "format true": json.dumps({"format": True, "files": [good]}).encode(),
            "format 1.0": json.dumps({"format": 1.0, "files": [good]}).encode(),
            "files an object": json.dumps({"format": 1, "files": {"a": good}}).encode(),
            "a row not an object": contract_manifest([good, "x.kar"]),
            "a row without a filename": contract_manifest([good, {"folder": "", "health": "ok"}]),
            "an empty filename": contract_manifest([good, {"filename": ""}]),
            "a folder not a string": contract_manifest([good, {"filename": "x.kar", "folder": 3}]),
            "length_s a string": contract_manifest([dict(good, length_s="195")]),
            "length_s negative": contract_manifest([dict(good, length_s=-1)]),
            "length_s true": contract_manifest([dict(good, length_s=True)]),
            "length_s NaN": b'{"format": 1, "files": [{"filename": "x.kar", "length_s": NaN}]}',
            "lyric_lines a float": contract_manifest([dict(good, lyric_lines=1.5)]),
            "lyric_lines negative": contract_manifest([dict(good, lyric_lines=-1)]),
            "health unknown": contract_manifest([dict(good, health="great")]),
            "health a list": contract_manifest([dict(good, health=["ok"])]),
            "content_hash a number": contract_manifest([dict(good, content_hash=5)]),
            "the plan-v4 row shape": json.dumps({"format": 1, "files": [
                {"name": self.ROXANNE, "health": "ok"}]}).encode(),
            "nested past the parser": b"[" * 100000 + b"]" * 100000,
        }
        for label, data in cases.items():
            with self.subTest(label):
                doc = self.build(data)
                self.assertEqual(bad_manifest_notices(doc),
                                 [{"level": "problem", "path": self.PATH,
                                   "text": sc.NOTICE_BAD_MANIFEST}])
                self.assertNotIn("health", by_filename(doc)[self.ROXANNE])
                self.assertEqual(len(doc["files"]), 16, "the songs themselves are all there")

    def test_an_encrypted_manifest_is_one_problem(self):
        root = sample_dir(self)
        rewrite_midi_pack(root, None)
        members = [member(si.PACK_MANIFEST, contract_manifest([]), flags=0x1),
                   member("Some - Song - SBA.kar", sl.MIDI_BYTES)]
        with open(os.path.join(root, si.PACK_DIR, "locked.zip"), "wb") as fh:
            fh.write(raw_zip(members))
        doc = sc.build(root, phase2=False)
        self.assertEqual(bad_manifest_notices(doc),
                         [{"level": "problem", "path": "song_packs/locked.zip/" + si.PACK_MANIFEST,
                           "text": sc.NOTICE_BAD_MANIFEST}])
        self.assertIn("Some - Song - SBA.kar", by_filename(doc))


# ---------------------------------------------------------------- plays first


def row(kind="midi", source="SBA", code=1, **extra):
    r = {"kind": kind, "filename": "x", "code": code, "source": source}
    r.update(extra)
    return r


class TestPlaysFirst(unittest.TestCase):
    def first(self, *rows):
        return sc.plays_first(list(rows), list(range(len(rows))), SB)

    def test_not_broken_first(self):
        self.assertEqual(self.first(row("audio", "MY", 1, lyrics="a.lrc", health="broken"),
                                    row("midi", "SBC", None, health="check")), 1)
        self.assertEqual(self.first(row(health="broken"), row(health="ok")), 1)
        self.assertEqual(self.first(row(health="ok"), row()), 0, "unknown health is not broken")

    def test_audio_and_video_before_midi(self):
        self.assertEqual(self.first(row("midi", "MY", 1, lyric_lines=50),
                                    row("audio", "SBC", None)), 1)
        self.assertEqual(self.first(row("midi", "MY", 1, lyric_lines=50),
                                    row("video", "SBC", None)), 1)
        # audio and video are equal at this rung: the next one decides
        self.assertEqual(self.first(row("video", "SBB", 1), row("audio", "SBA", 9)), 1)
        self.assertEqual(self.first(row("audio", "SBB", 1), row("video", "SBA", 9)), 1)

    def test_songbook_order(self):
        order = ["MY", "SBA", "MIDI", "SBB", "SBC"]
        self.assertEqual(list(SB.plays_first), order, "the library's plays_first decides")
        for i, better in enumerate(order):
            for worse in order[i + 1:] + ["", "KPOP"]:
                self.assertEqual(self.first(row(source=worse, code=1, lyric_lines=9),
                                            row(source=better, code=99)), 1, (better, worse))
        self.assertEqual(self.first(row(source="KPOP", code=1), row(source="", code=2)), 0,
                         "any other songbook ties: the next rung decides")

    def test_has_lyrics(self):
        self.assertEqual(self.first(row("audio", code=1), row("audio", code=2, lyrics="b.lrc")), 1)
        self.assertEqual(self.first(row("audio", code=1, lyrics=None),
                                    row("audio", code=2, lyrics="b.kar")), 1)
        self.assertEqual(self.first(row(code=1, lyric_lines=0), row(code=2, lyric_lines=3)), 1)
        self.assertEqual(self.first(row(code=1), row(code=2, lyric_lines=1)), 1,
                         "unknown lyric_lines counts as none")
        self.assertEqual(self.first(row(code=1, lyric_lines=True), row(code=2, lyric_lines=1)), 1)
        # a karaoke video's words are in the picture: it has lyrics
        self.assertEqual(self.first(row("video", code=1), row("audio", code=2, lyrics="b.lrc")), 0)
        self.assertEqual(self.first(row("audio", code=1), row("video", code=2)), 1)
        # a MIDI's paired "lyrics" field is not how a MIDI has lyrics
        self.assertEqual(self.first(row(code=1, lyrics="x.lrc"), row(code=2, lyric_lines=1)), 1)

    def test_lowest_number_no_number_last(self):
        self.assertEqual(self.first(row(code=20856), row(code=5973)), 1)
        self.assertEqual(self.first(row(code=None), row(code=99999)), 1)
        self.assertEqual(self.first(row(code=0), row(code=1)), 0)

    def test_files_order_last(self):
        self.assertEqual(self.first(row(), row()), 0)
        files = [row()] * 6
        self.assertEqual(sc.plays_first(files, [5, 2, 4], SB), 2)
        self.assertEqual(self.first(row(code=None), row(code=None)), 0)

    def test_ranked_copies_list_every_copy_in_plays_first_order(self):
        files = [row(), row("audio", "SBB", 5, lyrics="a"), row("midi", "SBA", 9, lyric_lines=3),
                 row("midi", "SBA", 2, lyric_lines=3), row("midi", "SBC", 1, lyric_lines=3)]
        self.assertEqual(sc.ranked_copies(files, [0, 4, 3, 2, 1], SB), [1, 3, 2, 0, 4])   # songbook before lyrics
        self.assertEqual(sc.ranked_copies(files, [4, 2], SB)[0], sc.plays_first(files, [4, 2], SB))
        self.assertEqual(sc.ranked_copies(files, [], SB), [])

    def test_the_built_song_lists_its_copies_ranked(self):
        # files order puts the SBC copy first; PLAYS FIRST puts the SBA one (songbook order)
        from song_files import parse_name
        files = []
        for name in ("01 - Some Artist - Some Song - SBC.mid", "02 - Some Artist - Some Song - SBA.kar"):
            f = {"kind": "midi", "filename": name, "song": None, "lyric_lines": 9}
            f.update(parse_name(name, SB))
            files.append(f)
        with tempfile.TemporaryDirectory() as tmp:
            songs, _artists = sc._group(tmp, files, lambda *a: None, songbooks=SB)
        self.assertEqual(len(songs), 1)
        self.assertEqual(songs[0]["copies"], [1, 0])
        self.assertEqual(songs[0]["plays_first"], 1)

    def test_always_one_of_the_copies(self):
        files = [row("audio", "MY", 1, lyrics="a")] + [row()] * 3
        self.assertEqual(sc.plays_first(files, [1, 3], SB), 1, "the best file overall is not a copy")
        with self.assertRaises(ValueError):
            sc.plays_first(files, [], SB)


# ---------------------------------------------------------------- changed()


class TestChanged(unittest.TestCase):
    def built(self):
        root = sample_dir(self)
        doc = sc.build(root, phase2=False)
        return root, doc

    def changed(self, root, doc):
        return sc.changed(doc, si.SongIndex(root).scan())

    def test_nothing_changed(self):
        root, doc = self.built()
        self.assertFalse(self.changed(root, doc))
        later = sl.PACK_MTIMES[sl.AUDIO_PACK] + 3600                  # explicit times: no wall clock
        os.utime(os.path.join(root, si.PACK_DIR, sl.AUDIO_PACK), (later, later))   # the newest stays newest
        self.assertFalse(self.changed(root, doc), "the digest is over names, sizes and CRCs")

    def test_a_pack_made_newer_changes_the_winners(self):
        root, doc = self.built()
        later = sl.PACK_MTIMES[sl.AUDIO_PACK] + 3600
        os.utime(os.path.join(root, si.PACK_DIR, sl.MIDI_PACK), (later, later))    # the older pack, now the newest
        self.assertTrue(self.changed(root, doc), "its twin now wins over the other pack's")
        rebuilt = sc.build(root, phase2=False)
        self.assertFalse(self.changed(root, rebuilt))

    def test_data_songs(self):
        def path(r, *p):
            return os.path.join(r, si.SONGS_DIR, *p)

        def write(r, *p, data=b"", mode="wb"):
            with open(path(r, *p), mode) as fh:
                fh.write(data)

        leaves = ("Ben&Ben - Leaves.mp3",)
        cases = {
            "add": lambda r: write(r, "New - Song.mp3"),
            "add in a sub-folder": lambda r: write(r, "sub1", "New - Song.mp3"),
            "edit": lambda r: write(r, *leaves, data=b"more", mode="ab"),
            "touch": lambda r: os.utime(path(r, *leaves), (1, 1)),
            "rename": lambda r: os.rename(path(r, *leaves), path(r, "Ben&Ben - Leaves (Live).mp3")),
            "remove": lambda r: os.remove(path(r, *leaves)),
            "remove from a sub-folder": lambda r: os.remove(path(r, "sub2", "deeper",
                                                                 "Deep Artist - Deep Song.mp3")),
        }
        for label, change in cases.items():
            with self.subTest(label):
                root, doc = self.built()
                change(root)
                self.assertTrue(self.changed(root, doc))

    def test_packs(self):
        packs = lambda r, *p: os.path.join(r, si.PACK_DIR, *p)   # noqa: E731
        new_pack = lambda r: sl.write_pack(packs(r, "2026-12-01-new.zip"),   # noqa: E731
                                           [("New - Song - SBA.kar", sl.MIDI_BYTES, True)])

        def replace_contents(r):
            members = [m for m in sl.DATA_PACKS[sl.MIDI_PACK] if m[0] != sl.TWIN_PACK + ".kar"]
            sl.write_pack(packs(r, sl.MIDI_PACK), [(n, b"{}" if d is None else d, z)
                                                   for n, d, z in members], sl.PACK_MTIMES[sl.MIDI_PACK])

        cases = {
            "add": new_pack,
            "remove": lambda r: os.remove(packs(r, sl.MIDI_PACK)),
            "rename": lambda r: os.rename(packs(r, sl.MIDI_PACK), packs(r, "2026-11-28-renamed.zip")),
            "edit": replace_contents,
        }
        for label, change in cases.items():
            with self.subTest(label):
                root, doc = self.built()
                change(root)
                self.assertTrue(self.changed(root, doc))

    def test_a_catalog_that_is_not_one(self):
        root, _doc = self.built()
        index = si.SongIndex(root).scan()
        for bad in (None, {}, {"sources": None}, {"sources": [{"path": "songs"}]}, {"sources": ["x"]}):
            self.assertTrue(sc.changed(bad, index), bad)


# ---------------------------------------------------------------- atomic writes


class TestAtomicWrite(unittest.TestCase):
    def setUp(self):
        self.root = sample_dir(self)
        self.path = os.path.join(self.root, sc.CATALOG_NAME)

    def test_no_temp_file_after_a_build(self):
        patch_group(self)
        sc.build(self.root)
        self.assertEqual(temp_files(self.root), [])
        self.assertEqual(sorted(os.listdir(self.root)),
                         [sc.CATALOG_NAME, "song_packs", "songbooks.json", "songs"])

    def test_a_failing_phase_2_leaves_the_phase_1_file(self):
        phase1 = []

        def group(files, answers, progress=None, *, songbooks=None):
            phase1.append(read_catalog(self.root))
            raise RuntimeError("grouping broke")

        patch_group(self, group)
        with self.assertRaises(RuntimeError):
            sc.build(self.root)
        self.assertEqual(read_catalog(self.root), phase1[0])
        self.assertEqual(json.loads(phase1[0].decode("utf-8"))["phase"], 1)
        self.assertEqual(temp_files(self.root), [])

    def test_a_failing_phase_2_write_leaves_the_phase_1_file(self):
        patch_group(self)
        real_replace = os.replace
        calls = []

        def replace(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(sc.os, "replace", side_effect=replace):
            with self.assertRaises(OSError):
                sc.build(self.root)
        self.assertEqual(calls, [self.path, self.path])
        self.assertEqual(json.loads(read_catalog(self.root).decode("utf-8"))["phase"], 1)
        self.assertEqual(temp_files(self.root), [])

    def test_a_failing_phase_1_leaves_the_old_file(self):
        patch_group(self)
        with open(self.path, "wb") as fh:
            fh.write(b'{"old": true}')
        for where in ("replace", "fsync"):
            with self.subTest(where):
                with mock.patch.object(sc.os, where, side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        sc.build(self.root)
                self.assertEqual(read_catalog(self.root), b'{"old": true}')
                self.assertEqual(temp_files(self.root), [])

    def test_a_lone_surrogate_is_written_escaped(self):
        doc = {"format": 1, "files": [{"filename": "bad\udcff name.mp3"}], "x": "é"}
        sc._write_atomic(self.path, doc)
        raw = read_catalog(self.root)
        self.assertIn(b"\\udcff", raw)
        self.assertEqual(json.loads(raw.decode("ascii")), doc)
        self.assertEqual(temp_files(self.root), [])


# ---------------------------------------------------------------- facts of data/songs/ files (M8)

T0 = 1_795_000_000                          # explicit file times: no wall clock
LRC2 = b"[00:01.00]one\n[00:02.00]two\n"
OWN = {
    "01 - A - Song - SBA.kar": sl.midi_song(40.0),
    "B - Audio.mp3": sl.mp3_bytes(2000, tag="Xing"),           # 52.2 s by its frame count
    "B - Audio.lrc": LRC2,
    "sub/C - Plain.mp3": sl.mp3_bytes(1500),                  # CBR, no lyrics: 39.1 s, check
    "sub/D - Clip.webm": sl.EBML_BYTES,
}


def own_lib(test):
    lib = Lib(test)
    for rel, data in OWN.items():
        lib.song(rel, data, mtime=T0)
    lib.pack("p.zip", [("05 - E - Packed - SBA.kar", sl.midi_song(35.0), True),
                       ("F - Packed.mp3", sl.mp3_bytes(1500), False)])
    return lib


def facts_of(f) -> dict:
    return {k: f[k] for k in FACTS if k in f}


def counted(test):
    """song_facts.file_facts, spied on: the filenames it is called with, in order."""
    p = mock.patch.object(sc.song_facts, "file_facts", wraps=sc.song_facts.file_facts)
    spy = p.start()
    test.addCleanup(p.stop)
    return lambda: [c.args[3] for c in spy.call_args_list]


class TestOwnFacts(unittest.TestCase):
    def setUp(self):
        self.lib = own_lib(self)

    def test_data_songs_files_carry_facts_read_from_their_bytes(self):
        doc = sc.build(self.lib.root, phase2=False)
        files = by_filename(doc)
        self.assertEqual(facts_of(files["01 - A - Song - SBA.kar"]),
                         {"length_s": 40.0, "lyric_lines": 2, "health": "ok",
                          "content_hash": sha12(OWN["01 - A - Song - SBA.kar"])})
        self.assertEqual(facts_of(files["B - Audio.mp3"]),
                         {"length_s": 52.2, "lyric_lines": 2, "health": "ok",
                          "content_hash": sha12(OWN["B - Audio.mp3"])})
        self.assertEqual(facts_of(files["C - Plain.mp3"]),
                         {"length_s": 39.1, "health": "check", "content_hash": sha12(OWN["sub/C - Plain.mp3"])})
        self.assertEqual(facts_of(files["D - Clip.webm"]), {"content_hash": sha12(sl.EBML_BYTES)})
        for name in ("05 - E - Packed - SBA.kar", "F - Packed.mp3"):
            self.assertEqual(facts_of(files[name]), {}, "a pack with no manifest: no facts")
        for f in doc["files"]:
            self.assertEqual(list(f), [k for k in FILE_KEYS if k in f], f["filename"])

    def test_the_facts_are_song_facts_of_the_file_and_its_lyrics(self):
        files = by_filename(sc.build(self.lib.root, phase2=False))
        data, lrc = OWN["B - Audio.mp3"], LRC2
        want = sc.song_facts.file_facts(lambda o, n: data[o:o + n], len(data), "audio", "B - Audio.mp3",
                                        lyrics_read=lambda o, n: lrc[o:o + n], lyrics_size=len(lrc),
                                        lyrics_name="B - Audio.lrc")
        self.assertEqual(facts_of(files["B - Audio.mp3"]), want)

    def test_pack_files_are_never_read_for_facts(self):
        names = counted(self)
        sc.build(self.lib.root, phase2=False)
        self.assertEqual(sorted(names()), sorted(["01 - A - Song - SBA.kar", "B - Audio.mp3",
                                                  "C - Plain.mp3", "D - Clip.webm"]))

    def test_reading_many_files_reports_progress(self):
        lib = Lib(self)
        for n in range(250):
            lib.song("many/%03d - A - Song %d - SBA.kar" % (n, n), sl.midi_song(40.0, lyrics=("x",)),
                     mtime=T0)
        states = []
        sc.build(lib.root, phase2=False, progress=states.append)
        seen = [(s["done"], s["total"]) for s in states if s["phase"] == 1]
        self.assertIn((100, 250), seen, "one folder of 250 files: progress while its facts are read")
        self.assertIn((200, 250), seen)
        self.assertEqual(seen, sorted(seen))
        states.clear()
        sc.build(lib.root, phase2=False, progress=states.append)
        self.assertNotIn((100, 250), [(s["done"], s["total"]) for s in states], "nothing read again")

    def test_facts_decide_what_plays_first(self):
        # a broken MP3 of your own loses to a pack's MIDI copy (audio would otherwise go first)
        self.lib.song("E - Packed.mp3", b"\x00" * 500, mtime=T0)
        patch_group(self)
        doc = sc.build(self.lib.root)
        files = doc["files"]
        mine = next(i for i, f in enumerate(files) if f["filename"] == "E - Packed.mp3")
        song = doc["songs"][files[mine]["song"]]
        self.assertEqual(files[mine]["health"], "broken")
        self.assertEqual(files[song["plays_first"]]["filename"], "05 - E - Packed - SBA.kar")


class TestOwnFactsCache(unittest.TestCase):
    def setUp(self):
        self.lib = own_lib(self)
        self.first = sc.build(self.lib.root, phase2=False)

    def rebuild(self):
        names = counted(self)
        doc = sc.build(self.lib.root, phase2=False)
        return doc, names()

    def test_a_rebuild_reads_no_unchanged_file(self):
        index = si.SongIndex(self.lib.root).scan()
        with mock.patch.object(index, "read_range", side_effect=AssertionError("a file was read")), \
                mock.patch.object(index, "inflate", side_effect=AssertionError("a file was read")):
            doc = sc.build(self.lib.root, index=index, phase2=False)
        self.assertEqual(doc["files"], self.first["files"])
        doc, names = self.rebuild()
        self.assertEqual(names, [])
        self.assertEqual(doc["files"], self.first["files"])

    def test_a_changed_file_is_read_again_and_only_it(self):
        def touch(rel, data=None):
            path = os.path.join(self.lib.songs, *rel.split("/"))
            if data is not None:
                with open(path, "wb") as fh:
                    fh.write(data)
            os.utime(path, (T0 + 60, T0 + 60))

        cases = [
            ("the song edited", lambda: touch("01 - A - Song - SBA.kar", sl.midi_song(20.0)),
             ["01 - A - Song - SBA.kar"]),
            ("only its time", lambda: touch("sub/C - Plain.mp3"), ["C - Plain.mp3"]),
            ("its lyrics edited", lambda: touch("B - Audio.lrc", LRC2 + b"[00:03.00]three\n"),
             ["B - Audio.mp3"]),
            ("its lyrics removed", lambda: os.remove(os.path.join(self.lib.songs, "B - Audio.lrc")),
             ["B - Audio.mp3"]),
            ("a file added", lambda: self.lib.song("sub/G - New.mp3", sl.mp3_bytes(900), mtime=T0),
             ["G - New.mp3"]),
            ("a file renamed", lambda: os.rename(os.path.join(self.lib.songs, "sub", "D - Clip.webm"),
                                                 os.path.join(self.lib.songs, "sub", "D - Clip 2.webm")),
             ["D - Clip 2.webm"]),
            ("a file moved to another folder",
             lambda: os.rename(os.path.join(self.lib.songs, "sub", "C - Plain.mp3"),
                               os.path.join(self.lib.songs, "C - Plain.mp3")), ["C - Plain.mp3"]),
        ]
        for label, change, read in cases:
            with self.subTest(label):
                self.lib = own_lib(self)
                sc.build(self.lib.root, phase2=False)
                change()
                doc, names = self.rebuild()
                self.assertEqual(names, read)
        files = by_filename(doc)
        self.assertEqual(files["C - Plain.mp3"]["length_s"], 39.1)

    def test_what_is_read_again_gets_its_new_facts(self):
        path = os.path.join(self.lib.songs, "B - Audio.lrc")
        with open(path, "wb") as fh:
            fh.write(LRC2 + b"[00:03.00]three\n")
        os.utime(path, (T0 + 60, T0 + 60))
        doc, _names = self.rebuild()
        self.assertEqual(by_filename(doc)["B - Audio.mp3"]["lyric_lines"], 3)

    def edit_catalog(self, change):
        path = os.path.join(self.lib.root, sc.CATALOG_NAME)
        with open(path, "rb") as fh:
            doc = json.loads(fh.read().decode("utf-8"))
        change(doc)
        with open(path, "wb") as fh:
            fh.write(json.dumps(doc).encode("utf-8") if isinstance(doc, dict) else doc)

    def row(self, doc, name):
        return next(f for f in doc["files"] if f["filename"] == name)

    def test_the_cached_facts_are_the_previous_rows(self):
        self.edit_catalog(lambda doc: self.row(doc, "B - Audio.mp3").update(length_s=1.5))
        doc, names = self.rebuild()
        self.assertEqual(names, [])
        self.assertEqual(by_filename(doc)["B - Audio.mp3"]["length_s"], 1.5, "reused, not read")

    def test_only_well_formed_data_songs_rows_are_reused(self):
        def bad_health(doc):
            self.row(doc, "B - Audio.mp3")["health"] = "great"

        def no_hash(doc):
            del self.row(doc, "01 - A - Song - SBA.kar")["content_hash"]

        def as_a_pack(doc):
            doc["sources"][0]["path"] = "song_packs/elsewhere.zip"

        def other_kind(doc):
            self.row(doc, "D - Clip.webm")["kind"] = "audio"

        def other_lyrics(doc):
            self.row(doc, "B - Audio.mp3")["lyrics"] = "B - Audio.vtt"

        def format_2(doc):
            doc["format"] = 2

        everything = ["01 - A - Song - SBA.kar", "B - Audio.mp3", "C - Plain.mp3", "D - Clip.webm"]
        cases = [("a health that is not one", bad_health, ["B - Audio.mp3"]),
                 ("no content_hash", no_hash, ["01 - A - Song - SBA.kar"]),
                 ("rows of a pack", as_a_pack, everything),
                 ("another kind", other_kind, ["D - Clip.webm"]),
                 ("another lyrics file", other_lyrics, ["B - Audio.mp3"]),
                 ("another format", format_2, everything),
                 ("not a catalog", lambda doc: doc.clear() or doc.update(x=1), everything)]
        for label, change, read in cases:
            with self.subTest(label):
                self.lib = own_lib(self)
                first = sc.build(self.lib.root, phase2=False)
                self.edit_catalog(change)
                doc, names = self.rebuild()
                self.assertEqual(sorted(names), read)
                self.assertEqual(doc["files"], first["files"])
        self.lib = own_lib(self)
        with open(os.path.join(self.lib.root, sc.CATALOG_NAME), "wb") as fh:
            fh.write(b"{not json")
        self.assertEqual(sorted(self.rebuild()[1]), everything)

    def test_no_files_in_data_songs_no_previous_catalog_read(self):
        lib = Lib(self)
        lib.pack("p.zip", [("05 - E - Packed - SBA.kar", sl.midi_song(35.0), True)])
        sc.build(lib.root, phase2=False)
        with mock.patch.object(sc, "_previous_facts", side_effect=AssertionError("read")) as prev:
            sc.build(lib.root, phase2=False)
        prev.assert_not_called()
        with mock.patch.object(sc, "_previous_facts", wraps=sc._previous_facts) as prev:
            sc.build(self.lib.root, phase2=False)
        prev.assert_called_once_with(os.path.join(self.lib.root, sc.CATALOG_NAME))

    def test_a_file_gone_during_the_build_gets_no_facts_and_is_read_next_time(self):
        lib = own_lib(self)
        index = si.SongIndex(lib.root).scan()
        with mock.patch.object(index, "read_range", side_effect=FileNotFoundError("gone")):
            doc = sc.build(lib.root, index=index, phase2=False)
        for name in ("01 - A - Song - SBA.kar", "B - Audio.mp3"):
            self.assertEqual(facts_of(by_filename(doc)[name]), {}, name)
        self.lib = lib
        doc, names = self.rebuild()
        self.assertEqual(len(names), 4)
        self.assertEqual(by_filename(doc)["B - Audio.mp3"]["length_s"], 52.2)


# ---------------------------------------------------------------- a manifest's songbook (M8)


class TestManifestSongbook(unittest.TestCase):
    NAMES = ("Gloc-9 - Upuan.mp3", "Gloc-9 - Upuan - SBA.kar", "01 - Sbc - Song - OPM - SBC.mid")

    def build(self, **manifest):
        lib = Lib(self)
        doc = {"format": 1, "files": [{"filename": self.NAMES[0], "health": "ok"}]}
        doc.update(manifest)
        lib.pack("2026-11-29-my-songs.zip", [
            (si.PACK_MANIFEST, json.dumps(doc).encode("utf-8"), True),
            (self.NAMES[0], sl.MP3_BYTES, False),
            (self.NAMES[1], sl.MIDI_BYTES, True),
            (self.NAMES[2], sl.MIDI_BYTES + b"tj", True)])
        built = sc.build(lib.root, phase2=False)
        self.notes = [n for n in built["notices"] if n["level"] == "note"
                      and n["text"].startswith("the pack's songbook")]
        return by_filename(built), bad_manifest_notices(built)

    def sources(self, files):
        return [files[n]["source"] for n in self.NAMES]

    def test_the_songbook_is_the_source_of_untagged_files(self):
        files, problems = self.build(songbook="MY")
        self.assertEqual(problems, [])
        self.assertEqual(self.sources(files), ["MY", "SBA", "SBC"], "a filename tag still wins")
        self.assertEqual(files[self.NAMES[0]]["health"], "ok", "the facts are joined as before")
        files, _ = self.build(songbook="SBB")
        self.assertEqual(self.sources(files), ["SBB", "SBA", "SBC"])

    def test_no_songbook_leaves_untagged_files_untagged(self):
        self.assertEqual(self.sources(self.build()[0]), ["", "SBA", "SBC"])
        self.assertEqual(self.sources(self.build(songbook="")[0]), ["", "SBA", "SBC"])

    def test_a_songbook_that_is_not_a_string_is_a_malformed_manifest(self):
        for value in (5, None, ["MY"], True):
            with self.subTest(value=value):
                files, problems = self.build(songbook=value)
                self.assertEqual(len(problems), 1)
                self.assertEqual(self.sources(files), ["", "SBA", "SBC"])
                self.assertNotIn("health", files[self.NAMES[0]], "no facts from that pack")

    def test_a_songbook_the_library_does_not_declare_is_one_note_and_the_facts_stay(self):
        for value in ("KPOP", "my", " MY"):
            with self.subTest(value=value):
                files, problems = self.build(songbook=value)
                self.assertEqual(problems, [], "not a malformed manifest")
                self.assertEqual(self.sources(files), ["", "SBA", "SBC"], "its untagged files have none")
                self.assertEqual(files[self.NAMES[0]]["health"], "ok", "the pack's facts are used")
                self.assertEqual(self.notes, [{"level": "note", "path": "song_packs/2026-11-29-my-songs.zip",
                                               "text": sc.NOTICE_UNKNOWN_SONGBOOK.format(tag=value)}])

    def test_manifest_facts_refuses_only_a_songbook_that_is_not_a_string(self):
        # tools/pack.py verify checks a pack's song list with _manifest_facts
        self.assertEqual(sc._manifest_facts({"format": 1, "songbook": "MY", "files": []}), {})
        self.assertEqual(sc._manifest_facts({"format": 1, "songbook": "KPOP", "files": []}), {})
        with self.assertRaises(ValueError):
            sc._manifest_facts({"format": 1, "songbook": 5, "files": []})
        self.assertEqual(sc._manifest_songbook({"format": 1}, SB), ("", None))
        self.assertEqual(sc._manifest_songbook({"songbook": ""}, SB), ("", None))
        self.assertEqual(sc._manifest_songbook({"songbook": "MY"}, SB), ("MY", None))
        self.assertEqual(sc._manifest_songbook({"songbook": "SBA"}, SB), ("SBA", None))
        self.assertEqual(sc._manifest_songbook({"songbook": "SBA"}, songbooks.BUILTIN), ("", "SBA"))
        self.assertEqual(sc._manifest_songbook({"songbook": "KPOP"}, SB), ("", "KPOP"))
        with self.assertRaises(ValueError):
            sc._manifest_songbook({"songbook": 5}, SB)

    def test_data_songs_untagged_files_stay_my_whatever_a_pack_says(self):
        lib = Lib(self)
        lib.song("Gloc-9 - Mine.mp3", sl.MP3_BYTES)
        lib.pack("p.zip", [(si.PACK_MANIFEST, json.dumps({"format": 1, "songbook": "SBA"}).encode(), True),
                           ("Other - Song.mp3", sl.MP3_BYTES + b"2", False)])
        files = by_filename(sc.build(lib.root, phase2=False))
        self.assertEqual((files["Gloc-9 - Mine.mp3"]["source"], files["Other - Song.mp3"]["source"]),
                         ("MY", "SBA"))


# ---------------------------------------------------------------- SongIndex.read_manifest


class TestReadManifest(unittest.TestCase):
    def test_on_the_sample_data_dir(self):
        root = sample_dir(self)
        index = si.SongIndex(root).scan()
        paths = [s["path"] for s in index.sources]
        self.assertIsNone(index.read_manifest(0), "data/songs/ has no manifest")
        self.assertIsNone(index.read_manifest(paths.index("song_packs/" + sl.AUDIO_PACK)))
        midi = paths.index("song_packs/" + sl.MIDI_PACK)
        self.assertEqual(index.read_manifest(midi), json.loads(json.dumps(sl.PACK_MANIFEST_DOC)))
        for bad in (-1, len(paths)):
            with self.assertRaises(IndexError):
                index.read_manifest(bad)

    def manifest_of(self, *members):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip(list(members) + [member("x.mid", sl.MIDI_BYTES)]))
        return lib.index().read_manifest(1)

    def test_stored_deflated_bom_and_the_first_of_two(self):
        doc = {"format": 1, "files": []}
        raw = json.dumps(doc).encode()
        self.assertEqual(self.manifest_of(member(si.PACK_MANIFEST, raw, method=0)), doc)
        self.assertEqual(self.manifest_of(member(si.PACK_MANIFEST, raw)), doc)
        self.assertEqual(self.manifest_of(member(si.PACK_MANIFEST, b"\xef\xbb\xbf" + raw)), doc)
        self.assertEqual(self.manifest_of(member(si.PACK_MANIFEST, raw),
                                          member(si.PACK_MANIFEST, b'{"second": 1}')), doc)

    def test_only_the_top_level_counts(self):
        self.assertIsNone(self.manifest_of(member("sub/" + si.PACK_MANIFEST, b'{"format": 1}')))

    def test_unreadable_is_a_value_error(self):
        raw = b'{"format": 1}'
        cases = {
            "not json": member(si.PACK_MANIFEST, b"{nope"),
            "json, not an object": member(si.PACK_MANIFEST, b'["format", 1]'),
            "not utf-8": member(si.PACK_MANIFEST, b'{"x": "\xff"}'),
            "encrypted": member(si.PACK_MANIFEST, raw, flags=0x1),
            "bzip2": member(si.PACK_MANIFEST, raw, method=12, raw=b"BZh9"),
            "crc": member(si.PACK_MANIFEST, raw, crc=0x12345678),
            "size": member(si.PACK_MANIFEST, raw, size=99),
            "a corrupt deflate stream": member(si.PACK_MANIFEST, raw, raw=b"\xff" * 20),
            "nested past the parser": member(si.PACK_MANIFEST, b"[" * 100000 + b"]" * 100000),
        }
        for label, m in cases.items():
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    self.manifest_of(m)

    def test_the_inflate_cap(self):
        lib = Lib(self)
        body = json.dumps({"format": 1, "pad": "x" * 500}).encode()
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, body)]))
        index = lib.index()
        with mock.patch.object(si, "INFLATE_CAP", 100):
            with self.assertRaises(ValueError) as caught:
                index.read_manifest(1)
        self.assertIn("INFLATE_CAP", str(caught.exception))
        bomb = b'{"format": 1, "pad": "' + b"x" * 5000 + b'"}'
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, bomb, size=10, crc=0)]))
        index = lib.index()
        with mock.patch.object(si, "INFLATE_CAP", 1000):
            with self.assertRaises(ValueError):
                index.read_manifest(1)

    def test_a_pack_changed_or_gone_since_the_scan(self):
        lib = Lib(self)
        path = lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, b'{"format": 1}')]),
                              mtime=1795867200.0)
        index = lib.index()
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, b'{"format": 1, "x": 2}')]),
                       mtime=1795867200.0)
        with self.assertRaises(ValueError):
            index.read_manifest(1)
        self.assertEqual(lib.index().read_manifest(1), {"format": 1, "x": 2})
        index = lib.index()
        os.remove(path)
        with self.assertRaises(ValueError):
            index.read_manifest(1)

    def test_reads_in_place(self):
        lib = Lib(self)
        lib.pack_bytes("p.zip", raw_zip([member(si.PACK_MANIFEST, b'{"format": 1}')]))
        index = lib.index()
        with mock.patch("zipfile.ZipFile.open", side_effect=AssertionError("zipfile.open")):
            self.assertEqual(index.read_manifest(1), {"format": 1})
        self.assertEqual(sorted(os.listdir(lib.packs)), ["p.zip"])


if __name__ == "__main__":
    unittest.main()
