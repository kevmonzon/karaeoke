/*
 * settings-add-songs-pack.test.js — Settings → Library → Pack my songs (song packs M8, lane C) in
 * src/js/library-settings.js, against the contract (C3 my-songs, C4 POST /api/library/pack-my-songs
 * and status.my_songs / status.pack) with a stubbed fetch — the route is tools/serve.py's.
 *
 *   1. The pure parts: what the confirm says (one pack, its name, the trash, by this computer's
 *      date), the result line (pack, songs, where the originals went; or the refusal reasons), the
 *      refusals as sentences.
 *   2. requestPackMySongs: POST {}; 202 started; 400 / 403 / 409 / no server → a sentence.
 *   3. The wiring, on a fake page: "Pack my songs (N)" only on this computer and while N > 0; it
 *      asks first (inline: Cancel focused; or the caller's confirm) and never packs without asking;
 *      the pack is followed through the status poll ("Packing your songs…", then the rebuild's
 *      words), then the result from status.pack and "Song list rebuilt." with Reload — only when
 *      the pack worked; refusals shown; the question closes with Settings or a build.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  packConfirmText, packResultText, packErrorText, localDate, requestPackMySongs, initLibrarySettings,
  PACKING_TEXT, PACK_CONFIRM_TITLE, PACK_OK_LABEL, REBUILT_TEXT, POLL_BUILDING_MS, REPORT_ROWS,
} from "../src/js/library-settings.js";

const STATUS = Object.freeze({
  ok: true, exists: true, phase: 2, built: "2026-11-29T14:02:31+08:00", files: 10, songs: 8, artists: 5,
  sources: 2, building: false, progress: null, changed: false, problems: 0, notes: 0, error: null,
  canRebuild: true, my_songs: 3, pack: null,
});
const NOW = () => new Date(2026, 10, 29, 21, 30);       // 29 Nov 2026, this computer's clock
// As tools/pack.py my_songs reports it: names relative to the data folder.
const PACKED = Object.freeze({
  ok: true, pack: "2026-11-29-my-songs.zip", songs: 3, trash: ".trash/2026-11-29/songs", error: null, reasons: [],
});

// ---------------------------------------------------------------- 1. pure parts

test("localDate: this computer's date, YYYY-MM-DD", () => {
  assert.equal(localDate(NOW()), "2026-11-29");
  assert.equal(localDate(new Date(2027, 0, 5, 0, 0)), "2027-01-05");
  assert.match(localDate(new Date("junk")), /^\d{4}-\d{2}-\d{2}$/, "a bad clock falls back to now");
});

test("packConfirmText: one pack, its name, checked, the originals to the trash, the rebuild", () => {
  const text = packConfirmText(3, "2026-11-29");
  assert.equal(text, "Pack the 3 song files in data/songs/ into one song pack, data/song_packs/2026-11-29-my-songs.zip, "
    + "checked byte for byte. The originals then move to data/.trash/2026-11-29/ (empty it yourself later) and the song "
    + "list is rebuilt. Favorites, the queue and scores keep working: the songs keep their names. If any file cannot be "
    + "packed, nothing is written or moved.");
  assert.match(packConfirmText(1, "2026-11-29"), /^Pack the 1 song file in data\/songs\//);
  assert.match(packConfirmText(1234, "d"), /^Pack the 1,234 song files/);
});

test("packResultText: the pack, its songs and the trash; or the refusal and its reasons", () => {
  assert.deepEqual(packResultText(PACKED), {
    ok: true, reasons: [],
    text: "Packed 3 songs into data/song_packs/2026-11-29-my-songs.zip. The original files are in data/.trash/2026-11-29/songs — empty it once the pack plays.",
  });
  assert.equal(packResultText({ ok: true, pack: "p.zip", songs: 1, trash: null }).text, "Packed 1 song into data/song_packs/p.zip.");
  assert.equal(packResultText({ ok: true, pack: "m-1.zip, m-2.zip", songs: 2, trash: "/srv/k/.trash/d/songs" }).text,
    "Packed 2 songs into data/song_packs/m-1.zip, data/song_packs/m-2.zip. The original files are in /srv/k/.trash/d/songs — empty it once the pack plays.",
    "every part named; an absolute path as given");
  assert.equal(packResultText({ ok: true, pack: "song_packs/p.zip", songs: 1, trash: "data/.trash/d/songs" }).text,
    "Packed 1 song into data/song_packs/p.zip. The original files are in data/.trash/d/songs — empty it once the pack plays.");
  assert.equal(packResultText({ ok: true }).text, "Packed your songs.");
  const refused = packResultText({ ok: false, pack: null, songs: 0, trash: null, error: "the pack was refused.", reasons: ["a.lrc: lyrics with no song file", "", 7, "b.wma: format not supported"] });
  assert.deepEqual(refused, {
    ok: false, text: "Couldn't pack your songs: the pack was refused. Nothing was written or moved.",
    reasons: ["a.lrc: lyrics with no song file", "b.wma: format not supported"], more: 0,
  });
  assert.equal(packResultText({ ok: false, error: "disk full", reasons: [] }).text, "Couldn't pack your songs: disk full.",
    "an error without reasons does not claim nothing moved");
  assert.equal(packResultText({ ok: false, error: "refused (nothing written, nothing moved)", reasons: ["a"] }).text,
    "Couldn't pack your songs: refused (nothing written, nothing moved).", "said once");
  const many = packResultText({ ok: false, error: null, reasons: Array.from({ length: 250 }, (_, i) => `r${i}`) });
  assert.equal(many.text, "Couldn't pack your songs. Nothing was written or moved.");
  assert.equal(many.reasons.length, REPORT_ROWS);
  assert.equal(many.more, 50);
  assert.equal(packResultText(null), null);
  assert.equal(packResultText("x"), null);
});

test("packErrorText: each refusal as a sentence", () => {
  assert.equal(packErrorText(400, "no songs to pack"), "Couldn't pack your songs: no songs to pack.");
  assert.equal(packErrorText(400, null), "There are no songs in data/songs/ to pack.");
  assert.equal(packErrorText(403, "x"), "Only the computer running Ka-Rae-oke can pack your songs.");
  assert.equal(packErrorText(409, "x"), "A rebuild or a pack is running. Pack your songs when it has finished.");
  assert.equal(packErrorText(404, null), "This server cannot pack your songs yet.");
  assert.equal(packErrorText(500, ""), "Couldn't pack your songs: HTTP 500.");
});

// ---------------------------------------------------------------- 2. requestPackMySongs

function fakeFetch(routes) {
  const calls = [];
  const fn = async (url, opts = {}) => {
    calls.push({ url, ...opts });
    let r = routes[url];
    if (typeof r === "function") r = await r(calls.length, opts);
    if (!r) throw new Error(`no route ${url}`);
    if (r instanceof Error) throw r;
    return {
      ok: r.status >= 200 && r.status < 300, status: r.status,
      json: async () => { if (r.body === undefined) throw new SyntaxError("not JSON"); return r.body; },
    };
  };
  fn.calls = calls;
  return fn;
}

test("requestPackMySongs: POSTs {}; 202 started; anything else a sentence", async () => {
  const ok = fakeFetch({ "/api/library/pack-my-songs": { status: 202, body: { ok: true, packing: true } } });
  assert.equal(await requestPackMySongs({ fetchFn: ok }), "started");
  assert.equal(ok.calls[0].method, "POST");
  assert.equal(ok.calls[0].body, "{}");
  assert.equal(ok.calls[0].headers["Content-Type"], "application/json");
  const cases = [
    [{ status: 400, body: { ok: false, error: "no songs to pack" } }, "Couldn't pack your songs: no songs to pack."],
    [{ status: 403, body: { ok: false, error: "x" } }, "Only the computer running Ka-Rae-oke can pack your songs."],
    [{ status: 409, body: { ok: false, error: "busy" } }, "A rebuild or a pack is running. Pack your songs when it has finished."],
    [{ status: 500 }, "Couldn't pack your songs: HTTP 500."],
    [new Error("offline"), "Couldn't reach the server to pack your songs."],
  ];
  for (const [reply, text] of cases) {
    await assert.rejects(requestPackMySongs({ fetchFn: fakeFetch({ "/api/library/pack-my-songs": reply }) }), { message: text });
  }
});

// ---------------------------------------------------------------- 3. the wiring

class El {
  constructor(doc, tag, id = "") {
    Object.assign(this, {
      doc, tagName: tag.toUpperCase(), id, className: "", attrs: new Map(), children: [], parentNode: null,
      ownText: "", hidden: false, disabled: false, open: false, value: "", title: "", listeners: {},
    });
  }
  get classList() {                                   // over className, as the DOM's
    const names = () => this.className.split(/\s+/).filter(Boolean);
    const set = (list) => { this.className = list.join(" "); };
    return {
      contains: (c) => names().includes(c),
      add: (c) => { if (!names().includes(c)) set([...names(), c]); },
      remove: (c) => set(names().filter((n) => n !== c)),
      toggle: (c, on) => { const has = names().includes(c); const want = on === undefined ? !has : !!on; if (want !== has) set(want ? [...names(), c] : names().filter((n) => n !== c)); return want; },
    };
  }
  get textContent() { return this.ownText + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { for (const c of this.children) c.parentNode = null; this.children = []; this.ownText = String(v); }
  get innerHTML() { throw new Error("innerHTML must not be read"); }
  set innerHTML(_) { throw new Error("innerHTML must not be used: names are text"); }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  hasAttribute(k) { return this.attrs.has(k); }
  removeAttribute(k) { this.attrs.delete(k); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  fire(type, ev = {}) { return Promise.all((this.listeners[type] || []).map((fn) => fn(ev))); }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, ref) {
    c.parentNode = this;
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    return c;
  }
  get nextSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) + 1] || null : null; }
  focus() { if (this.hidden || this.disabled) return; this.doc.activeElement = this; }   // as a browser: no focus on hidden / disabled
}

const IDS = ["settings-panel", "btn-settings", "lib-summary", "lib-changed", "lib-progress", "lib-error", "lib-rebuild",
  "lib-notices", "lib-notices-count", "lib-notices-list", "lib-add-local", "lib-add-remote", "lib-check-form",
  "lib-check-path", "lib-check-run", "lib-check-status", "lib-check-report", "lib-pack-block", "lib-pack",
  "lib-pack-confirm", "lib-pack-confirm-text", "lib-pack-go", "lib-pack-cancel", "lib-pack-result"];

function fakePage({ without = [] } = {}) {
  const doc = { activeElement: null, createElement: (tag) => new El(doc, tag) };
  const els = Object.fromEntries(IDS.filter((id) => !without.includes(id)).map((id) => [id, new El(doc, "div", id)]));
  for (const id of ["lib-add-local", "lib-add-remote", "lib-check-status", "lib-check-report", "lib-pack-block",
    "lib-pack-confirm", "lib-pack-result"]) if (els[id]) els[id].hidden = true;
  if (els["lib-check-status"]) els["lib-check-status"].className = "hint sub";          // as index.html has them
  if (els["lib-pack-result"]) els["lib-pack-result"].className = "lib-pack-result hint sub";
  doc.getElementById = (id) => els[id] || null;
  const section = new El(doc, "section");
  section.appendChild(els["lib-rebuild"]);
  return { els, doc, section };
}

function harness(statusFn, routes = {}, { without, ...opts } = {}) {
  const timers = [];
  let observed = null;
  const { els, doc, section } = fakePage({ without });
  const fetchFn = fakeFetch({ "/api/library/status": () => ({ status: 200, body: statusFn() }), ...routes });
  class Observer { constructor(cb) { this.cb = cb; } observe() { observed = this.cb; } }
  const ctl = initLibrarySettings({
    doc, fetchFn, Observer, now: NOW,
    setTimer: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    clearTimer: (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); },
    ...opts,
  });
  const panel = async (open) => {
    if (open) els["settings-panel"].classList.add("open"); else els["settings-panel"].classList.remove("open");
    observed();
    await settle(ctl);
  };
  const tick = async () => { const t = timers.shift(); t.fn(); await settle(ctl); return t.ms; };
  return { els, doc, section, ctl, timers, panel, tick, fetchFn };
}

async function settle(ctl) {
  for (let i = 0; i < 5; i++) { await ctl.refresh(); await new Promise((r) => setImmediate(r)); }
}

const packs = (h) => h.fetchFn.calls.filter((c) => c.url === "/api/library/pack-my-songs");
const resultLines = (h) => h.els["lib-pack-result"].children.map((c) => (c.tagName === "UL" ? c.children.map((li) => li.textContent) : c.textContent));

test("wiring: \"Pack my songs (N)\" on this computer while it has songs of its own", async () => {
  let status = { ...STATUS };
  const h = harness(() => status);
  await h.ctl.ready;
  assert.equal(h.els["lib-pack-block"].hidden, false);
  assert.equal(h.els["lib-pack"].textContent, "📦 Pack my songs (3)");
  assert.equal(h.els["lib-pack"].disabled, false);
  for (const [s, why] of [
    [{ ...STATUS, my_songs: 0 }, "nothing in data/songs/"],
    [{ ...STATUS, my_songs: undefined }, "an older server says nothing"],
    [{ ...STATUS, my_songs: "3" }, "not a count"],
    [{ ...STATUS, canRebuild: false }, "a phone or a TV box"],
  ]) {
    status = s;
    await h.panel(true);
    assert.equal(h.els["lib-pack-block"].hidden, true, why);
    await h.panel(false);
  }
  status = { ...STATUS, my_songs: 1234 };
  await h.panel(true);
  assert.equal(h.els["lib-pack"].textContent, "📦 Pack my songs (1,234)");
  status = { ...STATUS, building: true, progress: { phase: 1 } };
  await h.tick();
  assert.equal(h.els["lib-pack"].disabled, true, "not while a build runs");
});

test("wiring: it asks first — Cancel is focused, and Cancel packs nothing", async () => {
  const h = harness(() => ({ ...STATUS }), { "/api/library/pack-my-songs": { status: 202, body: { ok: true, packing: true } } });
  await h.ctl.ready;
  await h.els["lib-pack"].fire("click");
  assert.equal(packs(h).length, 0, "nothing sent before the answer");
  assert.equal(h.els["lib-pack-confirm"].hidden, false);
  assert.equal(h.els["lib-pack-confirm-text"].textContent, packConfirmText(3, "2026-11-29"));
  assert.equal(h.doc.activeElement, h.els["lib-pack-cancel"]);
  await h.els["lib-pack-cancel"].fire("click");
  assert.equal(h.els["lib-pack-confirm"].hidden, true);
  assert.equal(h.doc.activeElement, h.els["lib-pack"], "focus goes back to the button");
  assert.equal(packs(h).length, 0);
});

test("wiring: Pack them POSTs, follows the pack, then shows the result and \"Song list rebuilt.\"", async () => {
  let status = { ...STATUS, pack: { ok: false, error: "an old refusal", reasons: [] } };
  const h = harness(() => status, { "/api/library/pack-my-songs": { status: 202, body: { ok: true, packing: true } } });
  await h.ctl.ready;
  assert.deepEqual(resultLines(h), ["Couldn't pack your songs: an old refusal."], "the last result, from status.pack");
  await h.els["lib-pack"].fire("click");
  status = { ...STATUS, building: true, progress: { phase: 0, done: 0, total: 0, text: PACKING_TEXT } };
  await h.els["lib-pack-go"].fire("click");
  await settle(h.ctl);
  assert.equal(packs(h).length, 1);
  assert.equal(h.els["lib-pack-confirm"].hidden, true);
  assert.equal(h.els["lib-pack"].disabled, true);
  assert.equal(h.els["lib-progress"].textContent, PACKING_TEXT);
  assert.deepEqual(resultLines(h), [PACKING_TEXT], "the progress where the button was, not the old result");
  assert.equal(h.doc.activeElement, h.els["lib-pack-result"], "focus on the line that says what happens");
  assert.deepEqual(h.timers.map((t) => t.ms), [POLL_BUILDING_MS]);
  const shown = h.els["lib-pack-result"].children[0];
  await h.tick();
  assert.equal(h.els["lib-pack-result"].children[0], shown, "an unchanged line is not redrawn (no re-announcement)");
  status = { ...STATUS, building: true, progress: { phase: 2, done: 1, total: 2, text: "Grouping songs…" } };
  await h.tick();
  assert.deepEqual(resultLines(h), ["Grouping songs… 50%"], "then the rebuild's own words");
  assert.equal(h.section.children.length, 1, "no rebuilt line while it runs");
  status = { ...STATUS, my_songs: 0, built: "2026-11-29T21:31:00+08:00", pack: { ...PACKED } };
  await h.tick();
  assert.deepEqual(resultLines(h), [packResultText(PACKED).text]);
  assert.equal(h.els["lib-pack-result"].hidden, false, "the result stays after the button goes");
  assert.equal(h.els["lib-pack-block"].hidden, true, "nothing left to pack");
  assert.equal(h.els["lib-pack-result"].className, "lib-pack-result hint sub", "its own classes kept, no warn");
  const line = h.section.children[1];
  assert.equal(line.id, "lib-rebuilt");
  assert.equal(line.hidden, false);
  assert.equal(line.children[0].textContent, `${REBUILT_TEXT} `);
});

test("wiring: a refused pack lists its reasons and offers no Reload", async () => {
  let status = { ...STATUS };
  const h = harness(() => status, { "/api/library/pack-my-songs": { status: 202, body: { ok: true, packing: true } } });
  await h.ctl.ready;
  await h.els["lib-pack"].fire("click");
  status = { ...STATUS, building: true, progress: { text: PACKING_TEXT } };
  await h.els["lib-pack-go"].fire("click");
  await settle(h.ctl);
  status = { ...STATUS, pack: { ok: false, pack: null, songs: 0, trash: null, error: null,
    reasons: ["two files are named Leaves.mp3: Leaves.mp3, old/Leaves.mp3", "<b>x.lrc</b>: lyrics with no song file"] } };
  await h.tick();
  assert.deepEqual(resultLines(h), [
    "Couldn't pack your songs. Nothing was written or moved.",
    ["two files are named Leaves.mp3: Leaves.mp3, old/Leaves.mp3", "<b>x.lrc</b>: lyrics with no song file"],
  ], "reasons are text");
  assert.equal(h.els["lib-pack-result"].className, "lib-pack-result hint sub warn");
  h.els["lib-pack-result"].classList.add("filtered-out");              // Settings search hides hints
  status = { ...STATUS, pack: { ok: false, error: "x", reasons: [] } };
  await settle(h.ctl);
  assert.equal(h.els["lib-pack-result"].className, "lib-pack-result hint sub warn filtered-out", "a search's class is left alone");
  assert.equal(h.section.children.length, 1, "the pack failed: no \"Song list rebuilt.\"");
  assert.equal(h.els["lib-pack-block"].hidden, false, "the songs are still there to pack");
});

test("wiring: a refused POST says why; the next press clears it", async () => {
  let reply = { status: 409, body: { ok: false, error: "a build is running" } };
  const h = harness(() => ({ ...STATUS }), { "/api/library/pack-my-songs": () => reply });
  await h.ctl.ready;
  await h.els["lib-pack"].fire("click");
  await h.els["lib-pack-go"].fire("click");
  assert.deepEqual(resultLines(h), ["A rebuild or a pack is running. Pack your songs when it has finished."]);
  assert.equal(h.doc.activeElement, h.els["lib-pack-result"]);
  reply = { status: 400, body: { ok: false, error: "no songs to pack" } };
  await h.els["lib-pack"].fire("click");
  assert.equal(h.els["lib-pack-result"].hidden, true, "a new question: the old answer goes");
  await h.els["lib-pack-go"].fire("click");
  assert.deepEqual(resultLines(h), ["Couldn't pack your songs: no songs to pack."]);
  assert.equal(packs(h).length, 2);
});

test("wiring: the caller's confirm (overlays.confirm) asks instead, with the same words", async () => {
  const asked = [];
  let answer = false;
  const confirm = async (opts, openOpts) => { asked.push({ opts, openOpts }); return answer; };
  const h = harness(() => ({ ...STATUS }), { "/api/library/pack-my-songs": { status: 202, body: { ok: true } } }, { confirm });
  await h.ctl.ready;
  await h.els["lib-pack"].fire("click");
  assert.deepEqual(asked[0].opts, { title: PACK_CONFIRM_TITLE, text: packConfirmText(3, "2026-11-29"), okLabel: PACK_OK_LABEL });
  assert.equal(asked[0].openOpts.opener, h.els["lib-pack"], "focus comes back to the button");
  assert.equal(h.els["lib-pack-confirm"].hidden, true, "the inline question is not used");
  assert.equal(packs(h).length, 0, "Cancel: nothing sent");
  answer = true;
  await h.els["lib-pack"].fire("click");
  assert.equal(packs(h).length, 1);
  assert.equal(PACK_CONFIRM_TITLE, "Pack my songs?");
  assert.equal(PACK_OK_LABEL, "Pack them");
});

test("wiring: with no way to ask, it never packs", async () => {
  const h = harness(() => ({ ...STATUS }), { "/api/library/pack-my-songs": { status: 202, body: { ok: true } } },
    { without: ["lib-pack-confirm", "lib-pack-go"] });
  await h.ctl.ready;
  await h.els["lib-pack"].fire("click");
  assert.equal(packs(h).length, 0);
});

test("wiring: the question closes when Settings closes or a build starts", async () => {
  let status = { ...STATUS };
  const h = harness(() => status);
  await h.ctl.ready;
  await h.panel(true);
  await h.els["lib-pack"].fire("click");
  assert.equal(h.els["lib-pack-confirm"].hidden, false);
  await h.panel(false);
  assert.equal(h.els["lib-pack-confirm"].hidden, true, "a closed panel keeps no question open");
  await h.panel(true);
  await h.els["lib-pack"].fire("click");
  status = { ...STATUS, building: true, progress: { phase: 1 } };
  await h.tick();
  assert.equal(h.els["lib-pack-confirm"].hidden, true, "someone's build: the question is gone");
  await h.els["lib-pack"].fire("click");
  assert.equal(h.els["lib-pack-confirm"].hidden, true, "and the disabled button does not ask");
});
