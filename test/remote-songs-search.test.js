/*
 * remote-songs-search.test.js — the phone's Search tab with songs (song packs M7, plan "The phone
 * remote groups songs the same way"): the pure half in src/js/remote-browse.js over a library that
 * song-groups.js buildGroups() makes of a decoded compact body, as remote.js builds it.
 *   * a song row says title, version tag, artist line, "N copies" (2+) and the keyword hint;
 *   * a typed query finds songs (direct, then keyword matches with "from Frozen"), then the records
 *     in no song; the close tier (records) maps to songs, once each, skipping the exact tier;
 *   * Artists counts songs (groupArtistIndex / groupsByArtist), cached per library.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { decodeCompact, decodeCompactSongs } from "../src/js/compact-catalog.js";
import { Catalog } from "../src/js/catalog.js";
import { buildGroups } from "../src/js/song-groups.js";
import { UNKNOWN_ARTIST } from "../src/js/library-browse.js";
import {
  createArtistBrowse, isGroup, songRowOf, songRowText, copyCountLabel, searchRecords, searchSongRows,
  rowRecordIndexes, closeSongRows, isBackRow, BACK_KEY,
} from "../src/js/remote-browse.js";

const SRC = ["", "SBA", "SBB", "SBC", "MIDI", "MY"];
const KINDS = ["midi", "video", "audio"];
const R = (code, name, artist, src, kind = "midi") => [code, name, artist, SRC.indexOf(src), KINDS.indexOf(kind), 0];

/** A compact body as serve.py sends a grouped catalogue's (rows + songs + artists). */
function songsBody() {
  return {
    v: 1, rev: "r1", sources: SRC, kinds: KINDS, langs: [""], cols: ["code", "name", "artist", "source", "kind", "lang"],
    rows: [
      R(5973, "Roxanne", "The Police", "SBA"),                       // 0
      R(20856, "Roxanne", "POLICE", "SBA"),                          // 1
      R(1, "Roxanne", "The Police", "SBB", "audio"),            // 2
      R(19193, "Roxanne", "The Police", "MIDI"),                    // 3
      R(4567, "Roxanne", "Arizona Zervas", "SBA"),                   // 4
      R(8498, "Copacabana", "Barry Manilow", "MIDI"),               // 5
      R(3089, "Copacabana", "Barry Manilow", "SBB"),            // 6
      R(1686, "Copacabana (English Version)", "Barry Manilow", "MIDI"),   // 7
      R(28744, "Copacabana (Spanish Version)", "Barry Manilow", "MIDI"),  // 8
      R(4321, "Let It Go", "Idina Menzel", "SBA"),                   // 9
      R(400, "Passenger Seat", "Stephen Speaks", "SBC", "audio"),     // 10
      R("", "Untitled drop-in", "", "", "video"),                   // 11: in no song
      R(77, "Lupang Hinirang", "", "MY"),                           // 12
    ],
    song_cols: ["title", "artist", "version", "show", "family", "artists", "featured", "keywords", "copies"],
    songs: [
      ["Roxanne", "The Police", "", "", "police/roxanne", [0], [], [], [2, 0, 1, 3]],
      ["Roxanne", "Arizona Zervas", "", "", "arizonazervas/roxanne", [1], [], [], [4]],
      ["Copacabana", "Barry Manilow", "", "", "barrymanilow/copacabana", [2], [], [], [5, 6]],
      ["Copacabana", "Barry Manilow", "English Version", "", "barrymanilow/copacabana", [2], [], [], [7]],
      ["Copacabana", "Barry Manilow", "Spanish Version", "", "barrymanilow/copacabana", [2], [], [], [8]],
      ["Let It Go", "Idina Menzel", "", "Frozen", "idinamenzel/letitgo", [3], [], ["Frozen", "Disney"], [9]],
      ["Passenger Seat", "Stephen Speaks", "", "", "stephenspeaks/passengerseat", [4], [0], [], [10]],
      ["Lupang Hinirang", "", "", "", "/lupanghinirang", [], [], [], [12]],
    ],
    artists: [["police", "The Police"], ["arizonazervas", "Arizona Zervas"], ["barrymanilow", "Barry Manilow"],
      ["idinamenzel", "Idina Menzel"], ["stephenspeaks", "Stephen Speaks"]],
  };
}

/** What remote.js loadSongbook builds: the adopted records, the library, the loose records. */
function phoneSongbook(body = songsBody()) {
  const records = decodeCompact(body);
  const grouping = decodeCompactSongs(body);
  const catalog = new Catalog();
  catalog.adopt(records, { deferCodeIndex: true });
  catalog.library = buildGroups({ songs: grouping.songs, artists: grouping.artists, recordOf: (i) => records[i] });
  const loose = catalog.songs.filter((s) => !s.group);
  return { catalog, records, library: catalog.library, loose };
}

test("a song row is a group or a search match; a record is not", () => {
  const { library, records } = phoneSongbook();
  const g = library.groups[0];
  assert.equal(isGroup(g), true);
  assert.equal(isGroup(records[0]), false, "a record (it has a group, but no copies of its own)");
  assert.deepEqual(songRowOf(g), { group: g, hint: "" });
  assert.deepEqual(songRowOf({ group: g, hint: "from Frozen" }), { group: g, hint: "from Frozen" });
  assert.equal(songRowOf(records[0]), null, "a record of a song is still a record row (the number tier)");
  assert.equal(songRowOf(records[11]), null);
  assert.equal(songRowOf(Catalog.makeYoutubeRecord({ videoId: "x", title: "Y" })), null);
  for (const junk of [null, undefined, 5, "x", {}, { group: {} }]) assert.equal(songRowOf(junk), null);
});

test("a song row says title, version tag, artist, N copies (2+) and the hint", () => {
  const { library } = phoneSongbook();
  const [roxanne, zervas, , english] = library.groups;
  assert.deepEqual(songRowText(roxanne), { title: "Roxanne", version: "", artist: "The Police", copies: "4 copies", hint: "" });
  assert.equal(songRowText(zervas).copies, "", "one copy: no chip");
  assert.equal(songRowText(english).version, "English Version");
  assert.equal(songRowText(roxanne, "from Frozen").hint, "from Frozen");
  assert.equal(copyCountLabel(1), "1 copy");
  assert.equal(copyCountLabel(7), "7 copies");
  assert.equal(copyCountLabel(12345), `${(12345).toLocaleString()} copies`);
  assert.equal(copyCountLabel(undefined), "0 copies");
});

test("the empty field lists one row per song, in the catalogue's order, then the records in no song", () => {
  const { library, loose, records } = phoneSongbook();
  assert.deepEqual(library.groups.map((g) => g.title + (g.version ? ` (${g.version})` : "")), [
    "Roxanne", "Roxanne", "Copacabana", "Copacabana (English Version)", "Copacabana (Spanish Version)",
    "Let It Go", "Passenger Seat", "Lupang Hinirang"]);
  assert.deepEqual(loose, [records[11]], "the record in no song is listed on its own");
});

test("a typed query finds songs: direct matches first, then keyword matches with their hint", () => {
  const { library, loose } = phoneSongbook();
  const r = searchSongRows(library, loose, "copacabana");
  assert.equal(r.total, 3);
  assert.deepEqual(r.rows.map((m) => m.group.version), ["", "English Version", "Spanish Version"],
    "the versions sit with the plain song");
  assert.deepEqual(searchSongRows(library, loose, "copacabana spanish").rows.map((m) => m.group.version), ["Spanish Version"]);
  const frozen = searchSongRows(library, loose, "frozen").rows;
  assert.equal(frozen.length, 1);
  assert.equal(frozen[0].group.title, "Let It Go");
  assert.equal(frozen[0].hint, "from Frozen", "the keyword is the song's show");
  assert.equal(searchSongRows(library, loose, "disney").rows[0].hint, "Disney");
  // One row per song, however many copies match: Roxanne by The Police has four.
  assert.deepEqual(searchSongRows(library, loose, "roxanne").rows.map((m) => m.group.artist).sort(), ["Arizona Zervas", "The Police"]);
  // A copy's own haystack counts (its songbook): "sbb roxanne" finds the song through copy 2.
  assert.deepEqual(searchSongRows(library, loose, "sbb roxanne").rows.map((m) => m.group.artist), ["The Police"]);
});

test("records in no song are searched too, after the songs; the limit cuts, total counts", () => {
  const { library, loose } = phoneSongbook();
  const r = searchSongRows(library, loose, "untitled");
  assert.deepEqual(r.rows.map((x) => x.name), ["Untitled drop-in"]);
  assert.equal(songRowOf(r.rows[0]), null, "a record row");
  const cut = searchSongRows(library, loose, "copacabana", 2);
  assert.equal(cut.rows.length, 2);
  assert.equal(cut.total, 3);
  assert.deepEqual(searchSongRows(library, loose, "  ").rows, []);
  assert.deepEqual(searchSongRows(null, null, "roxanne"), { rows: [], total: 0 });
  assert.deepEqual(searchRecords(loose, "drop untitled").map((x) => x.i), [11], "token-AND, any order");
  assert.deepEqual(searchRecords(loose, "nope"), []);
});

test("the close tier: each record's song once, the exact tier's songs skipped, loose records as themselves", () => {
  const { library, records } = phoneSongbook();
  const [roxanne, zervas, copa] = library.groups;
  const exact = [{ group: zervas, hint: "" }];
  assert.deepEqual(rowRecordIndexes(exact), [4]);
  assert.deepEqual(rowRecordIndexes([{ group: roxanne, hint: "" }, records[11]]), [2, 0, 1, 3, 11], "every copy, and a record's own");
  // Hits as the worker returns them (records, best first): two Roxanne copies, a Zervas copy (shown),
  // a Copacabana copy, the loose record.
  const close = closeSongRows([records[1], records[4], records[3], records[6], records[11], records[11]], exact);
  assert.deepEqual(close, [roxanne, copa, records[11]]);
  assert.deepEqual(closeSongRows([records[1], records[6]], [], 1), [roxanne], "at most max");
  assert.deepEqual(closeSongRows([null, 3, records[5]], [roxanne]), [copa]);
});

test("Artists counts songs, not files, and lists one artist's songs (with the library)", () => {
  const { library, catalog } = phoneSongbook();
  const b = createArtistBrowse();
  assert.equal(b.ready(library), false, "nothing is built before the first visit");
  const list = b.artists(library, "");
  assert.equal(b.ready(library), true);
  assert.equal(b.ready(catalog.songs), false, "the index is per source: the records would be another");
  const count = Object.fromEntries(list.map((a) => [a.name, a.count]));
  assert.equal(count["The Police"], 2, "Roxanne, and Passenger Seat as featured — not 5 files");
  assert.equal(count["Barry Manilow"], 3, "three songs: the plain one and two versions");
  assert.equal(list.at(-1).key, UNKNOWN_ARTIST, "Lupang Hinirang has no artist: last");
  assert.deepEqual(b.artists(library, "man").map((a) => a.name), ["Barry Manilow"], "the field filters names");
  const { name, count: n, rows } = b.artistSongs(library, "barrymanilow");
  assert.equal(name, "Barry Manilow");
  assert.equal(n, 3);
  assert.ok(isBackRow(rows[0]));
  assert.equal(rows[0].key, BACK_KEY);
  assert.deepEqual(rows.slice(1).map((g) => g.version), ["", "English Version", "Spanish Version"]);
  assert.ok(rows.slice(1).every(isGroup), "song rows: they open the song's sheet");
  assert.deepEqual(b.artistSongs(library, "nobody").rows.length, 1, "only the back row");
  // The records path is unchanged: a record array still groups by artist name, counted in files.
  const files = createArtistBrowse().artists(catalog.songs, "police");
  assert.deepEqual(files.map((a) => [a.name, a.count]), [["POLICE", 1], ["The Police", 3]],
    "file-counted, by spelling, as before M7");
});
