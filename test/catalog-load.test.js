/*
 * catalog-load.test.js — Catalog.load() from data/song-catalog.json (song packs M5): one record per
 * file, the ids (kind + normName(filename)), the URLs with ?rev=, the duplicate-id guard, the wait
 * for a first build, and saved ids from before song packs being skipped quietly.
 * Run with:  node --test
 *
 * The documents below have the shape tools/song_catalog.py writes (format 1). fetch is stubbed.
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { Catalog, normName, resolveSongRef, keptRefs, waitForSongList, SONG_LIST_POLL_MS, SONG_LIST_WAIT_MS } from "../src/js/catalog.js";
import { createSession, SESSION_KEY } from "../src/js/session.js";
import { createLibraryView, FAVORITES_KEY } from "../src/js/library-view.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

// --- fixture ------------------------------------------------------------------------------------
const SOURCES_ROWS = [
  { path: "songs", label: "data/songs", digest: "d0" },
  { path: "song_packs/kar.zip", label: "kar.zip", digest: "d1" },
];

/** Phase 1: songs and artists null. A packed MIDI with facts, an audio song with lyrics, a video
 *  with a flag, an untagged file of data/songs/ ("MY"), and a file with no number. */
function phase1() {
  return {
    format: 1, built: "2026-11-29T14:02:31+08:00", phase: 1, sources: SOURCES_ROWS, songbooks: { books: SAMPLE_SONGBOOKS },
    files: [
      { kind: "audio", filename: "Ben&Ben - Leaves.mp3", lyrics: "Ben&Ben - Leaves.lrc", from: 0,
        rev: "1234-1700000000", lyrics_rev: "56-1700000001", code: null, name: "Leaves",
        artistName: "Ben&Ben", langName: "", source: "MY", song: null },
      { kind: "midi", filename: "05973 - Police - Roxanne - SBA.kar", from: 1, rev: "0a1b2c3d",
        code: 5973, name: "Roxanne", artistName: "Police", langName: "", source: "SBA", song: null,
        length_s: 192.5, lyric_lines: 41, health: "ok", content_hash: "abc" },
      { kind: "midi", filename: "12 - Paréng - OPM - MIDI.mid", folder: "disc1", from: 1,
        rev: "9f9f9f9f", code: 12, name: "Paréng", artistName: "", langName: "OPM", source: "MIDI",
        song: null },
      { kind: "video", filename: "Halo - Beyonce.mp4", from: 0, rev: "999-1700000002", code: null,
        name: "Halo", artistName: "Beyonce", langName: "", source: "MY", song: null, flags: ["hevc"] },
    ],
    songs: null, artists: null, notices: [],
  };
}

/** The same files after phase 2: each file points at its song. */
function phase2() {
  const doc = phase1();
  doc.phase = 2;
  doc.files.forEach((f, i) => { f.song = i; });
  doc.songs = doc.files.map((f, i) => ({ key: `k${i}`, title: f.name, copies: [i], plays_first: i }));
  doc.artists = [{ key: "police", name: "Police", spellings: ["Police"] }];
  return doc;
}

function stubFetch(map) {
  const prev = global.fetch;
  const calls = [];
  global.fetch = async (url) => {
    calls.push(String(url));
    const key = String(url);
    if (key in map) return { ok: true, status: 200, json: async () => structuredClone(map[key]) };
    return { ok: false, status: 404, json: async () => ({ ok: false }) };
  };
  return { calls, restore: () => { global.fetch = prev; } };
}

async function loaded(doc) {
  const f = stubFetch({ "/song-catalog.json": doc });
  const c = new Catalog();
  try { await c.load(); } finally { f.restore(); }
  return c;
}

/** The haystack tag() builds for the same fields (Catalog.adopt tags an untagged record). */
function tagHaystack(rec) {
  const plain = { code: rec.code, name: rec.name, artistName: rec.artistName, langName: rec.langName,
                  source: rec.source, kind: rec.kind };
  new Catalog().adopt([plain]);
  return plain._search;
}

// --- normName -------------------------------------------------------------------------------------
// Expected values were computed with the Python reference, tools/song_files.py norm_name(), e.g.
//   python3 -c 'import sys; sys.path.insert(0, "tools"); from song_files import norm_name;
//               print(ascii(norm_name("Cafe\u0001́.mp3")))'
// and are hard-coded here, so the two implementations are held to the same answers.
test("normName gives what the Python norm_name gives", () => {
  const cases = [
    ["Paré - Máhal Kita.kar", "Paré - Máhal Kita.kar"],      // NFD → NFC
    ["Paré - Máhal Kita.kar", "Paré - Máhal Kita.kar"],        // NFC stays
    ["A\u0000B\u0007C\u001fD\u007fE\u0080F\u009fG.mid", "ABCDEFG.mid"],          // C0, DEL, C1 go
    ["x\ty\nz\r.lrc", "xyz.lrc"],
    ["Cafe\u0001́.mp3", "Café.mp3"],          // the control character goes FIRST, then NFC composes
    ["각.mp4", "각.mp4"],            // Hangul jamo compose
    ["Å Song.kar", "Å Song.kar"],              // a singleton (Angstrom sign)
    ["a b​c­ d.mp3", "a b​c­ d.mp3"],   // not Cc: kept
    ["05973 - Police - Roxanne - SBA.kar", "05973 - Police - Roxanne - SBA.kar"],
  ];
  for (const [given, want] of cases) assert.equal(normName(given), want, JSON.stringify(given));
  // NFC first would leave the accent uncomposed: the order matters, and this is not it.
  assert.notEqual("Cafe\u0001́.mp3".normalize("NFC").replace(/\u0001/g, ""), "Café.mp3");
  assert.equal(normName(null), "");
  assert.equal(normName(undefined), "");
});

// --- load ---------------------------------------------------------------------------------------
test("load reads /song-catalog.json once, one record per file, in files order (phase 1)", async () => {
  const f = stubFetch({ "/song-catalog.json": phase1() });
  const c = new Catalog();
  let n;
  try { n = await c.load(); } finally { f.restore(); }
  assert.deepEqual(f.calls, ["/song-catalog.json"], "no old catalogue is asked for");
  assert.equal(n, 4);
  assert.deepEqual(c.songs.map((s) => s.filename), phase1().files.map((x) => x.filename));
  assert.equal(c.groups, null);
  assert.equal(c.artists, null);
  assert.deepEqual(c.sources, SOURCES_ROWS);
  assert.deepEqual(c.songs.map((s) => s.song), [null, null, null, null]);
});

test("record fields", async () => {
  const c = await loaded(phase1());
  const [audio, midi, nfd, video] = c.songs;
  assert.deepEqual({ ...audio, _search: undefined }, {
    code: "", name: "Leaves", artistName: "Ben&Ben", langName: "", source: "MY", kind: "audio",
    type: "AUDIO", filename: "Ben&Ben - Leaves.mp3", file: "song/Ben&Ben - Leaves.mp3",
    lyrics: "song/Ben&Ben - Leaves.lrc", rev: "1234-1700000000", lyricsRev: "56-1700000001", song: null,
    id: "audio:Ben&Ben - Leaves.mp3", _search: undefined,
  });
  assert.deepEqual({ ...midi, _search: undefined }, {
    code: 5973, name: "Roxanne", artistName: "Police", langName: "", source: "SBA", kind: "midi",
    type: "MIDI", filename: "05973 - Police - Roxanne - SBA.kar", file: "song/05973 - Police - Roxanne - SBA.kar",
    rev: "0a1b2c3d", song: null, length_s: 192.5, lyric_lines: 41, health: "ok",
    id: "midi:05973 - Police - Roxanne - SBA.kar", _search: undefined,
  });
  assert.equal("lyrics" in midi, false, "no lyrics key without a sidecar");
  assert.equal("lyricsRev" in midi, false);
  assert.equal("content_hash" in midi, false, "only the facts the app uses");
  assert.equal("folder" in nfd, false, "where a file lives is the server's business");
  assert.equal(nfd.filename, "12 - Paréng - OPM - MIDI.mid", "the filename as it is, for /song/");
  assert.equal(nfd.id, "midi:12 - Paréng - OPM - MIDI.mid", "the id from normName");
  assert.deepEqual([video.type, video.flags, video.code], ["VIDEO", ["hevc"], ""]);
  for (const s of c.songs) {
    assert.equal(s._search, tagHaystack(s), `${s.id}: the haystack tag() builds`);
    assert.equal(c.getById(s.id), s);
  }
  assert.equal(midi._search, "roxanne police  5973 sba");
  // the code index: numbers dial, a file with no number does not
  assert.equal(c.get(5973), midi);
  assert.deepEqual(c.lookupCode("12", "MIDI"), [nfd]);
  assert.equal(c.get(""), undefined);
});

test("phase 2 keeps the groups and artists, and each file's song", async () => {
  const c = await loaded(phase2());
  assert.equal(c.songs.length, 4, "still one row per file");
  assert.deepEqual(c.songs.map((s) => s.song), [0, 1, 2, 3]);
  assert.equal(c.groups.length, 4);
  assert.equal(c.groups[1].title, "Roxanne");
  assert.deepEqual(c.artists, [{ key: "police", name: "Police", spellings: ["Police"] }]);
  const one = await loaded(phase1());
  assert.deepEqual(c.songs.map((s) => s.id), one.songs.map((s) => s.id), "the ids do not change between phases");
});

test("ids are unique and none of the old shapes", async () => {
  const c = await loaded(phase2());
  const ids = c.songs.map((s) => s.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ids) {
    assert.match(id, /^(midi|video|audio):[^/]+$/, id);
    assert.equal(/^midi:\d+$/.test(id), false, "never kind:code");
  }
});

test("entries that are not usable files are skipped, as the compact list skips them", async () => {
  const doc = phase1();
  doc.files.splice(1, 0, null, "x", { kind: "karaoke", filename: "a.kar" }, { kind: "midi" },
    { kind: "midi", filename: "" }, ["midi", "b.kar"]);
  const c = await loaded(doc);
  assert.deepEqual(c.songs.map((s) => s.name), ["Leaves", "Roxanne", "Paréng", "Halo"]);
});

test("a load that fails says why: 404 (not built yet) as status, a non-catalog as an error", async () => {
  let f = stubFetch({});
  const c = new Catalog();
  try {
    await assert.rejects(c.load(), (e) => e.status === 404 && /song-catalog\.json/.test(e.message));
  } finally { f.restore(); }
  f = stubFetch({ "/song-catalog.json": [{ code: 1, name: "an old catalog.json array", file: "kar_raw/1.mid" }] });
  try { await assert.rejects(c.load(), /not a song catalog/); } finally { f.restore(); }
  assert.equal(c.songs.length, 0);
});

// --- the duplicate-id guard --------------------------------------------------------------------
test("the first record keeps an id two records share; the other stays reachable", async () => {
  // Cannot happen with a valid document (the index keeps one file per normalised name), so the
  // two spellings below are written by hand: NFC and NFD of one name, and a third copy.
  const doc = phase1();
  const base = { kind: "midi", from: 1, code: 7, artistName: "", langName: "", source: "SBA", song: null };
  doc.files = [
    { ...base, filename: "7 - Paré - SBA.kar", rev: "1", name: "First" },
    { ...base, filename: "7 - Paré - SBA.kar", rev: "2", name: "Second" },
    { ...base, filename: "7 - Paré - SBA.kar", rev: "3", name: "Third" },
  ];
  const c = await loaded(doc);
  assert.deepEqual(c.songs.map((s) => s.id), ["midi:7 - Paré - SBA.kar", "midi:7 - Paré - SBA.kar#2",
    "midi:7 - Paré - SBA.kar#3"]);
  assert.equal(c.getById("midi:7 - Paré - SBA.kar").name, "First");
  assert.equal(c.getById("midi:7 - Paré - SBA.kar#2").name, "Second");
  assert.equal(c.getById("midi:7 - Paré - SBA.kar#3").name, "Third");
  assert.deepEqual(c.lookupCode("7").map((s) => s.name), ["First", "Second", "Third"]);
});

// --- URLs ---------------------------------------------------------------------------------------
test("fileUrl and lyricsUrl: /song/<filename>?rev=<rev>, every part encoded", async () => {
  const c = await loaded(phase1());
  const [audio, midi, nfd] = c.songs;
  assert.equal(Catalog.fileUrl(audio), "/song/Ben%26Ben%20-%20Leaves.mp3?rev=1234-1700000000");
  assert.equal(Catalog.lyricsUrl(audio), "/song/Ben%26Ben%20-%20Leaves.lrc?rev=56-1700000001");
  assert.equal(Catalog.fileUrl(midi), "/song/05973%20-%20Police%20-%20Roxanne%20-%20SBA.kar?rev=0a1b2c3d");
  assert.equal(Catalog.lyricsUrl(midi), null);
  assert.equal(Catalog.fileUrl(nfd), "/song/12%20-%20Pare%CC%81ng%20-%20OPM%20-%20MIDI.mid?rev=9f9f9f9f",
    "the filename as stored (NFD here), not its id spelling");
  // a rev that needs encoding, a name with ? and #, and no rev at all
  assert.equal(Catalog.fileUrl({ file: "song/What? #1.mp3", rev: "a b/c&d" }), "/song/What%3F%20%231.mp3?rev=a%20b%2Fc%26d");
  assert.equal(Catalog.lyricsUrl({ lyrics: "song/x.lrc", lyricsRev: 42 }), "/song/x.lrc?rev=42");
  assert.equal(Catalog.fileUrl({ file: "song/x.mp3" }), "/song/x.mp3");
  assert.equal(Catalog.fileUrl({ file: "song/x.mp3", rev: "" }), "/song/x.mp3");
  assert.equal(Catalog.lyricsUrl({ lyrics: "song/x.lrc", rev: "the song's rev, not the lyrics'" }), "/song/x.lrc");
  assert.equal(Catalog.fileUrl(Catalog.makeYoutubeRecord({ videoId: "abc" })), null, "YouTube has no file");
});

test("a changed file gets a new URL, an unchanged one keeps its URL", async () => {
  const before = await loaded(phase1());
  const doc = phase1();
  doc.files[0].lyrics_rev = "57-1700000099";            // the .lrc was edited, the .mp3 was not
  const after = await loaded(doc);
  assert.equal(Catalog.fileUrl(after.songs[0]), Catalog.fileUrl(before.songs[0]));
  assert.notEqual(Catalog.lyricsUrl(after.songs[0]), Catalog.lyricsUrl(before.songs[0]));
  assert.equal(after.songs[0].id, before.songs[0].id, "the id does not follow the rev");
});

// --- saved ids from before song packs --------------------------------------------------------------
/** A localStorage stand-in. */
function memoryStorage(init = {}) {
  const m = new Map(Object.entries(init));
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); },
           removeItem: (k) => { m.delete(k); }, dump: () => Object.fromEntries(m) };
}

const OLD_IDS = ["midi:5973", "midi:kar_raw/05973 - Police - Roxanne - SBA.kar", "video:videos/Halo - Beyonce.mp4",
  "audio:audio_lyrics/Ben&Ben - Leaves.mp3", "audio:9700", "", null, 42.5, {}, ["x"]];

test("an old saved id resolves to nothing, and nothing throws", async () => {
  const c = await loaded(phase1());
  for (const ref of OLD_IDS.filter((r) => typeof r === "string" && r.includes(":"))) {
    assert.equal(resolveSongRef(c, ref), undefined, ref);
    assert.equal(c.getById(ref), undefined, ref);
  }
  for (const ref of ["", null, 42.5, {}, ["x"], undefined]) assert.equal(resolveSongRef(c, ref), undefined, String(ref));
  // the new ids resolve
  assert.equal(resolveSongRef(c, "midi:05973 - Police - Roxanne - SBA.kar").name, "Roxanne");
  // the pre-ids format (a bare dial number) still means "that number", as before
  assert.equal(resolveSongRef(c, 5973).name, "Roxanne");
});

test("a saved queue and recent list with old ids restore to the songs that still resolve", async () => {
  const c = await loaded(phase1());
  const storage = memoryStorage({
    [SESSION_KEY]: JSON.stringify({ queue: [...OLD_IDS, "audio:Ben&Ben - Leaves.mp3"],
                                    recent: [...OLD_IDS, "video:Halo - Beyonce.mp4"] }),
  });
  const session = createSession({ catalog: c, storage });
  const { queue, recent } = session.restore();
  assert.deepEqual(queue.map((s) => s.name), ["Leaves"]);
  assert.deepEqual(recent, ["video:Halo - Beyonce.mp4"]);
  assert.deepEqual(session.recentSongs().map((s) => s.name), ["Halo"]);
  // an old list alone restores to nothing (and the caller then leaves the queue alone)
  const empty = createSession({ catalog: c, storage: memoryStorage({ [SESSION_KEY]: JSON.stringify({ queue: OLD_IDS, recent: OLD_IDS }) }) });
  assert.deepEqual(empty.restore(), { recent: [], queue: [] });
});

test("old favourite ids are dropped from the Favourites list; no broken row", async () => {
  const c = await loaded(phase1());
  const storage = memoryStorage({ [FAVORITES_KEY]: JSON.stringify([...OLD_IDS, "midi:05973 - Police - Roxanne - SBA.kar"]) });
  let list = null;
  const lib = { renderList(rows) { list = rows; }, renderRows(rows) { list = rows; }, getList: () => list, refresh() {} };
  const status = [];
  const view = createLibraryView({
    catalog: c, settings: { get: () => false }, getLib: () => lib, setStatus: (m) => status.push(m),
    youtubeSupported: () => false, getQueueIds: () => [], getRecentIds: () => [], getRecentSongs: () => [],
    storage,
  });
  view.loadFavorites();
  view.showFavorites();
  assert.deepEqual(list.map((s) => s.name), ["Roxanne"]);
  assert.ok(list.every((s) => s && s.id && s.file), "every row is a real song");
  assert.equal(status.at(-1), "1 favorite");
});

// --- old ids survive a save (kept hidden, for a later carry-over) ------------------------------
/** The old ids a save keeps: the strings and numbers, not "", null, objects or arrays. */
const KEPT_OLD = OLD_IDS.filter((r) => (typeof r === "string" && r !== "") || typeof r === "number");

test("keptRefs: what does not resolve and is not being written, once each, in stored order", async () => {
  const c = await loaded(phase1());
  const roxanne = "midi:05973 - Police - Roxanne - SBA.kar";
  assert.deepEqual(keptRefs(c, [...OLD_IDS, "midi:5973", roxanne], []), KEPT_OLD);
  assert.deepEqual(keptRefs(c, ["midi:5973", "audio:9700"], ["audio:9700"]), ["midi:5973"], "already written → not twice");
  assert.deepEqual(keptRefs(c, [roxanne], []), [], "a ref that resolves but is not written was removed → gone");
  assert.deepEqual(keptRefs(null, ["midi:5973", roxanne], []), ["midi:5973", roxanne], "no list yet → keep all");
  for (const bad of [null, undefined, "midi:1", {}, 7]) assert.deepEqual(keptRefs(c, bad, []), [], String(bad));
});

test("a save keeps the old queue and recent ids hidden after the shown ones; they come back once they resolve", async () => {
  const c = await loaded(phase1());
  const leaves = "audio:Ben&Ben - Leaves.mp3";
  const halo = "video:Halo - Beyonce.mp4";
  const storage = memoryStorage({ [SESSION_KEY]: JSON.stringify({ queue: [...OLD_IDS, leaves], recent: [...OLD_IDS, halo] }) });
  const session = createSession({ catalog: c, storage });
  session.restore();
  session.push({ id: leaves });
  session.save([]);                         // the queue was emptied, a song played
  const saved = JSON.parse(storage.getItem(SESSION_KEY));
  assert.deepEqual(saved.queue, KEPT_OLD, "the shown queue song was removed; the hidden old ids stay");
  assert.deepEqual(saved.recent, [leaves, halo, ...KEPT_OLD]);
  // shown lists are unchanged by what is kept
  const again = createSession({ catalog: c, storage });
  const out = again.restore();
  assert.deepEqual(out.queue, []);
  assert.deepEqual(out.recent, [leaves, halo]);
  // a later library where an old id resolves again shows it
  const later = { get: () => undefined, getById: (id) => (id === "midi:5973" ? { id, name: "Roxanne (old)" } : c.getById(id)) };
  const back = createSession({ catalog: later, storage }).restore();
  assert.deepEqual(back.queue.map((s) => s.id), ["midi:5973"]);
  assert.deepEqual(back.recent, [leaves, halo, "midi:5973"]);
});

test("starring and un-starring keeps the old favourite ids hidden in storage", async () => {
  const c = await loaded(phase1());
  const roxanne = "midi:05973 - Police - Roxanne - SBA.kar";
  const storage = memoryStorage({ [FAVORITES_KEY]: JSON.stringify([...OLD_IDS, roxanne]) });
  const view = createLibraryView({
    catalog: c, settings: { get: () => false }, getLib: () => ({ renderList() {}, renderRows() {}, refresh() {} }),
    setStatus: () => {}, youtubeSupported: () => false, getQueueIds: () => [], getRecentIds: () => [],
    getRecentSongs: () => [], storage,
  });
  view.loadFavorites();
  const song = c.getById(roxanne);
  view.toggleFavorite(song);                // un-star the one shown favourite
  assert.deepEqual(JSON.parse(storage.getItem(FAVORITES_KEY)), KEPT_OLD);
  view.toggleFavorite(song);                // star it again
  assert.deepEqual(JSON.parse(storage.getItem(FAVORITES_KEY)), [roxanne, ...KEPT_OLD]);
});

// --- waiting for the first build ---------------------------------------------------------------
/** A clock that sleep() advances, and a status answer per call. */
function waitHarness(answers) {
  let t = 0;
  const calls = [];
  const fetchFn = async (url, opts) => {
    calls.push({ url, opts, at: t });
    const a = answers[Math.min(calls.length - 1, answers.length - 1)];
    if (a instanceof Error) throw a;
    return { ok: a.status === 200, status: a.status, json: async () => a.body };
  };
  return { calls, fetchFn, sleep: async (ms) => { t += ms; }, now: () => t };
}
const st = (body, status = 200) => ({ status, body: { ok: true, ...body } });

test("waitForSongList asks every 2 s and says yes once the list exists", async () => {
  assert.equal(SONG_LIST_POLL_MS, 2000);
  assert.equal(SONG_LIST_WAIT_MS, 120000);
  const h = waitHarness([st({ exists: false, building: true }), new TypeError("network"),
    st({}, 500), st({ exists: false, building: true }), st({ exists: true, building: true, phase: 1 })]);
  assert.equal(await waitForSongList(h), true);
  assert.deepEqual(h.calls.map((c) => c.at), [2000, 4000, 6000, 8000, 10000], "the first ask after 2 s");
  assert.ok(h.calls.every((c) => c.url === "/api/library/status" && c.opts.cache === "no-store"));
});

test("waitForSongList says no when no build runs, or after 2 minutes", async () => {
  const idle = waitHarness([st({ exists: false, building: true }), st({ exists: false, building: false, error: "disk full" })]);
  assert.equal(await waitForSongList(idle), false);
  assert.equal(idle.calls.length, 2, "nothing will write it: no point waiting");
  const slow = waitHarness([st({ exists: false, building: true })]);
  assert.equal(await waitForSongList(slow), false);
  assert.equal(slow.calls.length, 60, "120 s at one ask per 2 s");
  const down = waitHarness([new TypeError("network")]);
  assert.equal(await waitForSongList({ ...down, limitMs: 10000 }), false, "never throws");
});
