/*
 * song-copies-reload.test.js — M7 lane A (A7): the songs arriving after boot. A TV that booted on
 * the build's first phase (one row per file) asks GET /api/library/status every few seconds until a
 * finished phase-2 list exists, then reloads it in place: the queue keeps every song in its place
 * (re-resolved by id; one whose id is gone keeps its old record), YouTube records keep resolving,
 * and the list becomes one row per song. watchForGroupedList runs on stubbed fetch and node:test's
 * mock timers. Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { Catalog } from "../src/js/catalog.js";
import { createQueue } from "../src/js/queue.js";
import {
  watchForGroupedList, reresolveInPlace, createLibraryView, songTotal,
  GROUPED_POLL_MS, GROUPED_MAX_FAILURES, GROUPED_MAX_RELOADS,
} from "../src/js/library-view.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

const flush = async (n = 4) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

/** A status endpoint whose answers the test sets; records every request. */
function statusServer(initial) {
  const server = { answer: initial, asked: [] };
  server.fetchFn = async (url, opts) => {
    server.asked.push([url, opts]);
    const a = typeof server.answer === "function" ? server.answer() : server.answer;
    if (a instanceof Error) throw a;
    if (a === "500") return { ok: false, status: 500, json: async () => ({}) };
    return { ok: true, json: async () => a };
  };
  return server;
}
const BUILDING = { ok: true, exists: true, phase: 1, building: true, error: null };
const READY = { ok: true, exists: true, phase: 2, building: false, error: null };
const STALLED = { ok: true, exists: true, phase: 1, building: false, error: "boom" };

async function tick(t, ms) { t.mock.timers.tick(ms); await flush(); }

test("polls every few seconds while the songs are building, then reloads once and stops", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = statusServer(BUILDING);
  let reloads = 0;
  const w = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => { reloads++; return true; } });
  assert.equal(GROUPED_POLL_MS, 3000);
  assert.equal(server.asked.length, 0, "the first ask waits one interval");
  await tick(t, GROUPED_POLL_MS);
  assert.equal(server.asked.length, 1);
  assert.deepEqual(server.asked[0], ["/api/library/status", { cache: "no-store" }]);
  await tick(t, GROUPED_POLL_MS - 1);
  assert.equal(server.asked.length, 1, "not before the interval");
  await tick(t, 1);
  assert.equal(server.asked.length, 2);
  server.answer = READY;
  await tick(t, GROUPED_POLL_MS);
  assert.equal(reloads, 1);
  assert.equal(await w.done, true);
  assert.equal(w.running, false);
  await tick(t, 10 * GROUPED_POLL_MS);
  assert.equal(server.asked.length, 3, "no more asking once the songs are in");
  assert.equal(reloads, 1);
});

test("no build running and no phase-2 list: nothing will write one, the watch ends", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = statusServer(STALLED);
  let reloads = 0;
  const w = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => { reloads++; return true; } });
  await tick(t, GROUPED_POLL_MS);
  assert.equal(w.running, false, "ended on the first answer");
  assert.equal(await w.done, false);
  assert.equal(reloads, 0);
  await tick(t, 5 * GROUPED_POLL_MS);
  assert.equal(server.asked.length, 1);
});

test("unreadable answers: retried, and a run of them ends the watch (no endless loop)", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let n = 0;
  const answers = () => { n++; return n % 2 ? new Error("offline") : "500"; };
  const server = statusServer(answers);
  const w = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => true });
  for (let i = 0; i < GROUPED_MAX_FAILURES - 1; i++) await tick(t, GROUPED_POLL_MS);
  assert.equal(w.running, true, `${GROUPED_MAX_FAILURES - 1} failures: still waiting`);
  await tick(t, GROUPED_POLL_MS);
  assert.equal(w.running, false, `${GROUPED_MAX_FAILURES} failures in a row end it`);
  assert.equal(await w.done, false);
  assert.equal(server.asked.length, GROUPED_MAX_FAILURES);
  await tick(t, 10 * GROUPED_POLL_MS);
  assert.equal(server.asked.length, GROUPED_MAX_FAILURES, "stopped asking");
  // { ok: false } and a non-JSON body count as unreadable too
  const odd = statusServer({ ok: false });
  const w2 = watchForGroupedList({ fetchFn: odd.fetchFn, reload: async () => true, maxFailures: 2 });
  await tick(t, GROUPED_POLL_MS);
  await tick(t, GROUPED_POLL_MS);
  assert.equal(await w2.done, false);
});

test("a readable 'still building' resets the failure count", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const seq = [new Error("x"), new Error("x"), BUILDING, new Error("x"), new Error("x"), READY];
  const server = statusServer(() => seq.shift() ?? READY);
  const w = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => true, maxFailures: 3 });
  for (let i = 0; i < 6; i++) await tick(t, GROUPED_POLL_MS);
  assert.equal(await w.done, true, "never three failures in a row");
});

test("a failed reload is tried again, at most GROUPED_MAX_RELOADS times", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = statusServer(READY);
  let reloads = 0;
  const w = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => { reloads++; if (reloads === 1) throw new Error("404"); return false; } });
  const errors = t.mock.method(console, "error", () => {});
  for (let i = 0; i < GROUPED_MAX_RELOADS + 3; i++) await tick(t, GROUPED_POLL_MS);
  assert.equal(reloads, GROUPED_MAX_RELOADS);
  assert.equal(await w.done, false);
  assert.equal(errors.mock.callCount(), 1, "the throw is logged");
  // …and one that works on the second try ends the watch with true
  let k = 0;
  const w2 = watchForGroupedList({ fetchFn: server.fetchFn, reload: async () => (++k === 2) });
  await tick(t, GROUPED_POLL_MS);
  await tick(t, GROUPED_POLL_MS);
  assert.equal(await w2.done, true);
});

test("stop() ends the watch at once, even with a request in flight", { timeout: 10000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let release;
  const fetchFn = () => new Promise((r) => { release = r; });
  let reloads = 0;
  const w = watchForGroupedList({ fetchFn, reload: async () => { reloads++; return true; } });
  await tick(t, GROUPED_POLL_MS);
  w.stop();
  release({ ok: true, json: async () => READY });
  await flush();
  assert.equal(reloads, 0, "the late answer is dropped");
  assert.equal(await w.done, false);
});

// --- re-resolving the queue -----------------------------------------------------------------------
test("reresolveInPlace: queued songs keep their place and who reserved them; a gone id keeps its record", () => {
  const q = createQueue();
  const old = ["a", "b", "gone", "a"].map((id) => ({ id, name: `old ${id}` }));
  old.forEach((s, i) => q.add(s, ["Rae", "", "Mia", "Cha"][i]));
  const fresh = { a: { id: "a", name: "new a" }, b: { id: "b", name: "new b" } };
  const n = reresolveInPlace(q.list, (id) => fresh[id]);
  assert.equal(n, 3);
  assert.deepEqual(q.list.map((s) => s.name), ["new a", "new b", "old gone", "new a"]);
  assert.deepEqual(q.listBy, ["Rae", "", "Mia", "Cha"], "attribution untouched");
  assert.equal(q.length, 4, "nothing lost");
  assert.equal(reresolveInPlace(q.list, (id) => fresh[id]), 0, "already current: nothing to do");
  assert.equal(reresolveInPlace(null, () => null), 0);
  assert.equal(reresolveInPlace([{ id: "x" }], () => { throw new Error("no"); }), 0, "a throwing resolver keeps the record");
});

// --- the whole reload, with a real catalogue ----------------------------------------------------
const FILES = [
  ["05973 - Police - Roxanne - SBA.kar", { code: 5973, name: "Roxanne", artistName: "Police", source: "SBA" }],
  ["20856 - The Police - Roxanne - SBA.kar", { code: 20856, name: "Roxanne", artistName: "The Police", source: "SBA" }],
  ["00123 - Solo - Lonely - SBA.kar", { code: 123, name: "Lonely", artistName: "Solo", source: "SBA" }],
];
function catalogDoc(phase) {
  const files = FILES.map(([filename, f], i) => ({ kind: "midi", filename, from: 0, rev: `r${i}`, langName: "", song: null, ...f }));
  const songs = [
    { key: "police/roxanne/", family: "police/roxanne", title: "Roxanne", version: "", show: "", artist: "The Police", artists: [0], featured: [], keywords: [], copies: [1, 0] },
    { key: "solo/lonely/", family: "solo/lonely", title: "Lonely", version: "", show: "", artist: "Solo", artists: [1], featured: [], keywords: [], copies: [2] },
  ];
  const artists = [{ key: "police", name: "The Police", spellings: [] }, { key: "solo", name: "Solo", spellings: [] }];
  return phase === 2 ? { format: 1, phase: 2, songbooks: { books: SAMPLE_SONGBOOKS }, files, songs, artists, sources: [], notices: [] }
    : { format: 1, phase: 1, songbooks: { books: SAMPLE_SONGBOOKS }, files, songs: null, artists: null, sources: [], notices: [] };
}
async function load(c, phase) {
  const prev = global.fetch;
  global.fetch = async () => ({ ok: true, json: async () => structuredClone(catalogDoc(phase)) });
  try { await c.load(); } finally { global.fetch = prev; }
}

test("the reload in place: one row per file becomes one row per song; the queue and YouTube records carry on", async () => {
  const c = new Catalog();
  await load(c, 1);
  let list = [];
  const renders = [];
  const lib = { renderList(rows, e, o = {}) { list = rows; renders.push({ rows, groupRows: !!o.groupRows }); }, renderRows() {}, getList: () => list, refresh() {} };
  const status = [];
  const queue = createQueue();
  const view = createLibraryView({
    catalog: c, settings: { get: () => false }, getLib: () => lib, setStatus: (m) => status.push(m),
    youtubeSupported: () => false, getQueueIds: () => queue.list.map((s) => s.id), getRecentIds: () => [],
    getRecentSongs: () => [], storage: null,
  });
  const yt = view.registerYoutube({ id: "youtube:v1", kind: "youtube", videoId: "v1", name: "YT", code: "" });
  view.renderAll();
  assert.equal(list.length, 3, "phase 1: one row per file");
  assert.equal(songTotal(c), 3);
  const playing = c.songs[0];                        // the song on stage: its record is never touched
  queue.add(c.songs[1], "Rae");
  queue.add(yt, "");
  queue.add(c.songs[2], "Mia");
  const oldRecords = queue.list.slice();

  // What app.js reloadSongList does, in its order:
  await load(c, 2);
  assert.equal(c.getById("youtube:v1"), undefined, "load() cleared the external records…");
  view.afterReload();
  assert.equal(c.getById("youtube:v1"), yt, "…afterReload registers them again");
  const n = reresolveInPlace(queue.list, (id) => c.getById(id));
  assert.equal(n, 2, "the two local songs are the new records; YouTube resolves to itself");
  assert.deepEqual(queue.list.map((s) => s.id), oldRecords.map((s) => s.id), "same songs, same order");
  assert.deepEqual(queue.listBy, ["Rae", "", "Mia"]);
  assert.ok(queue.list[0] !== oldRecords[0] && queue.list[0].group, "re-resolved: the record of the new list, with its song");
  view.rerender("");
  assert.equal(list.length, 2, "phase 2: one row per song");
  assert.equal(renders.at(-1).groupRows, true);
  assert.equal(list[0], c.songs[1], "the plays-first copy");
  assert.equal(status.at(-1), "2 songs");
  assert.equal(view.songCount(), 2);
  assert.equal(playing.group, undefined, "the playing record is the old one, untouched");
  assert.equal(view.songInfo(playing), null, "…so its sheet would show it as a copy alone");
});
