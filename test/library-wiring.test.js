/*
 * library-wiring.test.js — the list's rows and the song sheet (src/js/library-wiring.js, I10), driven
 * in Node: a row opens the sheet; each of the sheet's buttons on a song row and on a queue row; a
 * stale queue index never acts on the wrong song (§5.22); an artist row; and the playback state
 * staying app.js's (§5.29 rules 1 and 4 — Play now / Reserve / Play next are actions).
 *
 * The queue is the real queue.js; the list (library-ui), the sheet (song-sheet), library-view, the
 * overlays and app.js's actions are fakes that record what they were asked.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { createLibraryWiring, resolveQueueIndex, CHOOSING_ACTIONS } from "../src/js/library-wiring.js";
import { BACK_ROW } from "../src/js/library-ui.js";
import { createQueue } from "../src/js/queue.js";

const song = (id, extra = {}) => ({ id, name: `Song ${id}`, artistName: `Artist ${id}`, kind: "midi", ...extra });

function rig({ searchOpen = true, queueTab = false, favorite = false } = {}) {
  const log = [];
  const say = (s) => log.push(s);
  const queue = createQueue();
  let listCb = null, sheetCb = null;
  const list = [];
  const activeEl = { id: "row" };
  const songList = { contains: (el) => el === activeEl };
  const field = { value: "ab" };
  const doc = { activeElement: activeEl, getElementById: (id) => ({ "song-list": songList, search: field, "ov-song": { id: "ov-song" } }[id] || null) };
  const libraryView = {
    artistShown: "band-x",
    isFavorite: () => favorite,
    chooseCopy: (s) => say(`chooseCopy:${s.id}`),
    toggleFavorite: (s) => say(`favorite:${s.id}`),
    songInfo: () => null, pick: () => null,
    showArtists: (q) => { say(`showArtists:${q}`); return [{ key: "x" }, { key: "band-x" }, { key: "y" }]; },
    showArtistSongs: (k) => say(`showArtistSongs:${k}`),
  };
  const w = createLibraryWiring({
    libraryView, queue, doc,
    ui: {
      openOverlay: (id, o) => say(`open:${id}${o && o.opener ? `:${o.opener.id}` : ""}`),
      closeOverlay: (id) => say(`close:${id}`),
      isOpen: (id) => id === "search" && searchOpen,
      queueTabShown: () => queueTab,
      setStatus: (m) => say(`status:${m}`),
    },
    actions: {
      playNow: (s, by) => say(`playNow:${s.id}:${by}`),
      enqueue: (s) => say(`enqueue:${s.id}`),
      playNext: (s, by) => say(`playNext:${s.id}:${by}`),
    },
    createList: (cb) => {
      listCb = cb;
      return { getList: () => list, focusRow: (i) => say(`focusRow:${i}`), focusQueueRow: (i) => say(`focusQueueRow:${i}`) };
    },
    createSheet: (cb) => {
      sheetCb = cb;
      return { show: (s, o) => say(`show:${s.id}:${o.mode}:${o.index}:${o.length}:${o.isFavorite}`), firstButton: () => null };
    },
  });
  return { w, log, queue, list, listCb, sheetCb, libraryView, clear: () => { log.length = 0; } };
}

// --- a row opens the sheet -----------------------------------------------------------------------

test("I10: a row's tap / Enter renders the sheet FIRST, then opens it with the row as its opener", () => {
  const r = rig({ favorite: true });
  const row = { id: "row3", dataset: { index: "3" } };
  r.listCb.onActivate(song("a"), row);
  assert.deepEqual(r.log, ["show:a:library:3:0:true", "open:song:row3"]);
  r.clear();
  r.queue.add(song("q1")); r.queue.add(song("q2"));
  r.listCb.onQueueActivate(1, song("q2"), { id: "qrow" });
  assert.deepEqual(r.log, ["show:q2:queue:1:2:true", "open:song:qrow"], "a queue row: its position and the queue's length");
  assert.equal(r.sheetCb.onAction, r.w.onSheetAction, "the sheet reports to the wiring");
});

test("I10: the list's direct actions — ＋ queues (app.js's enqueue), ✕ removes, the old play path plays and closes Songs", () => {
  const r = rig();
  r.listCb.onQueue(song("a"));
  r.queue.add(song("b")); r.queue.add(song("c"));
  r.listCb.onRemoveFromQueue(0);
  r.listCb.onPlay(song("d"));
  assert.deepEqual(r.log, ["enqueue:a", "playNow:d:", "close:search"]);
  assert.deepEqual(r.queue.list.map((s) => s.id), ["c"]);
});

// --- the sheet on a song row ----------------------------------------------------------------------

test("I10: the sheet's buttons on a song row — it closes first; Reserve / Play next say so, then ask app.js", () => {
  const r = rig();
  const a = song("a");
  r.list.push(song("x"), a);
  r.w.onSheetAction("reserve", a, { mode: "library", index: 1 });
  assert.deepEqual(r.log, ["close:song", "status:Reserved: Song a", "enqueue:a", "focusRow:1"], "back on its row");
  r.clear();
  r.w.onSheetAction("next", a, { mode: "library", index: 1 });
  assert.deepEqual(r.log, ["close:song", "status:Up next: Song a", "playNext:a:", "focusRow:1"], "an explicit jump: app.js's playNext");
  r.clear();
  r.w.onSheetAction("now", a, { mode: "library", index: 1 });
  assert.deepEqual(r.log, ["close:song", "playNow:a:", "close:search"], "Play now: the panel has done its job, no refocus");
  r.clear();
  r.w.onSheetAction("favorite", a, { mode: "library", index: 1 });
  assert.deepEqual(r.log, ["close:song", "favorite:a", "focusRow:1"]);
  r.clear();
  r.w.onSheetAction("cancel", a, { mode: "library", index: 1 });
  assert.deepEqual(r.log, ["close:song", "focusRow:1"]);
});

test("I10: a copy moved to in the sheet is remembered for the four acting buttons only, before the action", () => {
  const r = rig();
  const a = song("a");
  for (const id of ["reserve", "next", "now", "favorite"]) {
    r.clear();
    r.w.onSheetAction(id, a, { mode: "library", index: 0, moved: true });
    assert.equal(r.log[1], "chooseCopy:a", `${id}: chosen right after the sheet closes, before it acts`);
  }
  r.clear();
  r.w.onSheetAction("cancel", a, { mode: "library", index: 0, moved: true });
  assert.ok(!r.log.includes("chooseCopy:a"), "Cancel chooses nothing");
  r.clear();
  r.w.onSheetAction("reserve", a, { mode: "library", index: 0 });
  assert.ok(!r.log.includes("chooseCopy:a"), "acted on as it opened: nothing recorded");
  r.clear();
  r.w.onSheetAction("now", a, { mode: "queue", index: 0, moved: true });
  assert.ok(!r.log.includes("chooseCopy:a"), "never for a queue row's sheet");
  assert.deepEqual([...CHOOSING_ACTIONS].sort(), ["favorite", "next", "now", "reserve"]);
});

test("I10: back on the row only while Songs is open and the row still holds the song", () => {
  const r = rig({ searchOpen: false });
  const a = song("a");
  r.list.push(a);
  r.w.onSheetAction("reserve", a, { mode: "library", index: 0 });
  assert.ok(!r.log.some((l) => l.startsWith("focusRow")), "the panel is closed");
  const o = rig();
  o.list.push(song("other"));
  o.w.onSheetAction("reserve", a, { mode: "library", index: 0 });
  assert.ok(!o.log.some((l) => l.startsWith("focusRow")), "a re-render moved it: overlays-dom's restore stands");
  const n = rig();
  n.w.onSheetAction("reserve", null, { mode: "library", index: 0 });
  assert.deepEqual(n.log, ["close:song"], "no song: the sheet closes, nothing else");
});

// --- the sheet on a queue row ---------------------------------------------------------------------

test("I10: on a queue row — Play now takes it out of the queue and plays it for its singer; the moves keep focus on it", () => {
  const r = rig({ queueTab: true });
  for (const [id, by] of [["a", ""], ["b", "Mia"], ["c", ""], ["d", "Kai"]]) r.queue.add(song(id), by);
  r.w.onSheetAction("now", r.queue.list[1], { mode: "queue", index: 1 });
  assert.deepEqual(r.log, ["close:song", "playNow:b:Mia", "close:search"]);
  assert.deepEqual(r.queue.list.map((s) => s.id), ["a", "c", "d"]);
  r.clear();
  r.w.onSheetAction("top", r.queue.list[2], { mode: "queue", index: 2 });
  assert.deepEqual(r.queue.list.map((s) => s.id), ["d", "a", "c"]);
  assert.deepEqual(r.log, ["close:song", "focusQueueRow:0"]);
  r.clear();
  r.w.onSheetAction("down", r.queue.list[0], { mode: "queue", index: 0 });
  r.w.onSheetAction("up", r.queue.list[2], { mode: "queue", index: 2 });
  assert.deepEqual(r.queue.list.map((s) => s.id), ["a", "c", "d"]);
  assert.deepEqual(r.log.filter((l) => l.startsWith("focus")), ["focusQueueRow:1", "focusQueueRow:1"]);
  r.clear();
  r.w.onSheetAction("remove", r.queue.list[2], { mode: "queue", index: 2 });
  assert.deepEqual(r.queue.list.map((s) => s.id), ["a", "c"]);
  assert.deepEqual(r.log, ["close:song", "focusQueueRow:1"], "the row that took its place");
  r.clear();
  r.w.onSheetAction("remove", r.queue.list[0], { mode: "queue", index: 0 });
  r.w.onSheetAction("remove", r.queue.list[0], { mode: "queue", index: 0 });
  assert.equal(r.queue.length, 0);
  assert.ok(!r.log.includes("focusQueueRow:-1"), "an emptied queue leaves focus to the re-render");
  const hidden = rig({ queueTab: false });
  hidden.queue.add(song("a")); hidden.queue.add(song("b"));
  hidden.w.onSheetAction("top", hidden.queue.list[1], { mode: "queue", index: 1 });
  assert.ok(!hidden.log.some((l) => l.startsWith("focusQueueRow")), "the Queue tab is not on screen");
});

test("I10 (§5.22): a stale queue index acts on the song's position now — or says it is gone, and does nothing", () => {
  const r = rig({ queueTab: true });
  for (const id of ["a", "b", "c"]) r.queue.add(song(id));
  const b = r.queue.list[1];
  r.queue.addFront(song("z"));                 // a phone put a song in front while the sheet was open
  r.w.onSheetAction("remove", b, { mode: "queue", index: 1 });
  assert.deepEqual(r.queue.list.map((s) => s.id), ["z", "a", "c"], "b went, not the song now at 1");
  r.clear();
  r.w.onSheetAction("now", b, { mode: "queue", index: 1 });
  assert.deepEqual(r.log, ["close:song", "status:That song is no longer in the queue"]);
  assert.deepEqual(r.queue.list.map((s) => s.id), ["z", "a", "c"]);
  r.clear();
  r.w.onSheetAction("cancel", b, { mode: "queue", index: 1 });
  assert.deepEqual(r.log, ["close:song"], "Cancel on a gone song says nothing");
  // twice queued: the nearest copy of it
  const q = createQueue();
  for (const id of ["x", "a", "y", "y", "a"]) q.add(song(id));
  assert.equal(resolveQueueIndex(q, 1, "a"), 1, "still there");
  assert.equal(resolveQueueIndex(q, 3, "a"), 4, "moved: the nearer of positions 1 and 4");
  assert.equal(resolveQueueIndex(q, 0, "gone"), -1);
});

// --- an artist row --------------------------------------------------------------------------------

test("I10: an artist row opens its songs; ← Artists goes back to the list, on the artist we came from", () => {
  const r = rig();
  r.listCb.onArtist("band-x");
  assert.deepEqual(r.log, ["showArtistSongs:band-x"]);
  r.clear();
  r.listCb.onArtist(BACK_ROW);
  assert.deepEqual(r.log, ["showArtists:ab", "focusRow:1"], "the field's text filters; focus back on that artist");
  const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
  assert.match(app, /libWiring\.openArtist\(a\.key\);/, "Enter on the artist list (app.js takeTopHit) takes the same path");
});

// --- the playback state stays app.js's ------------------------------------------------------------

test("I10 (§5.29): library-wiring.js reads and writes no playback state; app.js keeps the auto-start guard", () => {
  const src = readFileSync(new URL("../src/js/library-wiring.js", import.meta.url), "utf8");
  // the code only: no comments, and no import lines (songTitle, a name helper, comes from playback.js)
  const code = src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "").replace(/^import .*$/gm, "");
  assert.match(src, /^import \{ songTitle \} from "\.\/playback\.js";/m, "the one thing it takes from playback.js");
  for (const word of ["current", "currentBy", "media", "loadingSong", "endGuard", "advanceQueue", "playback"]) {
    assert.doesNotMatch(code, new RegExp(`\\b${word}\\b`), word);
  }
  const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
  assert.match(app, /function playNextSong\(song, by = ""\) \{\n  queue\.addFront\(song, by\);\n  if \(!current && !playback\.loadingSong\) advanceQueue\(\);\n\}/);
  assert.match(app, /playNext: \(song, by\) => playNextSong\(song, by\),/, "the sheet and the phones share it");
  assert.equal((app.match(/playNext: \(song, by\) => playNextSong\(song, by\)/g) || []).length, 2);
  assert.match(app, /enqueue: \(song\) => enqueue\(song\),/);
});
