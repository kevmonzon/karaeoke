/*
 * library-settings.test.js — Settings → Library (src/js/library-settings.js, song packs M4).
 *
 *   1. The pure parts: the summary line, the progress line, the notice counts and their order,
 *      when the gear's dot shows, when to poll again.
 *   2. The server reads: any doubt (a failed fetch, a 404 from an older server) is null, never a
 *      throw; a rebuild resolves "started" / "running" and rejects with the server's reason.
 *   3. The wiring, on a fake page: the button only when canRebuild, the hint only when changed,
 *      progress while building, the dot on the gear, polling at 2 s / 60 s / not at all.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  formatCount, plural, formatBuilt, summaryText, progressText, noticeCountText, orderNotices,
  noticeText, showsDot, nextPollMs, fetchStatus, fetchNotices, requestRebuild, initLibrarySettings,
  POLL_BUILDING_MS, POLL_OPEN_MS, NOTICES_SHOWN, CHANGED_HINT, GEAR_CHANGED_TITLE,
} from "../src/js/library-settings.js";

const BUILT = "2026-11-29T14:02:31+08:00";
const STATUS = Object.freeze({
  ok: true, exists: true, phase: 2, built: BUILT, files: 99309, songs: 51469, artists: 12895,
  sources: 4, building: false, progress: null, changed: false, problems: 3, notes: 12, error: null,
  canRebuild: true,
});

// ---------------------------------------------------------------- 1. pure parts

test("formatCount and plural", () => {
  assert.equal(formatCount(0), "0");
  assert.equal(formatCount(999), "999");
  assert.equal(formatCount(51469), "51,469");
  assert.equal(formatCount(1234567), "1,234,567");
  assert.equal(formatCount("x"), "0");
  assert.equal(plural(1, "song"), "1 song");
  assert.equal(plural(0, "song"), "0 songs");
  assert.equal(plural(99309, "file"), "99,309 files");
});

test("formatBuilt reads the server's own clock", () => {
  assert.equal(formatBuilt(BUILT), "29 Nov, 14:02");
  assert.equal(formatBuilt("2026-01-05T09:07:00Z"), "5 Jan, 09:07");
  assert.equal(formatBuilt("2026-12-31T23:59:59-05:00"), "31 Dec, 23:59", "no shift to this browser's zone");
  for (const bad of ["", null, undefined, "yesterday", "2026-13-01T00:00:00", 1764396000]) {
    assert.equal(formatBuilt(bad), "", String(bad));
  }
});

test("summaryText", () => {
  assert.equal(summaryText(STATUS), "51,469 songs · 99,309 files · 4 sources · built 29 Nov, 14:02");
  assert.equal(summaryText({ ...STATUS, phase: 1, songs: null, artists: null }),
    "99,309 files · 4 sources · built 29 Nov, 14:02", "phase 1: no songs yet");
  assert.equal(summaryText({ ...STATUS, songs: 1, files: 1, sources: 1 }), "1 song · 1 file · 1 source · built 29 Nov, 14:02");
  assert.equal(summaryText({ ...STATUS, built: null }), "51,469 songs · 99,309 files · 4 sources");
  assert.equal(summaryText({ ...STATUS, exists: false }), "No song list yet.");
  assert.equal(summaryText(null), "The song list's status could not be read.");
  assert.equal(summaryText({ ok: false }), "The song list's status could not be read.");
});

test("progressText", () => {
  assert.equal(progressText(null), "");
  assert.equal(progressText({ phase: 1, done: 500, total: 1000, text: "Reading files…" }), "Reading files…");
  assert.equal(progressText({ phase: 2, done: 40, total: 100 }), "Grouping songs… 40%");
  assert.equal(progressText({ phase: 2, done: 2, total: 3 }), "Grouping songs… 66%", "floored, never 100% early");
  assert.equal(progressText({ phase: 2, done: 9, total: 5 }), "Grouping songs… 100%");
  assert.equal(progressText({ phase: 2, done: 0, total: 0 }), "Grouping songs…");
  assert.equal(progressText({ phase: 2 }), "Grouping songs…");
});

test("progressText: Pack my songs says it is packing, then the rebuild's own words (M8)", async () => {
  const { PACKING_TEXT } = await import("../src/js/library-settings.js");
  assert.equal(PACKING_TEXT, "Packing your songs…");
  for (const phase of [0, 1, 2, null, undefined]) {
    assert.equal(progressText({ phase, done: 1, total: 3, text: PACKING_TEXT }), PACKING_TEXT, `phase ${phase}`);
  }
  assert.equal(progressText({ phase: 1, done: 0, total: 0, text: "Reading files…" }), "Reading files…");
  assert.equal(progressText({ phase: 2, done: 1, total: 4, text: "Grouping songs…" }), "Grouping songs… 25%");
  assert.equal(progressText({ phase: 1, text: "<b>anything else</b>" }), "Reading files…", "only the packing words are taken as given");
});

test("noticeCountText", () => {
  assert.equal(noticeCountText(3, 12), "3 problems · 12 notes");
  assert.equal(noticeCountText(1, 1), "1 problem · 1 note");
  assert.equal(noticeCountText(0, 2), "0 problems · 2 notes");
  assert.equal(noticeCountText(0, 0), "");
  assert.equal(noticeCountText(undefined, null), "");
});

test("orderNotices: problems first, each level in its order, at most 200", () => {
  const list = [];
  for (let i = 0; i < 150; i++) {
    list.push({ level: "note", path: `songs/n${i}`, text: "a note" });
    list.push({ level: "problem", path: `songs/p${i}`, text: "a problem" });
  }
  const shown = orderNotices([null, "x", ...list]);
  assert.equal(NOTICES_SHOWN, 200);
  assert.equal(shown.length, 200);
  assert.deepEqual(shown.slice(0, 150), list.filter((n) => n.level === "problem"));
  assert.deepEqual(shown.slice(150), list.filter((n) => n.level === "note").slice(0, 50));
  assert.deepEqual(orderNotices(list, 3).map((n) => n.path), ["songs/p0", "songs/p1", "songs/p2"]);
  assert.deepEqual(orderNotices(undefined), []);
});

test("noticeText", () => {
  assert.equal(noticeText({ level: "problem", path: "songs/Old Song - Tape.wma", text: "format not supported" }),
    "Problem · songs/Old Song - Tape.wma: format not supported");
  assert.equal(noticeText({ level: "note", path: "", text: "x" }), "Note: x");
});

test("showsDot: changed, and no build running", () => {
  assert.equal(showsDot({ ...STATUS, changed: true }), true);
  assert.equal(showsDot({ ...STATUS, changed: false }), false);
  assert.equal(showsDot({ ...STATUS, changed: true, building: true }), false, "a build is about to answer it");
  assert.equal(showsDot({ ...STATUS, changed: "yes" }), false);
  assert.equal(showsDot({ ...STATUS, ok: false, changed: true }), false);
  assert.equal(showsDot(null), false);
});

test("nextPollMs: 2 s while building, 60 s while open, else not at all", () => {
  assert.equal(POLL_BUILDING_MS, 2000);
  assert.equal(POLL_OPEN_MS, 60000);
  assert.equal(nextPollMs({ ...STATUS, building: true }, false), 2000, "keeps polling with Settings closed");
  assert.equal(nextPollMs({ ...STATUS, building: true }, true), 2000);
  assert.equal(nextPollMs(STATUS, true), 60000);
  assert.equal(nextPollMs(STATUS, false), null);
  assert.equal(nextPollMs(null, true), 60000);
  assert.equal(nextPollMs(null, false), null);
});

// ---------------------------------------------------------------- 2. server reads

/** A fetch that answers from `routes` (path → {status, body} | Error | fn) and records each call. */
function fakeFetch(routes) {
  const calls = [];
  const fn = async (url, opts = {}) => {
    calls.push({ url, ...opts });
    let r = routes[url];
    if (typeof r === "function") r = r(calls.length);
    if (!r) throw new Error(`no route ${url}`);
    if (r instanceof Error) throw r;
    return { ok: r.status >= 200 && r.status < 300, status: r.status, json: async () => r.body };
  };
  fn.calls = calls;
  return fn;
}

test("fetchStatus and fetchNotices: any doubt is null", async () => {
  const ok = fakeFetch({ "/api/library/status": { status: 200, body: STATUS } });
  assert.deepEqual(await fetchStatus({ fetchFn: ok }), STATUS);
  assert.equal(ok.calls[0].cache, "no-store");
  for (const r of [{ status: 404, body: null }, { status: 200, body: { ok: false } }, { status: 500, body: {} }, new Error("offline")]) {
    assert.equal(await fetchStatus({ fetchFn: fakeFetch({ "/api/library/status": r }) }), null);
  }
  const notices = { ok: true, total: 1, notices: [{ level: "note", path: "p", text: "t" }] };
  assert.deepEqual(await fetchNotices({ fetchFn: fakeFetch({ "/api/library/notices": { status: 200, body: notices } }) }), notices);
  assert.equal(await fetchNotices({ fetchFn: fakeFetch({ "/api/library/notices": { status: 200, body: { ok: true } } }) }), null);
  assert.equal(await fetchNotices({ fetchFn: fakeFetch({ "/api/library/notices": new Error("x") }) }), null);
});

test("requestRebuild: POSTs JSON; 202 started, 409 running, else the server's reason", async () => {
  const started = fakeFetch({ "/api/library/rebuild": { status: 202, body: { ok: true, building: true } } });
  assert.equal(await requestRebuild({ fetchFn: started }), "started");
  assert.equal(started.calls[0].method, "POST");
  assert.equal(started.calls[0].headers["Content-Type"], "application/json");
  assert.equal(await requestRebuild({ fetchFn: fakeFetch({ "/api/library/rebuild": { status: 409, body: {} } }) }), "running");
  const refused = fakeFetch({ "/api/library/rebuild": { status: 403, body: { ok: false, error: "only this computer can rebuild the song list" } } });
  await assert.rejects(requestRebuild({ fetchFn: refused }), /only this computer/);
  await assert.rejects(requestRebuild({ fetchFn: fakeFetch({ "/api/library/rebuild": { status: 404, body: null } }) }), /HTTP 404/);
});

// ---------------------------------------------------------------- 3. the wiring

function fakeEl(extra = {}) {
  const attrs = new Map();
  const listeners = {};
  const classes = new Set();
  return {
    hidden: false, disabled: false, title: "", open: false, textContent: "", className: "", children: [],
    classList: { contains: (c) => classes.has(c), add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    hasAttribute(k) { return attrs.has(k); },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    fire(type) { return Promise.all((listeners[type] || []).map((fn) => fn())); },
    appendChild(child) { this.children.push(child); return child; },
    ...extra,
  };
}

function fakePage() {
  const ids = ["settings-panel", "btn-settings", "lib-summary", "lib-changed", "lib-progress", "lib-error",
    "lib-rebuild", "lib-notices", "lib-notices-count", "lib-notices-list"];
  const els = Object.fromEntries(ids.map((id) => [id, fakeEl()]));
  els["btn-settings"].title = "Settings";
  const list = els["lib-notices-list"];
  Object.defineProperty(list, "textContent", { get: () => "", set() { list.children = []; } });
  const doc = { getElementById: (id) => els[id] || null, createElement: () => fakeEl() };
  return { els, doc };
}

/** Timers you advance by hand; Observer calls back when `panel(open)` is used. */
function harness(statusFn, routes = {}) {
  const timers = [];
  let observed = null;
  const { els, doc } = fakePage();
  const fetchFn = fakeFetch({ "/api/library/status": () => ({ status: 200, body: statusFn() }), ...routes });
  class Observer { constructor(cb) { this.cb = cb; } observe(target) { observed = this.cb; assert.equal(target, els["settings-panel"]); } }
  const ctl = initLibrarySettings({
    doc, fetchFn, Observer,
    setTimer: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    clearTimer: (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); },
  });
  const panel = async (open) => {
    if (open) els["settings-panel"].classList.add("open"); else els["settings-panel"].classList.remove("open");
    observed();
    await settle(ctl);
  };
  const tick = async () => { const t = timers.shift(); t.fn(); await settle(ctl); return t.ms; };
  return { els, ctl, timers, panel, tick, fetchFn };
}

async function settle(ctl) {
  for (let i = 0; i < 5; i++) { await ctl.refresh(); await new Promise((r) => setImmediate(r)); }
}

test("wiring: no Library section, nothing wired", () => {
  assert.equal(initLibrarySettings({ doc: { getElementById: () => null } }), null);
});

test("wiring: checks once at app start; the dot and its title when the songs changed", async () => {
  let status = { ...STATUS, changed: true };
  const h = harness(() => status);
  await h.ctl.ready;
  const gear = h.els["btn-settings"];
  assert.equal(gear.hasAttribute("data-lib-changed"), true);
  assert.equal(gear.title, GEAR_CHANGED_TITLE);
  assert.equal(h.els["lib-changed"].hidden, false);
  assert.equal(CHANGED_HINT, "Your songs changed since the last build.");
  assert.equal(h.timers.length, 0, "Settings closed and no build: no polling");
  status = { ...STATUS };
  await h.panel(true);
  assert.equal(gear.hasAttribute("data-lib-changed"), false);
  assert.equal(gear.title, "Settings", "the gear's own title comes back");
  assert.equal(h.els["lib-changed"].hidden, true);
});

test("wiring: the summary, the button only when canRebuild, the notice count", async () => {
  let status = { ...STATUS, canRebuild: false };
  const h = harness(() => status);
  await h.ctl.ready;
  assert.equal(h.els["lib-summary"].textContent, "51,469 songs · 99,309 files · 4 sources · built 29 Nov, 14:02");
  assert.equal(h.els["lib-rebuild"].hidden, true, "a phone or TV box never sees Rebuild");
  assert.equal(h.els["lib-notices"].hidden, false);
  assert.equal(h.els["lib-notices-count"].textContent, "3 problems · 12 notes");
  status = { ...STATUS, problems: 0, notes: 0 };
  await h.panel(true);
  assert.equal(h.els["lib-rebuild"].hidden, false);
  assert.equal(h.els["lib-notices"].hidden, true, "nothing to list");
});

test("wiring: polls every 60 s while Settings is open, 2 s while building, stops when closed", async () => {
  let status = { ...STATUS };
  const h = harness(() => status);
  await h.ctl.ready;
  await h.panel(true);
  assert.deepEqual(h.timers.map((t) => t.ms), [POLL_OPEN_MS]);
  status = { ...STATUS, building: true, progress: { phase: 2, done: 2, total: 5 } };
  assert.equal(await h.tick(), POLL_OPEN_MS);
  assert.deepEqual(h.timers.map((t) => t.ms), [POLL_BUILDING_MS]);
  assert.equal(h.els["lib-progress"].hidden, false);
  assert.equal(h.els["lib-progress"].textContent, "Grouping songs… 40%");
  assert.equal(h.els["lib-rebuild"].disabled, true);
  await h.panel(false);
  assert.deepEqual(h.timers.map((t) => t.ms), [POLL_BUILDING_MS], "a build is followed to its end");
  status = { ...STATUS, built: "2026-11-29T15:00:00+08:00" };
  await h.tick();
  assert.equal(h.timers.length, 0, "closed and done: no more polling");
  assert.equal(h.els["lib-progress"].hidden, true);
  assert.equal(h.els["lib-summary"].textContent, "51,469 songs · 99,309 files · 4 sources · built 29 Nov, 15:00");
});

test("wiring: Rebuild POSTs, then follows the build; a refusal is shown", async () => {
  let status = { ...STATUS };
  let reply = { status: 202, body: { ok: true, building: true } };
  const h = harness(() => status, { "/api/library/rebuild": () => reply });
  await h.ctl.ready;
  status = { ...STATUS, building: true, progress: { phase: 1, done: 0, total: 0 } };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  assert.equal(h.fetchFn.calls.filter((c) => c.url === "/api/library/rebuild").length, 1);
  assert.equal(h.els["lib-progress"].textContent, "Reading files…");
  assert.deepEqual(h.timers.map((t) => t.ms), [POLL_BUILDING_MS]);
  status = { ...STATUS, error: "disk full" };
  await h.tick();
  assert.equal(h.els["lib-error"].hidden, false);
  assert.equal(h.els["lib-error"].textContent, "The last rebuild failed: disk full");
  reply = { status: 403, body: { ok: false, error: "only this computer can rebuild the song list" } };
  status = { ...STATUS };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  assert.equal(h.els["lib-error"].textContent, "Couldn't rebuild: only this computer can rebuild the song list");
});

test("wiring: notices load when opened, as text, problems first, once per build", async () => {
  const notices = {
    ok: true, total: 203,
    notices: [{ level: "note", path: "songs/<b>x</b>.mp3", text: "n" }, { level: "problem", path: "songs/y.wma", text: "p" }],
  };
  const h = harness(() => ({ ...STATUS }), { "/api/library/notices": { status: 200, body: notices } });
  await h.ctl.ready;
  await h.panel(true);
  h.els["lib-notices"].open = true;
  await h.els["lib-notices"].fire("toggle");
  await settle(h.ctl);
  const items = h.els["lib-notices-list"].children;
  assert.deepEqual(items.map((li) => li.textContent), [
    "Problem · songs/y.wma: p", "Note · songs/<b>x</b>.mp3: n", "… and 201 more",
  ]);
  assert.equal(items[0].className, "lib-problem");
  await h.tick();
  assert.equal(h.fetchFn.calls.filter((c) => c.url === "/api/library/notices").length, 1, "same build: not read again");
});

test("wiring: a rebuild started here that finishes shows \"Song list rebuilt.\" with Reload (M5)", async () => {
  const { REBUILT_TEXT, RELOAD_LABEL } = await import("../src/js/library-settings.js");
  let status = { ...STATUS };
  let reply = { status: 409, body: { ok: false, error: "a rebuild is already running" } };
  const h = harness(() => status, { "/api/library/rebuild": () => reply });
  const section = fakeEl();
  h.els["lib-rebuild"].parentNode = section;        // the line goes beside the button
  await h.ctl.ready;
  // Someone else's build (409) finishing is not one this page started: no line.
  status = { ...STATUS, building: true };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  status = { ...STATUS };
  await h.tick();
  assert.equal(section.children.length, 0);
  // Started here (202), then a failed phase 2: the error, no line.
  reply = { status: 202, body: { ok: true, building: true } };
  status = { ...STATUS, building: true };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  status = { ...STATUS, phase: 1, error: "disk full" };
  await h.tick();
  assert.equal(section.children.length, 0);
  // Started here and finished with phase 2: the line, its text and its Reload button.
  status = { ...STATUS, building: true };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  assert.equal(section.children.length, 0, "not while it runs");
  status = { ...STATUS, built: "2026-11-29T15:00:00+08:00" };
  await h.tick();
  assert.equal(section.children.length, 1);
  const line = section.children[0];
  assert.equal(line.hidden, false);
  assert.equal(line.id, "lib-rebuilt");
  const [text, button] = line.children;
  assert.equal(`${text.textContent}${button.textContent}`, `${REBUILT_TEXT} ${RELOAD_LABEL}`);
  assert.equal(REBUILT_TEXT, "Song list rebuilt.");
  assert.equal(button.className, "reset-btn");
  const saved = Object.getOwnPropertyDescriptor(globalThis, "location");
  let reloads = 0;
  Object.defineProperty(globalThis, "location", { value: { reload: () => { reloads++; } }, configurable: true });
  try { await button.fire("click"); } finally {
    if (saved) Object.defineProperty(globalThis, "location", saved); else delete globalThis.location;
  }
  assert.equal(reloads, 1, "Reload reloads the page; nothing is re-indexed in place");
  await h.panel(true);
  assert.equal(line.hidden, false, "it stays until the next Rebuild");
  status = { ...STATUS, building: true };
  await h.els["lib-rebuild"].fire("click");
  await settle(h.ctl);
  assert.equal(line.hidden, true, "a new Rebuild hides it");
  assert.equal(section.children.length, 1, "made once");
});
