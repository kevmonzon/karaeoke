/*
 * catalog-source.test.js — the songbook `source` field on the client side: dial-code
 * normalisation, the (source, code) index, lookupCode() and adopt().
 * Run with:  node --test    (or  npm test)
 *
 * The catalogue loader is exercised through a stubbed global fetch, as in unit.test.js, over a
 * song-catalog.json made of the record lists below (song packs M5).
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { Catalog, SOURCES, normalizeCode } from "../src/js/catalog.js";
import { searchTiers } from "../src/js/library-view.js";
import { orderNumberMatches } from "../src/js/search-core.js";

// Stub global fetch so load() can run without a server.
function stubFetch(map) {
  const prev = global.fetch;
  global.fetch = async (url) => {
    const key = String(url);
    if (key in map) return { ok: true, json: async () => structuredClone(map[key]) };
    return { ok: false, status: 404, json: async () => [] };
  };
  return () => { global.fetch = prev; };
}

// The catalogue as data/song-catalog.json holds it (song packs M5): one "files" entry per record,
// in the order given (kind from `type`, filename = the base name of `file`).
function songCatalog(...lists) {
  const files = lists.flat().map((r, i) => ({
    kind: String(r.type || "MIDI").toLowerCase(), filename: r.file.split("/").pop(),
    ...(r.lyrics ? { lyrics: r.lyrics.split("/").pop() } : {}),
    from: 0, rev: `r${i}`, code: r.code === "" ? null : r.code, name: r.name,
    artistName: r.artistName ?? "", langName: r.langName ?? "",
    ...("source" in r ? { source: r.source } : {}), song: null,
  }));
  return { format: 1, built: "2026-11-29T12:00:00+08:00", phase: 1, sources: [], files,
           songs: null, artists: null, notices: [] };
}

async function loadCatalogs(...lists) {
  const restore = stubFetch({ "/song-catalog.json": songCatalog(...lists) });
  const c = new Catalog();
  try { await c.load(); } finally { restore(); }
  return c;
}

// One dial number (5) in four songbooks and two kinds, plus a same-source collision.
const MIDI = [
  { code: 5, name: "Sba Five", artistName: "A", langName: "", type: "MIDI", source: "SBA", file: "song/5 - A - Sba Five - SBA.kar" },
  { code: 5, name: "Midi Five", artistName: "B", langName: "OPM", type: "MIDI", source: "MIDI", file: "song/5 - B - Midi Five - OPM - MIDI.mid" },
  { code: 5, name: "Sbc Five", artistName: "C", langName: "AB", type: "MIDI", source: "SBC", file: "song/5 - C - Sbc Five - AB - SBC.mid" },
  { code: 7, name: "Sbb Seven", artistName: "", langName: "", type: "MIDI", source: "SBB", file: "song/7 - Sbb Seven - SBB.mid" },
  { code: 7, name: "Sbb Seven Again", artistName: "", langName: "", type: "MIDI", source: "SBB", file: "song/7 - Sbb Seven Again - SBB.mid" },
];
const AUDIO = [
  { code: 5, name: "Sbc Five Recorded", artistName: "C", langName: "AB", type: "AUDIO", source: "SBC", file: "song/5.mp3" },
];

const stripSource = (list) => list.map(({ source, ...rest }) => rest);

test("normalizeCode strips zeros", () => {
  assert.equal(normalizeCode("00123"), "123");
  assert.equal(normalizeCode("000"), "0");
  assert.equal(normalizeCode(""), "");
  assert.equal(normalizeCode("12a"), "12");
  assert.equal(normalizeCode("0"), "0");
  assert.equal(normalizeCode(147), "147");
  assert.equal(normalizeCode(" 0 0 7 "), "7");   // digits only, wherever they are
  assert.equal(normalizeCode(null), "");
  assert.equal(normalizeCode(undefined), "");
  assert.equal(normalizeCode("abc"), "");
});

test("SOURCES: the song rules' SONGBOOK_TAGS, My songs first (M8)", () => {
  assert.deepEqual(SOURCES, ["MY", "SBA", "SBB", "SBC", "MIDI"]);
  const py = readFileSync(new URL("../tools/song_files.py", import.meta.url), "utf8");
  const m = py.match(/^SONGBOOK_TAGS = \(([^)]*)\)/m);
  assert.ok(m, "SONGBOOK_TAGS not found in tools/song_files.py");
  const tags = [...m[1].matchAll(/"([^"]+)"/g)].map((x) => x[1]);
  assert.deepEqual([...SOURCES].sort(), [...tags].sort(), "the same songbooks as the song rules");
  // "MY" (your own songs) leads the number tier; the others keep the song rules' order.
  assert.deepEqual(SOURCES.slice(1), tags.filter((t) => t !== "MY"));
});

// M8: your own songs ("MY": an untagged file of data/songs/, or one Pack my songs packed).
const MINE = [
  { code: 5, name: "My Five", artistName: "Me", langName: "", type: "AUDIO", source: "MY", file: "song/5 - Me - My Five.mp3" },
  { code: 5, name: "My Five Again", artistName: "Me", langName: "", type: "MIDI", source: "MY", file: "song/5 - Me - My Five Again.mid" },
];

test("a number search lists My songs first, then SBA, SBB, SBC, MIDI — on the TV and the phone (M8)", async () => {
  const c = await loadCatalogs(MIDI, AUDIO, MINE);        // your songs come LAST in the file order
  const want = [["MY", "midi"], ["MY", "audio"], ["SBA", "midi"], ["SBC", "midi"], ["SBC", "audio"], ["MIDI", "midi"]];
  // The TV: library-view.js searchTiers, its default songbook order (SOURCES).
  const tv = searchTiers({ catalog: c, query: "5" });
  assert.equal(tv.numeric, true);
  assert.deepEqual(tv.rows.slice(0, 6).map((s) => [s.source, s.kind]), want);
  assert.deepEqual(tv.rows.slice(0, 2).map((s) => s.name), ["My Five Again", "My Five"], "MIDI before audio, as in every songbook");
  // The phone (remote.js phoneTiers): the same call with the same SOURCES.
  const phone = orderNumberMatches(c.lookupCode(normalizeCode("005"), "all"), SOURCES);
  assert.deepEqual(phone.map((s) => [s.source, s.kind]), want);
  // A number dialled in My songs alone.
  assert.deepEqual(c.lookupCode("5", "MY").map((s) => s.name), ["My Five", "My Five Again"]);
});

test("lookupCode all returns every source in order", async () => {
  const c = await loadCatalogs(MIDI, AUDIO);
  const hits = c.lookupCode("5");
  assert.deepEqual(hits.map((s) => s.name), ["Sba Five", "Midi Five", "Sbc Five", "Sbc Five Recorded"]);
  assert.deepEqual(hits.map((s) => s.kind), ["midi", "midi", "midi", "audio"]);
  assert.deepEqual(c.lookupCode("5", null).map((s) => s.id), hits.map((s) => s.id));  // null = all
  assert.deepEqual(c.lookupCode("404"), []);
  assert.deepEqual(c.lookupCode(""), []);
});

test("lookupCode by source returns one", async () => {
  const c = await loadCatalogs(MIDI, AUDIO);
  assert.deepEqual(c.lookupCode("5", "SBA").map((s) => s.name), ["Sba Five"]);
  assert.deepEqual(c.lookupCode("5", "MIDI").map((s) => s.name), ["Midi Five"]);
  // one songbook, two kinds: the MIDI record and the recorded one both answer
  assert.deepEqual(c.lookupCode("5", "SBC").map((s) => s.name), ["Sbc Five", "Sbc Five Recorded"]);
  // a collision inside one songbook keeps both, in catalogue order
  assert.deepEqual(c.lookupCode("7", "SBB").map((s) => s.name), ["Sbb Seven", "Sbb Seven Again"]);
  assert.deepEqual(c.lookupCode("5", "SBB"), []);
  assert.deepEqual(c.lookupCode("5", ""), []);           // every record here has a source
  assert.equal(c.bySourceCode.get("SBA:5").length, 1);
  // the result is a copy: changing it leaves the index alone
  c.lookupCode("5", "SBA").pop();
  assert.equal(c.lookupCode("5", "SBA").length, 1);
});

test("lookupCode treats code as a string", async () => {
  const c = await loadCatalogs(MIDI);
  assert.deepEqual(c.lookupCode(5).map((s) => s.id), c.lookupCode("5").map((s) => s.id));
  assert.equal(c.lookupCode(5, "SBA")[0].name, "Sba Five");
  // compared as String(song.code), unnormalised: a typed number goes through normalizeCode
  assert.deepEqual(c.lookupCode("005"), []);
  assert.equal(c.lookupCode(normalizeCode("005")).length, 3);
});

test("a catalogue without source fields still loads", async () => {
  const c = await loadCatalogs(stripSource(MIDI), stripSource(AUDIO));
  assert.equal(c.songs.length, 6);
  for (const s of c.songs) assert.equal(s.source, "");
  assert.equal(c.lookupCode("5", "").length, 4);       // all unsourced
  assert.equal(c.lookupCode("5", "SBA").length, 0);
  assert.equal(c.bySourceCode.get(":7").length, 2);
  // the haystack is exactly the pre-source one: title, artist, lang, code
  assert.equal(c.getById("midi:5 - A - Sba Five - SBA.kar")._search, "sba five a  5");
  assert.equal(c.get(5).name, "Sba Five");              // byCode: first wins, as before
});

test("source is searchable text", async () => {
  const c = await loadCatalogs(MIDI);
  assert.deepEqual(c.search("sbb").map((s) => s.name).sort(), ["Sbb Seven", "Sbb Seven Again"]);
  assert.deepEqual(c.search("sbc").map((s) => s.name), ["Sbc Five"]);
  assert.deepEqual(c.search("seven SBB").map((s) => s.name).sort(), ["Sbb Seven", "Sbb Seven Again"]);
  assert.equal(c.getById("midi:7 - Sbb Seven - SBB.mid")._search, "sbb seven   7 sbb");
  assert.equal(c.search("5").length, 3);               // numeric dial search is unchanged
});

test("ids are unchanged by the new field", async () => {
  const withSource = await loadCatalogs(MIDI, AUDIO);
  const without = await loadCatalogs(stripSource(MIDI), stripSource(AUDIO));
  const expected = [
    "midi:5 - A - Sba Five - SBA.kar",                   // kind + filename (M5): a shared code
    "midi:5 - B - Midi Five - OPM - MIDI.mid",         // needs no disambiguation
    "midi:5 - C - Sbc Five - AB - SBC.mid",
    "midi:7 - Sbb Seven - SBB.mid",
    "midi:7 - Sbb Seven Again - SBB.mid",
    "audio:5.mp3",                                     // other kinds keep their own namespace
  ];
  assert.deepEqual(withSource.songs.map((s) => s.id), expected);
  assert.deepEqual(without.songs.map((s) => s.id), expected);
  for (const id of expected) assert.equal(withSource.getById(id).name, without.getById(id).name);
});

test("adopt rebuilds every index", async () => {
  const c = await loadCatalogs(MIDI, AUDIO);
  const keep = c.songs.filter((s) => s.code === 7);   // already tagged by load()
  const fresh = { code: 9, name: "Fresh Nine", artistName: "D", langName: "", type: "VIDEO", source: "SBA", kind: "video", file: "song/9.mp4" };
  const n = c.adopt([...keep, fresh]);
  assert.equal(n, 3);
  assert.deepEqual(c.songs.map((s) => s.name), ["Sbb Seven", "Sbb Seven Again", "Fresh Nine"]);
  // the old list is gone from every index
  assert.equal(c.get(5), undefined);
  assert.equal(c.getById("midi:5 - A - Sba Five - SBA.kar"), undefined);
  assert.equal(c.bySourceCode.has("SBA:5"), false);
  assert.deepEqual(c.lookupCode("5"), []);
  // the new list is in every index
  assert.equal(c.get(7).name, "Sbb Seven");
  assert.equal(c.getById("midi:7 - Sbb Seven Again - SBB.mid").name, "Sbb Seven Again");
  assert.equal(c.getById("video:9").name, "Fresh Nine");     // untagged record → tagged with its own kind
  assert.deepEqual(c.lookupCode("7", "SBB").map((s) => s.name), ["Sbb Seven", "Sbb Seven Again"]);
  assert.deepEqual(c.lookupCode(9, "SBA").map((s) => s.name), ["Fresh Nine"]);
  assert.deepEqual(c.search("fresh").map((s) => s.name), ["Fresh Nine"]);
  // a junk list empties the catalogue instead of throwing
  assert.equal(c.adopt(null), 0);
  assert.equal(c.byId.size + c.byCode.size + c.bySourceCode.size, 0);
});

// M7 integration (the phone, plan R31): adopt can defer the code maps — most of its time on a
// 124k-song catalogue — and they are built on first use, with the same answers as an eager adopt.
test("adopt with deferCodeIndex builds the code maps on first use, with the same answers", async () => {
  const c = await loadCatalogs(MIDI, AUDIO);
  const songs = c.songs.slice();
  const eager = new Catalog(); eager.adopt(songs);
  const lazy = new Catalog(); lazy.adopt(songs, { deferCodeIndex: true });
  assert.equal(lazy.bySourceCode.size + lazy.byCode.size, 0, "nothing built yet");
  assert.equal(lazy.getById(songs[0].id), songs[0], "ids are indexed at once");
  for (const code of ["5", "7", "9", "404"]) {
    for (const src of ["all", "SBA", "SBB"]) {
      assert.deepEqual(lazy.lookupCode(code, src), eager.lookupCode(code, src), `${code}/${src}`);
    }
    assert.equal(lazy.get(code), eager.get(code));
  }
  assert.equal(lazy.bySourceCode.size, eager.bySourceCode.size, "built once, completely");
  const first = new Catalog(); first.adopt(songs, { deferCodeIndex: true });
  assert.equal(first.get("7"), eager.get("7"), "get() alone builds the maps");
  const again = new Catalog(); again.adopt(songs, { deferCodeIndex: true }); again.ensureCodeIndex(); again.ensureCodeIndex();
  assert.equal(again.lookupCode("7").length, eager.lookupCode("7").length, "ensureCodeIndex twice indexes once");
});

test("adopt does not re-tag records that have an id", () => {
  const c = new Catalog();
  const prepared = [
    // ids and haystacks as the host computed them; re-tagging would turn the second id
    // back into "midi:5" and overwrite both haystacks
    { code: 5, name: "First", source: "SBA", kind: "midi", id: "midi:5", _search: "host haystack one" },
    { code: 5, name: "Second", source: "SBA", kind: "midi", id: "midi:second.mid", _search: "host haystack two" },
    // no id yet: tagged as load() would, kind defaulting to midi, collision → name
    { code: 5, name: "Third", source: "SBC" },
  ];
  c.adopt(prepared);
  assert.equal(c.songs[0], prepared[0]);                     // same objects, not copies
  assert.equal(prepared[0].id, "midi:5");
  assert.equal(prepared[1].id, "midi:second.mid");
  assert.equal(prepared[0]._search, "host haystack one");
  assert.equal(prepared[1]._search, "host haystack two");
  assert.equal(prepared[2].kind, "midi");
  assert.equal(prepared[2].id, "midi:Third");
  assert.equal(prepared[2]._search, "third   5 sbc");
  assert.deepEqual(c.search("haystack").map((s) => s.name).sort(), ["First", "Second"]);
  assert.deepEqual(c.lookupCode(5).map((s) => s.name), ["First", "Second", "Third"]);
  assert.equal(c.getById("midi:5").name, "First");
});

test("digitsOnly accepts digits and rejects mixed text and empty", async () => {
  const { digitsOnly } = await import("../src/js/catalog.js");
  for (const t of ["0", "7", "123", "00123", " 42 ", "\t9\n", 123]) assert.equal(digitsOnly(t), true, JSON.stringify(t));
  for (const t of ["", "   ", "12a", "a12", "1 2", "-1", "1.5", "+3", "١٢٣", "１２３", null, undefined, NaN, {}]) {
    assert.equal(digitsOnly(t), false, JSON.stringify(t));
  }
});

