/*
 * song-copies-view.test.js — M7 lane A: what the TV's song list SHOWS once the catalogue has its
 * songs (catalog.library, phase 2): one row per song on the All tab and in a text search, each row
 * the copy that plays first here (chosen.pick); a keyword match's hint; numbers still per copy; the
 * close tier mapped to songs; the counts in songs (closeWanted, the YouTube gate, the status line);
 * the Artists tab in songs; and a copy chosen in the sheet moving its song's row in place.
 * Phase 1 (no library) must stay exactly one row per file.
 *
 * The catalogue is a real Catalog loaded through a stubbed fetch from a small song-catalog.json;
 * library-ui is a fake that records what it was asked to draw. Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { Catalog } from "../src/js/catalog.js";
import { createChosenCopies } from "../src/js/song-groups.js";
import { createLibraryView, searchTiers, songTotal } from "../src/js/library-view.js";
import { BACK_ROW } from "../src/js/library-ui.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

// --- fixture ------------------------------------------------------------------------------------
// One "files" entry per copy, then the songs over them (copies ranked: the first plays first).
const F = [
  ["05973 - Police - Roxanne - SBA.kar", { code: 5973, name: "Roxanne", artistName: "Police", source: "SBA", length_s: 192.1 }],
  ["20856 - The Police - Roxanne - SBA.kar", { code: 20856, name: "Roxanne", artistName: "The Police", source: "SBA" }],
  ["19193 - Police - Roxanne - International - MIDI.mid", { code: 19193, name: "Roxanne", artistName: "Police", source: "MIDI" }],
  ["00001 - Police - Roxanne - SBB.mp3", { kind: "audio", code: 1, name: "Roxanne", artistName: "Police", source: "SBB", length_s: 200 }],
  ["10713 - Arizona Zervas - Roxanne - SBA.kar", { code: 10713, name: "Roxanne", artistName: "Arizona Zervas", source: "SBA" }],
  ["28450 - Arizona Zervas - Roxanne - SBB.mid", { code: 28450, name: "Roxanne", artistName: "Arizona Zervas", source: "SBB" }],
  ["8498 - Barry Manilow - Copacabana - OPM - MIDI.mid", { code: 8498, name: "Copacabana", artistName: "Barry Manilow", source: "MIDI" }],
  ["03089 - Barry Manilow - Copacabana - SBB.mid", { code: 3089, name: "Copacabana", artistName: "Barry Manilow", source: "SBB" }],
  ["1686 - Barry Manilow - Copacabana (English Version) - MIDI.mid", { code: 1686, name: "Copacabana", artistName: "Barry Manilow", source: "MIDI" }],
  ["28744 - Barry Manilow - Copacabana (Spanish Version) - MIDI.mid", { code: 28744, name: "Copacabana", artistName: "Barry Manilow", source: "MIDI" }],
  ["01111 - Idina Menzel - Let It Go - SBA.kar", { code: 1111, name: "Let It Go", artistName: "Idina Menzel", source: "SBA" }],
  ["02222 - Idina Menzel - Let It Go - SBB.mid", { code: 2222, name: "Let It Go", artistName: "Idina Menzel", source: "SBB" }],
  ["00123 - Solo Artist - Lonely Song - SBA.kar", { code: 123, name: "Lonely Song", artistName: "Solo Artist", source: "SBA" }],
  ["00999 - Nobody - Orphan Tune - SBA.kar", { code: 999, name: "Orphan Tune", artistName: "Nobody", source: "SBA" }],
];
const SONGS = [
  { key: "thepolice/roxanne/", family: "thepolice/roxanne", title: "Roxanne", version: "", show: "", artist: "The Police", artists: [0], featured: [], keywords: [], copies: [0, 1, 2, 3] },
  { key: "arizonazervas/roxanne/", family: "arizonazervas/roxanne", title: "Roxanne", version: "", show: "", artist: "Arizona Zervas", artists: [1], featured: [], keywords: [], copies: [4, 5] },
  { key: "barrymanilow/copacabana/", family: "barrymanilow/copacabana", title: "Copacabana", version: "", show: "", artist: "Barry Manilow", artists: [2], featured: [], keywords: ["OPM"], copies: [6, 7] },
  { key: "barrymanilow/copacabana/english", family: "barrymanilow/copacabana", title: "Copacabana", version: "English Version", show: "", artist: "Barry Manilow", artists: [2], featured: [], keywords: [], copies: [8] },
  { key: "barrymanilow/copacabana/spanish", family: "barrymanilow/copacabana", title: "Copacabana", version: "Spanish Version", show: "", artist: "Barry Manilow", artists: [2], featured: [], keywords: [], copies: [9] },
  { key: "idinamenzel/letitgo/", family: "idinamenzel/letitgo", title: "Let It Go", version: "", show: "Frozen", artist: "Idina Menzel", artists: [3], featured: [], keywords: ["Frozen"], copies: [10, 11] },
  { key: "soloartist/lonelysong/", family: "soloartist/lonelysong", title: "Lonely Song", version: "", show: "", artist: "Solo Artist", artists: [4], featured: [], keywords: [], copies: [12] },
  // file 13 (Orphan Tune) belongs to no song: listed after the songs
];
const ARTISTS = [
  { key: "thepolice", name: "The Police", spellings: ["Police", "The Police"] },
  { key: "arizonazervas", name: "Arizona Zervas", spellings: ["Arizona Zervas"] },
  { key: "barrymanilow", name: "Barry Manilow", spellings: ["Barry Manilow"] },
  { key: "idinamenzel", name: "Idina Menzel", spellings: ["Idina Menzel"] },
  { key: "soloartist", name: "Solo Artist", spellings: ["Solo Artist"] },
];

function doc(phase) {
  const files = F.map(([filename, f], i) => ({
    kind: "midi", filename, from: 0, rev: `r${i}`, langName: "", song: null, ...f,
  }));
  return phase === 2
    ? { format: 1, phase: 2, sources: [], songbooks: { books: SAMPLE_SONGBOOKS }, files, songs: SONGS, artists: ARTISTS, notices: [] }
    : { format: 1, phase: 1, sources: [], songbooks: { books: SAMPLE_SONGBOOKS }, files, songs: null, artists: null, notices: [] };
}

async function loadCatalog(phase = 2, c = new Catalog()) {
  const prev = global.fetch;
  global.fetch = async () => ({ ok: true, json: async () => structuredClone(doc(phase)) });
  try { await c.load(); } finally { global.fetch = prev; }
  return c;
}

const memStorage = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
};
const file = (c, i) => c.songs[i];                     // files are records, in order (none unusable here)
const songOf = (c, title, version = "", artist = null) =>
  c.library.groups.find((g) => g.title === title && g.version === version && (artist == null || g.artist === artist));

/** A library-ui stand-in recording every render; replaceItem swaps in place like the real one. */
function fakeLib() {
  let list = [];
  const renders = [];
  const lib = {
    renders,
    replaced: [],
    renderList(rows, empty, opts = {}) {
      list = rows;
      renders.push({ rows, empty, closeSet: opts.closeSet || null, groupRows: !!opts.groupRows, hints: opts.hints || null });
    },
    renderRows(items, opts = {}) {
      list = items;
      renders.push({ rows: items, rowKind: opts.rowKind || "song", groupRows: !!opts.groupRows });
    },
    replaceItem(prev, next) {
      let n = 0;
      list.forEach((s, i) => { if (s === prev) { list[i] = next; n++; } });
      lib.replaced.push([prev, next, n]);
      return n;
    },
    getList: () => list,
    refresh() {},
  };
  return lib;
}

function fakeClient(answer = () => []) {
  const calls = [];
  return {
    calls, ready: true,
    query(q, opts = {}) { calls.push({ q, exclude: [...(opts.exclude || [])] }); return Promise.resolve(answer(q, opts)); },
  };
}

function makeView(catalog, { client = null, fuzzy = false, below = 20, chosen = createChosenCopies({ storage: memStorage() }),
  settings = { get: () => false }, youtube = false } = {}) {
  const lib = fakeLib();
  const status = [];
  const view = createLibraryView({
    catalog, settings, getLib: () => lib, setStatus: (m) => status.push(m), youtubeSupported: () => youtube,
    getQueueIds: () => [], getRecentIds: () => [], getRecentSongs: () => [],
    storage: null, searchClient: client, getFuzzy: () => fuzzy, fuzzyBelow: below, chosen,
  });
  return { view, lib, status, chosen };
}

// --- A1: the All tab ------------------------------------------------------------------------------
test("All tab, empty query: one row per song in library order, then the record outside every song", async () => {
  const c = await loadCatalog(2);
  const { view, lib, status } = makeView(c);
  view.showAll("");
  const r = lib.renders.at(-1);
  assert.equal(r.groupRows, true, "the rows stand for songs");
  assert.deepEqual(r.rows, [...c.library.groups.map((g) => g.copies[0]), file(c, 13)]);
  assert.equal(r.rows.length, 8, "7 songs + 1 loose record, not 14 files");
  assert.equal(status.at(-1), "8 songs", "the count is songs");
});

test("All tab: the row is the copy this browser chose last, else the plays-first copy", async () => {
  const c = await loadCatalog(2);
  const chosen = createChosenCopies({ storage: memStorage() });
  chosen.choose(file(c, 3));                         // the SBB audio copy of The Police's Roxanne
  const { view, lib } = makeView(c, { chosen });
  view.renderAll();
  assert.equal(lib.getList()[0], file(c, 3));
  assert.equal(lib.getList()[1], file(c, 4), "other songs: copies[0]");
});

test("phase 1 (no library): exactly one row per file, as before M7", async () => {
  const c = await loadCatalog(1);
  assert.equal(c.library, null);
  const { view, lib, status } = makeView(c);
  view.showAll("");
  assert.equal(lib.renders.at(-1).rows, c.songs, "the catalogue's own array, every file");
  assert.equal(lib.renders.at(-1).groupRows, false);
  assert.equal(status.at(-1), "14 songs");
  view.renderSearchResults("roxanne", null);
  assert.deepEqual(lib.getList(), c.search("roxanne"), "a text search is Catalog.search");
  assert.equal(lib.renders.at(-1).groupRows, false);
  assert.equal(songTotal(c), 14);
});

// --- A2: text search, numbers, the close tier ----------------------------------------------------
test("a text search lists songs: copies collapse, versions are their own rows", async () => {
  const c = await loadCatalog(2);
  const { view, lib } = makeView(c);
  view.renderSearchResults("roxanne", null);
  assert.deepEqual(lib.getList().map((s) => s.group.artist).sort(), ["Arizona Zervas", "The Police"], "two songs, not six files");
  assert.equal(lib.renders.at(-1).groupRows, true);
  view.renderSearchResults("copacabana", null);
  assert.deepEqual(lib.getList().map((s) => s.group.version), ["", "English Version", "Spanish Version"]);
  view.renderSearchResults("copacabana spanish", null);
  assert.deepEqual(lib.getList(), [file(c, 9)], "the version directly");
  assert.equal(view.topHit(), file(c, 9), "Enter takes the first row's record");
});

test("a keyword match carries its hint to the row", async () => {
  const c = await loadCatalog(2);
  const { view, lib } = makeView(c);
  view.renderSearchResults("frozen", null);
  const r = lib.renders.at(-1);
  assert.deepEqual(r.rows, [file(c, 10)]);
  assert.ok(r.hints instanceof Map);
  assert.equal(r.hints.get(file(c, 10)), "from Frozen");
  view.renderSearchResults("let it go", null);
  assert.equal(lib.renders.at(-1).hints, null, "a direct match has no hint");
});

test("searchTiers: digits stay per copy; text with a library is songs; pick decides the record", async () => {
  const c = await loadCatalog(2);
  const n = searchTiers({ catalog: c, query: "1686" });
  assert.equal(n.numeric, true);
  assert.equal(n.grouped, false);
  assert.equal(n.rows[0], file(c, 8), "the English Version's own copy, by its number");
  // "1": copy number 1 exactly (SBB 00001, a copy of a 4-copy song), then the prefixes, all per copy.
  const one = searchTiers({ catalog: c, query: "1" });
  assert.equal(one.rows[0], file(c, 3));
  assert.ok(one.rows.includes(file(c, 10)) && one.rows.includes(file(c, 2)), "several copies of one song can list");
  const t = searchTiers({ catalog: c, query: "roxanne", pick: (g) => g.copies.at(-1) });
  assert.equal(t.grouped, true);
  assert.deepEqual(new Set(t.rows), new Set([file(c, 3), file(c, 5)]));
  // the record outside every song is still found by text
  assert.deepEqual(searchTiers({ catalog: c, query: "orphan" }).rows, [file(c, 13)]);
  // an empty query is every song
  assert.equal(searchTiers({ catalog: c, query: "" }).rows.length, 8);
});

test("numbers dial copies: a digits-only search is per copy rows, unchanged", async () => {
  const c = await loadCatalog(2);
  const { view, lib } = makeView(c);
  view.renderSearchResults("5973", null);
  assert.equal(lib.getList()[0], file(c, 0));
  assert.equal(lib.renders.at(-1).groupRows, false, "per copy rows");
  view.renderSearchResults("20856", null);
  assert.equal(lib.getList()[0], file(c, 1), "the second copy of the same song dials itself");
});

test("the close tier: hits become songs, an exact song or a repeat is dropped, ≈ kept, every exact copy excluded", async () => {
  const c = await loadCatalog(2);
  // "lonely" finds Lonely Song exactly. The fake "finds" a copy of Lonely Song (dropped), two copies
  // of The Police's Roxanne (one row: its pick), and a copy of Let It Go.
  const client = fakeClient(() => [12, 2, 0, 11].map((i) => ({ i, score: 1 })));
  const chosen = createChosenCopies({ storage: memStorage() });
  chosen.choose(file(c, 3));
  const { view, lib } = makeView(c, { client, fuzzy: true, chosen });
  await view.renderSearchResults("lonely", null);
  assert.deepEqual(client.calls[0].exclude, [12], "every copy of the exact songs (one here)");
  const r = lib.renders.at(-1);
  assert.deepEqual(r.rows, [file(c, 12), file(c, 3), file(c, 10)], "exact, then one row per close song (its pick)");
  assert.deepEqual([...r.closeSet], [file(c, 3), file(c, 10)]);
  assert.equal(r.groupRows, true);

  // An exact song with several copies excludes them all.
  const c2 = fakeClient();
  await makeView(c, { client: c2, fuzzy: true }).view.renderSearchResults("zervas", null);
  assert.deepEqual(c2.calls[0].exclude, [4, 5]);
});

test("'the exact list is short' counts songs", async () => {
  const c = await loadCatalog(2);
  // Roxanne: 2 songs (6 files). fuzzyBelow 3 → 2 < 3 → close matches are asked for.
  const client = fakeClient();
  await makeView(c, { client, fuzzy: true, below: 3 }).view.renderSearchResults("roxanne", null);
  assert.equal(client.calls.length, 1, "2 songs < 3, even though 6 files match");
});

test("the YouTube gate counts songs", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const c = await loadCatalog(2);
  const field = { value: "roxanne" };
  const saved = { document: globalThis.document, fetch: globalThis.fetch };
  const asked = [];
  globalThis.document = { getElementById: (id) => (id === "search" ? field : null) };
  globalThis.fetch = async (url, o) => { asked.push([url, JSON.parse(o.body).q]); return { json: async () => ({ items: [] }) }; };
  try {
    const values = { "youtube.enabled": true, "youtube.autoThreshold": 3, "youtube.debounceMs": 1000, "youtube.keyword": "" };
    const { view } = makeView(c, { settings: { get: (k) => values[k] }, youtube: true });
    view.renderSearchResults("roxanne", null);
    view.scheduleYoutubeSearch("roxanne");
    t.mock.timers.tick(1000);
    await new Promise((r) => setImmediate(r));
    assert.equal(asked.length, 1, "2 songs < 3: YouTube is asked (6 files would have skipped it)");
    values["youtube.autoThreshold"] = 2;
    view.scheduleYoutubeSearch("roxanne");
    t.mock.timers.tick(1000);
    await new Promise((r) => setImmediate(r));
    assert.equal(asked.length, 1, "2 songs ≥ 2: the local list is enough");
  } finally {
    globalThis.document = saved.document;
    globalThis.fetch = saved.fetch;
  }
});

// --- A5: the Artists tab --------------------------------------------------------------------------
test("Artists tab: counted in songs; one artist's songs are picked rows under ← Artists", async () => {
  const c = await loadCatalog(2);
  const { view, lib, status } = makeView(c);
  const items = view.showArtists("");
  const police = items.find((a) => a.key === "thepolice");
  assert.equal(police.count, 1, "The Police: one song (four files)");
  assert.equal(items.find((a) => a.key === "barrymanilow").count, 3, "three songs: plain, English, Spanish");
  assert.equal(status.at(-1), "5 artists");
  const rows = view.showArtistSongs("barrymanilow");
  assert.deepEqual(rows, [file(c, 6), file(c, 8), file(c, 9)], "by title, then version");
  const r = lib.renders.at(-1);
  assert.equal(r.rows[0].key, BACK_ROW);
  assert.equal(r.rows[0].count, 3);
  assert.equal(r.groupRows, true);
  assert.equal(status.at(-1), "Barry Manilow: 3 songs");
  view.showArtists("pol");
  assert.deepEqual(lib.getList().map((a) => a.key), ["thepolice"], "filterArtists works on the song index (spellings too)");
});

test("the artist index is cached per library object", async () => {
  const c = await loadCatalog(2);
  const { view } = makeView(c);
  const a = view.showArtists("");
  const b = view.showArtists("");
  assert.deepEqual(a, b);
  // filterArtists("") returns the index itself: the same array object means it was not rebuilt
  assert.equal(a, b, "no rebuild for the same library");
  await loadCatalog(2, c);                           // a reload: a new library object
  const d = view.showArtists("");
  assert.notEqual(d, a, "a new library: a new index");
  assert.equal(d.find((x) => x.key === "thepolice").count, 1);
});

// --- A6: counts ---------------------------------------------------------------------------------
test("songTotal: songs plus loose records with a library, files without", async () => {
  assert.equal(songTotal(await loadCatalog(2)), 8);
  assert.equal(songTotal(await loadCatalog(1)), 14);
  assert.equal(songTotal(null), 0);
  const c = await loadCatalog(2);
  assert.equal(makeView(c).view.songCount(), 8);
});

// --- choosing a copy ------------------------------------------------------------------------------
test("chooseCopy: the song's row on screen shows the chosen copy, in place; later lists pick it", async () => {
  const c = await loadCatalog(2);
  const { view, lib, chosen } = makeView(c);
  view.renderAll();
  const before = lib.renders.length;
  view.chooseCopy(file(c, 2));                       // the MIDI copy of The Police's Roxanne
  assert.equal(chosen.pick(c.library.groups[0]), file(c, 2), "remembered");
  assert.equal(lib.renders.length, before, "no new render (the scroll and focus stay)");
  assert.deepEqual(lib.replaced.map(([p, n, k]) => [p, n, k]), [[file(c, 0), file(c, 2), 1]]);
  assert.equal(lib.getList()[0], file(c, 2));
  view.renderAll();
  assert.equal(lib.getList()[0], file(c, 2), "the empty query's cached list was kept in step");
  view.renderSearchResults("roxanne", null);
  assert.ok(lib.getList().includes(file(c, 2)) && !lib.getList().includes(file(c, 0)), "a search picks it too");

  // A per copy list (numbers) is never rewritten.
  view.renderSearchResults("5973", null);
  const shown = lib.getList().slice();
  view.chooseCopy(file(c, 0));
  assert.deepEqual(lib.getList(), shown, "per copy rows stay as they are");
});

test("chooseCopy: the copy that already plays first is not remembered (as on the phone)", async () => {
  const c = await loadCatalog(2);
  const { view, lib, chosen } = makeView(c);
  view.renderAll();
  const first = chosen.pick(c.library.groups[0]);
  view.chooseCopy(first);
  assert.equal(chosen.size, 0, "nothing written");
  assert.equal(chosen.isChosen(first), false);
  assert.deepEqual(lib.replaced, [], "no row rewritten");
  view.chooseCopy(file(c, 2));                       // another copy: remembered
  assert.equal(chosen.size, 1);
  view.chooseCopy(file(c, 2));                       // the same copy again: it plays first now
  assert.equal(chosen.size, 1);
});

test("chooseCopy: when the cap drops an older choice, that song goes back to its plays-first copy", async () => {
  const c = await loadCatalog(2);
  const chosen = createChosenCopies({ storage: memStorage(), max: 2 });
  const { view, lib } = makeView(c, { chosen });
  view.chooseCopy(file(c, 3));                       // The Police → audio
  view.chooseCopy(file(c, 5));                       // Arizona Zervas → SBB
  view.renderAll();
  assert.equal(lib.getList()[0], file(c, 3));
  view.chooseCopy(file(c, 7));                       // Copacabana → SBB: the oldest (The Police) drops
  view.renderAll();
  assert.equal(lib.getList()[0], file(c, 0), "back to copies[0]: the caches did not keep the stale pick");
  assert.equal(lib.getList()[1], file(c, 5));
  assert.equal(lib.getList()[2], file(c, 7));
});

// --- the sheet's facts ----------------------------------------------------------------------------
test("songInfo: ranked copies, versions and other singers; null for a record outside every song", async () => {
  const c = await loadCatalog(2);
  const chosen = createChosenCopies({ storage: memStorage() });
  chosen.choose(file(c, 3));
  const { view } = makeView(c, { chosen });
  const info = view.songInfo(file(c, 1));
  assert.equal(info.group, c.library.groups[0]);
  assert.deepEqual(info.copies, [file(c, 3), file(c, 0), file(c, 1), file(c, 2)], "the chosen copy first");
  assert.deepEqual(info.versions, [], "no other versions");
  assert.deepEqual(info.alsoSungBy.map((g) => g.artist), ["Arizona Zervas"]);
  const copa = view.songInfo(file(c, 6));
  assert.deepEqual(copa.versions.map((g) => g.version), ["English Version", "Spanish Version"]);
  assert.equal(view.songInfo(file(c, 13)), null);
  assert.equal(view.songInfo({ id: "youtube:x", kind: "youtube" }), null);
  assert.equal(view.pick(c.library.groups[0]), file(c, 3));
  // A record kept from before a reload belongs to the old library: its copies still list, no other songs.
  const old = file(c, 6);
  await loadCatalog(2, c);
  const stale = view.songInfo(old);
  assert.equal(stale.copies.length, 2);
  assert.deepEqual(stale.versions, []);
  assert.deepEqual(stale.alsoSungBy, []);
});
