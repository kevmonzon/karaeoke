#!/usr/bin/env python3
"""
test_song_groups.py — which files are one song and which spellings are one artist
(tools/song_groups.py), on made-up filenames.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)

These tests pin the main rules of the reviewed grouping as group() applies them to a file list:
copies across songbooks, artist spellings that merge and that do not, versions, songs with no
artist, featured artists, shows, every kind of review answer (keyed by filename, or by name),
keywords, the review-answers reader, determinism and labels. Whether group() reproduces the
reviewed build of the real library is the job of tools/check-library-groups.py, run by hand —
never here.

Stdlib unittest only. Python 3.7+.
"""

import copy
import csv
import io
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))

import song_files as sf  # noqa: E402
import sample_library as sl  # noqa: E402
import songbooks  # noqa: E402
import song_groups as sg  # noqa: E402

SB = songbooks.parse(sl.SAMPLE_SONGBOOKS)       # the made-up library's songbooks


def library(names, labels=None):
    """group()'s file entries for these filenames (labels default to opaque 'f<i>')."""
    out = []
    for i, n in enumerate(names):
        entry = {"label": labels[i] if labels else "f%d" % i, "filename": n}
        entry.update(sf.parse_name(n, SB))
        out.append(entry)
    return out


def answer(kind, action, a="", b="", files_a=None, files_b=None, artist=""):
    """One answer as read_review_answers() returns it."""
    return {"kind": kind, "action": action, "a": a, "b": b, "artist": artist, "how": "", "check_id": "C0001",
            "answer": "Y", "note": "", "proposal": "", "file": "made-up.csv", "files_a": files_a, "files_b": files_b}


def run(names, answers=(), labels=None):
    files = library(names, labels)
    return sg.group(files, list(answers), songbooks=SB), files


def song_files_of(res, files):
    """{(artist, title, version): [filenames]} — one entry per song."""
    out = {}
    for s in res["songs"]:
        key = (s["artist"], s["title"], s["version"])
        assert key not in out, key
        out[key] = [files[i]["filename"] for i in s["copies"]]
    return out


def artist_names(res):
    return [a["name"] for a in res["artists"]]


def canonical(res, files):
    """The grouping as sets: songs by their files, with the shown names; artists with spellings."""
    songs = {(frozenset(files[i]["filename"] for i in s["copies"]), s["title"], s["version"], s["show"], s["artist"])
             for s in res["songs"]}
    artists = {(a["name"], frozenset(a["spellings"])) for a in res["artists"]}
    return songs, artists


TRUST = ["00001 - Francesca Beghe - Trust in Me - SBA.kar",
         "12345 - Francesca Beghe - Trust In Me - SBB.mid",
         "054321 - Francesca Beghe - Trust in Me - POP - SBC.mid"]
POLICE = ["00002 - The Police - Roxanne - SBA.kar",
          "22222 - Police - Roxanne - SBB.mid",
          "00003 - Police - Message in a Bottle - SBA.kar"]
VINCE_APART = ["00004 - Vince Gill - Go Rest High on That Mountain - SBA.kar",
               "00005 - Vince Hill - Edelweiss - SBA.kar"]
VINCE_SHARED = ["00006 - Vince Gill - Edelweiss - SBA.kar",
                "00007 - Vince Hill - Edelweiss - SBA.kar"]
HELLO = ["00008 - Adele - Hello - SBA.kar",
         "00009 - Adele - Hello (Live) - SBA.kar",
         "23456 - Adele - Hello (LIVE) - SBB.mid"]
AFFIRMATION = ["45163 - Affirmation - SBA.kar",
               "47755 - Affirmation - SBA.kar",
               "8522 - Take That - Affirmation - PHILIPPINES - MIDI.mid"]
ROLLING = ["00010 - Adele - Rolling in the Deep - SBA.kar",
           "00011 - Adele - Rolling on the Beep - SBA.kar"]
SWIFT = ["00012 - Taylor Swift - Love Story - SBA.kar",
         "00013 - Taylor Swift - Shake It Off - SBA.kar",
         "00014 - Taylor Swifft - Fifteen - SBA.kar"]
SANA = ["44444 - Ariel Rivera$1Vehnee Saturno$2Vehnee Saturno - Sana Kahit Minsan - SBB.kar",
        "00015 - Ariel Rivera - Sana Kahit Minsan (Minsan Lang) - SBA.kar",
        "777 - Ariel Rivera - Sana Kahit Minsan - Pop - MIDI.mid",
        "054322 - Ariel Rivera - Sana Kahit Minsan - POP - SBC.mid",
        "44445 - Ariel Rivera$1Ariel Rivera - Sana Kahit Minsan - SBB.kar",
        "00016 - Ariel Rivera - Sana Kahit Minsan (feat. Ogie Alcasid) - SBA.kar",
        "00017 - Ariel Rivera - Sana Kahit Minsan (From Sana Maulit Muli) - SBA.kar"]
FROZEN = ["00018 - Idina Menzel - Let It Go (From Frozen) - SBA.kar",
          "33333 - Idina Menzel - Let It Go (Frozen OST) - SBB.mid"]
EVERYTHING = (TRUST + POLICE + VINCE_APART + HELLO + AFFIRMATION + ROLLING + SWIFT + SANA + FROZEN
              + ["00019 - Drake - Take Care (feat. Rihanna) - SBA.kar",
                 "00020 - Calvin Harris feat. Rihanna - This Is What You Came For - SBA.kar",
                 "00021 - Ilocano Song - Pamulinawen - SBA.kar"])

SONG_KEYS = {"key", "family", "title", "version", "show", "artist", "artists", "featured", "also", "category",
             "genre", "other_title", "writers", "copies", "anchor", "keywords"}


class CopiesAcrossSongbooks(unittest.TestCase):
    def test_one_song_three_songbooks(self):
        res, files = run(TRUST)
        self.assertEqual(song_files_of(res, files), {("Francesca Beghe", "Trust in Me", ""): TRUST})
        self.assertEqual(artist_names(res), ["Francesca Beghe"])

    def test_title_spelled_by_most_copies(self):
        res, _ = run(TRUST)
        self.assertEqual(res["songs"][0]["title"], "Trust in Me")      # two copies say "in", one says "In"


class ArtistSpellings(unittest.TestCase):
    def test_police_and_the_police_are_one_artist(self):
        res, files = run(POLICE)
        self.assertEqual(len(res["artists"]), 1)
        self.assertEqual(sorted(res["artists"][0]["spellings"]), ["Police", "The Police"])
        self.assertEqual(song_files_of(res, files)[("Police", "Roxanne", "")], POLICE[:2])

    def test_vince_gill_and_vince_hill_with_no_shared_title_stay_apart(self):
        res, _ = run(VINCE_APART)
        self.assertEqual(sorted(artist_names(res)), ["Vince Gill", "Vince Hill"])
        self.assertEqual([(c["kind"], c["a"], c["b"], c["did"]) for c in res["checks"]],
                         [("artist: one letter apart", "Vince Gill", "Vince Hill", "kept apart")])

    def test_similar_spellings_sharing_a_title_merge(self):
        res, files = run(VINCE_SHARED)
        self.assertEqual(len(res["artists"]), 1)
        self.assertEqual(sorted(res["artists"][0]["spellings"]), ["Vince Gill", "Vince Hill"])
        self.assertEqual(len(res["songs"]), 1)

    def test_artist_key_is_the_shown_name_letters(self):
        res, _ = run(POLICE)
        self.assertEqual(res["artists"][0]["key"], "police")


class Versions(unittest.TestCase):
    def test_a_version_is_its_own_song_in_the_same_family(self):
        res, files = run(HELLO)
        songs = song_files_of(res, files)
        self.assertEqual(songs, {("Adele", "Hello", ""): HELLO[:1], ("Adele", "Hello", "Live"): HELLO[1:]})
        plain, live = res["songs"]
        self.assertEqual(plain["family"], live["family"])
        self.assertNotEqual(plain["key"], live["key"])
        self.assertEqual(live["version"], "Live")                   # "(LIVE)" in capitals reads as Live too


class NoArtist(unittest.TestCase):
    def test_a_title_alone_is_shown_as_unknown_artist(self):
        res, files = run(AFFIRMATION)
        songs = song_files_of(res, files)
        self.assertEqual(songs[(sg.UNKNOWN_ARTIST, "Affirmation", "")], AFFIRMATION[:2])
        self.assertEqual(songs[("Take That", "Affirmation", "")], AFFIRMATION[2:])
        unknown = [s for s in res["songs"] if s["artist"] == sg.UNKNOWN_ARTIST][0]
        self.assertEqual(unknown["artists"], [])
        self.assertEqual(artist_names(res), ["Take That"])         # Unknown Artist is a label, not an artist

    def test_a_label_in_the_artist_field_becomes_the_category(self):
        res, _ = run(["00021 - Ilocano Song - Pamulinawen - SBA.kar"])
        s = res["songs"][0]
        self.assertEqual((s["artist"], s["category"], s["keywords"]), (sg.UNKNOWN_ARTIST, "Ilocano song", ["Ilocano song"]))


class Featured(unittest.TestCase):
    def test_feat_in_the_title_is_a_featured_artist(self):
        res, _ = run(["00019 - Drake - Take Care (feat. Rihanna) - SBA.kar"])
        s = res["songs"][0]
        self.assertEqual((s["title"], s["artist"]), ("Take Care", "Drake feat. Rihanna"))
        self.assertEqual([res["artists"][a]["name"] for a in s["artists"]], ["Drake"])
        self.assertEqual([res["artists"][a]["name"] for a in s["featured"]], ["Rihanna"])

    def test_feat_in_the_artist_field_is_a_featured_artist(self):
        res, _ = run(["00020 - Calvin Harris feat. Rihanna - This Is What You Came For - SBA.kar"])
        s = res["songs"][0]
        self.assertEqual(s["artist"], "Calvin Harris feat. Rihanna")
        self.assertEqual([res["artists"][a]["name"] for a in s["featured"]], ["Rihanna"])


class Show(unittest.TestCase):
    def test_from_frozen_and_frozen_ost_are_the_show(self):
        res, files = run(FROZEN)
        self.assertEqual(song_files_of(res, files), {("Idina Menzel", "Let It Go", ""): FROZEN})
        self.assertEqual((res["songs"][0]["show"], res["songs"][0]["keywords"]), ("Frozen", ["Frozen"]))


class Answers(unittest.TestCase):
    def test_same_song_by_filename(self):
        a = answer("song: no-artist lyrics check", "same song", files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:])
        res, files = run(AFFIRMATION, [a])
        self.assertEqual(song_files_of(res, files), {("Take That", "Affirmation", ""): AFFIRMATION})

    def test_same_song_joins_two_titles(self):
        a = answer("song: lyrics check of near-same titles", "same song", files_a=ROLLING[:1], files_b=ROLLING[1:])
        res, _ = run(ROLLING, [a])
        self.assertEqual(len(res["songs"]), 1)
        self.assertEqual(len(res["songs"][0]["copies"]), 2)

    def test_two_songs_by_filename_takes_the_pair_off_the_check_list(self):
        res, _ = run(ROLLING)
        self.assertEqual([c["kind"] for c in res["checks"]], ["song: title nearly the same, same artist"])
        a = answer("song: lyrics check of near-same titles", "keep as two songs", files_a=ROLLING[:1], files_b=ROLLING[1:])
        res, files = run(ROLLING, [a])
        self.assertEqual(res["checks"], [])
        self.assertEqual(sorted(song_files_of(res, files).values()), [ROLLING[:1], ROLLING[1:]])

    def test_merge_by_name(self):
        res, _ = run(SWIFT)
        self.assertEqual(set(artist_names(res)), {"Taylor Swift", "Taylor Swifft"})
        a = answer("artist: one letter apart", "merge", a="Taylor Swifft", b="Taylor Swift")
        res, _ = run(SWIFT, [a])
        self.assertEqual(artist_names(res), ["Taylor Swift"])
        self.assertEqual(set(res["artists"][0]["spellings"]), {"Taylor Swift", "Taylor Swifft"})
        self.assertEqual({s["artist"] for s in res["songs"]}, {"Taylor Swift"})
        self.assertEqual(res["checks"], [])

    def test_keep_apart_by_name(self):
        a = answer("artist: one letter apart", "keep apart", a="Vince Gill", b="Vince Hill")
        res, _ = run(VINCE_SHARED, [a])
        self.assertEqual(sorted(artist_names(res)), ["Vince Gill", "Vince Hill"])

    def test_one_act_by_name(self):
        names = ["00022 - Bob Marley & The Wailers - One Love - SBA.kar", "00023 - Bob Marley - Jamming - SBA.kar",
                 "00024 - Bob Marley - Is This Love - SBA.kar", "00025 - The Wailers - Simmer Down - SBA.kar",
                 "00026 - The Wailers - Jah Live - SBA.kar"]
        res, _ = run(names)
        self.assertNotIn("Bob Marley & The Wailers", artist_names(res))     # split: both parts are credited alone
        res, _ = run(names, [answer("artist: joined credit", "keep as one act", a="Bob Marley & The Wailers")])
        self.assertIn("Bob Marley & The Wailers", artist_names(res))

    def test_credit_by_filename(self):
        a = answer("song: earlier-guess credit", "credit", artist="Take That", files_a=AFFIRMATION[:1], files_b=[])
        res, files = run(AFFIRMATION, [a])
        songs = song_files_of(res, files)
        self.assertEqual(songs[("Take That", "Affirmation", "")], [AFFIRMATION[0], AFFIRMATION[2]])
        self.assertEqual(songs[(sg.UNKNOWN_ARTIST, "Affirmation", "")], AFFIRMATION[1:2])

    def test_an_answer_naming_an_absent_file_is_ignored(self):
        plain, files = run(AFFIRMATION)
        a = answer("song: no-artist lyrics check", "same song", files_a=["99 - Nobody - Nothing - SBA.kar"],
                   files_b=AFFIRMATION[2:])
        res, _ = run(AFFIRMATION, [a])
        self.assertEqual(res, plain)

    def test_only_the_absent_names_of_an_answer_are_dropped(self):
        a = answer("song: no-artist lyrics check", "same song",
                   files_a=["99 - Nobody - Nothing - SBA.kar", AFFIRMATION[0]], files_b=AFFIRMATION[2:])
        res, files = run(AFFIRMATION, [a])
        self.assertEqual(song_files_of(res, files), {("Take That", "Affirmation", ""): AFFIRMATION})

    def test_filenames_match_after_norm_name(self):
        nfd = "00027 - Beyoncé - Halo - SBA.kar"                 # the answer spells it decomposed
        names = ["00027 - Beyoncé - Halo - SBA.kar", "00028 - Halo - SBA.kar"]
        a = answer("song: no-artist lyrics check", "same song", files_a=names[1:], files_b=[nfd])
        res, _ = run(names, [a])
        self.assertEqual(len(res["songs"]), 1)

    def test_answers_are_not_changed(self):
        answers = [answer("song: earlier-guess credit", "credit", artist="Take That", files_a=AFFIRMATION[:1], files_b=[]),
                   answer("artist: one letter apart", "merge", a="Taylor Swifft", b="Taylor Swift")]
        before = copy.deepcopy(answers)
        sg.group(library(AFFIRMATION + SWIFT), answers, songbooks=SB)
        self.assertEqual(answers, before)


class Keywords(unittest.TestCase):
    def test_merged_once_each_first_spelling_wins(self):
        res, _ = run(SANA)
        self.assertEqual(len(res["songs"]), 1)
        s = res["songs"][0]
        self.assertEqual((s["artist"], s["show"], s["other_title"], s["genre"]),
                         ("Ariel Rivera", "Sana Maulit Muli", "Minsan Lang", "Pop"))
        self.assertEqual(s["writers"], "Vehnee Saturno | Ariel Rivera")
        # show, other titles, version, category, genres, also credited, writers; "POP" repeats "Pop",
        # "Vehnee Saturno" is written twice, "Ariel Rivera" is the shown artist
        self.assertEqual(s["keywords"], ["Sana Maulit Muli", "Minsan Lang", "Pop", "Ogie Alcasid", "Vehnee Saturno"])

    def test_the_title_is_left_out(self):
        res, _ = run(["00029 - Idina Menzel - Frozen Heart (From Frozen Heart) - SBA.kar"])
        self.assertEqual((res["songs"][0]["show"], res["songs"][0]["keywords"]), ("Frozen Heart", []))

    def test_the_version_is_a_keyword(self):
        res, _ = run(HELLO)
        self.assertEqual([s["keywords"] for s in res["songs"]], [[], ["Live"]])

    def test_also_credited_names(self):
        names = ["00030 - Calvin Harris - Summer - SBA.kar", "00031 - Calvin Harris - Summer - SBB.kar",
                 "00032 - Calvin Harris - Summer (feat. Rihanna) - SBA.kar"]
        res, _ = run(names)
        s = res["songs"][0]
        self.assertEqual((s["artist"], [res["artists"][a]["name"] for a in s["also"]], s["keywords"]),
                         ("Calvin Harris", ["Rihanna"], ["Rihanna"]))


class ReadReviewAnswers(unittest.TestCase):
    HEADER = ["Answer id", "Kind", "Read as", "A", "B", "Artist", "How", "Check id (28 Nov)", "Your answer", "Your note",
              "Proposal", "From file", "Keyed by", "Files A", "Files B", "Changed since review"]

    def write(self, rows, header=None):
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header or self.HEADER)
            w.writerows(rows)
        return path

    def test_columns_and_multi_line_cells(self):
        path = self.write([
            ["RA00001", "song: no-artist lyrics check", "same song", "S1 Affirmation (no artist)", "S2 Take That – Affirmation",
             "", "", "C0007", "Y", "", "merge into Take That – Affirmation", "check.csv", "files",
             AFFIRMATION[0] + "\n" + AFFIRMATION[1], AFFIRMATION[2], "x.kar → kept copy y.kar"],
            ["RA00002", "artist: one letter apart", "merge", "Taylor Swifft", "Taylor Swift", "", "", "C0008", "", "typo",
             "keep apart", "check-b.csv", "names", "", "", ""],
            ["RA00003", "song: earlier-guess credit", "unknown artist", "S3 Song (no artist)", "Unknown Artist",
             "Unknown Artist", 'blank = "Unknown Artist"', "P0001", "", "", "keep no artist", "guesses.csv", "files",
             AFFIRMATION[0], "", ""]])
        got = sg.read_review_answers(path)
        self.assertEqual(got[0], {
            "kind": "song: no-artist lyrics check", "action": "same song", "a": "S1 Affirmation (no artist)",
            "b": "S2 Take That – Affirmation", "artist": "", "how": "", "check_id": "C0007", "answer": "Y", "note": "",
            "proposal": "merge into Take That – Affirmation", "file": "check.csv",
            "files_a": AFFIRMATION[:2], "files_b": AFFIRMATION[2:], "id": "RA00001"})
        self.assertEqual((got[1]["action"], got[1]["note"], got[1]["files_a"], got[1]["files_b"]), ("merge", "typo", None, None))
        self.assertEqual([a["id"] for a in got], ["RA00001", "RA00002", "RA00003"])
        self.assertEqual((got[2]["artist"], got[2]["how"], got[2]["files_a"], got[2]["files_b"]),
                         ("Unknown Artist", 'blank = "Unknown Artist"', AFFIRMATION[:1], []))

    def test_crlf_inside_a_cell(self):
        path = self.write([["RA1", "song: lyrics check of near-same titles", "same song", "", "", "", "", "", "", "", "",
                            "", "files", ROLLING[0] + "\r\n" + ROLLING[1] + "\r\n", "", ""]])
        self.assertEqual(sg.read_review_answers(path)[0]["files_a"], ROLLING)

    def test_a_missing_file_reads_as_no_answers(self):
        self.assertEqual(sg.read_review_answers(os.path.join(tempfile.gettempdir(), "no-such-answers-file.csv")), [])

    def test_the_id_is_the_answer_id_cell(self):
        # M9: song_catalog merges the answers of several packs by it; "" when there is none
        path = self.write([[" RA00007 ", "artist: one letter apart", "merge", "A", "B"] + [""] * 11,
                           ["", "artist: one letter apart", "merge", "C", "D"] + [""] * 11])
        self.assertEqual([a["id"] for a in sg.read_review_answers(path)], ["RA00007", ""])
        path = self.write([["artist: one letter apart", "merge", "A", "B", "names", "", ""]],
                          header=["Kind", "Read as", "A", "B", "Keyed by", "Files A", "Files B"])
        got = sg.read_review_answers(path)
        self.assertEqual((got[0]["id"], got[0]["action"], got[0]["files_a"]), ("", "merge", None),
                         "a file without the column (ADDING-SONGS.md's example) reads as before")

    def test_the_id_never_reaches_the_rules(self):
        plain = [answer("song: no-artist lyrics check", "same song", files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:])]
        with_id = [dict(plain[0], id="RA00001")]
        self.assertEqual(run(AFFIRMATION, with_id)[0], run(AFFIRMATION, plain)[0])

    def test_read_answers_drive_group(self):
        path = self.write([["RA1", "song: no-artist lyrics check", "same song", "", "", "", "", "", "Y", "", "", "",
                            "files", "\n".join(AFFIRMATION[:2]), AFFIRMATION[2], ""]])
        res, files = run(AFFIRMATION, sg.read_review_answers(path))
        self.assertEqual(song_files_of(res, files), {("Take That", "Affirmation", ""): AFFIRMATION})


class ParseReviewAnswers(unittest.TestCase):
    """parse_review_answers(text): the reader without the file (M9: a song pack's
    karaeoke-answers.csv is read from inside the zip, then parsed)."""

    def csv_text(self, rows, header=ReadReviewAnswers.HEADER, newline="\r\n"):
        buf = io.StringIO(newline="")
        w = csv.writer(buf, lineterminator=newline)
        w.writerow(header)
        w.writerows(rows)
        return buf.getvalue()

    ROWS = [["RA00001", "song: no-artist lyrics check", "same song", "", "", "", "", "C0007", "Y", "", "", "x.csv",
             "files", AFFIRMATION[0] + "\n" + AFFIRMATION[1], AFFIRMATION[2], ""],
            ["RA00002", "artist: one letter apart", "merge", "Taylor Swifft", "Taylor Swift", "", "", "", "", "",
             "", "", "names", "", "", ""]]

    def test_the_same_rows_as_read_review_answers(self):
        text = self.csv_text(self.ROWS)
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(text)
        got = sg.parse_review_answers(text)
        self.assertEqual(got, sg.read_review_answers(path))
        self.assertEqual([(a["id"], a["files_a"], a["files_b"]) for a in got],
                         [("RA00001", AFFIRMATION[:2], AFFIRMATION[2:]), ("RA00002", None, None)])

    def test_a_bom_and_lf_line_ends(self):
        plain = sg.parse_review_answers(self.csv_text(self.ROWS))
        self.assertEqual(sg.parse_review_answers("\ufeff" + self.csv_text(self.ROWS)), plain)
        self.assertEqual(sg.parse_review_answers(self.csv_text(self.ROWS, newline="\n")), plain)

    def test_empty_text_and_a_header_alone(self):
        self.assertEqual(sg.parse_review_answers(""), [])
        self.assertEqual(sg.parse_review_answers(self.csv_text([])), [])

    def test_long_cells_and_the_field_limit_restored(self):
        many = ["%05d - Some Artist - Song %d - SBA.kar" % (i, i) for i in range(20000)]   # > 131,072 chars
        row = ["RA9", "song: lyrics check of near-same titles", "same song"] + [""] * 9 + \
              ["files", "\n".join(many), many[0], ""]
        before = csv.field_size_limit()
        self.assertEqual(sg.parse_review_answers(self.csv_text([row]))[0]["files_a"], many)
        self.assertEqual(csv.field_size_limit(), before)

    def test_pure(self):
        text = self.csv_text(self.ROWS)
        with mock.patch("builtins.open", side_effect=AssertionError("opened a file")):
            self.assertEqual(len(sg.parse_review_answers(text)), 2)


class Determinism(unittest.TestCase):
    def test_two_runs_are_equal(self):
        answers = [answer("artist: one letter apart", "merge", a="Taylor Swifft", b="Taylor Swift"),
                   answer("song: no-artist lyrics check", "same song", files_a=AFFIRMATION[:2], files_b=AFFIRMATION[2:])]
        one, _ = run(EVERYTHING, answers)
        two, _ = run(EVERYTHING, answers)
        self.assertEqual(one, two)


class Labels(unittest.TestCase):
    def test_shuffled_opaque_labels_do_not_change_the_result(self):
        labels = ["file-%s" % chr(65 + i % 26) * (1 + i // 26) for i in range(len(EVERYTHING))]
        one, _ = run(EVERYTHING, labels=labels)
        for seed in range(3):
            shuffled = labels[:]
            random.Random(seed).shuffle(shuffled)
            two, _ = run(EVERYTHING, labels=shuffled)
            self.assertEqual(one, two)

    def test_shuffled_number_labels_keep_the_groups(self):
        labels = ["%07d" % i for i in range(len(EVERYTHING))]
        one, files = run(EVERYTHING, labels=labels)
        shuffled = labels[:]
        random.Random(1).shuffle(shuffled)
        two, files2 = run(EVERYTHING, labels=shuffled)
        self.assertEqual(canonical(one, files), canonical(two, files2))

    def test_number_labels_break_ties_as_masterlist_rows_did(self):
        tie = ["777 - Ariel Rivera - Sana Kahit Minsan - Pop - MIDI.mid",
               "054322 - Ariel Rivera - Sana Kahit Minsan - POP - SBC.mid"]
        self.assertEqual(run(tie)[0]["songs"][0]["genre"], "Pop")                      # one each: the first read
        self.assertEqual(run(tie, labels=["20", "10"])[0]["songs"][0]["genre"], "POP")  # row 10 is read first
        same_number = ["000619 - Anne Murray - Snowbird - AD - SBC.mid",
                       "000619 - Anne Murray - Snowbird - AD - SBC.mp3"]
        self.assertEqual(run(same_number)[0]["songs"][0]["anchor"], 0)
        self.assertEqual(run(same_number, labels=["9", "3"])[0]["songs"][0]["anchor"], 1)

    def test_number_labels_in_position_order_equal_opaque_labels(self):
        one, _ = run(EVERYTHING, labels=["%07d" % i for i in range(len(EVERYTHING))])
        two, _ = run(EVERYTHING)
        self.assertEqual(one, two)


class Shape(unittest.TestCase):
    def test_the_documented_shape(self):
        res, files = run(EVERYTHING)
        self.assertEqual(set(res), {"songs", "artists", "checks", "log"})
        self.assertTrue(all(isinstance(line, str) for line in res["log"]))
        n_artists = len(res["artists"])
        seen = []
        for s in res["songs"]:
            self.assertEqual(set(s), SONG_KEYS)
            self.assertEqual(s["copies"], sorted(s["copies"]))
            self.assertIn(s["anchor"], s["copies"])
            for field in ("artists", "featured", "also"):
                self.assertTrue(all(0 <= a < n_artists for a in s[field]))
            self.assertTrue(s["key"].startswith(s["family"] + "/"))
            seen += s["copies"]
        self.assertEqual(sorted(seen), list(range(len(files))))    # every file in exactly one song
        self.assertEqual(len({s["key"] for s in res["songs"]}), len(res["songs"]))
        for a in res["artists"]:
            self.assertEqual(set(a), {"key", "name", "spellings"})
            self.assertIn(a["name"], a["spellings"])

    def test_songs_sort_by_artist_then_title(self):
        res, _ = run(EVERYTHING)
        order = [(sg.letters(s["artist"]) or "~", sg.letters(s["title"]), sg.version_key(s["version"])) for s in res["songs"]]
        self.assertEqual(order, sorted(order))

    def test_keys_stay_unique_when_two_songs_read_the_same(self):
        names = ["00033 - Ilocano Song - Pamulinawen - SBA.kar", "00034 - Pamulinawen - SBA.kar"]
        res, _ = run(names)
        self.assertEqual([s["artist"] for s in res["songs"]], [sg.UNKNOWN_ARTIST] * 2)   # categories differ
        self.assertEqual(len({s["key"] for s in res["songs"]}), 2)
        self.assertEqual(len({s["family"] for s in res["songs"]}), 1)

    def test_progress(self):
        calls = []
        sg.group(library(EVERYTHING), [], progress=lambda done, total, text: calls.append((done, total, text)), songbooks=SB)
        self.assertGreater(len(calls), 2)
        self.assertEqual([c[0] for c in calls], sorted(c[0] for c in calls))
        self.assertEqual(calls[-1][0], calls[-1][1])
        self.assertTrue(all(isinstance(c[2], str) and c[2] for c in calls))

    def test_no_files(self):
        self.assertEqual(sg.group([], [], songbooks=SB), {"songs": [], "artists": [], "checks": [], "log": sg.group([], [], songbooks=SB)["log"]})


class TestGenreKeywords(unittest.TestCase):
    def test_two_character_genre_codes_are_not_keywords(self):
        files = [{"label": "1", "filename": "000400 - Stephen Speaks - Passenger Seat - AD - SBC.mid",
                  "source": "SBC", "code": 400, "artistName": "Stephen Speaks", "name": "Passenger Seat",
                  "langName": "AD"},
                 {"label": "2", "filename": "07001 - Stephen Speaks - Passenger Seat - OPM - MIDI.mid",
                  "source": "MIDI", "code": 7001, "artistName": "Stephen Speaks", "name": "Passenger Seat",
                  "langName": "OPM"},
                 {"label": "3", "filename": "000401 - Other - Song - - AD - SBC.mid",
                  "source": "SBC", "code": 401, "artistName": "Other", "name": "Song",
                  "langName": "- AD"}]
        songs = {s["title"]: s for s in sg.group(files, [], songbooks=SB)["songs"]}
        self.assertEqual(len(songs["Passenger Seat"]["copies"]), 2)
        self.assertIn("OPM", songs["Passenger Seat"]["keywords"])
        self.assertNotIn("AD", songs["Passenger Seat"]["keywords"])
        self.assertEqual([k for k in songs["Song"]["keywords"] if "AD" in k], [])
        self.assertTrue(sg._genre_is_a_word("International"))
        self.assertFalse(sg._genre_is_a_word("G2"))


if __name__ == "__main__":
    unittest.main()
