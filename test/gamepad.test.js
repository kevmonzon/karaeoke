/*
 * gamepad.test.js — a game controller drives the app as a TV remote does (ui/gamepad.js, 2026-11-30):
 * the control names and keys, the sticks' dead zone + hysteresis, held-button repeat, the poller on a
 * fake navigator / document, the browser defaults a synthetic key does not get, and the key map /
 * input mode / wiring that make a pad's keys mean what a remote's do.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  STANDARD_BUTTONS, REPEATING, REPEAT_DELAY_MS, REPEAT_EVERY_MS, STICK_ON, STICK_OFF, TAP_ONLY, TAP_MAX_MS,
  IGNORED_WHEN_HELD_AT_APPEAR, LINUX_NO_PAD_HINT, keyFor, controlsOf, createRepeater, applyDefault, createGamepad,
  statusText,
} from "../src/js/ui/gamepad.js";
import {
  GAMEPAD_KEYS, isGamepadKey, DEFAULT_BINDINGS, SHORTCUT_ACTIONS, ACTIONS, keyToAction, keyLabel,
  isRebindableKey, resolveBindings,
} from "../src/js/ui/keymap.js";
import { classifyInput } from "../src/js/ui/input-mode.js";

// --- fakes -------------------------------------------------------------------------------------
class FakeEvent {
  constructor(type, init = {}) {
    this.type = type;
    Object.assign(this, init);
    this.defaultPrevented = false;
  }
  preventDefault() { if (this.cancelable !== false) this.defaultPrevented = true; }
}
class FakeKeyboardEvent extends FakeEvent {}

function el(tagName, props = {}) {
  const attrs = new Map(Object.entries(props.attrs || {}));
  const node = {
    nodeType: 1, tagName: tagName.toUpperCase(), parentElement: null, events: [], clicks: 0,
    getAttribute: (n) => (attrs.has(n) ? attrs.get(n) : null),
    hasAttribute: (n) => attrs.has(n),
    dispatchEvent(ev) { node.events.push(ev); (node.onEvent || (() => {}))(ev); return !ev.defaultPrevented; },
    click() { node.clicks++; },
    scrollBy(o) { node.scrolled = (node.scrolled || []).concat([o]); },
    ...props,
  };
  delete node.attrs;
  return node;
}

function makeDoc() {
  const body = el("body");
  const doc = {
    body, hidden: false, activeElement: body, documentElement: el("html"),
    scrollingElement: el("html"),
    defaultView: { Event: FakeEvent, getComputedStyle: (n) => n.style || { overflowX: "visible", overflowY: "visible" } },
  };
  body.ownerDocument = doc;
  return doc;
}

const pad = (pressed = [], axes = [0, 0, 0, 0], extra = {}) => ({
  index: 0, connected: true, mapping: "standard",
  buttons: Array.from({ length: 17 }, (_, i) => {
    const v = typeof pressed === "object" && !Array.isArray(pressed) ? pressed[i] : undefined;
    if (typeof v === "number") return { pressed: v >= 0.5, value: v };
    return { pressed: Array.isArray(pressed) && pressed.includes(i), value: Array.isArray(pressed) && pressed.includes(i) ? 1 : 0 };
  }),
  axes, ...extra,
});

function rig({ pads = [], enabled = true, supported = true, userAgent = "Mozilla/5.0 (Macintosh)" } = {}) {
  const doc = makeDoc();
  let t = 0;
  const frames = [];
  const statuses = [];
  const listeners = new Map();
  const docListeners = new Map();
  doc.addEventListener = (type, fn) => docListeners.set(type, fn);
  doc.removeEventListener = (type) => docListeners.delete(type);
  const win = {
    KeyboardEvent: FakeKeyboardEvent,
    navigator: supported ? { userAgent, getGamepads: () => rigObj.pads } : { userAgent },
    requestAnimationFrame: (fn) => { frames.push(fn); return frames.length; },
    cancelAnimationFrame: () => {},
    addEventListener: (t2, fn) => listeners.set(t2, fn),
    removeEventListener: (t2) => listeners.delete(t2),
  };
  const rigObj = { doc, win, pads, frames, statuses, listeners, docListeners, advance: (ms) => { t += ms; } };
  rigObj.gp = createGamepad({ win, doc, enabled, now: () => t, onStatus: (text) => statuses.push(text) });
  rigObj.runFrame = () => rigObj.frames.shift()();
  rigObj.keys = () => doc.activeElement.events.filter((e) => e.type === "keydown").map((e) => e.key + (e.repeat ? "*" : ""));
  return rigObj;
}

// --- pure ----------------------------------------------------------------------------------------
test("keyFor: the D-pad is the arrows, A is Enter, B is Escape, the rest are Gamepad… keys", () => {
  assert.equal(keyFor("A"), "Enter");
  assert.equal(keyFor("B"), "Escape");
  assert.deepEqual(["Up", "Down", "Left", "Right"].map(keyFor), ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]);
  for (const c of ["X", "Y", "LB", "RB", "LT", "RT", "View", "Menu", "L3", "R3", "RightUp", "RightDown", "RightLeft", "RightRight"]) {
    assert.ok(GAMEPAD_KEYS.includes(keyFor(c)), c);
  }
  assert.equal(STANDARD_BUTTONS.length, 16, "16 (Guide / Steam) belongs to the system");
});

test("controlsOf: buttons, triggers by value, sticks by their dominant axis", () => {
  assert.deepEqual([...controlsOf(pad([0, 9, 12]))].sort(), ["A", "Menu", "Up"]);
  assert.deepEqual([...controlsOf(pad({ 6: 0.4, 7: 0.8 }))], ["RT"], "a trigger counts from half travel");
  assert.deepEqual([...controlsOf(pad([], [0.9, 0.3]))], ["Right"], "left stick → the D-pad");
  assert.deepEqual([...controlsOf(pad([], [0.5, -0.7]))], ["Up"], "the dominant axis only: no diagonal");
  assert.deepEqual([...controlsOf(pad([], [0, 0, 0, 0.9]))], ["RightDown"]);
  assert.deepEqual([...controlsOf(pad([], [0.3, 0.2]))], [], "inside the dead zone");
  assert.deepEqual([...controlsOf(pad([16]))], [], "the Guide button is never read");
  assert.deepEqual([...controlsOf(null)], []);
});

test("controlsOf: a stick lets go only under STICK_OFF (hysteresis)", () => {
  const mid = (STICK_ON + STICK_OFF) / 2;
  assert.deepEqual([...controlsOf(pad([], [mid, 0]))], [], "not yet pressed: needs STICK_ON");
  assert.deepEqual([...controlsOf(pad([], [mid, 0]), new Set(["Right"]))], ["Right"], "held: stays down");
  assert.deepEqual([...controlsOf(pad([], [STICK_OFF - 0.01, 0]), new Set(["Right"]))], [], "under STICK_OFF: released");
  assert.deepEqual([...controlsOf(pad([], [-mid, 0]), new Set(["Right"]))], [], "the other way does not inherit the hold");
});

test("controlsOf: a non-standard pad gives A B X Y and its left stick only", () => {
  const p = pad([0, 3, 4, 12], [0, 0, 0, 0.9], { mapping: "" });
  assert.deepEqual([...controlsOf(p)].sort(), ["A", "Y"]);
});

test("createRepeater: one press, then repeats after the delay for REPEATING controls only", () => {
  const r = createRepeater();
  assert.deepEqual(r.step(0, new Set(["Down", "A"])).presses, [{ control: "Down", repeat: false }, { control: "A", repeat: false }]);
  assert.deepEqual(r.step(REPEAT_DELAY_MS - 1, new Set(["Down", "A"])).presses, []);
  assert.deepEqual(r.step(REPEAT_DELAY_MS, new Set(["Down", "A"])).presses, [{ control: "Down", repeat: true }], "A never repeats");
  const let_go = r.step(REPEAT_DELAY_MS + REPEAT_EVERY_MS - 1, new Set(["Down"]));
  assert.deepEqual(let_go.presses, []);
  assert.deepEqual(let_go.releases, ["A"]);
  const s = r.step(REPEAT_DELAY_MS + 10 * REPEAT_EVERY_MS, new Set(["Down"]));
  assert.deepEqual(s.presses, [{ control: "Down", repeat: true }], "a slow frame sends one repeat, never a burst");
  assert.deepEqual(s.releases, []);
  assert.deepEqual(r.step(5000, new Set()).releases, ["Down"]);
  for (const c of ["LB", "RB", "X", "Y", "View", "Menu", "L3", "R3", "A", "B"]) assert.equal(REPEATING.has(c), false, c);
  r.step(6000, new Set(["Up"]));
  r.reset();
  assert.deepEqual(r.step(6001, new Set(["Up"])).presses, [{ control: "Up", repeat: false }], "after reset a held control presses afresh");
});

// --- the poller ----------------------------------------------------------------------------------
test("poll: a press is a keydown on the focused element, marked fromPad; a release is a keyup", () => {
  const R = rig({ pads: [pad([2])] });
  const btn = el("button");
  R.doc.activeElement = btn;
  R.gp.poll();
  assert.equal(btn.events.length, 1);
  const ev = btn.events[0];
  assert.equal(ev.type, "keydown");
  assert.equal(ev.key, "GamepadX");
  assert.equal(ev.fromPad, true);
  assert.equal(ev.bubbles, true);
  assert.equal(ev.cancelable, true);
  R.gp.poll();
  assert.equal(btn.events.length, 1, "held X: no second press");
  R.pads = [pad([])];
  R.gp.poll();
  assert.deepEqual(btn.events.map((e) => `${e.type}:${e.key}`), ["keydown:GamepadX", "keyup:GamepadX"]);
});

test("poll: a held D-pad repeats with repeat: true; two pads act as one", () => {
  const R = rig({ pads: [pad([13]), { ...pad([13]), index: 1 }] });
  R.gp.poll();
  R.advance(REPEAT_DELAY_MS);
  R.gp.poll();
  R.advance(REPEAT_EVERY_MS);
  R.gp.poll();
  assert.deepEqual(R.keys(), ["ArrowDown", "ArrowDown*", "ArrowDown*"]);
});

test("poll: off, hidden, or no Gamepad API → nothing", () => {
  const off = rig({ pads: [pad([0])], enabled: false });
  off.gp.poll();
  assert.deepEqual(off.keys(), []);
  off.gp.setEnabled(true);
  off.gp.poll();
  assert.deepEqual(off.keys(), ["Enter"]);
  off.gp.setEnabled(false);
  off.pads = [pad([1])];
  off.gp.poll();
  assert.deepEqual(off.keys(), ["Enter"], "turned off again: B is not sent");

  const hidden = rig({ pads: [pad([0])] });
  hidden.doc.hidden = true;
  hidden.gp.poll();
  assert.deepEqual(hidden.keys(), []);

  const none = rig({ supported: false });
  assert.equal(none.gp.supported, false);
  none.gp.start();
  assert.equal(none.listeners.size, 0, "no API: no listeners, no loop");
});

test("start: listens for pads and polls by animation frame only while one is connected", () => {
  const R = rig({ pads: [] });
  R.gp.start();
  assert.ok(R.listeners.has("gamepadconnected") && R.listeners.has("gamepaddisconnected"));
  assert.equal(R.frames.length, 1, "one frame to look for a pad that connected before the page");
  R.frames.shift()();
  assert.equal(R.frames.length, 0, "no pad: the loop idles");
  R.pads = [pad([3])];
  R.listeners.get("gamepadconnected")();
  assert.equal(R.frames.length, 1);
  R.frames.shift()();
  assert.deepEqual(R.keys(), ["GamepadY"]);
  assert.equal(R.frames.length, 1, "a pad is connected: the loop goes on");
  R.gp.stop();
  assert.equal(R.listeners.size, 0);
});

test("a key a widget prevents gets no default; one nobody prevents does (Enter clicks the button)", () => {
  const R = rig({ pads: [pad([0])] });
  const btn = el("button");
  R.doc.activeElement = btn;
  R.gp.poll();
  assert.equal(btn.clicks, 1, "nobody prevented Enter: the button is clicked, as a real Enter would");
  const R2 = rig({ pads: [pad([0])] });
  const btn2 = el("button", { onEvent: (e) => e.preventDefault() });
  R2.doc.activeElement = btn2;
  R2.gp.poll();
  assert.equal(btn2.clicks, 0, "a widget handled it: no click");
});

// --- applyDefault --------------------------------------------------------------------------------
test("applyDefault: Enter clicks buttons, links with href, summary, button-like inputs and roles", () => {
  const doc = makeDoc();
  for (const node of [el("button"), el("a", { attrs: { href: "#" } }), el("summary"), el("input", { type: "submit" }),
    el("div", { attrs: { role: "button" } })]) {
    assert.equal(applyDefault(doc, node, "Enter"), "click", node.tagName);
    assert.equal(node.clicks, 1);
  }
  for (const node of [el("a"), el("div"), el("input", { type: "text" }), el("button", { disabled: true })]) {
    assert.equal(applyDefault(doc, node, "Enter"), "", node.tagName);
    assert.equal(node.clicks, 0);
  }
});

test("applyDefault: an owned arrow steps a range / number (input + change) or moves a caret", () => {
  const doc = makeDoc();
  const mk = (type, extra = {}) => {
    const n = el("input", { type, value: "5", ...extra });
    n.ownerDocument = doc;
    n.stepUp = () => { n.value = String(+n.value + 1); };
    n.stepDown = () => { n.value = String(+n.value - 1); };
    return n;
  };
  const range = mk("range");
  assert.equal(applyDefault(doc, range, "ArrowRight"), "step");
  assert.equal(range.value, "6");
  assert.deepEqual(range.events.map((e) => e.type), ["input", "change"]);
  applyDefault(doc, range, "ArrowLeft");
  assert.equal(range.value, "5");
  assert.equal(applyDefault(doc, range, "ArrowUp"), "scroll", "a horizontal range releases Up / Down");
  const vertical = mk("range", { dataset: { navAxis: "vertical" } });
  applyDefault(doc, vertical, "ArrowUp");
  assert.equal(vertical.value, "6", "data-nav-axis=vertical owns Up / Down");
  const num = mk("number");
  applyDefault(doc, num, "ArrowDown");
  assert.equal(num.value, "4");
  const atMax = mk("range");
  atMax.stepUp = () => {};                       // at its max: the value does not move
  applyDefault(doc, atMax, "ArrowRight");
  assert.equal(atMax.events.length, 0, "no change: no input / change events");

  const text = el("input", { type: "search", value: "abc", selectionStart: 3, selectionEnd: 3 });
  text.setSelectionRange = (a, b) => { text.selectionStart = a; text.selectionEnd = b; };
  assert.equal(applyDefault(doc, text, "ArrowLeft"), "caret");
  assert.equal(text.selectionStart, 2);
  text.selectionStart = 0; text.selectionEnd = 3;
  applyDefault(doc, text, "ArrowRight");
  assert.deepEqual([text.selectionStart, text.selectionEnd], [3, 3], "a selection collapses to its end");
});

test("applyDefault: any other arrow scrolls the nearest scroll box that can move", () => {
  const doc = makeDoc();
  const box = el("div", { style: { overflowY: "auto" }, scrollHeight: 900, clientHeight: 300, scrollTop: 0 });
  const inner = el("button", { parentElement: box });
  assert.equal(applyDefault(doc, inner, "ArrowDown"), "scroll");
  assert.deepEqual(box.scrolled, [{ top: 60 }]);
  applyDefault(doc, inner, "ArrowUp");
  assert.equal(box.scrolled.length, 1, "already at the top: the box does not take Up");
  assert.deepEqual(doc.scrollingElement.scrolled, [{ top: -60 }], "…the page does");
});

// --- what the keys mean ----------------------------------------------------------------------------
test("keymap: the controller's default shortcuts, rebindable, and live while typing", () => {
  const want = {
    GamepadX: "playPause", GamepadY: "searchToggle", GamepadLB: "restart", GamepadRB: "next",
    GamepadLT: "keyDown", GamepadRT: "keyUp", GamepadRightUp: "volumeUp", GamepadRightDown: "volumeDown",
    GamepadView: "openQueue", GamepadMenu: "openSettings", GamepadL3: "melodyToggle",
  };
  for (const [key, action] of Object.entries(want)) {
    assert.ok(DEFAULT_BINDINGS[action].includes(key), `${key} → ${action}`);
    assert.equal(keyToAction({ key }, {})?.action, action, key);
    assert.equal(keyToAction({ key }, { typing: true })?.action, action, `${key} while typing (a pad never types)`);
    assert.ok(isRebindableKey(key), key);
    assert.match(keyLabel(key), /^Pad /, key);
  }
  for (const key of GAMEPAD_KEYS) assert.ok(isGamepadKey(key) && isRebindableKey(key), key);
  assert.equal(isGamepadKey("x"), false);
  assert.equal(keyToAction({ key: "x" }, { typing: true }), null, "a letter still types");
  assert.ok(ACTIONS.includes("openSettings"));
  assert.ok(SHORTCUT_ACTIONS.some((a) => a.id === "openSettings" && a.group === "Panels"));
  // A rebind moves the button like any key.
  const t = resolveBindings({ fullscreen: ["GamepadX"] });
  assert.equal(keyToAction({ key: "GamepadX" }, {}, t)?.action, "fullscreen");
  assert.equal(t.playPause.includes("GamepadX"), false);
  // The fixed controls stay fixed: A / B / D-pad are Enter / Escape / arrows, never table keys.
  assert.equal(keyToAction({ key: "Enter" }, {}), null);
  assert.equal(keyToAction({ key: "Escape" }, {})?.action, "back");
  assert.equal(keyToAction({ key: "ArrowUp" }, {})?.action, "nav");
});

test("input mode: a controller's key means keys, even in a text field", () => {
  const field = { tagName: "INPUT", type: "search" };
  assert.equal(classifyInput({ type: "keydown", key: "ArrowDown", target: field }), null, "a keyboard arrow in a field: typing");
  assert.equal(classifyInput({ type: "keydown", key: "ArrowDown", target: field, fromPad: true }), "keys");
  assert.equal(classifyInput({ type: "keydown", key: "GamepadY", target: { tagName: "DIV" } }), "keys");
});

// --- wiring, pinned by text (app.js is not importable in Node) ------------------------------------
test("wiring: app.js starts the controller, follows keys.gamepad; Settings and config carry it", () => {
  const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
  assert.match(app, /import \{ createGamepad \} from "\.\/ui\/gamepad\.js"/);
  assert.match(app, /gamepad = createGamepad\(\{\s*enabled: settings\.get\("keys\.gamepad"\) !== false,/);
  assert.match(app, /onStatus: \(text\) => \{ const el = \$\("set-gamepad-status"\); if \(el\) el\.textContent = text; \}/);
  assert.match(app, /\}\);\s*gamepad\.start\(\);/);
  assert.match(app, /path === "keys\.gamepad"\) && gamepad\) gamepad\.setEnabled/);
  assert.match(app, /openSettings: \(\) => \{\s*if \(sheetOrDialogOnTop\(\)\) return false;/);
  const html = readFileSync(new URL("../src/index.html", import.meta.url), "utf8");
  assert.match(html, /<input id="set-gamepad" type="checkbox" \/>/);
  assert.match(html, /<div id="set-gamepad-status" class="hint sub" role="status" aria-live="polite"><\/div>/);
  const cfg = readFileSync(new URL("../src/config.js", import.meta.url), "utf8");
  assert.match(cfg, /keys: \{ bindings: \{\}, gamepad: true \}/);
  const ui = readFileSync(new URL("../src/js/settings-ui.js", import.meta.url), "utf8");
  assert.match(ui, /\{ id: "set-gamepad", path: "keys\.gamepad", type: "check" \}/);
});

test("serve-lan.sh: every Chromium kiosk launch lifts the autoplay gesture rule; Firefox gets no Chromium flag", () => {
  const sh = readFileSync(new URL("../tools/serve-lan.sh", import.meta.url), "utf8");
  const chromium = sh.split("\n").filter((l) => /--app=/.test(l) && !/^\s*#/.test(l));
  assert.ok(chromium.length >= 3, "the flatpak, override and native launches");
  for (const l of chromium) assert.match(l, /--kiosk --autoplay-policy=no-user-gesture-required --app=/, l.trim());
  for (const l of sh.split("\n").filter((x) => /firefox/.test(x) && /--kiosk/.test(x))) {
    assert.doesNotMatch(l, /autoplay-policy/, l.trim());
  }
  assert.match(sh, /pgrep -f -- "--kiosk\.\*localhost:\$\{PORT\}\/"/, "the close-by-URL match still fits the new command line");
  // a Flatpak browser gets udev (how Linux browsers find controllers) — as a run option, BEFORE the app id
  const flatpakRuns = sh.split("\n").filter((l) => /flatpak run /.test(l) && !/^\s*#/.test(l));
  assert.equal(flatpakRuns.length, 2, "the Firefox and the Chromium-family launch");
  for (const l of flatpakRuns) assert.match(l, /flatpak run --filesystem=\/run\/udev:ro "\$1" --kiosk/, l.trim());
  assert.doesNotMatch(sh, /flatpak override/, "a run option only: no lasting change to the browser's sandbox");
});

// --- recovery (2026-11-30: "when switching between keyboard/mouse and controller, the controller breaks") ---
test("once a pad has shown, the loop polls every frame for good — a pad that vanishes with no event works when back", () => {
  const R = rig({ pads: [] });
  R.gp.start();
  R.runFrame();
  assert.equal(R.frames.length, 0, "no pad seen yet: asleep until gamepadconnected");
  R.pads = [pad([])];
  R.listeners.get("gamepadconnected")();
  R.runFrame();
  R.pads = [];                                   // the browser shows none for a moment — no event
  for (let i = 0; i < 5; i++) { assert.equal(R.frames.length, 1, "still polling"); R.runFrame(); }
  R.pads = [pad([3])];                           // back, with no gamepadconnected
  R.runFrame();
  assert.deepEqual(R.keys(), ["GamepadY"], "the first press after the gap counts");
  R.gp.setEnabled(false);
  R.runFrame();
  assert.equal(R.frames.length, 0, "off: the loop stops");
  R.gp.setEnabled(true);
  assert.equal(R.frames.length, 1, "on again: it polls");
  R.gp.stop();
});

test("window focus or the page coming back wakes a loop that is asleep", () => {
  const R = rig({ pads: [] });
  R.gp.start();
  R.runFrame();
  assert.equal(R.frames.length, 0);
  R.listeners.get("focus")();
  assert.equal(R.frames.length, 1, "focus: a frame now");
  R.runFrame();
  R.doc.hidden = true;
  R.docListeners.get("visibilitychange")();
  assert.equal(R.frames.length, 0, "a hidden page does not wake it");
  R.doc.hidden = false;
  R.docListeners.get("visibilitychange")();
  assert.equal(R.frames.length, 1);
  R.gp.stop();
  assert.equal(R.listeners.has("focus") || R.docListeners.has("visibilitychange"), false);
});

test("Menu acts on a short tap, when let go; a long hold (a Steam Deck switching modes) does nothing", () => {
  assert.deepEqual([...TAP_ONLY], ["Menu"]);
  const R = rig({ pads: [pad([])] });
  R.gp.poll();
  R.pads = [pad([9])];
  R.gp.poll();
  assert.deepEqual(R.keys(), [], "nothing on the press");
  R.advance(TAP_MAX_MS - 100);
  R.pads = [pad([])];
  R.gp.poll();
  assert.deepEqual(R.doc.activeElement.events.map((e) => `${e.type}:${e.key}`), ["keydown:GamepadMenu", "keyup:GamepadMenu"],
    "a tap: press + release when let go");
  R.pads = [pad([9])];
  R.gp.poll();
  R.advance(TAP_MAX_MS + 1);
  R.gp.poll();
  R.pads = [pad([])];
  R.gp.poll();
  assert.deepEqual(R.keys(), ["GamepadMenu"], "a long hold: nothing more");
  // the pad going away with Menu down is not a tap, however short
  R.pads = [pad([9])];
  R.gp.poll();
  R.advance(50);
  R.pads = [];
  R.gp.poll();
  assert.deepEqual(R.keys(), ["GamepadMenu"], "vanished mid-press: nothing");
  R.pads = [pad([])];
  R.gp.poll();
  // a long hold that ends with the pad going away (the mode switch) does nothing either
  R.pads = [pad([9])];
  R.gp.poll();
  R.advance(2000);
  R.pads = [];
  R.gp.poll();
  assert.deepEqual(R.keys(), ["GamepadMenu"]);
});

test("Menu held when a pad appears is ignored until let go; other buttons count", () => {
  assert.deepEqual([...IGNORED_WHEN_HELD_AT_APPEAR], ["Menu"]);
  const R = rig({ pads: [pad([9])] });
  R.gp.poll();
  R.pads = [pad([])];                            // let go quickly — would be a tap if it counted
  R.gp.poll();
  assert.deepEqual(R.keys(), [], "held at appearance: no Settings");
  R.pads = [pad([9])];
  R.gp.poll();
  R.pads = [pad([])];
  R.gp.poll();
  assert.deepEqual(R.keys(), ["GamepadMenu"], "a fresh tap counts");
  // back after a gap with Menu down again: ignored again
  R.pads = [];
  R.gp.poll();
  R.pads = [pad([9])];
  R.gp.poll();
  R.pads = [pad([])];
  R.gp.poll();
  assert.deepEqual(R.keys(), ["GamepadMenu"]);
  // the press that reveals a pad is a real press: A held at appearance counts
  const A = rig({ pads: [pad([0])] });
  A.gp.poll();
  assert.deepEqual(A.keys(), ["Enter"]);
});

test("statusText: on Linux (a Steam Deck) the no-controller line says what to check", () => {
  const plain = "No controller seen yet — press a button on it.";
  assert.equal(statusText({ supported: true, on: true, pads: [] }), plain);
  assert.equal(statusText({ supported: true, on: true, pads: [], linux: true }), plain + LINUX_NO_PAD_HINT);
  assert.match(LINUX_NO_PAD_HINT, /serve-lan\.sh/);
  assert.match(LINUX_NO_PAD_HINT, /Gamepad controller layout/);
  assert.equal(statusText({ supported: true, on: true, pads: [{ id: "P", mapping: "standard" }], linux: true }), "P — standard layout.",
    "a controller showing: no hint");
  const deck = rig({ pads: [], userAgent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36" });
  deck.gp.start();
  assert.equal(deck.statuses[0], plain + LINUX_NO_PAD_HINT);
  for (const ua of ["Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile", "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0)", "Mozilla/5.0 (Macintosh)"]) {
    const r = rig({ pads: [], userAgent: ua });
    r.gp.start();
    assert.equal(r.statuses[0], plain, ua);
  }
});

test("statusText and onStatus: what the browser sees, said once per change", () => {
  assert.match(statusText({ supported: false, on: true, pads: [] }), /localhost or an https/);
  assert.equal(statusText({ supported: true, on: false, pads: [] }), "Off.");
  assert.match(statusText({ supported: true, on: true, pads: [] }), /No controller seen yet/);
  assert.equal(statusText({ supported: true, on: true, pads: [{ id: "Xbox Wireless Controller (STANDARD GAMEPAD)", mapping: "standard" }] }),
    "Xbox Wireless Controller (STANDARD GAMEPAD) — standard layout.");
  assert.match(statusText({ supported: true, on: true, pads: [{ id: "Odd pad", mapping: "" }] }), /^Odd pad — not a standard layout: only A, B, X, Y/);
  assert.equal(statusText({ supported: true, on: true, pads: [{ id: "x".repeat(200), mapping: "standard" }] }).length, 80 + " — standard layout.".length);
  const R = rig({ pads: [] });
  R.gp.start();
  assert.deepEqual(R.statuses, ["No controller seen yet — press a button on it."]);
  R.pads = [{ ...pad([]), id: "Pad One" }];
  R.gp.poll(); R.gp.poll();
  assert.deepEqual(R.statuses.slice(1), ["Pad One — standard layout."], "said once, not every frame");
  R.gp.setEnabled(false);
  assert.equal(R.statuses.at(-1), "Off.");
  R.gp.setEnabled(true);
  assert.equal(R.statuses.at(-1), "Pad One — standard layout.");
  const none = rig({ supported: false });
  none.gp.start();
  assert.match(none.statuses[0], /localhost or an https/);
});
