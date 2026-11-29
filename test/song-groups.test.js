/*
 * song-groups.test.js — songs with their copies (song packs M7): buildGroups, the copy this
 * browser chose last, keyword search with its hint, the artist list counted in songs, other
 * versions and other singers, and Catalog.load building `library` from a phase-2 document.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  buildGroups, copyKey, createChosenCopies, keywordHint, searchGroups, groupArtistIndex, groupsByArtist,
  CHOSEN_KEY, CHOSEN_MAX, GROUP_RANK_CAP,
} from "../src/js/song-groups.js";
import { Catalog } from "../src/js/catalog.js";
import { UNKNOWN_ARTIST, UNKNOWN_ARTIST_LABEL, filterArtists } from "../src/js/library-browse.js";

// --- fixture ------------------------------------------------------------------------------------

function rec(filename, extra = {}) {
  const name = extra.name ?? filename;
  const r = { kind: "midi", filename, code: 1, name, artistName: "", source: "SBA", langName: "", ...extra };
  r._search = `${r.name} ${r.artistName} ${r.langName} ${r.code} ${r.source}`.toLowerCase();
  return r;
}

const ARTISTS = [
  { key: "police", name: "The Police", spellings: ["Police", "The Police"] },
  { key: "manilow", name: "Barry Manilow", spellings: ["Barry Manilow"] },
  { key: "menzel", name: "Idina Menzel", spellings: ["Idina Menzel"] },
  { key: "bell", name: "Kristen Bell", spellings: ["Kristen Bell"] },
  { key: "zervas", name: "Arizona Zervas", spellings: ["Arizona Zervas"] },
];

/** records 0..8 and the songs over them (copies already ranked, as the server writes them). */
function fixture() {
  const records = [
    rec("05973 - Police - Roxanne - SBA.kar", { code: 5973, name: "Roxanne", artistName: "Police" }),
    rec("20856 - The Police - Roxanne - SBA.kar", { code: 20856, name: "Roxanne", artistName: "The Police" }),
    rec("00001 - The Police - Roxanne - SBB.mp3", { kind: "audio", code: 1, name: "Roxanne", artistName: "The Police", source: "SBB" }),
    rec("8498 - Barry Manilow - Copacabana - OPM - MIDI.mid", { code: 8498, name: "Copacabana", artistName: "Barry Manilow", source: "MIDI", langName: "OPM" }),
    rec("28744 - Barry Manilow - Copacabana (Spanish Version) - International - MIDI.mid", { code: 28744, name: "Copacabana", artistName: "Barry Manilow", source: "MIDI" }),
    rec("10001 - Idina Menzel - Let It Go (Frozen OST) - SBA.kar", { code: 10001, name: "Let It Go", artistName: "Idina Menzel" }),
    rec("10002 - Kristen Bell - Do You Want To Build A Snowman - SBA.kar", { code: 10002, name: "Do You Want To Build A Snowman", artistName: "Kristen Bell" }),
    rec("10003 - Arizona Zervas - Roxanne - SBA.kar", { code: 10003, name: "Roxanne", artistName: "Arizona Zervas" }),
    rec("10004 - Copacabana - SBA.kar", { code: 10004, name: "Copacabana", artistName: "" }),
  ];
  const songs = [
    { key: "police/roxanne/", family: "police/roxanne", title: "Roxanne", version: "", show: "", artist: "The Police",
      artists: [0], featured: [], keywords: [], copies: [2, 0, 1] },
    { key: "manilow/copacabana/", family: "manilow/copacabana", title: "Copacabana", version: "", show: "",
      artist: "Barry Manilow", artists: [1], featured: [], keywords: ["OPM"], copies: [3, 8] },
    { key: "manilow/copacabana/spanish", family: "manilow/copacabana", title: "Copacabana", version: "Spanish Version",
      show: "", artist: "Barry Manilow", artists: [1], featured: [], keywords: ["Spanish Version", "International"], copies: [4] },
    { key: "menzel/letitgo/", family: "menzel/letitgo", title: "Let It Go", version: "", show: "Frozen", artist: "Idina Menzel",
      artists: [2], featured: [], keywords: ["Frozen", "Disney"], copies: [5] },
    { key: "bell/snowman/", family: "bell/doyouwanttobuildasnowman", title: "Do You Want To Build A Snowman", version: "",
      show: "Frozen", artist: "Kristen Bell", artists: [3], featured: [2], keywords: ["Frozen"], copies: [6] },
    { key: "zervas/roxanne/", family: "zervas/roxanne", title: "Roxanne", version: "", show: "", artist: "Arizona Zervas",
      artists: [4], featured: [], keywords: [], copies: [7] },
  ];
  return { records, songs };
}

function built() {
  const { records, songs } = fixture();
  const lib = buildGroups({ songs, artists: ARTISTS, recordOf: (i) => records[i] });
  return { records, songs, lib };
}

function memoryStorage(init = {}) {
  const m = new Map(Object.entries(init));
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); },
           removeItem: (k) => { m.delete(k); }, dump: () => Object.fromEntries(m) };
}

// --- buildGroups ----------------------------------------------------------------------------------

test("each song gets its copies as records, in the given (ranked) order, and each copy its song", () => {
  const { records, lib } = built();
  assert.equal(lib.groups.length, 6);
  const rox = lib.groups[0];
  assert.deepEqual(rox.copies, [records[2], records[0], records[1]]);
  for (const c of rox.copies) assert.equal(c.group, rox);
  assert.equal(rox.i, 0);
  assert.equal(records[8].group, lib.groups[1], "a copy with no artist in its name joins by the song");
  assert.equal(lib.artists[0].name, "The Police");
  assert.deepEqual(lib.artists[0].spellings, ["Police", "The Police"]);
});

test("the haystack is the song's title, version and artist line plus every copy's own text", () => {
  const { lib } = built();
  const spanish = lib.groups[2];
  assert.ok(spanish._hay.startsWith("copacabana spanish version barry manilow"));
  assert.ok(spanish._hay.includes("28744"));
  assert.equal(lib.groups[3]._kw, "frozen\ndisney");
  assert.ok(!lib.groups[3]._hay.includes("frozen"), "the show is a keyword, not part of the haystack");
});

test("refs that do not resolve, records taken twice and songs left with no copy are skipped", () => {
  const records = [rec("a.kar"), rec("b.kar")];
  const songs = [
    { title: "A", copies: [0, 7, -1, "x"] },
    { title: "Gone", copies: [9] },
    { title: "Dup", copies: [0, 1] },
    null,
    { title: "Empty" },
  ];
  const lib = buildGroups({ songs, recordOf: (i) => records[i] });
  assert.deepEqual(lib.groups.map((g) => g.title), ["A", "Dup"]);
  assert.deepEqual(lib.groups.map((g) => g.i), [0, 1], "i is the position in groups");
  assert.deepEqual(lib.groups[1].copies, [records[1]], "a record belongs to the first song that names it");
  assert.equal(records[0].group, lib.groups[0]);
  assert.deepEqual(lib.groups[0].artists, []);
  assert.equal(lib.groups[0].version, "");
  assert.deepEqual(buildGroups({ songs: null, recordOf: () => undefined }).groups, []);
});

test("other versions: the plain song first, then by version; also sung by: same title, other artists", () => {
  const { lib } = built();
  const [rox, plainCopa, spanish, , , zervas] = lib.groups;
  assert.deepEqual(lib.versionsOf(spanish), [plainCopa]);
  assert.deepEqual(lib.versionsOf(plainCopa), [spanish]);
  assert.deepEqual(lib.versionsOf(rox), []);
  assert.deepEqual(lib.alsoSungBy(rox), [zervas]);
  assert.deepEqual(lib.alsoSungBy(zervas), [rox]);
  assert.deepEqual(lib.alsoSungBy(plainCopa), [], "the Spanish Version is the same family, not another singer");
  assert.deepEqual(lib.versionsOf(null), []);
  assert.deepEqual(lib.alsoSungBy(undefined), []);
});

// --- the chosen copy ----------------------------------------------------------------------------

test("copyKey: the filename on the TV (normalised as ids are), the parsed fields on the phone", () => {
  assert.equal(copyKey(rec("05973 - Police - Roxanne - SBA.kar")), "midi:05973 - Police - Roxanne - SBA.kar");
  const nfd = "Paréng\u0001.mid";
  assert.equal(copyKey({ kind: "audio", filename: nfd }), "audio:Paréng.mid");
  assert.equal(copyKey({ kind: "midi", code: 5973, name: "Roxanne", artistName: "Police", source: "SBA" }),
    "midi|SBA|5973|Roxanne|Police");
  assert.equal(copyKey({ name: "X" }), "midi|||X|");
  assert.equal(copyKey(null), "");
});

test("with nothing chosen the first copy plays first; a chosen copy plays first after it", () => {
  const { records, lib } = built();
  const storage = memoryStorage();
  const chosen = createChosenCopies({ storage });
  const rox = lib.groups[0];
  assert.equal(chosen.pick(rox), records[2]);
  assert.deepEqual(chosen.rank(rox), [records[2], records[0], records[1]]);
  chosen.choose(records[1]);
  assert.equal(chosen.pick(rox), records[1]);
  assert.deepEqual(chosen.rank(rox), [records[1], records[2], records[0]]);
  assert.equal(chosen.isChosen(records[1]), true);
  assert.equal(chosen.isChosen(records[0]), false);
  assert.deepEqual(JSON.parse(storage.dump()[CHOSEN_KEY]), [copyKey(records[1])]);
  // a new page (another createChosenCopies over the same storage) remembers it
  assert.equal(createChosenCopies({ storage }).pick(rox), records[1]);
});

test("one choice per song: choosing another copy replaces the first; other songs keep theirs", () => {
  const { records, lib } = built();
  const storage = memoryStorage();
  const chosen = createChosenCopies({ storage });
  chosen.choose(records[1]);
  chosen.choose(records[8]);           // Copacabana's second copy
  chosen.choose(records[0]);           // Roxanne again, another copy
  assert.equal(chosen.pick(lib.groups[0]), records[0]);
  assert.equal(chosen.pick(lib.groups[1]), records[8]);
  assert.deepEqual(JSON.parse(storage.dump()[CHOSEN_KEY]), [copyKey(records[0]), copyKey(records[8])]);
  assert.equal(chosen.size, 2);
});

test("the remembered list keeps the newest `max` choices", () => {
  const storage = memoryStorage();
  const chosen = createChosenCopies({ storage, max: 2 });
  const a = rec("a.kar"), b = rec("b.kar"), c = rec("c.kar");
  chosen.choose(a); chosen.choose(b); chosen.choose(c);
  assert.deepEqual(JSON.parse(storage.dump()[CHOSEN_KEY]), ["midi:c.kar", "midi:b.kar"]);
  assert.equal(chosen.isChosen(a), false);
  assert.equal(CHOSEN_MAX, 2000);
});

test("a corrupt, foreign or throwing storage reads as nothing chosen and never throws", () => {
  const { records, lib } = built();
  for (const value of ["{not json", "42", '{"a":1}', '[1, null, "", "midi:20856 - The Police - Roxanne - SBA.kar"]']) {
    const chosen = createChosenCopies({ storage: memoryStorage({ [CHOSEN_KEY]: value }) });
    const want = value.startsWith("[") ? records[1] : records[2];
    assert.equal(chosen.pick(lib.groups[0]), want, value);
  }
  const broken = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("full"); } };
  const chosen = createChosenCopies({ storage: broken });
  assert.doesNotThrow(() => chosen.choose(records[0]));
  assert.equal(chosen.pick(lib.groups[0]), records[0], "still remembered for this page");
  assert.equal(chosen.pick({ copies: [] }), undefined);
  assert.deepEqual(chosen.rank(null), []);
  assert.doesNotThrow(() => chosen.choose(null));
});

// --- search -------------------------------------------------------------------------------------

test("keywordHint: 'from <show>' for the song's show, else the keyword itself", () => {
  const { lib } = built();
  assert.equal(keywordHint(lib.groups[3], "Frozen"), "from Frozen");
  assert.equal(keywordHint(lib.groups[3], "frozen"), "from frozen");
  assert.equal(keywordHint(lib.groups[3], "Disney"), "Disney");
  assert.equal(keywordHint(lib.groups[1], "OPM"), "OPM");
  assert.equal(keywordHint(lib.groups[1], ""), "");
});

test("a keyword finds songs with a hint saying why; title and artist matches come first", () => {
  const { lib } = built();
  const hits = searchGroups(lib.groups, "Frozen");
  assert.deepEqual(hits.map((h) => h.group.title), ["Let It Go", "Do You Want To Build A Snowman"]);
  assert.deepEqual(hits.map((h) => h.hint), ["from Frozen", "from Frozen"]);
  const let_ = searchGroups(lib.groups, "let it go");
  assert.equal(let_[0].group.title, "Let It Go");
  assert.equal(let_[0].hint, "", "a direct match has no hint");
});

test("words may span the haystack and the keywords; a word in neither finds nothing", () => {
  const { lib } = built();
  const hits = searchGroups(lib.groups, "menzel frozen");
  assert.deepEqual(hits.map((h) => [h.group.title, h.hint]), [["Let It Go", "from Frozen"]]);
  assert.deepEqual(searchGroups(lib.groups, "menzel zzz"), []);
  const disney = searchGroups(lib.groups, "disney");
  assert.deepEqual(disney.map((h) => h.hint), ["Disney"]);
});

test("direct matches are ranked like Catalog.search; a version is found directly", () => {
  const { lib } = built();
  const rox = searchGroups(lib.groups, "roxanne");
  assert.deepEqual(rox.map((h) => h.group.artist), ["The Police", "Arizona Zervas"]);
  const spanish = searchGroups(lib.groups, "copacabana spanish");
  assert.deepEqual(spanish.map((h) => [h.group.version, h.hint]), [["Spanish Version", ""]]);
  const copa = searchGroups(lib.groups, "copacabana");
  assert.equal(copa.length, 2);
  assert.equal(copa[0].group.version, "", "the plain song is the tighter title");
  // a copy's own text counts: its number and its songbook
  assert.equal(searchGroups(lib.groups, "28744")[0].group.version, "Spanish Version");
  assert.deepEqual(searchGroups(lib.groups, "roxanne sbb").map((h) => h.group.artist), ["The Police"]);
});

test("the keyword tier comes after every direct match, and limit cuts the joined list", () => {
  const { lib } = built();
  const hits = searchGroups(lib.groups, "international");
  assert.deepEqual(hits.map((h) => [h.group.version, h.hint]), [["Spanish Version", "International"]],
    "the genre is a keyword: found with a hint");
  const mixed = searchGroups(lib.groups, "copacabana");
  assert.ok(mixed.every((h) => h.hint === ""), "both Copacabanas match directly");
  const both = searchGroups(lib.groups, "o");   // direct for most songs; none only by keyword here
  assert.ok(both.length >= 5);
  const opm = searchGroups(lib.groups, "opm");
  assert.deepEqual(opm.map((h) => h.hint), ["OPM"], "OPM is not on the row: the keyword says why");
  assert.equal(searchGroups(lib.groups, "o", { limit: 2 }).length, 2);
  assert.deepEqual(searchGroups(lib.groups, "   "), []);
  assert.deepEqual(searchGroups(null, "x"), []);
  assert.equal(GROUP_RANK_CAP, 2000);
});

test("a direct match stays above a keyword match even when the keyword song would score higher", () => {
  const records = [
    rec("1 - A - A Very Long Title Of Songs (Disney Version) - SBA.kar", { name: "A Very Long Title Of Songs (Disney Version)" }),
    rec("2 - B - Go - SBA.kar", { name: "Go" }),
  ];
  const songs = [
    { title: "A Very Long Title Of Songs", version: "Disney Version", artist: "A", copies: [0] },
    { title: "Go", artist: "B", show: "", keywords: ["Disney"], copies: [1] },
  ];
  const lib = buildGroups({ songs, recordOf: (i) => records[i] });
  const hits = searchGroups(lib.groups, "disney");
  assert.deepEqual(hits.map((h) => [h.group.title, h.hint]), [["A Very Long Title Of Songs", ""], ["Go", "Disney"]],
    "the version is shown on the row: direct, above the shorter keyword song");
});

test("the hint is judged against what the row shows, not the copies' own names (real filenames)", () => {
  // The real library: every copy keeps its brackets ("Let It Go (Frozen OST)") and the keywords
  // come from the same filenames, so a match on the copies' text alone would hide every hint.
  const records = [
    rec("10001 - Idina Menzel - Let It Go (Frozen OST) - SBA.kar", { name: "Let It Go (Frozen OST)", artistName: "Idina Menzel" }),
    rec("10002 - Idina Menzel - Let It Go - PHILIPPINES - MIDI.mid", { name: "Let It Go", artistName: "Idina Menzel", langName: "PHILIPPINES", source: "MIDI" }),
    rec("10003 - Madonna - Frozen - SBA.kar", { name: "Frozen", artistName: "Madonna" }),
  ];
  const songs = [
    { title: "Let It Go", show: "Frozen", artist: "Idina Menzel", keywords: ["Frozen", "PHILIPPINES"], copies: [0, 1] },
    { title: "Frozen", artist: "Madonna", copies: [2] },
  ];
  const lib = buildGroups({ songs, recordOf: (i) => records[i] });
  assert.deepEqual(searchGroups(lib.groups, "frozen").map((h) => [h.group.title, h.hint]),
    [["Frozen", ""], ["Let It Go", "from Frozen"]]);
  assert.deepEqual(searchGroups(lib.groups, "let it go frozen").map((h) => h.hint), ["from Frozen"]);
  assert.deepEqual(searchGroups(lib.groups, "philippines").map((h) => h.hint), ["PHILIPPINES"]);
  assert.deepEqual(searchGroups(lib.groups, "let midi").map((h) => h.hint), [""],
    "a copy's songbook finds the song, but no keyword explains it: no hint");
});

// --- artists ------------------------------------------------------------------------------------

test("the artist list counts songs, not files; featured artists count; no artist goes last", () => {
  const { lib } = built();
  const index = groupArtistIndex(lib);
  assert.deepEqual(index.map((a) => [a.name, a.count]), [
    ["Arizona Zervas", 1], ["Barry Manilow", 2], ["Idina Menzel", 2], ["Kristen Bell", 1], ["The Police", 1],
  ]);
  assert.deepEqual(index.find((a) => a.key === "police").spellings, ["Police", "The Police"]);
  const lone = buildGroups({ songs: [{ title: "X", copies: [0] }], artists: [], recordOf: () => rec("x.kar") });
  assert.deepEqual(groupArtistIndex(lone), [{ key: UNKNOWN_ARTIST, name: UNKNOWN_ARTIST_LABEL, count: 1, spellings: [] }]);
  assert.deepEqual(filterArtists(index, "manil").map((a) => a.key), ["manilow"], "filterArtists works on these rows");
  assert.deepEqual(groupArtistIndex(null), []);
});

test("one artist's songs: main or featured, by title, then version", () => {
  const { lib } = built();
  assert.deepEqual(groupsByArtist(lib, "manilow").map((g) => g.version), ["", "Spanish Version"]);
  assert.deepEqual(groupsByArtist(lib, "menzel").map((g) => g.title), ["Do You Want To Build A Snowman", "Let It Go"]);
  assert.deepEqual(groupsByArtist(lib, "nobody"), []);
  const lone = buildGroups({ songs: [{ title: "X", copies: [0] }], artists: [], recordOf: () => rec("x.kar") });
  assert.deepEqual(groupsByArtist(lone, UNKNOWN_ARTIST).map((g) => g.title), ["X"]);
});

// --- Catalog.load ---------------------------------------------------------------------------------

function doc(phase) {
  const files = [
    { kind: "midi", filename: "05973 - Police - Roxanne - SBA.kar", from: 0, rev: "a", code: 5973, name: "Roxanne",
      artistName: "Police", langName: "", source: "SBA", song: phase === 2 ? 0 : null },
    { kind: "playlist", filename: "skip-me.m3u", from: 0, rev: "z", code: null, name: "x", artistName: "", source: "", song: null },
    { kind: "audio", filename: "00001 - The Police - Roxanne - SBB.mp3", lyrics: "00001 - The Police - Roxanne - SBB.mid",
      from: 0, rev: "b", code: 1, name: "Roxanne", artistName: "The Police", langName: "", source: "SBB", song: phase === 2 ? 0 : null },
  ];
  const d = { format: 1, built: "2026-11-29T15:00:00+08:00", phase, sources: [{ path: "song_packs/x.zip", digest: "d" }], files,
    songs: null, artists: null, notices: [] };
  if (phase === 2) {
    d.songs = [{ key: "police/roxanne/", family: "police/roxanne", title: "Roxanne", version: "", show: "", artist: "The Police",
      artists: [0], featured: [], also: [], category: "", genre: "", other_title: "", writers: "", keywords: [],
      copies: [2, 0], plays_first: 2 }];
    d.artists = [{ key: "police", name: "The Police", spellings: ["Police", "The Police"] }];
  }
  return d;
}

async function loaded(d) {
  const prev = global.fetch;
  global.fetch = async () => ({ ok: true, status: 200, json: async () => structuredClone(d) });
  const c = new Catalog();
  try { await c.load(); } finally { global.fetch = prev; }
  return c;
}

test("Catalog.load builds library in phase 2, its copies found by their place in files", async () => {
  const c = await loaded(doc(2));
  assert.equal(c.phase, 2);
  assert.equal(c.songs.length, 2, "the playlist entry is not a record");
  const g = c.library.groups[0];
  assert.deepEqual(g.copies.map((r) => r.kind), ["audio", "midi"], "file 2 is record 1: ranked as written");
  assert.equal(c.songs[0].group, g);
  assert.equal(c.songs[1].group, g);
  assert.equal(c.library.artists[0].name, "The Police");
});

test("Catalog.load in phase 1 has no library; adopt() clears it", async () => {
  const c = await loaded(doc(1));
  assert.equal(c.phase, 1);
  assert.equal(c.library, null);
  assert.equal(c.songs[0].group, undefined);
  const two = await loaded(doc(2));
  two.adopt([{ code: 1, name: "x" }]);
  assert.equal(two.library, null);
});
