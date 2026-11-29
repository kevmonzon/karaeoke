/*
 * remote-songs-sheet.test.js — the phone's song sheet with songs (song packs M7, plan "In the song
 * sheet" and "The phone remote groups songs the same way"), the pure half in src/js/remote-browse.js:
 *   * a song with 2+ copies lists them ranked (the copy that plays first here on top), each with its
 *     format, songbook + number ("Songbook A 05973") and the artist as written when it is not the song's;
 *   * the selection starts on the copy that plays first (or on THE copy a number row named), a tap
 *     moves it, and Reserve / Play next / Play now name the selected copy as ref { i, code };
 *   * a moved choice is remembered in the phone's own store and plays first next time;
 *   * "Other versions" and "Also sung by" (at most 8);
 *   * remote.js / remote.html / remote.css wire it (structure only: remote.js boots a DOM on import).
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { decodeCompact, decodeCompactSongs } from "../src/js/compact-catalog.js";
import { Catalog } from "../src/js/catalog.js";
import { buildGroups, createChosenCopies, CHOSEN_KEY } from "../src/js/song-groups.js";
import {
  createSongSheet, songCommand, copyFormat, copyNumber, copyLineText, relatedSongs, ALSO_SUNG_MAX,
  REMOTE_CHOSEN_KEY, NUMBER_DIGITS, FORMAT_LABEL, SONGBOOK_NAME,
} from "../src/js/remote-browse.js";
import { copyFacts as tvCopyFacts, SONGBOOK_NAME as TV_SONGBOOK_NAME } from "../src/js/ui/song-sheet.js";

const SRC = ["", "SBA", "SBB", "SBC", "MIDI", "MY"];
const KINDS = ["midi", "video", "audio"];
const R = (code, name, artist, src, kind = "midi") => [code, name, artist, SRC.indexOf(src), KINDS.indexOf(kind), 0];
const COLS = ["title", "artist", "version", "show", "family", "artists", "featured", "keywords", "copies"];

/** A grouped compact body: Roxanne (4 copies, ranked audio first) and its other singers, Copacabana
 *  with two versions. `extraRoxannes` more "Roxanne"s by other artists (for the Also sung by cap). */
function body(extraRoxannes = 0) {
  const rows = [
    R(5973, "Roxanne", "The Police", "SBA"),                       // 0
    R(20856, "Roxanne", "Police", "SBA"),                          // 1
    R(1, "Roxanne", "The Police", "SBB", "audio"),            // 2
    R(19193, "Roxanne", "THE POLICE", "MIDI"),                    // 3
    R(4567, "Roxanne", "Arizona Zervas", "SBA"),                   // 4
    R(8498, "Copacabana", "Barry Manilow", "MIDI"),               // 5
    R(1686, "Copacabana (English Version)", "Barry Manilow", "MIDI"),   // 6
    R(28744, "Copacabana (Spanish Version)", "Barry Manilow", "MIDI"),  // 7
  ];
  const songs = [
    ["Roxanne", "The Police", "", "", "police/roxanne", [0], [], [], [2, 0, 1, 3]],
    ["Roxanne", "Arizona Zervas", "", "", "arizonazervas/roxanne", [1], [], [], [4]],
    ["Copacabana", "Barry Manilow", "", "", "barrymanilow/copacabana", [2], [], [], [5]],
    ["Copacabana", "Barry Manilow", "English Version", "", "barrymanilow/copacabana", [2], [], [], [6]],
    ["Copacabana", "Barry Manilow", "Spanish Version", "", "barrymanilow/copacabana", [2], [], [], [7]],
  ];
  for (let k = 0; k < extraRoxannes; k++) {
    rows.push(R(100 + k, "Roxanne", `Singer ${k}`, "SBA"));
    songs.push(["Roxanne", `Singer ${k}`, "", "", `singer${k}/roxanne`, [], [], [], [rows.length - 1]]);
  }
  return {
    v: 1, sources: SRC, kinds: KINDS, langs: [""], cols: ["code", "name", "artist", "source", "kind", "lang"], rows,
    song_cols: COLS, songs, artists: [["police", "The Police"], ["arizonazervas", "Arizona Zervas"], ["barrymanilow", "Barry Manilow"]],
  };
}

function phone(b = body()) {
  const records = decodeCompact(b);
  const g = decodeCompactSongs(b);
  const catalog = new Catalog();
  catalog.adopt(records, { deferCodeIndex: true });
  catalog.library = buildGroups({ songs: g.songs, artists: g.artists, recordOf: (i) => records[i] });
  return { records, library: catalog.library };
}

/** A Storage in memory. */
function memoryStorage() {
  const m = new Map();
  return { m, getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
}

function sheetWith(storage = memoryStorage()) {
  const chosen = createChosenCopies({ storage, key: REMOTE_CHOSEN_KEY });
  return { storage, chosen, sheet: createSongSheet({ chosen }) };
}

// ---------------------------------------------------------------------------------------------
test("your own songs (MY) print as \"My songs\", the same line as the TV's sheet (M8)", () => {
  assert.deepEqual(SONGBOOK_NAME, { MY: "My songs", SBA: "Songbook A", SBB: "Songbook B", SBC: "Songbook C" });
  assert.deepEqual(SONGBOOK_NAME, TV_SONGBOOK_NAME, "one table on both screens");
  assert.equal(copyNumber({ source: "MY", code: 7 }), "My songs 7", "MY numbers are not padded");
  assert.equal(copyNumber({ source: "my", code: 7 }), "my 7", "only the exact tag");
  assert.equal(copyNumber({ source: "constructor", code: 7 }), "constructor 7", "no inherited names");
  const b = body();
  b.rows.push(R("", "Leaves", "Ben&Ben", "MY", "audio"));                              // 8
  b.songs.push(["Leaves", "Ben&Ben", "", "", "benandben/leaves", [3], [], [], [8]]);
  b.artists.push(["benandben", "Ben&Ben"]);
  const { records, library } = phone(b);
  const mine = records[8];
  assert.equal(mine.source, "MY");
  const leaves = library.groups.find((g) => g.copies.includes(mine));
  assert.deepEqual(copyLineText(mine, leaves), { format: "Audio", number: "My songs", artist: "" });
  // The TV (copyFacts) and the phone (copyNumber) give the same line for the same copy, given a
  // filename that writes its number as the phone pads it.
  const copies = [
    { kind: "midi", source: "MY", code: "", filename: "Me - Mine.mid" },
    { kind: "audio", source: "MY", code: 12, filename: "12 - Me - Mine.mp3" },
    { kind: "midi", source: "SBA", code: 5973, filename: "05973 - Police - Roxanne - SBA.kar" },
    { kind: "midi", source: "MIDI", code: 1686, filename: "1686 - A - T - OPM - MIDI.mid" },
  ];
  for (const c of copies) assert.equal(copyNumber(c), tvCopyFacts(c).number, c.filename);
});

test("a copy line: format, songbook + number as the filename spells it, the artist as written", () => {
  const { records, library } = phone();
  assert.deepEqual(FORMAT_LABEL, { midi: "MIDI", audio: "Audio", video: "Video" });
  assert.equal(copyFormat(records[2]), "Audio");
  assert.equal(copyFormat(records[0]), "MIDI");
  assert.equal(copyFormat({ kind: "video" }), "Video");
  assert.equal(copyFormat({ kind: "youtube" }), "");
  assert.deepEqual(NUMBER_DIGITS, { SBA: 5, SBB: 5, SBC: 6 });
  assert.equal(copyNumber(records[0]), "Songbook A 05973");
  assert.equal(copyNumber(records[2]), "Songbook B 00001");
  assert.equal(copyNumber(records[6]), "MIDI 1686", "MIDI numbers are not padded");
  assert.equal(copyNumber({ source: "SBC", code: 400 }), "Songbook C 000400");
  assert.equal(copyNumber({ source: "SBA", code: 123456 }), "Songbook A 123456", "longer than the pad: as is");
  assert.equal(copyNumber({ source: "MY", code: "" }), "My songs", "no number: the songbook alone");
  assert.equal(copyNumber({ source: "", code: 42 }), "42");
  assert.equal(copyNumber({ source: "SBA", code: "A12" }), "Songbook A A12", "not digits: never padded");
  assert.equal(copyNumber({ source: "", code: null }), "");
  assert.equal(copyNumber(null), "");
  const police = library.groups[0];
  assert.deepEqual(copyLineText(records[1], police), { format: "MIDI", number: "Songbook A 20856", artist: "Police" },
    "the artist as written, when it is another spelling");
  assert.equal(copyLineText(records[3], police).artist, "", "only case differs: the same artist");
  assert.equal(copyLineText(records[0], police).artist, "");
});

test("the sheet lists a song's copies ranked, the copy that plays first selected", () => {
  const { library, records } = phone();
  const { sheet } = sheetWith();
  const st = sheet.open(library.groups[0]);
  assert.equal(st.group, library.groups[0]);
  assert.deepEqual(st.copies.map((r) => r.i), [2, 0, 1, 3], "the server's plays-first order");
  assert.equal(st.selected, records[2]);
  assert.equal(st.moved, false);
  assert.equal(sheet.open({ group: library.groups[0], hint: "from Frozen" }).selected, records[2], "a search match opens its song");
});

test("Reserve names THE selected copy: a tap moves the selection, the command carries its ref", () => {
  const { library, records } = phone();
  const { sheet } = sheetWith();
  sheet.open(library.groups[0]);
  const st = sheet.select(records[3]);
  assert.equal(st.selected, records[3]);
  assert.equal(st.moved, true);
  const rec = sheet.act();
  assert.equal(rec, records[3]);
  assert.deepEqual(songCommand("enqueue", rec), { type: "enqueue", ref: { i: 3, code: 19193 }, source: "MIDI",
    name: "Roxanne", artist: "THE POLICE", kind: "midi" }, "the host plays row 3, not the copy that plays first");
  // Unmoved: the copy that plays first.
  sheet.open(library.groups[0]);
  assert.deepEqual(songCommand("priority", sheet.act()).ref, { i: 3, code: 19193 }, "…which is now the one chosen last");
  // A copy of another song, or junk, does not move the selection.
  sheet.open(library.groups[1]);
  assert.equal(sheet.select(records[0]).selected, records[4]);
  assert.equal(sheet.select(null).moved, false);
});

test("a moved choice is remembered (the phone's own store) and plays first next time; an unmoved one is not", () => {
  const { library, records } = phone();
  const { storage, sheet } = sheetWith();
  sheet.open(library.groups[0]);
  sheet.act();
  assert.equal(storage.m.size, 0, "acting on the copy that plays first writes nothing");
  sheet.open(library.groups[0]);
  sheet.select(records[0]);
  sheet.select(records[2]);
  sheet.act();
  assert.equal(storage.m.size, 0, "moved and moved back to the copy that plays first: nothing to remember");
  sheet.open(library.groups[0]);
  sheet.select(records[1]);
  sheet.act();
  assert.deepEqual(JSON.parse(storage.m.get(REMOTE_CHOSEN_KEY)), ["midi|SBA|20856|Roxanne|Police"],
    "remembered by the phone's copy key, under its own key");
  assert.notEqual(REMOTE_CHOSEN_KEY, CHOSEN_KEY, "never the TV's list");
  assert.ok(REMOTE_CHOSEN_KEY.startsWith("karaeoke."), "an app key (backups see it)");
  const again = sheet.open(library.groups[0]);
  assert.deepEqual(again.copies.map((r) => r.i), [1, 2, 0, 3], "the chosen copy plays first, the rest keep their order");
  assert.equal(again.selected, records[1]);
  // A new page load reads it back.
  const reloaded = sheetWith(storage).sheet.open(library.groups[0]);
  assert.equal(reloaded.selected, records[1]);
  // Moving back to the server's first copy replaces the choice (one per song).
  sheet.select(records[2]);
  sheet.act();
  assert.deepEqual(JSON.parse(storage.m.get(REMOTE_CHOSEN_KEY)), ["audio|SBB|1|Roxanne|The Police"]);
  // Moved away and back again before acting: nothing to remember.
  sheet.open(library.groups[0]);
  sheet.select(records[0]);
  sheet.select(records[2]);
  sheet.act();
  assert.deepEqual(JSON.parse(storage.m.get(REMOTE_CHOSEN_KEY)), ["audio|SBB|1|Roxanne|The Police"]);
});

test("a number row opens its song with THAT copy selected (every number dials that exact copy)", () => {
  const { library, records } = phone();
  const { storage, sheet } = sheetWith();
  const st = sheet.open(records[0]);
  assert.equal(st.group, library.groups[0]);
  assert.equal(st.copies.length, 4, "the whole song is listed");
  assert.equal(st.selected, records[0]);
  assert.equal(st.moved, false);
  assert.deepEqual(songCommand("playnow", sheet.act()).ref, { i: 0, code: 5973 });
  assert.equal(storage.m.size, 0, "dialling a number is not a moved choice");
});

test("a record in no song (phase 1, YouTube) is its own sheet: no copies list, nothing remembered", () => {
  const records = decodeCompact({ ...body(), songs: undefined, song_cols: undefined, artists: undefined });
  new Catalog().adopt(records);
  const { storage, sheet } = sheetWith();
  const st = sheet.open(records[1]);
  assert.equal(st.group, null);
  assert.deepEqual(st.copies, [records[1]]);
  assert.equal(sheet.act(), records[1]);
  assert.deepEqual(songCommand("enqueue", records[1]).ref, { i: 1, code: 20856 }, "named exactly as before M7");
  const yt = Catalog.makeYoutubeRecord({ videoId: "abc", title: "Live", channelTitle: "Ch" });
  sheet.open(yt);
  assert.deepEqual(songCommand("enqueue", sheet.act()), { type: "enqueue", kind: "youtube", videoId: "abc", name: "Live", artist: "Ch" });
  assert.equal(storage.m.size, 0);
  assert.equal(sheet.open(null).selected, null);
});

test("Other versions and Also sung by (at most 8)", () => {
  const { library } = phone();
  const [police, zervas, copa, english, spanish] = library.groups;
  assert.deepEqual(relatedSongs(library, copa).versions, [english, spanish]);
  assert.deepEqual(relatedSongs(library, spanish).versions, [copa, english], "the plain song first");
  assert.deepEqual(relatedSongs(library, copa).also, []);
  assert.deepEqual(relatedSongs(library, police), { versions: [], also: [zervas] });
  assert.deepEqual(relatedSongs(library, zervas).also, [police]);
  const many = phone(body(12)).library;
  const also = relatedSongs(many, many.groups[0]).also;
  assert.equal(ALSO_SUNG_MAX, 8);
  assert.equal(also.length, 8);
  assert.deepEqual(also.map((g) => g.artist), many.alsoSungBy(many.groups[0]).slice(0, 8).map((g) => g.artist), "in alsoSungBy's order");
  assert.deepEqual(relatedSongs(null, copa), { versions: [], also: [] }, "no library (phase 1)");
  assert.deepEqual(relatedSongs(library, copa.copies[0]), { versions: [], also: [] }, "a record");
});

// --- the phone page (structure only: remote.js boots a DOM on import) ----------------------------
test("remote.js builds the library after adopt and lists, searches and opens songs with it", () => {
  const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
  const js = read("../src/js/remote.js");
  const adopt = js.indexOf("catalog.adopt(r.songs, { deferCodeIndex: true });");
  const build = js.indexOf("buildGroups({ songs: r.grouping.songs, artists: r.grouping.artists, recordOf: (i) => r.songs[i] })");
  assert.ok(adopt > 0 && build > adopt, "built over the adopted records, after adopt() cleared catalog.library");
  assert.match(js, /catalog\.library = r\.grouping\s*\?/, "kept where the TV keeps its library");
  assert.match(js, /createChosenCopies\(\{ key: REMOTE_CHOSEN_KEY \}\)/, "the phone's own store");
  assert.match(js, /rows: songbook === "ready" \? \(songList \|\| catalog\.songs\) : \[\]/, "the empty field: every song");
  // The digits-only number tier comes before the song search: numbers still dial copies.
  const digits = js.indexOf('if (/^\\d+$/.test(q.trim())) {');
  const songs = js.indexOf("if (catalog.library) return { ...searchSongRows(catalog.library, loose, q, SEARCH_LIMIT), numeric: false };");
  assert.ok(digits > 0 && songs > digits, "number tier first, then songs");
  assert.match(js, /results\.close = library \? closeSongRows\(recs, tiers\.rows, MAX_CLOSE\) : recs\.slice\(0, MAX_CLOSE\)/);
  assert.match(js, /exclude: rowRecordIndexes\(tiers\.rows\)/);
  assert.match(js, /const s = sheetSong \? songSheet\.act\(\) : null;\s*closeSheet\(\);\s*if \(s\) requestSong\(type, s\);/,
    "the three buttons name the selected copy");
  assert.match(js, /cmd\(songCommand\(type, s\)\)/);
  assert.doesNotMatch(js, /^function songCommand/m, "one songCommand (remote-browse.js), tested above");
  // textContent-only rendering in the new rows and the sheet.
  const sheet = js.slice(js.indexOf("// --- the song sheet"), js.indexOf("// Tab 4 — Queue"));
  const row = js.slice(js.indexOf("function groupRow("), js.indexOf("// --- the song sheet"));
  assert.ok(sheet.length > 1000 && row.length > 500);
  for (const part of [sheet, row]) assert.doesNotMatch(part, /innerHTML|insertAdjacentHTML|outerHTML/);
  // Rows print no numbers; the copies list is the one place they show.
  assert.doesNotMatch(row, /copyNumber|copyLineText|\.code\b/);
  assert.match(sheet, /copyLineText\(rec, st\.group\)/);
});

test("the sheet's copies, versions and singers sit inside the dialog, above the buttons", () => {
  const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
  const html = read("../src/remote.html");
  const css = read("../src/css/remote.css");
  const card = html.slice(html.indexOf('<div class="sheet-card" role="dialog"'), html.indexOf('id="sheet-reserve"'));
  for (const id of ["sheet-body", "sheet-copies", "sheet-copy-list", "sheet-versions", "sheet-also"]) {
    assert.match(card, new RegExp(`id="${id}"`), id);
  }
  assert.match(card, /<h3 id="sheet-copies-h" class="sheet-sub">Copies<\/h3>/);
  assert.match(card, /Other versions/);
  assert.match(card, /Also sung by/);
  assert.match(card, /id="sheet-body" class="sheet-body" hidden/, "hidden until a song has something to list");
  assert.match(css, /\.sheet-body \{[^}]*overflow-y: auto/, "the middle scrolls; the buttons stay in reach");
  assert.match(css, /\.sheet-card \{ max-height: calc\(100dvh - 24px\); \}/);
  assert.match(css, /\.sheet-body\[hidden\], \.sheet-sec\[hidden\] \{ display: none; \}/);
});
