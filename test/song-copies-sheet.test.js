/*
 * song-copies-sheet.test.js — M7 lane A: the song sheet for a copy of a song (library mode with
 * songInfo): the song's header, the ranked Copies list (format, songbook + number as written,
 * length, the copy's own artist, "plays first"), the highlight and what the actions report,
 * Other versions / Also sung by re-showing the sheet in place, and the TV rules — first action
 * focused, DOM order, the 250 ms guard / held Enter / one action per show on the new buttons,
 * text only, the sheet's own scroll keeping a focused button in view. Queue mode is unchanged.
 * The fake DOM is song-sheet.test.js's, with focus and boxes. Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { createSongSheet, copyFacts, formatLength, ALSO_MAX } from "../src/js/ui/song-sheet.js";
import { setSongbooks } from "../src/js/songbooks.js";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

setSongbooks(SAMPLE_SONGBOOKS);

// --- a minimal fake DOM (song-sheet.test.js's, plus focus and boxes) ---------------------------
class El {
  constructor(doc, tag) {
    Object.assign(this, { doc, tagName: tag.toUpperCase(), className: "", attrs: new Map(),
      children: [], parentElement: null, ls: {}, ownText: "", box: null });
  }
  get textContent() { return this.ownText + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.detachAll(); this.ownText = String(v); }
  set innerHTML(_) { this.doc.htmlWrites++; throw new Error("innerHTML must not be used"); }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  hasAttribute(k) { return this.attrs.has(k); }
  detachAll() { for (const c of this.children) c.parentElement = null; this.children = []; }
  appendChild(c) { if (c.parentElement) c.parentElement.children = c.parentElement.children.filter((x) => x !== c); c.parentElement = this; this.children.push(c); return c; }
  replaceChildren(...cs) { this.detachAll(); this.ownText = ""; for (const c of cs) this.appendChild(c); }
  matches(sel) {
    if (sel[0] === "[") return this.hasAttribute(sel.slice(1, -1));
    if (sel[0] === ".") return this.className.split(/\s+/).includes(sel.slice(1));
    return this.tagName === sel.toUpperCase();
  }
  *walk() { for (const c of this.children) { yield c; yield* c.walk(); } }
  all(sel) { return [...this.walk()].filter((e) => e.matches(sel)); }
  one(sel) { return this.all(sel)[0] || null; }
  addEventListener(t, fn) { (this.ls[t] ||= []).push(fn); }
  fire(type, props = {}) {
    const ev = { type, target: this, defaultPrevented: false, preventDefault() { ev.defaultPrevented = true; }, ...props };
    for (let n = this; n; n = n.parentElement) for (const fn of n.ls[type] || []) fn(ev);
    return ev;
  }
  click() { return this.fire("click"); }
  focus() { this.doc.activeElement = this; this.fire("focusin"); }
  getBoundingClientRect() { return this.box || { top: 0, height: 0 }; }
}
function makeDoc() {
  const doc = { htmlWrites: 0, activeElement: null };
  doc.createElement = (tag) => new El(doc, tag);
  return doc;
}
// --- end of the fake DOM ------------------------------------------------------------------------

// A song with ranked copies, a family and other singers — the shape buildGroups gives.
function songWith(title, artist, copies, { version = "", i = 0 } = {}) {
  const g = { i, key: `${artist}/${title}/${version}`, title, version, artist, copies: [] };
  for (const c of copies) g.copies.push({ ...c, group: g });
  return g;
}
const ROX = songWith("Roxanne", "The Police", [
  { id: "audio:a", kind: "audio", filename: "00001 - Police - Roxanne - SBB.mp3", code: 1, source: "SBB", artistName: "Police", name: "Roxanne", length_s: 295 },
  { id: "midi:b", kind: "midi", filename: "05973 - Police - Roxanne - SBA.kar", code: 5973, source: "SBA", artistName: "Police", name: "Roxanne", length_s: 290.4 },
  { id: "midi:c", kind: "midi", filename: "20856 - The Police - Roxanne - SBA.kar", code: 20856, source: "SBA", artistName: "The Police", name: "Roxanne" },
  { id: "video:d", kind: "video", filename: "1406 - The Police - Roxanne - MIDI.mp4", code: 1406, source: "MIDI", artistName: "the police", name: "Roxanne", length_s: 285 },
]);
const ENG = songWith("Roxanne", "The Police", [{ id: "midi:e", kind: "midi", filename: "1686 - x.mid", code: 1686, source: "MIDI", artistName: "The Police", name: "Roxanne" }], { version: "Acoustic", i: 1 });
const ZERVAS = songWith("Roxanne", "Arizona Zervas", [{ id: "midi:z", kind: "midi", filename: "10713 - z.kar", code: 10713, source: "SBA", artistName: "Arizona Zervas", name: "Roxanne" }], { i: 2 });
const SOLO = songWith("Lonely", "Solo", [{ id: "midi:s", kind: "midi", filename: "00123 - s.kar", code: 123, source: "SBA", artistName: "Solo", name: "Lonely" }], { i: 3 });

function setup({ favs = new Set(), picks = new Map(), infoFor = null } = {}) {
  const doc = makeDoc();
  const el = doc.createElement("section");
  const clock = { t: 1000 };
  const calls = [];
  const info = infoFor || ((s) => {
    const g = s && s.group;
    if (!g) return null;
    const others = { [ROX.key]: { versions: [ENG], also: [ZERVAS] }, [ENG.key]: { versions: [ROX], also: [ZERVAS] },
      [ZERVAS.key]: { versions: [], also: [ROX, ENG] } }[g.key] || { versions: [], also: [] };
    return { group: g, copies: g.copies.slice(), versions: others.versions, alsoSungBy: others.also };
  });
  const sheet = createSongSheet({
    el, doc, now: () => clock.t, onAction: (...a) => calls.push(a),
    songInfo: info, pick: (g) => picks.get(g) || g.copies[0], isFavorite: (s) => favs.has(s.id),
  });
  const act = (id) => el.all("[data-act]").find((b) => b.getAttribute("data-act") === id);
  const copies = () => el.all("[data-copy]");
  const links = (cls) => (el.one(`.${cls}`) ? el.one(`.${cls}`).all("[data-song]") : []);
  const later = (ms = 300) => { clock.t += ms; };
  return { doc, el, clock, calls, sheet, act, copies, links, later };
}

// --- pure helpers -------------------------------------------------------------------------------
test("formatLength: m:ss, rounded; nothing for a missing length", () => {
  assert.equal(formatLength(295), "4:55");
  assert.equal(formatLength(290.4), "4:50");
  assert.equal(formatLength(59.6), "1:00");
  assert.equal(formatLength(3725), "62:05");
  for (const v of [undefined, null, "", 0, -3, NaN, "abc"]) assert.equal(formatLength(v), "", String(v));
});

test("copyFacts: format, songbook (never the number), length, own artist when it differs", () => {
  assert.deepEqual(copyFacts(ROX.copies[0], "The Police"), { format: "Audio", book: "Songbook B", length: "4:55", artist: "Police" });
  assert.deepEqual(copyFacts(ROX.copies[2], "The Police"), { format: "MIDI", book: "Songbook A", length: "", artist: "" });
  assert.equal(copyFacts(ROX.copies[3], "The Police").artist, "", "case aside, the same artist");
  assert.equal(copyFacts(ROX.copies[3], "The Police").format, "Video");
  assert.equal(copyFacts({ kind: "midi", code: 77, source: "" }).book, "", "no songbook: nothing — not the dial code");
  assert.equal(copyFacts({ kind: "midi", code: "", source: "MY" }).book, "My songs");
  assert.equal(copyFacts({ kind: "weird", artistName: "" }).format, "MIDI");
  assert.equal(copyFacts(null).book, "");
  assert.equal("number" in copyFacts(ROX.copies[0]), false, "no number field at all (Rae, 2026-11-30)");
});

test("copyFacts: your own songs (MY) print their songbook as \"My songs\" (M8)", () => {
  assert.equal(copyFacts({ kind: "audio", code: null, source: "MY", filename: "Ben&Ben - Leaves.mp3" }).book, "My songs");
  assert.equal(copyFacts({ kind: "midi", code: 7, source: "MY", filename: "007 - Me - Mine.mid" }).book, "My songs",
    "the filename's number is not printed");
  for (const [tag, shown] of [["SBA", "Songbook A"], ["SBB", "Songbook B"], ["SBC", "Songbook C"], ["MIDI", "MIDI"]]) {
    assert.equal(copyFacts({ kind: "midi", code: 1, source: tag, filename: "1 - A - T.mid" }).book, shown,
      `${tag}: shown as ${shown} (the table's name; a tag it lacks shows as itself)`);
  }
  assert.equal(copyFacts({ kind: "midi", code: 1, source: "my", filename: "1 - A - T.mid" }).book, "my", "only the exact tag");
  assert.equal(copyFacts({ kind: "midi", code: 1, source: "toString", filename: "1 - A - T.mid" }).book, "toString",
    "no inherited names");
});

// --- rendering ----------------------------------------------------------------------------------
test("the header is the song's; Copies are ranked with their facts and 'plays first'; DOM order", () => {
  const { el, sheet, copies } = setup();
  sheet.show(ROX.copies[0]);
  assert.equal(el.one(".sheet-title").textContent, "Roxanne");
  assert.equal(el.one(".sheet-artist").textContent, "The Police · 4 copies");
  const cs = copies();
  assert.equal(cs.length, 4);
  assert.deepEqual(cs.map((b) => b.one(".copy-book").textContent), ["Songbook B", "Songbook A", "Songbook A", "MIDI"],
    "the songbook, never the song number (Rae, 2026-11-30)");
  assert.equal(cs.some((b) => b.one(".copy-num")), false);
  assert.deepEqual(cs.map((b) => b.one(".copy-fmt").textContent), ["Audio", "MIDI", "MIDI", "Video"]);
  assert.deepEqual(cs.map((b) => b.one(".copy-len").textContent), ["4:55", "4:50", "", "4:45"]);
  assert.deepEqual(cs.map((b) => (b.one(".copy-artist") || { textContent: null }).textContent), ["Police", "Police", null, null]);
  assert.deepEqual(cs.map((b) => !!b.one(".copy-first")), [true, false, false, false], "the rank-first copy plays first");
  assert.deepEqual(cs.map((b) => b.getAttribute("aria-pressed")), ["true", "false", "false", "false"]);
  for (const b of cs) { assert.equal(b.tagName, "BUTTON"); assert.equal(b.getAttribute("type"), "button"); }
  // header · Copies · actions · Other versions · Also sung by
  assert.deepEqual(el.children.map((c) => c.className),
    ["sheet-head", "sheet-section sheet-copies", "sheet-actions", "sheet-section sheet-versions", "sheet-section sheet-also"]);
  assert.equal(sheet.firstButton(), el.one("[data-act]"));
  assert.equal(sheet.firstButton().getAttribute("data-act"), "reserve", "initial focus stays the first action");
  // Other versions: title + version; Also sung by: the artist line.
  assert.equal(el.one(".sheet-versions").one("[data-song]").textContent, "RoxanneAcoustic");
  assert.equal(el.one(".sheet-versions").one(".ver-tag").textContent, "Acoustic");
  assert.equal(el.one(".sheet-also").one("[data-song]").textContent, "Arizona Zervas");
});

test("a version's header carries its tag; a song with one copy has no Copies list", () => {
  const { el, sheet, copies } = setup();
  sheet.show(ENG.copies[0]);
  assert.equal(el.one(".sheet-title").one(".ver-tag").textContent, "Acoustic");
  assert.equal(el.one(".sheet-artist").textContent, "The Police", "one copy: no count");
  assert.equal(copies().length, 0);
  assert.equal(el.one(".sheet-copies"), null);
  sheet.show(SOLO.copies[0]);
  assert.deepEqual(el.children.map((c) => c.className), ["sheet-head", "sheet-actions"], "nothing else to show");
});

test("the highlight starts on the copy the sheet was shown with", () => {
  const { sheet, copies } = setup();
  sheet.show(ROX.copies[2]);                         // opened from a number search: the third copy
  assert.deepEqual(copies().map((b) => b.getAttribute("aria-pressed")), ["false", "false", "true", "false"]);
  assert.ok(copies()[0].one(".copy-first"), "'plays first' stays on the rank-first copy");
  assert.equal(sheet.song, ROX.copies[2]);
});

// --- the highlight and the actions --------------------------------------------------------------
test("choosing a copy moves the highlight; the actions report THAT copy with moved: true", () => {
  for (const id of ["reserve", "next", "now", "favorite"]) {
    const { calls, sheet, act, copies, later } = setup();
    sheet.show(ROX.copies[0]);
    later();
    copies()[1].click();
    assert.deepEqual(copies().map((b) => b.getAttribute("aria-pressed")), ["false", "true", "false", "false"]);
    assert.equal(calls.length, 0, "choosing a copy is not an action");
    assert.equal(sheet.song, ROX.copies[1]);
    act(id).click();
    assert.deepEqual(calls, [[id, ROX.copies[1], { mode: "library", index: -1, moved: true }]], id);
  }
});

test("a sheet acted on without moving the highlight reports no move", () => {
  const { calls, sheet, act, copies, later } = setup();
  sheet.show(ROX.copies[0], { index: 4 });
  later();
  copies()[0].click();                               // pressing the copy already highlighted
  act("reserve").click();
  assert.deepEqual(calls, [["reserve", ROX.copies[0], { mode: "library", index: 4 }]]);
});

test("the header's kind and the Favorite label follow the highlighted copy", () => {
  const { el, sheet, act, copies, later } = setup({ favs: new Set(["midi:b"]) });
  sheet.show(ROX.copies[0], { isFavorite: false });
  assert.equal(act("favorite").textContent, "★ Favorite");
  assert.equal(el.one(".kind").textContent, "🎵");
  later();
  copies()[1].click();
  assert.equal(act("favorite").textContent, "★ Remove favorite", "copy b is a favourite");
  assert.equal(el.one(".kind").textContent, "🎤");
  copies()[3].click();
  assert.equal(act("favorite").textContent, "★ Favorite");
  assert.equal(el.one(".kind").getAttribute("aria-label"), "Video");
});

// --- other songs ----------------------------------------------------------------------------------
test("Other versions / Also sung by re-show the sheet in place for that song's pick, focus on its first action", () => {
  const picks = new Map([[ZERVAS, ZERVAS.copies[0]]]);
  const { doc, el, calls, sheet, links, later } = setup({ picks });
  sheet.show(ROX.copies[1], { index: 7 });
  later();
  links("sheet-also")[0].click();
  assert.equal(calls.length, 0, "not an action: nothing is reported, the sheet stays");
  assert.equal(sheet.song, ZERVAS.copies[0]);
  assert.equal(el.one(".sheet-artist").textContent, "Arizona Zervas");
  assert.equal(doc.activeElement, sheet.firstButton(), "focus on the new sheet's first action");
  assert.equal(doc.activeElement.getAttribute("data-act"), "reserve");
  // the new show is guarded afresh, and reports the new song with the original row index
  sheet.firstButton().click();
  assert.equal(calls.length, 0, "inside the new show's 250 ms");
  later();
  sheet.firstButton().click();
  assert.deepEqual(calls, [["reserve", ZERVAS.copies[0], { mode: "library", index: 7 }]]);
});

test("Also sung by lists at most ALSO_MAX songs", () => {
  const many = Array.from({ length: 12 }, (_, k) => songWith("Stay", `Artist ${k}`, [{ id: `midi:st${k}`, kind: "midi", filename: `${k} - x.kar`, code: k, source: "SBA", name: "Stay", artistName: `Artist ${k}` }], { i: 10 + k }));
  const { el, sheet } = setup({ infoFor: (s) => ({ group: s.group, copies: s.group.copies, versions: [], alsoSungBy: many.filter((g) => g !== s.group) }) });
  sheet.show(many[0].copies[0]);
  assert.equal(ALSO_MAX, 8);
  assert.equal(el.one(".sheet-also").all("[data-song]").length, 8);
});

// --- the TV rules on the new buttons --------------------------------------------------------------
test("the 250 ms guard covers copies and other songs; one action per show disarms them too", () => {
  const { calls, sheet, act, copies, links, later } = setup();
  sheet.show(ROX.copies[0]);
  copies()[2].click();                               // the 2nd click of a double-click on the row
  links("sheet-versions")[0].click();
  assert.deepEqual(copies().map((b) => b.getAttribute("aria-pressed")), ["true", "false", "false", "false"]);
  assert.equal(sheet.song, ROX.copies[0], "no re-show inside the guard");
  later();
  act("next").click();
  copies()[2].click();                               // the sheet slides out: nothing more
  links("sheet-versions")[0].click();
  act("now").click();
  assert.deepEqual(calls.map((c) => c[0]), ["next"]);
  assert.equal(sheet.song, ROX.copies[0]);
});

test("a held Enter never presses a copy or another song", () => {
  const { sheet, copies, links, later } = setup();
  sheet.show(ROX.copies[0]);
  later(1000);
  assert.equal(copies()[1].fire("keydown", { key: "Enter", repeat: true }).defaultPrevented, true);
  assert.equal(links("sheet-also")[0].fire("keydown", { key: "Enter", repeat: true }).defaultPrevented, true);
  assert.equal(copies()[1].one(".copy-book").fire("keydown", { key: "Enter", repeat: true }).defaultPrevented, true,
    "from inside the button too");
});

test("a click on a span inside a copy button selects that copy", () => {
  const { sheet, copies, later } = setup();
  sheet.show(ROX.copies[0]);
  later();
  copies()[3].one(".copy-len").click();
  assert.equal(sheet.song, ROX.copies[3]);
});

test("queue mode is unchanged, even for a copy of a song", () => {
  const { el, calls, sheet, act, copies, later } = setup();
  sheet.show(ROX.copies[1], { mode: "queue", index: 1, length: 3 });
  assert.equal(copies().length, 0);
  assert.deepEqual(el.children.map((c) => c.className), ["sheet-head", "sheet-actions"]);
  assert.equal(el.one(".sheet-title").textContent, "Roxanne");
  assert.equal(el.one(".sheet-artist").textContent, "Police", "the copy's own artist, as before");
  later();
  act("remove").click();
  assert.deepEqual(calls, [["remove", ROX.copies[1], { mode: "queue", index: 1 }]]);
});

test("a record its song does not list is shown on its own", () => {
  const stray = { id: "midi:x", kind: "midi", name: "Stray", artistName: "Who", group: ROX };
  const { el, sheet, copies } = setup();
  sheet.show(stray);
  assert.equal(copies().length, 0);
  assert.equal(el.one(".sheet-title").textContent, "Stray");
});

test("titles, versions and artists render as text, never HTML", () => {
  const evil = '<img src=x onerror="alert(1)">';
  const g = songWith(evil, `<b>${evil}</b>`, [
    { id: "midi:1", kind: "midi", filename: "1 - a.kar", code: 1, source: "<i>SBA</i>", artistName: `<u>${evil}</u>`, name: evil },
    { id: "midi:2", kind: "midi", filename: "2 - b.kar", code: 2, source: "SBA", artistName: "x", name: evil },
  ], { version: `<s>${evil}</s>` });
  const { doc, el, sheet } = setup({ infoFor: (s) => ({ group: g, copies: g.copies, versions: [g], alsoSungBy: [g] }) });
  sheet.show(g.copies[0]);
  assert.equal(doc.htmlWrites, 0);
  assert.equal(el.one(".sheet-title").textContent, `${evil}<s>${evil}</s>`);
  assert.equal(el.one(".copy-artist").textContent, `<u>${evil}</u>`);
  assert.deepEqual(el.all("img"), []);
  assert.deepEqual(el.all("b"), []);
  assert.deepEqual(el.all("u"), []);
});

test("a focused button is kept in view by the sheet's own scroll", () => {
  const { el, sheet } = setup();
  sheet.show(ROX.copies[0]);
  el.box = { top: 100, height: 500 };
  el.clientHeight = 500;
  el.scrollTop = 0;
  const reserve = sheet.firstButton();
  reserve.box = { top: 700, height: 50 };            // below the fold under a long Copies list
  reserve.focus();
  assert.equal(el.scrollTop, 150, "scrolled just enough to show it (600 + 50 - 500)");
  const first = el.one("[data-copy]");
  first.box = { top: 40, height: 50 };               // above the top
  first.focus();
  assert.equal(el.scrollTop, 90, "scrolled up by 60");
  sheet.show(ROX.copies[0]);
  assert.equal(el.scrollTop, 0, "a new show starts at the top");
});
