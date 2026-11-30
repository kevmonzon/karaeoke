/*
 * stage-footer.test.js — the stage footer (src/js/stage-footer.js), driven in Node.
 *
 *   1. The seek bar as a slider (I13): its time text, its keys while focused (← / → 5 s, Home / End;
 *      ↑ / ↓ and chords are not its), the pointer, the aria values (about once a second, at once on
 *      a seek), and focus leaving it when the stage goes idle.
 *   2. Its wiring: the keymap's seekBack / seekForward, the markup and the focus ring, app.js.
 *   3. The status line (I10 / I15): what it shows for a state, drawn on a change only, and every
 *      setting it reads redraws it; the − + steps and ⏭.
 *
 * The elements are small fakes that record writes and listeners; the seeks and ⏭ are the `actions`
 * app.js hands in (its guards are pinned in playback-wiring.test.js).
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  createSeekBar, createStageFooter, statusTexts, fmtClock, seekText, seekKeyStep, showsOnStatusLine,
  SEEK_STEP_SEC, SEEK_ARIA_MS, STATUS_SETTINGS, VOLUME_STEP, TEMPO_STEP, OFFSET_STEP_MS,
} from "../src/js/stage-footer.js";
import { DEFAULT_BINDINGS, SHORTCUT_ACTIONS, ACTIONS, keyToAction, resolveBindings } from "../src/js/ui/keymap.js";

const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");

// --- the rig ---------------------------------------------------------------------------------------

function fakeEl(id = "") {
  const ls = {};
  const classes = new Set();
  const el = {
    id, attrs: {}, writes: [], style: {}, widthWrites: 0, captured: null,
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) },
    setAttribute(k, v) { el.attrs[k] = String(v); el.writes.push(k); },
    getAttribute(k) { return k in el.attrs ? el.attrs[k] : null; },
    addEventListener(t, fn) { (ls[t] ||= []).push(fn); },
    getBoundingClientRect: () => ({ left: 100, width: 1000 }),
    setPointerCapture(id) { el.captured = id; },
    focus() { el.doc.activeElement = el; },
    fire(type, ev = {}) {
      let prevented = !!ev.defaultPrevented;
      const e = { type, ...ev, get defaultPrevented() { return prevented; }, preventDefault() { prevented = true; } };
      for (const fn of ls[type] || []) fn(e);
      return e;
    },
  };
  return el;
}

function rig({ canSeek = true } = {}) {
  const doc = { activeElement: null };
  const el = fakeEl("seek-track");
  const stage = fakeEl("stage");
  el.doc = doc; stage.doc = doc;
  doc.getElementById = (id) => ({ "seek-track": el, stage }[id] || null);
  const bar = { style: {} };
  let width = "";
  let widthWrites = 0;
  Object.defineProperty(bar.style, "width", { get: () => width, set: (v) => { width = v; widthWrites++; } });
  const calls = [];
  const st = { canSeek, now: 0 };
  const sb = createSeekBar({
    el, bar, doc, now: () => st.now,
    actions: {
      canSeek: () => st.canSeek,
      seekBy: (s) => calls.push(["by", s]),
      seekFraction: (f) => calls.push(["fraction", f]),
    },
  });
  sb.wire();
  return { sb, el, bar, stage, doc, calls, st, get width() { return width; }, get widthWrites() { return widthWrites; } };
}

// --- 1. the seek bar as a slider ---------------------------------------------------------------------

test("I13: the slider's time text — 1:23 of 4:05; hours; nothing known is 0:00", () => {
  assert.equal(fmtClock(83), "1:23");
  assert.equal(fmtClock(83.99), "1:23", "whole seconds, never rounded up past the position");
  assert.equal(fmtClock(5), "0:05");
  assert.equal(fmtClock(3723), "1:02:03");
  for (const bad of [-4, NaN, undefined, null, Infinity]) assert.equal(fmtClock(bad), "0:00", String(bad));
  assert.equal(seekText(83, 245), "1:23 of 4:05");
  assert.equal(seekText(12, 0), "0:12", "the length is not known yet: the position alone");
  assert.equal(seekText(12, NaN), "0:12");
});

test("I13: its keys — ← / → step, Home / End jump; ↑ / ↓, other keys and chords are not its", () => {
  assert.equal(seekKeyStep({ key: "ArrowLeft" }), -1);
  assert.equal(seekKeyStep({ key: "ArrowRight" }), 1);
  assert.equal(seekKeyStep({ key: "Home" }), "start");
  assert.equal(seekKeyStep({ key: "End" }), "end");
  for (const key of ["ArrowUp", "ArrowDown", "Enter", " ", "Escape", "j", "PageUp"]) assert.equal(seekKeyStep({ key }), null, key);
  for (const mod of ["altKey", "ctrlKey", "metaKey"]) assert.equal(seekKeyStep({ key: "ArrowLeft", [mod]: true }), null, `${mod}: the browser's`);
  assert.equal(seekKeyStep(null), null);
  assert.equal(SEEK_STEP_SEC, 5);
});

test("I13: focused, ← / → seek 5 s and Home / End the start / the end — prevented, so the D-pad stays on it", () => {
  const r = rig();
  const left = r.el.fire("keydown", { key: "ArrowLeft" });
  const right = r.el.fire("keydown", { key: "ArrowRight" });
  const home = r.el.fire("keydown", { key: "Home" });
  const end = r.el.fire("keydown", { key: "End" });
  assert.deepEqual(r.calls, [["by", -5], ["by", 5], ["fraction", 0], ["fraction", 1]]);
  for (const e of [left, right, home, end]) assert.equal(e.defaultPrevented, true, `${e.key}: the router never sees it`);
  // Even with nothing to seek (the hand-off, a load): still the slider's key — focus must not jump off.
  r.st.canSeek = false;
  assert.equal(r.el.fire("keydown", { key: "ArrowLeft" }).defaultPrevented, true);
});

test("I13: ↑ / ↓ go through to spatial navigation; a chord, a prevented key or an IME key is left alone", () => {
  const r = rig();
  for (const key of ["ArrowUp", "ArrowDown", "Enter", " "]) {
    assert.equal(r.el.fire("keydown", { key }).defaultPrevented, false, key);
  }
  assert.equal(r.el.fire("keydown", { key: "ArrowLeft", altKey: true }).defaultPrevented, false, "Alt+← is the browser's Back");
  r.el.fire("keydown", { key: "ArrowLeft", defaultPrevented: true });
  r.el.fire("keydown", { key: "ArrowRight", isComposing: true });
  assert.deepEqual(r.calls, []);
});

test("I13: a press seeks to where it lands and a drag follows; nothing while it cannot seek", () => {
  const r = rig({ canSeek: false });
  r.el.fire("pointerdown", { clientX: 600, pointerId: 3 });
  r.el.fire("pointermove", { clientX: 700 });
  assert.deepEqual(r.calls, [], "the hand-off / a load: no seek, no drag");
  assert.equal(r.sb.dragging, false);
  r.st.canSeek = true;
  r.el.fire("pointerdown", { clientX: 600, pointerId: 3 });
  assert.equal(r.sb.dragging, true);
  assert.equal(r.el.classList.contains("dragging"), true);
  assert.equal(r.el.captured, 3);
  r.el.fire("pointermove", { clientX: 1300 });   // past the right edge: clamped
  r.el.fire("pointerup", {});
  r.el.fire("pointermove", { clientX: 200 });    // after the release: nothing
  assert.deepEqual(r.calls, [["fraction", 0.5], ["fraction", 1]]);
  assert.equal(r.el.classList.contains("dragging"), false);
});

test("I13: aria-valuenow / -valuetext follow the song about once a second, at once on a seek; the width only when it changed", () => {
  const r = rig();
  r.sb.show(10, 245);
  assert.deepEqual([r.el.attrs["aria-valuemax"], r.el.attrs["aria-valuenow"], r.el.attrs["aria-valuetext"]], ["245", "10", "0:10 of 4:05"]);
  assert.equal(r.width, "4.08%");
  const writes = r.el.writes.length;
  // Most of a second of frames at 1.5× tempo: the song's clock passes 11 s inside it, and still no write.
  for (let i = 1; i < 60; i++) { r.st.now = i * 16; r.sb.show(10 + i * 0.024, 245); }
  assert.equal(r.el.writes.length, writes, "no aria write inside the second");
  r.st.now = SEEK_ARIA_MS;
  r.sb.show(11.5, 245);
  assert.equal(r.el.attrs["aria-valuenow"], "11");
  assert.equal(r.el.attrs["aria-valuetext"], "0:11 of 4:05");
  assert.deepEqual(r.el.writes.slice(writes), ["aria-valuenow", "aria-valuetext"], "only what changed (the max did not)");
  // A seek says where it went at once.
  r.st.now += 10;
  r.sb.show(200, 245, { force: true });
  assert.equal(r.el.attrs["aria-valuetext"], "3:20 of 4:05");
  // Paused: the same position frame after frame writes nothing at all.
  const w = r.widthWrites, a = r.el.writes.length;
  for (let i = 0; i < 120; i++) { r.st.now += 16; r.sb.show(200, 245); }
  assert.equal(r.widthWrites, w, "the width is written only when it changes");
  assert.equal(r.el.writes.length, a);
});

test("I13: valuenow stays inside 0…valuemax; with no length yet both are 0 and the text has the position", () => {
  const r = rig();
  r.sb.show(12, 0, { force: true });
  assert.deepEqual([r.el.attrs["aria-valuemax"], r.el.attrs["aria-valuenow"], r.el.attrs["aria-valuetext"]], ["0", "0", "0:12"]);
  assert.equal(r.width, "", "no length: the bar is not drawn");
  r.sb.show(250, 245, { force: true });
  assert.equal(r.el.attrs["aria-valuenow"], "245");
  assert.equal(r.width, "100.00%");
});

test("I13: the stage cleared → back to 0; idle → focus on the slider goes to #stage (never <body>)", () => {
  const r = rig();
  r.sb.show(100, 200, { force: true });
  r.sb.clear();
  assert.equal(r.width, "0%");
  assert.deepEqual([r.el.attrs["aria-valuemax"], r.el.attrs["aria-valuenow"], r.el.attrs["aria-valuetext"]], ["0", "0", "0:00"]);
  r.doc.activeElement = { id: "toggle-lib" };
  r.sb.leave();
  assert.equal(r.doc.activeElement.id, "toggle-lib", "focus elsewhere is left alone");
  r.doc.activeElement = r.el;
  r.sb.leave();
  assert.equal(r.doc.activeElement, r.stage);
});

// --- 2. its wiring (keymap, markup, CSS, app.js — app.js is pinned by its text) ----------------------

test("I13: seekBack / seekForward are rebindable Playback shortcuts; j / l, ⏪ / ⏩ and the pad's right stick sideways", () => {
  for (const id of ["seekBack", "seekForward"]) {
    assert.ok(ACTIONS.includes(id), id);
    const a = SHORTCUT_ACTIONS.find((x) => x.id === id);
    assert.ok(a && a.group === "Playback", `${id} is listed with Playback (shortcuts-ui shows it)`);
  }
  assert.deepEqual(DEFAULT_BINDINGS.seekBack, ["j", "MediaRewind", "GamepadRightLeft"]);
  assert.deepEqual(DEFAULT_BINDINGS.seekForward, ["l", "MediaFastForward", "GamepadRightRight"]);
  const stage = { typing: false, inList: false, inSearch: false, modal: false };
  for (const [key, action] of [["j", "seekBack"], ["J", "seekBack"], ["l", "seekForward"], ["MediaRewind", "seekBack"],
    ["MediaFastForward", "seekForward"], ["GamepadRightLeft", "seekBack"], ["GamepadRightRight", "seekForward"]]) {
    assert.deepEqual(keyToAction({ key }, stage), { action }, key);
  }
  // The arrows stay spatial navigation: the slider takes ← / → only while focused (its own handler).
  assert.deepEqual(keyToAction({ key: "ArrowLeft" }, stage), { action: "nav", arg: "left" });
  assert.deepEqual(keyToAction({ key: "ArrowRight" }, stage), { action: "nav", arg: "right" });
  // While typing a letter types; the pad's stick never types, so it still seeks.
  assert.equal(keyToAction({ key: "l" }, { typing: true }), null);
  assert.deepEqual(keyToAction({ key: "GamepadRightLeft" }, { typing: true }), { action: "seekBack" });
  // Rebindable like any shortcut.
  assert.deepEqual(keyToAction({ key: "F9" }, stage, resolveBindings({ seekForward: ["F9"] })), { action: "seekForward" });
});

test("I13: #seek-track is a named slider in the tab order, with a focus ring drawn inside its edge", () => {
  const html = read("../src/index.html");
  const tag = html.slice(html.indexOf('<div id="seek-track"'), html.indexOf(">", html.indexOf('<div id="seek-track"')) + 1);
  for (const attr of ['role="slider"', 'tabindex="0"', 'aria-label="Song position"', 'aria-valuemin="0"',
    'aria-valuemax="0"', 'aria-valuenow="0"', 'aria-valuetext="0:00"']) {
    assert.ok(tag.includes(attr), attr);
  }
  const css = read("../src/css/stage.css");
  const ring = css.match(/\n\.seek-track:focus-visible \{([^}]*)\}/);
  assert.ok(ring, "a focus rule of its own");
  assert.match(ring[1], /outline-offset: calc\(-1 \* var\(--focus-w\)\); box-shadow: none;/, "the app's ring, inside (as a list row's)");
  assert.match(ring[1], /height: max\(12px, calc\(var\(--seek-h\) \* 3\)\);/, "thicker while focused");
  assert.ok(css.indexOf(".seek-track:focus-visible") > css.indexOf(".seek-track:hover"), "after the hover rule, so it wins");
  // The app's ring itself (overlays.css) covers [tabindex]:focus-visible — the colour and width come from there.
  assert.match(read("../src/css/overlays.css"), /\[tabindex\]:focus-visible \{\n  outline: var\(--focus-w\) solid var\(--focus\);/);
});

test("I13: app.js wires the slider — the D-pad scope, the shortcuts, idle — and the rAF loop only feeds it", () => {
  const app = read("../src/js/app.js");
  assert.match(app, /import \{[^}]*\bSEEK_STEP_SEC\b[^}]*\} from "\.\/stage-footer\.js";/);
  assert.match(app, /const l = \$\("bg-layer"\), seek = \$\("seek-track"\);\n\s*return \[\.\.\.\(l && l\.hasAttribute\("data-tap"\) \? \[l\] : \[\]\), \.\.\.\(seek \? \[seek\] : \[\]\)\];/,
    "the bare stage's scope includes the slider (nav-dom A12)");
  assert.match(app, /seekBack: \(\) => seekByKey\(-SEEK_STEP_SEC\),/);
  assert.match(app, /seekForward: \(\) => seekByKey\(SEEK_STEP_SEC\),/);
  assert.match(app, /if \(seekBar\) seekBar\.show\(t, d\);/, "the loop hands the time in; the bar decides what to write");
  assert.doesNotMatch(app, /\$\("seekbar"\)\.style\.width/, "nobody else writes the bar");
  assert.match(app, /if \(seekBar\) seekBar\.clear\(\);/, "clearStage resets it");
});

// --- 3. the status line: drawn on a change, never every frame (I15); the steps (I10) -------------------

test("I15: a change to what the status line shows reaches it; other settings do not", () => {
  for (const p of STATUS_SETTINGS) assert.equal(showsOnStatusLine(p), true, p);
  for (const p of ["*", "guide.vocal", "audio", "guide"]) assert.equal(showsOnStatusLine(p), true, `${p}: set whole`);
  for (const p of ["audio.reverb", "audio.eq.preset", "lyrics.style", "lyrics.offset", "guide.vocal.solo", "guide.enabled",
    "ui.theme", "", null, undefined, 7]) {
    assert.equal(showsOnStatusLine(p), false, String(p));
  }
});

/** The text of a top-level `function name(` (or `const name = …;` arrow) in app.js. */
function appDef(app, name) {
  let at = app.search(new RegExp(`\\n(?:async )?function ${name}\\(`));
  if (at >= 0) return app.slice(at, app.indexOf("\n}\n", at));
  at = app.indexOf(`\nconst ${name} = `);
  assert.ok(at >= 0, `${name} is defined`);
  return app.slice(at, app.indexOf(";\n", at));
}

test("I15: every setting the status line reads is one of STATUS_SETTINGS (so changing it redraws the line)", () => {
  const reads = new Set();
  const settings = { get: (p) => { reads.add(p); return undefined; } };
  const key = { keyPc: 5, mode: "major", source: "analysis" };
  for (const st of [{}, { song: { name: "A" }, playing: true, key }, { loading: true }]) statusTexts(settings, st);
  // the footer's own draw reads no more than that
  const f = createStageFooter({ settings, doc: fakeDoc().doc });
  f.status({ song: { name: "A" }, key });
  assert.deepEqual([...reads].sort(), [...STATUS_SETTINGS].sort(), "it reads exactly the status settings");
  for (const p of reads) assert.equal(showsOnStatusLine(p), true, `${p} is read by the status line`);
  // …and app.js's onSettingChanged asks for every change.
  const app = read("../src/js/app.js");
  assert.match(appDef(app, "onSettingChanged"), /\n  if \(showsOnStatusLine\(path\)\) updateStatusLine\(\);/);
});

test("I15: the rAF loop redraws the status line and the queue bar only when the play state changed", () => {
  const app = read("../src/js/app.js");
  const tick = appDef(app, "tick");
  assert.match(tick, /\n  if \(playStateChanged\(\)\) setPlayIcon\(\);/);
  for (const every of [/\n  setPlayIcon\(\);/, /\n  updateStageBanner\(\);/, /\n  updateStatusLine\(\);/]) {
    assert.doesNotMatch(tick, every, `not every frame: ${every}`);
  }
  // What counts as a change: the song, its singer, a load, play ↔ pause.
  const changed = appDef(app, "playStateChanged");
  for (const part of ["current === _drawn.current", "currentBy === _drawn.by", "loading === _drawn.loading",
    "playing === _drawn.playing", "const playing = !!(current && media && isPlaying());", "const loading = playback.loadingSong;"]) {
    assert.ok(changed.includes(part), part);
  }
  // The explicit hooks draw both; a queue change draws the queue bar.
  const icon = appDef(app, "setPlayIcon");
  assert.match(icon, /updateStatusLine\(\);/);
  assert.match(icon, /updateStageBanner\(\);/);
  assert.match(appDef(app, "renderQueueView"), /updateStageBanner\(\);/);
  // The seek bar is the one thing that moves every frame (stage-footer.js writes only a change).
  assert.match(tick, /if \(seekBar\) seekBar\.show\(t, d\);/);
});

// The footer's elements as index.html has them, each recording its writes; getElementById records
// which ids were asked for.
const FOOT_IDS = ["st-songs", "st-now", "st-next", "st-volume", "st-key", "st-tempo", "st-melody", "st-offset",
  "st-volume-down", "st-volume-up", "st-key-down", "st-key-up", "st-tempo-down", "st-tempo-up",
  "st-melody-down", "st-melody-up", "st-offset-down", "st-offset-up", "seek-track", "seekbar", "set-offset", "set-offset-val"];
function fakeDoc() {
  const asked = new Set();
  const els = {};
  for (const id of FOOT_IDS) {
    const el = fakeEl(id);
    let text = "", hidden = id === "st-now" || id === "st-next";
    el.textWrites = 0; el.hiddenWrites = 0;
    Object.defineProperty(el, "textContent", { get: () => text, set: (v) => { text = String(v); el.textWrites++; } });
    Object.defineProperty(el, "hidden", { get: () => hidden, set: (v) => { hidden = !!v; el.hiddenWrites++; } });
    el.click = () => el.fire("click");
    els[id] = el;
  }
  els.seekbar.style = {};
  const doc = { activeElement: null, getElementById: (id) => { asked.add(id); return els[id] || null; } };
  for (const el of Object.values(els)) el.doc = doc;
  return { doc, els, asked };
}

/** Settings as the app has them: get / set, every set recorded. */
function fakeSettings(init = {}) {
  const data = { "audio.volume": 0.9, "audio.key": 0, "audio.tempo": 1, "guide.vocal.volume": 1, "guide.vocal.mute": false,
    "lyrics.offsetMs": 0, ...init };
  const sets = [];
  return { data, sets, get: (p) => data[p], set: (p, v) => { data[p] = v; sets.push([p, v]); } };
}

function footerRig(init) {
  const { doc, els, asked } = fakeDoc();
  const settings = fakeSettings(init);
  const toasts = [], nexts = [];
  const f = createStageFooter({ settings, doc, actions: {
    showAdjust: (t) => toasts.push(t), next: () => nexts.push(1),
    canSeek: () => true, seekBy: () => {}, seekFraction: () => {},
  } });
  f.wire();
  return { f, doc, els, asked, settings, toasts, nexts };
}

test("I10: the status line — the song count while idle; the song, ▶ / ❚❚ and ⏭ while one is on the stage", () => {
  const r = footerRig();
  r.f.setSongCount(12345);
  r.f.status({});
  assert.equal(r.els["st-songs"].hidden, false);
  assert.equal(r.els["st-songs"].textContent, (12345).toLocaleString() + " songs");
  assert.equal(r.els["st-now"].hidden, true);
  assert.equal(r.els["st-next"].hidden, true, "⏭ only while a song is loaded");
  assert.deepEqual(["st-volume", "st-key", "st-tempo", "st-melody", "st-offset"].map((id) => r.els[id].textContent),
    ["90", "0", "1.00×", "100", "0"]);
  r.f.status({ loading: true });
  assert.equal(r.els["st-songs"].hidden, true, "a song on its way: the count goes");
  const song = { name: "Barcelona", artistName: "Duet" };
  r.f.status({ song, playing: true, key: { keyPc: 5, mode: "major", source: "analysis" } });
  assert.equal(r.els["st-now"].hidden, false);
  assert.equal(r.els["st-now"].textContent, "▶ Barcelona — Duet");
  assert.equal(r.els["st-next"].hidden, false);
  assert.equal(r.els["st-key"].textContent, "F");
  r.settings.data["audio.key"] = 2;
  r.f.status({ song, playing: false, key: { keyPc: 9, mode: "minor", source: "analysis" } });
  assert.equal(r.els["st-now"].textContent, "❚❚ Barcelona — Duet");
  assert.equal(r.els["st-key"].textContent, "Am → Bm");
  r.f.status({ song: { kind: "video" }, key: null });
  assert.equal(r.els["st-now"].textContent, "❚❚ (untitled)");
  assert.equal(r.els["st-key"].textContent, "+2", "no detected key: the transpose alone");
  r.f.setSongText("No catalogue");
  r.f.status({});
  assert.equal(r.els["st-songs"].textContent, "No catalogue");
});

test("I15: drawing the same state again writes nothing (every write is change-guarded)", () => {
  const r = footerRig();
  const st = { song: { name: "A" }, playing: true };
  r.f.status(st);
  const writes = FOOT_IDS.map((id) => r.els[id].textWrites + r.els[id].hiddenWrites);
  for (let i = 0; i < 50; i++) r.f.status(st);
  assert.deepEqual(FOOT_IDS.map((id) => r.els[id].textWrites + r.els[id].hiddenWrites), writes);
});

test("I10: the − + steps change their setting and say so; the status line follows the settings (app.js redraws it)", () => {
  const r = footerRig();
  r.els["st-volume-up"].click();
  r.els["st-volume-up"].click();
  r.els["st-volume-up"].click();
  assert.equal(r.settings.data["audio.volume"], 1, "capped at 100 %");
  r.els["st-volume-down"].click();
  r.els["st-key-up"].click();
  r.els["st-tempo-down"].click();
  r.els["st-melody-down"].click();
  r.els["st-offset-up"].click();
  assert.deepEqual(r.toasts, ["Volume 95%", "Volume 100%", "Volume 100%", "Volume 95%", "Key +1", "Tempo 0.95×",
    "Melody 75%", "Lyrics offset +10 ms"]);
  assert.equal(r.settings.data["audio.tempo"], 0.95);
  assert.equal(r.settings.data["guide.vocal.volume"], 0.75);
  r.f.status({});
  assert.deepEqual(["st-volume", "st-key", "st-tempo", "st-melody", "st-offset"].map((id) => r.els[id].textContent),
    ["95", "+1", "0.95×", "75", "+10"]);
  // Clamped: key ±12, tempo 0.5–1.5 with no drift, offset ±2 s, melody Off…100.
  for (let i = 0; i < 20; i++) { r.f.adjustKey(1); r.f.adjustTempo(TEMPO_STEP); r.f.nudgeOffset(500); r.f.stepMelodyBy(1); }
  assert.deepEqual([r.settings.data["audio.key"], r.settings.data["audio.tempo"], r.settings.data["lyrics.offsetMs"]], [12, 1.5, 2000]);
  for (let i = 0; i < 30; i++) r.f.adjustTempo(-TEMPO_STEP);
  assert.equal(r.settings.data["audio.tempo"], 0.5);
  r.settings.data["audio.tempo"] = 1;
  for (let i = 0; i < 3; i++) r.f.adjustTempo(TEMPO_STEP);
  assert.equal(r.settings.data["audio.tempo"], 1.15, "no float drift (1 + 3 × 0.05 is 1.1500000000000001 unrounded)");
  assert.equal(r.f.adjustVolume(VOLUME_STEP), true, "a step is handled (the key router)");
  assert.equal(r.f.nudgeOffset(-OFFSET_STEP_MS), true);
  assert.equal(r.f.stepMelody(), true);
});

test("R38: the offset step writes the setting only — never ⚙'s slider or its label", () => {
  const r = footerRig();
  r.els["st-offset-down"].click();
  r.f.nudgeOffset(OFFSET_STEP_MS);
  assert.deepEqual(r.settings.sets, [["lyrics.offsetMs", -10], ["lyrics.offsetMs", 0]]);
  assert.equal(r.asked.has("set-offset"), false);
  assert.equal(r.asked.has("set-offset-val"), false);
});

test("I10: ⏭ is app.js's skip; the seek bar is wired with the footer; wire() is once", () => {
  const r = footerRig();
  r.els["st-next"].click();
  assert.equal(r.nexts.length, 1);
  r.f.wire();
  r.els["st-volume-up"].click();
  assert.equal(r.toasts.length, 1, "wired once: one click, one step");
  assert.ok(r.f.seekBar, "the seek bar");
  assert.equal(r.els["seek-track"].attrs["aria-valuetext"], "0:00", "cleared when wired");
});

test("I10: app.js builds the footer with the shell, routes the step keys to it, and hands it the state at call time", () => {
  const app = read("../src/js/app.js");
  const shell = appDef(app, "buildShell");
  assert.match(shell, /footer = createStageFooter\(\{\n\s*settings,\n\s*actions: \{ showAdjust, next: \(\) => nextKey\(\), canSeek, seekBy, seekFraction \},\n\s*\}\);\n\s*footer\.wire\(\);\n\s*seekBar = footer\.seekBar;/);
  before(shell, "footer.wire();", "buildKeys();", "the steps work before the keys (and the catalogue) do");
  for (const [action, call] of [["keyUp", "footer.adjustKey(1)"], ["keyDown", "footer.adjustKey(-1)"],
    ["tempoUp", "footer.adjustTempo(TEMPO_STEP)"], ["tempoDown", "footer.adjustTempo(-TEMPO_STEP)"],
    ["offsetUp", "footer.nudgeOffset(OFFSET_STEP_MS)"], ["offsetDown", "footer.nudgeOffset(-OFFSET_STEP_MS)"],
    ["melodyToggle", "footer.stepMelody()"], ["melodyUp", "footer.stepMelodyBy(1)"], ["melodyDown", "footer.stepMelodyBy(-1)"],
    ["volumeUp", "footer.adjustVolume(VOLUME_STEP)"], ["volumeDown", "footer.adjustVolume(-VOLUME_STEP)"]]) {
    assert.ok(app.includes(`    ${action}: () => ${call},`), `${action} → ${call}`);
  }
  // §5.29 rule 2: the playback state goes in as arguments when app.js draws, never as a getter.
  assert.match(appDef(app, "updateStatusLine"),
    /footer\.status\(\{ song: current, playing: !!\(current && media && isPlaying\(\)\), loading: playback\.loadingSong, key: currentKey \}\);/);
  const src = read("../src/js/stage-footer.js").replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  for (const word of ["current", "currentBy", "media", "loadingSong", "endGuard", "playback"]) {
    assert.doesNotMatch(src, new RegExp(`\\b${word}\\b`), `stage-footer.js: no ${word}`);
  }
});

/** `a` occurs in `text`, before `b`. */
function before(text, a, b, msg) {
  const i = text.indexOf(a), j = text.indexOf(b);
  assert.ok(i >= 0 && j >= 0 && i < j, `${msg}: ${a} before ${b}`);
}
