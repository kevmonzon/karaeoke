/*
 * settings-add-songs-check.test.js — Settings → Library → Add songs (song packs M8, lane C): the
 * add-songs check in src/js/library-settings.js, against the contract (C3 REPORT, C4 routes) with a
 * stubbed fetch — the routes are tools/serve.py's.
 *
 *   1. The pure parts: the summary line, the phase note, one file's lines (read → shown, joins / new
 *      song / new artist, replaces, exact copy, repairs, notes), a problem, the refusals as sentences.
 *   2. requestCheck: POST {path} as JSON; 200 → the REPORT; 400 / 403 / 409 / 404 / anything else /
 *      no server → a sentence.
 *   3. The wiring, on a fake page: shown only on this computer (else one sentence), an empty path
 *      asks for one and sends nothing, one check at a time, none while building, the report drawn
 *      as text (never markup) with the first 200 files then "… and N more", the errors, and the
 *      report's own scrolling for the D-pad (released at its edges).
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  checkSummaryText, checkPhaseText, checkFileLines, checkProblemText, checkErrorText, nameText,
  readText, listText, requestCheck, initLibrarySettings, REPORT_ROWS, NOT_HERE_TEXT, CHECK_EMPTY_TEXT,
} from "../src/js/library-settings.js";
import { setSongbooks } from "../src/js/songbooks.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

setSongbooks(SAMPLE_SONGBOOKS);

const STATUS = Object.freeze({
  ok: true, exists: true, phase: 2, built: "2026-11-29T14:02:31+08:00", files: 10, songs: 8, artists: 5,
  sources: 2, building: false, progress: null, changed: false, problems: 0, notes: 0, error: null,
  canRebuild: true, my_songs: 0, pack: null,
});

/** One file of a REPORT, as tools/pack.py add writes it (C3). */
function file(over = {}) {
  return {
    name: "Ben&Ben - Leaves.mp3", folder: "", kind: "audio", lyrics: "Ben&Ben - Leaves.lrc",
    read: { code: null, artist: "Ben&Ben", title: "Leaves", version: "", songbook: "MY" },
    shown: { title: "Leaves", artist: "Ben&Ben", version: "" },
    repairs: [], song: { title: "Leaves", artist: "Ben&Ben", version: "", copies: 2, new: false },
    artist_new: false, replaces: null, exact_copy_of: [], notes: [],
    ...over,
  };
}

function report(over = {}) {
  return {
    ok: true, source: "/home/me/new songs", phase: 2,
    summary: { files: 2, songs: 2, new_songs: 1, joins: 1, exact_copies: 0, replaces: 0, problems: 1 },
    files: [
      file(),
      file({
        name: "Jos`e Mari Chan - Christmas in Our Hearts.kar", folder: "OPM", kind: "midi", lyrics: null,
        read: { code: 42, artist: "Jos`e Mari Chan", title: "Christmas in Our Hearts", version: "", songbook: "" },
        shown: { title: "Christmas in Our Hearts", artist: "José Mari Chan", version: "" },
        repairs: ["accent: Jos`e Mari Chan → José Mari Chan"], song: { title: "Christmas in Our Hearts", artist: "José Mari Chan", version: "", copies: 1, new: true },
        artist_new: true, notes: ["also a MIDI song of its own; x.mp3 uses other lyrics"],
      }),
    ],
    problems: [{ path: "OPM/Old Song.wma", text: "format not supported" }],
    ...over,
  };
}

// ---------------------------------------------------------------- 1. pure parts

test("checkSummaryText: the counts that are not zero, and the problems either way", () => {
  assert.equal(checkSummaryText(report()), "2 files · 2 songs, 1 new · 1 joins a song you have · 1 problem");
  assert.equal(checkSummaryText({ summary: { files: 12, songs: 10, new_songs: 4, joins: 6, exact_copies: 2, replaces: 3, problems: 0 } }),
    "12 files · 10 songs, 4 new · 6 join songs you have · 2 exact copies · 3 replace files of the same name · no problems");
  assert.equal(checkSummaryText({ summary: { files: 1, songs: 1, new_songs: 0, joins: 0, exact_copies: 1, replaces: 1, problems: 2 } }),
    "1 file · 1 song · 1 exact copy · 1 replaces a file of the same name · 2 problems");
  assert.equal(checkSummaryText({ summary: { files: 1234, problems: 0 } }), "1,234 files · no problems", "no songs count: left out");
  assert.equal(checkSummaryText(null), "0 files · no problems");
  assert.equal(checkSummaryText({ summary: { files: "x", songs: -1, joins: NaN } }), "0 files · no problems");
});

test("checkPhaseText: said when the song list cannot tell which songs the files join", () => {
  assert.equal(checkPhaseText(2), "");
  assert.match(checkPhaseText(1), /^The song list is not grouped yet, so the check cannot say which songs the files join\. Let the build finish \(or Rebuild\), then check again\.$/);
  assert.equal(checkPhaseText(null), "There is no song list yet, so the check cannot say which songs the files join.");
  assert.equal(checkPhaseText(undefined), checkPhaseText(null));
});

test("nameText, readText, listText", () => {
  assert.equal(nameText({ artist: "Ben&Ben", title: "Leaves", version: "Acoustic" }), "Ben&Ben – Leaves (Acoustic)");
  assert.equal(nameText({ artist: "", title: "Leaves" }), "Leaves");
  assert.equal(nameText(null), "");
  assert.equal(readText({ code: 5973, artist: "Police", title: "Roxanne", version: "", songbook: "SBA" }), "Police – Roxanne · Songbook A",
    "no song number on screen (Rae, 2026-11-30)");
  assert.equal(readText({ code: null, artist: "Me", title: "Mine", songbook: "MY" }), "Me – Mine · My songs", "MY reads as My songs");
  assert.equal(readText({ code: 0, title: "Zero", songbook: "" }), "Zero", "not even 0");
  assert.equal(readText({ code: null, artist: "Ben&Ben", title: "Leaves (Acoustic)", version: "Acoustic", songbook: "MY" }),
    "Ben&Ben – Leaves (Acoustic) · My songs", "the file's own title already writes its version");
  assert.equal(readText({ code: null, artist: "A", title: "T", version: "Live", songbook: "" }), "A – T (Live)");
  assert.equal(listText(["a"]), "a");
  assert.equal(listText(["a", "b"]), "a and b");
  assert.equal(listText(["a", "b", "c"]), "a, b and c");
  assert.equal(listText(["a", "b", "c", "d", "e"]), "a, b, c and 2 more");
  assert.equal(listText([null, "", 3, "x"]), "x", "strings only");
  assert.equal(listText(undefined), "");
});

test("checkFileLines: the name, how it reads and shows, the song it joins, then flags, repairs, notes", () => {
  const plain = checkFileLines(file());
  assert.equal(plain.name, "Audio · Ben&Ben - Leaves.mp3 + Ben&Ben - Leaves.lrc");
  assert.deepEqual(plain.lines, [
    { kind: "read", text: "Reads as Ben&Ben – Leaves · My songs" },
    { kind: "song", text: "Joins Ben&Ben – Leaves (2 copies)" },
  ], "the shown name is the read one: no arrow");
  const repaired = checkFileLines(report().files[1]);
  assert.equal(repaired.name, "MIDI · OPM/Jos`e Mari Chan - Christmas in Our Hearts.kar");
  assert.deepEqual(repaired.lines, [
    { kind: "read", text: "Reads as Jos`e Mari Chan – Christmas in Our Hearts → shown as José Mari Chan – Christmas in Our Hearts" },
    { kind: "song", text: "New song · new artist" },
    { kind: "repair", text: "Repair: accent: Jos`e Mari Chan → José Mari Chan" },
    { kind: "note", text: "Note: also a MIDI song of its own; x.mp3 uses other lyrics" },
  ]);
  const copy = checkFileLines(file({
    replaces: "Ben&Ben - Leaves.mp3", exact_copy_of: ["a.mp3", "b.mp3", "c.mp3", "d.mp3"], song: null, artist_new: null,
  }));
  assert.deepEqual(copy.lines.map((l) => [l.kind, l.text]), [
    ["read", "Reads as Ben&Ben – Leaves · My songs"],
    ["flag", "Replaces Ben&Ben - Leaves.mp3 (the same file name)"],
    ["flag", "Exact copy of a.mp3, b.mp3, c.mp3 and 1 more"],
  ], "phase 1: no song line at all");
  assert.deepEqual(checkFileLines(file({ song: null, artist_new: true })).lines.at(-1), { kind: "song", text: "New artist" });
  assert.equal(checkFileLines(file({ song: { title: "T", artist: "A", copies: 1, new: false } })).lines[1].text, "Joins A – T (1 copy)");
  assert.equal(checkFileLines(file({ kind: "weird", folder: "a/b", lyrics: null })).name, "a/b/Ben&Ben - Leaves.mp3");
  const versioned = checkFileLines(file({
    read: { code: null, artist: "Ben&Ben", title: "Leaves (Acoustic)", version: "Acoustic", songbook: "MY" },
    shown: { title: "Leaves", artist: "Ben&Ben", version: "Acoustic" },
  }));
  assert.equal(versioned.lines[0].text, "Reads as Ben&Ben – Leaves (Acoustic) · My songs", "read and shown the same: no arrow");
  assert.deepEqual(checkFileLines(null), { name: "", lines: [] });
});

test("checkProblemText", () => {
  assert.equal(checkProblemText({ path: "OPM/Old Song.wma", text: "format not supported" }), "OPM/Old Song.wma: format not supported");
  assert.equal(checkProblemText({ path: "", text: "lyrics with no song file" }), "lyrics with no song file");
  assert.equal(checkProblemText(null), "");
});

test("checkErrorText: each refusal as a sentence", () => {
  assert.equal(checkErrorText(400, "path must be absolute."), "Couldn't check that path: path must be absolute.");
  assert.equal(checkErrorText(400, ""), "Couldn't check that path: give the full path of a folder or a .zip on this computer.");
  assert.equal(checkErrorText(403, "not this computer"), "Only the computer running Ka-Rae-oke can check files.");
  assert.equal(checkErrorText(409, null), "Another check, a rebuild or a pack is running. Check again when it has finished.");
  assert.equal(checkErrorText(404, null), "This server has no add-songs check yet.");
  assert.equal(checkErrorText(500, "boom"), "Couldn't check: boom.");
  assert.equal(checkErrorText(502, undefined), "Couldn't check: HTTP 502.");
  assert.equal(checkErrorText(400, "x".repeat(400)).length, "Couldn't check that path: .".length + 300, "a long reason is cut");
});

// ---------------------------------------------------------------- 2. requestCheck

/** A fetch that answers from `routes` (path → {status, body} | Error | fn) and records each call. */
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

test("requestCheck: POSTs {path} as JSON; 200 is the report, anything else a sentence", async () => {
  const ok = fakeFetch({ "/api/library/check": { status: 200, body: report() } });
  assert.deepEqual(await requestCheck("/home/me/new songs", { fetchFn: ok }), report());
  assert.equal(ok.calls[0].method, "POST");
  assert.equal(ok.calls[0].headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(ok.calls[0].body), { path: "/home/me/new songs" });
  const cases = [
    [{ status: 400, body: { ok: false, error: "not a folder or a .zip" } }, "Couldn't check that path: not a folder or a .zip."],
    [{ status: 403, body: { ok: false, error: "only this computer" } }, "Only the computer running Ka-Rae-oke can check files."],
    [{ status: 409, body: { ok: false, error: "busy" } }, "Another check, a rebuild or a pack is running. Check again when it has finished."],
    [{ status: 500 }, "Couldn't check: HTTP 500."],
    [{ status: 200, body: { ok: true } }, "The check's answer could not be read."],
    [{ status: 200 }, "The check's answer could not be read."],
    [new Error("offline"), "Couldn't reach the server to check."],
  ];
  for (const [reply, text] of cases) {
    await assert.rejects(requestCheck("/x", { fetchFn: fakeFetch({ "/api/library/check": reply }) }), { message: text });
  }
});

// ---------------------------------------------------------------- 3. the wiring

class El {
  constructor(doc, tag, id = "") {
    Object.assign(this, {
      doc, tagName: tag.toUpperCase(), id, className: "", attrs: new Map(), children: [], parentNode: null,
      ownText: "", hidden: false, disabled: false, open: false, value: "", title: "", listeners: {},
      scrollTop: 0, clientHeight: 0, scrollHeight: 0,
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
  insertAdjacentHTML() { throw new Error("no markup"); }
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
  focus() { this.doc.activeElement = this; }
}

const IDS = ["settings-panel", "btn-settings", "lib-summary", "lib-changed", "lib-progress", "lib-error", "lib-rebuild",
  "lib-notices", "lib-notices-count", "lib-notices-list", "lib-add-local", "lib-add-remote", "lib-check-form",
  "lib-check-path", "lib-check-run", "lib-check-status", "lib-check-report", "lib-pack-block", "lib-pack",
  "lib-pack-confirm", "lib-pack-confirm-text", "lib-pack-go", "lib-pack-cancel", "lib-pack-result"];

function fakePage() {
  const doc = { activeElement: null, createElement: (tag) => new El(doc, tag) };
  const els = Object.fromEntries(IDS.map((id) => [id, new El(doc, "div", id)]));
  for (const id of ["lib-add-local", "lib-add-remote", "lib-check-status", "lib-check-report", "lib-pack-block",
    "lib-pack-confirm", "lib-pack-result"]) els[id].hidden = true;        // as index.html has them
  if (els["lib-check-status"]) els["lib-check-status"].className = "hint sub";          // as index.html has them
  if (els["lib-pack-result"]) els["lib-pack-result"].className = "lib-pack-result hint sub";
  doc.getElementById = (id) => els[id] || null;
  const section = new El(doc, "section");
  section.appendChild(els["lib-rebuild"]);
  return { els, doc, section };
}

/** Timers you advance by hand; `routes` answer the POSTs; the status comes from statusFn(). */
function harness(statusFn, routes = {}, opts = {}) {
  const timers = [];
  let observed = null;
  const { els, doc, section } = fakePage();
  const fetchFn = fakeFetch({ "/api/library/status": () => ({ status: 200, body: statusFn() }), ...routes });
  class Observer { constructor(cb) { this.cb = cb; } observe() { observed = this.cb; } }
  const ctl = initLibrarySettings({
    doc, fetchFn, Observer,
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

const posts = (h, url = "/api/library/check") => h.fetchFn.calls.filter((c) => c.url === url);
const submit = () => { const ev = { prevented: false, preventDefault() { this.prevented = true; } }; return ev; };

/** The report as lines of text: each child's text, a list as its rows' texts. */
function reportLines(box) {
  const out = [];
  for (const c of box.children) {
    if (c.tagName === "UL") for (const li of c.children) out.push(li.children.length ? li.children.map((d) => d.textContent) : li.textContent);
    else out.push(c.textContent);
  }
  return out;
}

test("wiring: the check is offered on this computer only; elsewhere one sentence says where it works", async () => {
  let status = { ...STATUS };
  const h = harness(() => status);
  await h.ctl.ready;
  assert.equal(h.els["lib-add-local"].hidden, false);
  assert.equal(h.els["lib-add-remote"].hidden, true);
  status = { ...STATUS, canRebuild: false };
  await h.panel(true);
  assert.equal(h.els["lib-add-local"].hidden, true, "a phone or a TV box never sees the check or Pack");
  assert.equal(h.els["lib-add-remote"].hidden, false);
  assert.equal(h.els["lib-add-remote"].textContent, NOT_HERE_TEXT);
  assert.equal(NOT_HERE_TEXT, "Adding songs and packing them work only on the computer running Ka-Rae-oke.");
  // An unreadable status says nothing either way (the summary already says it could not be read).
  const off = harness(() => null, { "/api/library/status": { status: 500, body: {} } });
  await off.ctl.ready;
  assert.equal(off.els["lib-add-local"].hidden, true);
  assert.equal(off.els["lib-add-remote"].hidden, true);
});

test("wiring: an empty path asks for one and sends nothing", async () => {
  const h = harness(() => ({ ...STATUS }), { "/api/library/check": { status: 200, body: report() } });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "   ";
  const ev = submit();
  await h.els["lib-check-form"].fire("submit", ev);
  assert.equal(ev.prevented, true, "the form never navigates");
  assert.equal(posts(h).length, 0);
  assert.equal(h.els["lib-check-status"].hidden, false);
  assert.equal(h.els["lib-check-status"].textContent, CHECK_EMPTY_TEXT);
  assert.match(h.els["lib-check-status"].className, /\bwarn\b/);
});

test("wiring: Check POSTs the path, says it is checking, then draws the report as text", async () => {
  let release;
  const gate = new Promise((r) => { release = r; });
  const h = harness(() => ({ ...STATUS }), {
    "/api/library/check": async () => { await gate; return { status: 200, body: report() }; },
  });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "  /home/me/new songs  ";
  const first = h.els["lib-check-form"].fire("submit", submit());
  await new Promise((r) => setImmediate(r));
  assert.equal(h.els["lib-check-status"].textContent, "Checking /home/me/new songs… A big folder takes a few seconds.");
  assert.equal(h.els["lib-check-run"].disabled, false, "the focused button keeps the focus while it runs");
  const second = h.els["lib-check-form"].fire("submit", submit());   // a second press while it runs
  release();
  await Promise.all([first, second]);
  assert.equal(posts(h).length, 1, "one check at a time");
  assert.deepEqual(JSON.parse(posts(h)[0].body), { path: "/home/me/new songs" });
  assert.equal(h.els["lib-check-status"].hidden, true);
  const box = h.els["lib-check-report"];
  assert.equal(box.hidden, false);
  assert.deepEqual(reportLines(box), [
    "Checked /home/me/new songs",
    "2 files · 2 songs, 1 new · 1 joins a song you have · 1 problem",
    ["Audio · Ben&Ben - Leaves.mp3 + Ben&Ben - Leaves.lrc", "Reads as Ben&Ben – Leaves · My songs", "Joins Ben&Ben – Leaves (2 copies)"],
    ["MIDI · OPM/Jos`e Mari Chan - Christmas in Our Hearts.kar", "Reads as Jos`e Mari Chan – Christmas in Our Hearts → shown as José Mari Chan – Christmas in Our Hearts",
      "New song · new artist", "Repair: accent: Jos`e Mari Chan → José Mari Chan", "Note: also a MIDI song of its own; x.mp3 uses other lyrics"],
    "1 problem",
    "OPM/Old Song.wma: format not supported",
  ], "phase 2: no phase note");
  const rows = box.children.find((c) => c.className === "lib-check-files").children;
  assert.deepEqual(rows[1].children.map((d) => d.className),
    ["lib-check-name", "lib-check-read", "lib-check-song", "lib-check-repair", "lib-check-note"]);
  assert.equal(box.children.find((c) => c.className === "lib-check-problems").children[0].className, "lib-problem");
});

test("wiring: names and paths are text, never markup", async () => {
  const evil = "<img src=x onerror=alert(1)>.mp3";
  const body = report({
    source: "/tmp/<script>alert(1)</script>",
    files: [file({ name: evil, folder: "<b>f</b>", repairs: ["<i>x</i> → y"], notes: ["<u>n</u>"], exact_copy_of: ["<s>c</s>.mp3"] })],
    problems: [{ path: "<a href=javascript:x>p</a>", text: "<em>t</em>" }],
  });
  const h = harness(() => ({ ...STATUS }), { "/api/library/check": { status: 200, body } });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "/tmp/x";
  await h.els["lib-check-form"].fire("submit", submit());          // innerHTML would throw in this fake
  const text = h.els["lib-check-report"].textContent;
  for (const s of ["/tmp/<script>alert(1)</script>", "<b>f</b>/<img src=x onerror=alert(1)>.mp3", "Repair: <i>x</i> → y",
    "Note: <u>n</u>", "Exact copy of <s>c</s>.mp3", "<a href=javascript:x>p</a>: <em>t</em>"]) {
    assert.ok(text.includes(s), s);
  }
});

test("wiring: a long report lists the first 200 files and 200 problems, then how many more", async () => {
  const files = Array.from({ length: 250 }, (_, i) => file({ name: `Song ${i}.mp3` }));
  const problems = Array.from({ length: 205 }, (_, i) => ({ path: `bad ${i}.wma`, text: "format not supported" }));
  const h = harness(() => ({ ...STATUS }), {
    "/api/library/check": { status: 200, body: report({ files, problems, summary: { files: 250, problems: 205 } }) },
  });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "/big";
  await h.els["lib-check-form"].fire("submit", submit());
  assert.equal(REPORT_ROWS, 200);
  const box = h.els["lib-check-report"];
  const list = box.children.find((c) => c.className === "lib-check-files").children;
  assert.equal(list.length, 201);
  assert.equal(list[199].children[0].textContent, "Audio · Song 199.mp3 + Ben&Ben - Leaves.lrc");
  assert.equal(list[200].textContent, "… and 50 more");
  assert.equal(list[200].className, "lib-check-more");
  const bad = box.children.find((c) => c.className === "lib-check-problems").children;
  assert.equal(bad.length, 201);
  assert.equal(bad[200].textContent, "… and 5 more");
  assert.ok(box.children.some((c) => c.textContent === "205 problems"));
});

test("wiring: phase 1 says why no songs are named; a new check clears the old report", async () => {
  let reply = { status: 200, body: report({ phase: 1, files: [file({ song: null, artist_new: null })] }) };
  const h = harness(() => ({ ...STATUS, phase: 1 }), { "/api/library/check": () => reply });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "/a";
  await h.els["lib-check-form"].fire("submit", submit());
  const box = h.els["lib-check-report"];
  assert.equal(box.children[2].className, "lib-check-note");
  assert.equal(box.children[2].textContent, checkPhaseText(1));
  reply = { status: 400, body: { ok: false, error: "not a folder or a .zip" } };
  await h.els["lib-check-form"].fire("submit", submit());
  assert.equal(box.hidden, true, "a refused check leaves no old report behind");
  assert.equal(box.children.length, 0);
  assert.equal(h.els["lib-check-status"].textContent, "Couldn't check that path: not a folder or a .zip.");
  assert.match(h.els["lib-check-status"].className, /\bwarn\b/);
});

test("wiring: 403 and 409 are sentences; no check while a build runs", async () => {
  let status = { ...STATUS };
  let reply = { status: 403, body: { ok: false, error: "only this computer can add songs" } };
  const h = harness(() => status, { "/api/library/check": () => reply });
  await h.ctl.ready;
  h.els["lib-check-path"].value = "/a";
  await h.els["lib-check-form"].fire("submit", submit());
  assert.equal(h.els["lib-check-status"].textContent, "Only the computer running Ka-Rae-oke can check files.");
  reply = { status: 409, body: { ok: false, error: "a build is running" } };
  await h.els["lib-check-form"].fire("submit", submit());
  assert.equal(h.els["lib-check-status"].textContent, "Another check, a rebuild or a pack is running. Check again when it has finished.");
  status = { ...STATUS, building: true, progress: { phase: 1 } };
  await h.panel(true);
  assert.equal(h.els["lib-check-run"].disabled, true);
  await h.els["lib-check-form"].fire("submit", submit());
  assert.equal(posts(h).length, 2, "nothing sent while building");
  status = { ...STATUS };
  await h.tick();
  assert.equal(h.els["lib-check-run"].disabled, false);
});

test("wiring: the report scrolls itself on ↑ ↓ PageUp PageDown and lets the D-pad go at its edges", async () => {
  const h = harness(() => ({ ...STATUS }));
  await h.ctl.ready;
  const box = h.els["lib-check-report"];
  Object.assign(box, { clientHeight: 200, scrollHeight: 1000, scrollTop: 0 });
  const key = async (k, extra = {}) => {
    const ev = { key: k, target: box, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
    await box.fire("keydown", ev);
    return ev.defaultPrevented;
  };
  assert.equal(await key("ArrowUp"), false, "at the top: ↑ goes on to the controls above");
  assert.equal(await key("ArrowDown"), true);
  assert.equal(box.scrollTop, 50, "a quarter of the view");
  assert.equal(await key("PageDown"), true);
  assert.equal(box.scrollTop, 230);
  assert.equal(await key("ArrowDown", { shiftKey: true }), false, "a chord is not ours");
  assert.equal(await key("Enter"), false);
  assert.equal(await key("ArrowDown", { target: {} }), false, "only with the focus on the report itself");
  box.scrollTop = 800;
  assert.equal(await key("ArrowDown"), false, "at the bottom: ↓ goes on to Pack my songs");
  assert.equal(box.scrollTop, 800);
  assert.equal(await key("ArrowUp"), true);
  assert.equal(box.scrollTop, 750);
  await key("ArrowDown", { defaultPrevented: true });
  assert.equal(box.scrollTop, 750, "a key someone else took is left alone");
});
