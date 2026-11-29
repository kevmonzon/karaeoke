/*
 * songbooks.test.js — the songbook table (src/js/songbooks.js) and everything that answers from it:
 * catalog.js load, the phone's compact body, the copy lines (remote-browse copyNumber, ui/song-sheet
 * copyFacts), the add-songs check's readText and the number search's order.
 * Run with:  node --test    (or  npm test)
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  BUILTIN_SONGBOOKS, readSongbooks, setSongbooks, songbookName, numberDigits, numberOrder,
} from "../src/js/songbooks.js";
import { Catalog } from "../src/js/catalog.js";
import { loadCompact } from "../src/js/compact-catalog.js";
import { copyNumber } from "../src/js/remote-browse.js";
import { copyFacts } from "../src/js/ui/song-sheet.js";
import { readText } from "../src/js/library-settings.js";
import { searchTiers } from "../src/js/library-view.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

function stubFetch(map) {
  const prev = global.fetch;
  global.fetch = async (url) => {
    const key = String(url);
    if (key in map) return { ok: true, json: async () => structuredClone(map[key]), headers: { get: () => null } };
    return { ok: false, status: 404, json: async () => [] };
  };
  return () => { global.fetch = prev; };
}

// A phase-1 song-catalog.json over `records` ([filename, source, code]) with the given songbooks key.
function doc(records, songbooks) {
  const files = records.map(([filename, source, code], i) => ({
    kind: "midi", filename, from: 0, rev: `r${i}`, code, name: `Song ${i}`, artistName: "", langName: "",
    source, song: null,
  }));
  return { format: 1, built: "2026-11-29T12:00:00+08:00", phase: 1, sources: [],
    ...(songbooks === undefined ? {} : { songbooks }), files, songs: null, artists: null, notices: [] };
}

async function loadDoc(d) {
  const restore = stubFetch({ "/song-catalog.json": d });
  const c = new Catalog();
  try { await c.load(); } finally { restore(); }
  return c;
}

const BUILT_IN_TAGS = ["MY", "MIDI"];

// --- readSongbooks ---------------------------------------------------------------------------------
test("readSongbooks: the built-ins are MY and MIDI, named", () => {
  assert.deepEqual(BUILTIN_SONGBOOKS.map((b) => b.tag), BUILT_IN_TAGS);
  const t = readSongbooks([]);
  assert.deepEqual([...t.order], BUILT_IN_TAGS);
  assert.equal(t.names.MY, "My songs");
  assert.equal(t.names.MIDI, "MIDI");
});

test("readSongbooks: a list keeps its order and names, MY and MIDI included", () => {
  const t = readSongbooks(SAMPLE_SONGBOOKS);
  assert.deepEqual([...t.order], ["MY", "SBA", "SBB", "SBC", "MIDI"]);
  assert.equal(t.names.SBA, "Songbook A");
  assert.deepEqual({ ...t.digits }, { SBA: 5, SBB: 5, SBC: 6 });
});

test("readSongbooks: built-ins the list leaves out are added, MY first and MIDI last", () => {
  const t = readSongbooks([{ tag: "SBB", name: "B" }, { tag: "SBA", name: "A" }]);
  assert.deepEqual([...t.order], ["MY", "SBB", "SBA", "MIDI"]);
  assert.equal(t.names.MY, "My songs");
  // …but a list that places them keeps its own places and names.
  const u = readSongbooks([{ tag: "SBA", name: "A" }, { tag: "MIDI", name: "Midi files" }, { tag: "MY", name: "Mine" }]);
  assert.deepEqual([...u.order], ["SBA", "MIDI", "MY"]);
  assert.equal(u.names.MY, "Mine");
  assert.equal(u.names.MIDI, "Midi files");
});

test("readSongbooks: a row that is not a tag with a name is skipped", () => {
  const t = readSongbooks([
    null, 7, "SBA", [], {}, { name: "No tag" }, { tag: 5, name: "Number" }, { tag: "", name: "Empty" },
    { tag: "sba", name: "Lower" }, { tag: "1AB", name: "Digit first" }, { tag: "A B", name: "Space" },
    { tag: "ABCDEFGHIJKLMNOPQ", name: "Seventeen" }, { tag: "SBC", name: "Songbook C" },
  ]);
  assert.deepEqual([...t.order], ["MY", "SBC", "MIDI"]);
  assert.equal(t.names.SBC, "Songbook C");
});

test("readSongbooks: a tag seen twice keeps its first row", () => {
  const t = readSongbooks([{ tag: "SBA", name: "First", digits: 5 }, { tag: "SBA", name: "Second", digits: 6 }]);
  assert.deepEqual([...t.order], ["MY", "SBA", "MIDI"]);
  assert.equal(t.names.SBA, "First");
  assert.equal(t.digits.SBA, 5);
});

test("readSongbooks: a missing or blank name is the tag; a name is trimmed", () => {
  const t = readSongbooks([{ tag: "SBA" }, { tag: "SBB", name: "   " }, { tag: "SBC", name: 7 }, { tag: "SBD", name: "  Four  " }]);
  assert.deepEqual({ ...t.names }, { SBA: "SBA", SBB: "SBB", SBC: "SBC", SBD: "Four", MY: "My songs", MIDI: "MIDI" });
});

test("readSongbooks: digits are whole numbers from 1 to 9, else none", () => {
  const books = [0, 1, 9, 10, -1, 5.5, "5", null, NaN].map((digits, i) => ({ tag: `S${i}`, name: "n", digits }));
  const t = readSongbooks(books);
  assert.deepEqual({ ...t.digits }, { S1: 1, S2: 9 });
  assert.equal("digits" in readSongbooks([{ tag: "SBA", name: "A" }]).digits, false);
});

test("readSongbooks: anything that is not an array gives the built-ins alone", () => {
  for (const v of [undefined, null, 0, "SBA", {}, { books: SAMPLE_SONGBOOKS }, true]) {
    assert.deepEqual([...readSongbooks(v).order], BUILT_IN_TAGS, String(v));
  }
});

// --- the table's answers ---------------------------------------------------------------------------
test("setSongbooks / songbookName / numberDigits / numberOrder answer from the table last set", () => {
  setSongbooks(SAMPLE_SONGBOOKS);
  assert.equal(songbookName("SBA"), "Songbook A");
  assert.equal(songbookName("MY"), "My songs");
  assert.equal(songbookName("MIDI"), "MIDI");
  assert.equal(numberDigits("SBA"), 5);
  assert.equal(numberDigits("SBC"), 6);
  assert.equal(numberDigits("MIDI"), 0, "a songbook that sets no digits pads nothing");
  assert.deepEqual(numberOrder(), ["MY", "SBA", "SBB", "SBC", "MIDI"]);
  setSongbooks([{ tag: "SBZ", name: "Zed", digits: 4 }]);
  assert.equal(songbookName("SBA"), "SBA", "the old table is gone");
  assert.equal(songbookName("SBZ"), "Zed");
  assert.equal(numberDigits("SBZ"), 4);
  assert.deepEqual(numberOrder(), ["MY", "SBZ", "MIDI"]);
});

test("songbookName: an unknown tag shows as itself, no tag shows nothing, nothing is inherited", () => {
  setSongbooks(SAMPLE_SONGBOOKS);
  assert.equal(songbookName("ELSEWHERE"), "ELSEWHERE");
  assert.equal(songbookName("sba"), "sba", "only the exact tag");
  assert.equal(songbookName(""), "");
  assert.equal(songbookName(undefined), "");
  assert.equal(songbookName(null), "");
  assert.equal(songbookName(7), "");
  assert.equal(songbookName("constructor"), "constructor");
  assert.equal(songbookName("toString"), "toString");
  assert.equal(numberDigits("constructor"), 0);
  assert.equal(numberDigits(undefined), 0);
  assert.equal(numberDigits("ELSEWHERE"), 0);
});

test("numberOrder: a fresh array each call", () => {
  setSongbooks(SAMPLE_SONGBOOKS);
  const a = numberOrder();
  a.reverse();
  a.push("JUNK");
  assert.deepEqual(numberOrder(), ["MY", "SBA", "SBB", "SBC", "MIDI"]);
  assert.notEqual(numberOrder(), numberOrder());
});

// --- catalog.load ----------------------------------------------------------------------------------
test("catalog.load sets the table from the document's songbooks, and a document without them resets it", async () => {
  setSongbooks([{ tag: "OLD", name: "Old book", digits: 3 }]);
  await loadDoc(doc([["1 - A - SBA.kar", "SBA", 1]], { books: SAMPLE_SONGBOOKS, plays_first: [], genre: [], audio_title_junk: [] }));
  assert.deepEqual(numberOrder(), ["MY", "SBA", "SBB", "SBC", "MIDI"]);
  assert.equal(songbookName("SBC"), "Songbook C");
  assert.equal(songbookName("OLD"), "OLD");

  await loadDoc(doc([["1 - A - SBA.kar", "SBA", 1]]));            // no "songbooks" key: the built-ins alone
  assert.deepEqual(numberOrder(), BUILT_IN_TAGS);
  assert.equal(songbookName("SBA"), "SBA");
  assert.equal(numberDigits("SBA"), 0);

  setSongbooks(SAMPLE_SONGBOOKS);
  await loadDoc(doc([], { plays_first: [] }));                    // a songbooks object without books
  assert.deepEqual(numberOrder(), BUILT_IN_TAGS);
  setSongbooks(SAMPLE_SONGBOOKS);
  await loadDoc(doc([], null));
  assert.deepEqual(numberOrder(), BUILT_IN_TAGS);
});

// --- the phone ---------------------------------------------------------------------------------------
function compactBody(extra = {}) {
  return { v: 1, rev: "r1", sources: ["", "SBA"], kinds: ["midi"], langs: [""],
    cols: ["code", "name", "artist", "source", "kind", "lang"], rows: [[5973, "Roxanne", "Police", 1, 0, 0]], ...extra };
}

test("the phone: loadCompact hands over the body's songbooks (an array, or null), remote.js sets them before the songs", async () => {
  const withBooks = await loadCompact("/c", async () => ({ ok: true, json: async () => compactBody({ songbooks: SAMPLE_SONGBOOKS }), headers: { get: () => null } }));
  assert.deepEqual(withBooks.songbooks, SAMPLE_SONGBOOKS);
  const without = await loadCompact("/c", async () => ({ ok: true, json: async () => compactBody(), headers: { get: () => null } }));
  assert.equal(without.songbooks, null);
  const junk = await loadCompact("/c", async () => ({ ok: true, json: async () => compactBody({ songbooks: { books: [] } }), headers: { get: () => null } }));
  assert.equal(junk.songbooks, null, "not an array: none");

  // remote.js is a page script (it needs a DOM): its order of events is read from the source.
  const js = readFileSync(new URL("../src/js/remote.js", import.meta.url), "utf8");
  const set = js.indexOf("setSongbooks(r.songbooks)");
  assert.ok(set > 0, "loadSongbook sets the table from the compact result");
  assert.ok(set < js.indexOf("catalog.adopt(r.songs"), "before the songs are adopted");
  assert.ok(set < js.indexOf('songbook = "ready"'), "and before the first render");
  // The table the phone sets names the copy lines.
  setSongbooks(withBooks.songbooks);
  assert.equal(copyNumber({ source: "SBA", code: 5973 }), "Songbook A 05973");
});

// --- the lines that name a songbook ------------------------------------------------------------------
test("copyNumber, copyFacts and readText go through the table", () => {
  setSongbooks(SAMPLE_SONGBOOKS);
  const copy = { kind: "midi", source: "SBA", code: 5973, filename: "05973 - Police - Roxanne - SBA.kar" };
  assert.equal(copyNumber(copy), "Songbook A 05973");
  assert.equal(copyFacts(copy).number, "Songbook A 05973");
  assert.equal(readText({ code: 5973, artist: "Police", title: "Roxanne", songbook: "SBA" }), "Police – Roxanne · No. 5973 · Songbook A");

  // Rename the songbook in the table and every line follows.
  setSongbooks(SAMPLE_SONGBOOKS.map((b) => (b.tag === "SBA" ? { ...b, name: "Red book" } : b)));
  assert.equal(copyNumber(copy), "Red book 05973");
  assert.equal(copyFacts(copy).number, "Red book 05973");
  assert.match(readText({ code: 5973, title: "Roxanne", songbook: "SBA" }), /· Red book$/);

  // The digits come from the table too: none set, none padded.
  setSongbooks([{ tag: "SBA", name: "Red book" }]);
  assert.equal(copyNumber({ source: "SBA", code: 5973 }), "Red book 5973");
  setSongbooks([{ tag: "SBA", name: "Red book", digits: 7 }]);
  assert.equal(copyNumber({ source: "SBA", code: 5973 }), "Red book 0005973");

  // A tag the table lacks shows as itself; no tag shows nothing.
  setSongbooks(SAMPLE_SONGBOOKS);
  const other = { kind: "midi", source: "SBQ", code: 12, filename: "12 - A - T - SBQ.kar" };
  assert.equal(copyNumber(other), "SBQ 12");
  assert.equal(copyFacts(other).number, "SBQ 12");
  assert.equal(readText({ code: null, title: "T", songbook: "SBQ" }), "T · SBQ");
  const none = { kind: "midi", source: "", code: 12, filename: "12 - A - T.kar" };
  assert.equal(copyNumber(none), "12");
  assert.equal(copyFacts(none).number, "12");
  assert.equal(readText({ code: 12, title: "T", songbook: "" }), "T · No. 12");
  assert.equal(copyNumber({ source: "", code: "" }), "");
});

// --- the number search --------------------------------------------------------------------------------
test("the number tier follows the table's order: swap two songbooks and their matches swap", async () => {
  const records = [["7 - A - SBA.kar", "SBA", 7], ["7 - B - SBB.kar", "SBB", 7], ["7 - C - SBC.kar", "SBC", 7]];
  const books = (tags) => ({ books: tags.map((tag) => ({ tag, name: tag })) });
  const sources = (c) => searchTiers({ catalog: c, query: "7" }).rows.slice(0, 3).map((s) => s.source);

  assert.deepEqual(sources(await loadDoc(doc(records, books(["SBA", "SBB", "SBC"])))), ["SBA", "SBB", "SBC"]);
  assert.deepEqual(sources(await loadDoc(doc(records, books(["SBB", "SBA", "SBC"])))), ["SBB", "SBA", "SBC"]);
  assert.deepEqual(sources(await loadDoc(doc(records, books(["SBC", "SBB", "SBA"])))), ["SBC", "SBB", "SBA"]);
  // The order is read at search time: the same catalogue, a new table, a new order.
  const c = await loadDoc(doc(records, books(["SBA", "SBB", "SBC"])));
  setSongbooks(books(["SBC", "SBA", "SBB"]).books);
  assert.deepEqual(sources(c), ["SBC", "SBA", "SBB"]);
});
