/*
 * gamepad.js — a game controller (an Xbox pad, a Steam Deck, any pad the browser maps "standard")
 * drives the app the way a TV remote does (2026-11-30, Rae: "controller support for navigation").
 *
 * The Gamepad API has no button events: it is POLLED. While a pad is connected (and the setting
 * `keys.gamepad` is on) each animation frame reads every pad's buttons and sticks, and every press
 * becomes a synthetic keydown on the focused element — the same key a remote would send:
 *
 *   D-pad, left stick      ArrowUp / ArrowDown / ArrowLeft / ArrowRight   (spatial navigation)
 *   A                      Enter    (OK)
 *   B                      Escape   (Back)
 *   every other control    a key named "Gamepad…" (keymap.js GAMEPAD_KEYS) that the binding table
 *                          maps to an action, so it is rebindable in ⚙ → Keys & controller
 *
 * So the key router (app.js routeKey), each widget's own key handler, the input mode, the footer's
 * wake-up and the shortcut capture all see a pad exactly as they see a remote: `defaultPrevented`
 * stays the protocol (§5.35). Every synthetic event carries `fromPad: true` (input-mode.js counts it
 * as "keys" even in a text field).
 *
 * A synthetic key event has NO browser default — nothing clicks a button on Enter, steps a slider
 * or moves a caret. So a keydown nobody prevented gets that default here (`applyDefault`): Enter
 * clicks a button / link / summary; an arrow a widget owns (nav-dom.js ownsArrow) steps a range or
 * a number field or moves a text caret; any other arrow scrolls the nearest scroll box.
 *
 * Held controls: the directions, LT / RT and the right stick repeat (after REPEAT_DELAY_MS, then
 * every REPEAT_EVERY_MS, `repeat: true` on the event, as a held key); A, B and the other buttons do
 * not. A stick press needs STICK_ON of travel and lets go under STICK_OFF (hysteresis), and only its
 * dominant axis counts, so a diagonal never moves twice. Two pads at once act as one.
 *
 * Not a user activation: browsers do not count a controller press as a gesture, so audio may stay
 * locked until a key, click or tap (tools/serve-lan.sh starts a Chromium kiosk with
 * --autoplay-policy=no-user-gesture-required for that reason). Some browsers expose controllers
 * only on a secure page (localhost, https); where navigator.getGamepads is missing this is inert.
 *
 * No DOM access at import time.
 */

import { describe, ownsArrow } from "./nav-dom.js";

/** The W3C "standard" mapping: button index → control name. 16 (Guide / Steam) belongs to the system. */
export const STANDARD_BUTTONS = Object.freeze([
  "A", "B", "X", "Y", "LB", "RB", "LT", "RT", "View", "Menu", "L3", "R3", "Up", "Down", "Left", "Right",
]);

/** control → the key name a press sends. The rest are "Gamepad" + control (keymap.js GAMEPAD_KEYS). */
const FIXED = Object.freeze({
  A: "Enter", B: "Escape", Up: "ArrowUp", Down: "ArrowDown", Left: "ArrowLeft", Right: "ArrowRight",
});

/** Controls that repeat while held (directions, key ±, the right stick's volume). */
export const REPEATING = Object.freeze(new Set([
  "Up", "Down", "Left", "Right", "LT", "RT", "RightUp", "RightDown", "RightLeft", "RightRight",
]));

export const REPEAT_DELAY_MS = 400;
export const REPEAT_EVERY_MS = 110;
/** A stick direction presses beyond STICK_ON and lets go below STICK_OFF (0–1 of full travel). */
export const STICK_ON = 0.6;
export const STICK_OFF = 0.35;
/** An analogue trigger (LT / RT) counts as pressed from this value. */
export const TRIGGER_ON = 0.5;

const report = (e) => { try { console.error(e); } catch { /* no console */ } };

/** Pure: the key name a control presses ("A" → "Enter", "X" → "GamepadX"). */
export function keyFor(control) {
  return Object.prototype.hasOwnProperty.call(FIXED, control) ? FIXED[control] : `Gamepad${control}`;
}

// One stick → the one direction it holds ("Up"/"Down"/"Left"/"Right" + prefix), or null. The
// dominant axis wins; `held` (the direction held last frame) keeps going down to STICK_OFF.
function stickDir(x, y, prefix, held) {
  const fx = Number.isFinite(x) ? x : 0;
  const fy = Number.isFinite(y) ? y : 0;
  const ax = Math.abs(fx), ay = Math.abs(fy);
  const horizontal = ax >= ay;
  const mag = horizontal ? ax : ay;
  const dir = prefix + (horizontal ? (fx < 0 ? "Left" : "Right") : (fy < 0 ? "Up" : "Down"));
  if (mag >= STICK_ON) return dir;
  if (dir === held && mag >= STICK_OFF) return dir;
  return null;
}

const pressedButton = (b, i) => {
  if (!b) return false;
  if (typeof b === "number") return b >= TRIGGER_ON;
  if (i === 6 || i === 7) return Number(b.value) >= TRIGGER_ON || (b.pressed === true && b.value == null);
  return b.pressed === true || Number(b.value) >= TRIGGER_ON;
};

/**
 * Pure: the controls one pad holds right now, as a Set of names ("A", "Up", "RightDown"…).
 * The left stick reads as the D-pad (Up / Down / Left / Right), the right stick as RightUp…;
 * `prev` (last frame's set) gives the sticks their hysteresis. A pad whose mapping is not
 * "standard" contributes its first four buttons (A B X Y) and its left stick only — the other
 * indexes mean different things on different pads.
 * @param {{buttons?: ArrayLike<{pressed?: boolean, value?: number}|number>, axes?: ArrayLike<number>, mapping?: string}} pad
 * @param {Set<string>} [prev]
 * @returns {Set<string>}
 */
export function controlsOf(pad, prev = new Set()) {
  const out = new Set();
  if (!pad || typeof pad !== "object") return out;
  const standard = pad.mapping === "standard";
  const buttons = pad.buttons || [];
  const n = Math.min(buttons.length >>> 0, standard ? STANDARD_BUTTONS.length : 4);
  for (let i = 0; i < n; i++) if (pressedButton(buttons[i], i)) out.add(STANDARD_BUTTONS[i]);
  const axes = pad.axes || [];
  const heldLeft = ["Up", "Down", "Left", "Right"].find((d) => prev.has(d)) || null;
  const left = stickDir(axes[0], axes[1], "", heldLeft);
  if (left) out.add(left);
  if (standard) {
    const heldRight = ["RightUp", "RightDown", "RightLeft", "RightRight"].find((d) => prev.has(d)) || null;
    const right = stickDir(axes[2], axes[3], "Right", heldRight);
    if (right) out.add(right);
  }
  return out;
}

/**
 * Pure state machine: the controls held each frame → the presses to send.
 *   step(held, now) → { presses: [{control, repeat}], releases: [control] }
 * A control held this frame but not last frame presses once (repeat false); a REPEATING control
 * still held presses again after REPEAT_DELAY_MS and then every REPEAT_EVERY_MS (repeat true; one
 * press per step at most, so a slow frame never bursts); a control let go is released.
 * reset() forgets everything held (the setting turned off, the page hidden).
 */
export function createRepeater({ delayMs = REPEAT_DELAY_MS, everyMs = REPEAT_EVERY_MS, repeating = REPEATING } = {}) {
  let held = new Map();          // control → time of its next repeat (Infinity: it never repeats)
  return {
    step(now, controls) {
      const presses = [];
      const releases = [];
      const next = new Map();
      for (const c of controls) {
        if (!held.has(c)) {
          presses.push({ control: c, repeat: false });
          next.set(c, repeating.has(c) ? now + delayMs : Infinity);
        } else {
          let due = held.get(c);
          if (now >= due) {
            presses.push({ control: c, repeat: true });
            due = now + everyMs;
          }
          next.set(c, due);
        }
      }
      for (const c of held.keys()) if (!next.has(c)) releases.push(c);
      held = next;
      return { presses, releases };
    },
    reset() { held = new Map(); },
    get held() { return new Set(held.keys()); },
  };
}

// --- browser defaults a synthetic key does not get ----------------------------------------------

const CLICKS_ON_ENTER = (el) => {
  const tag = String(el.tagName || "").toUpperCase();
  if (tag === "BUTTON" || tag === "SUMMARY") return true;
  if (tag === "A") return typeof el.hasAttribute === "function" && el.hasAttribute("href");
  if (tag === "INPUT") return /^(button|submit|reset|image)$/i.test(String(el.type || ""));
  const role = typeof el.getAttribute === "function" ? el.getAttribute("role") : null;
  return role === "button" || role === "link" || role === "tab" || role === "menuitem" || role === "option";
};

const ARROW_DIR = Object.freeze({ ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" });
const SCROLL_STEP_PX = 60;

function fire(el, type) {
  try { el.dispatchEvent(new (el.ownerDocument.defaultView.Event)(type, { bubbles: true })); } catch (e) { report(e); }
}

function step(el, up) {
  const before = el.value;
  try { if (up) el.stepUp(); else el.stepDown(); } catch { return; }
  if (el.value !== before) { fire(el, "input"); fire(el, "change"); }
}

function moveCaret(el, dir) {
  try {
    const len = String(el.value || "").length;
    const s = el.selectionStart, e = el.selectionEnd;
    if (s == null || e == null) return;
    const p = s !== e ? (dir === "left" ? s : e) : Math.max(0, Math.min(len, s + (dir === "left" ? -1 : 1)));
    el.setSelectionRange(p, p);
  } catch { /* a type with no selection API (email): nothing to move */ }
}

function scrollBox(doc, el, dir) {
  const win = doc.defaultView;
  const vertical = dir === "up" || dir === "down";
  const sign = dir === "up" || dir === "left" ? -1 : 1;
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    let cs;
    try { cs = win.getComputedStyle(n); } catch { cs = null; }
    const ov = cs ? (vertical ? cs.overflowY : cs.overflowX) : "";
    const room = vertical ? n.scrollHeight - n.clientHeight : n.scrollWidth - n.clientWidth;
    if (room > 1 && /^(auto|scroll|overlay)$/.test(ov)) {
      const at = vertical ? n.scrollTop : n.scrollLeft;
      if ((sign < 0 && at > 0) || (sign > 0 && at < room - 1)) {
        n.scrollBy(vertical ? { top: sign * SCROLL_STEP_PX } : { left: sign * SCROLL_STEP_PX });
        return true;
      }
    }
  }
  const page = doc.scrollingElement;
  if (page) page.scrollBy(vertical ? { top: sign * SCROLL_STEP_PX } : { left: sign * SCROLL_STEP_PX });
  return false;
}

/**
 * What the browser would have done for a REAL key nobody prevented, done for a synthetic one.
 * Exported for tests. Returns a word for what it did ("click" | "step" | "caret" | "scroll" | "").
 * @param {Document} doc
 * @param {Element} el    the event's target
 * @param {string} key
 */
export function applyDefault(doc, el, key) {
  if (!el || el === doc.body || el === doc.documentElement) {
    if (ARROW_DIR[key] && doc.body) { scrollBox(doc, doc.body, ARROW_DIR[key]); return "scroll"; }
    return "";
  }
  if (key === "Enter") {
    if (CLICKS_ON_ENTER(el) && !el.disabled && typeof el.click === "function") { el.click(); return "click"; }
    return "";
  }
  const dir = ARROW_DIR[key];
  if (!dir) return "";
  const desc = describe(el);
  if (ownsArrow(desc, dir)) {
    if (desc.tag === "input" && (desc.type === "range" || desc.type === "number")) {
      step(el, dir === "up" || dir === "right");
      return "step";
    }
    if (desc.tag === "select") return "";                     // nav-dom steps a select itself
    if (dir === "left" || dir === "right") { moveCaret(el, dir); return "caret"; }
    return "";                                                // a textarea's Up / Down: left alone
  }
  scrollBox(doc, el, dir);
  return "scroll";
}

// --- the poller ---------------------------------------------------------------------------------

/**
 * @param {object} [o]
 * @param {Window}   [o.win]      navigator, rAF, KeyboardEvent, the connect events
 * @param {Document} [o.doc]
 * @param {boolean}  [o.enabled]  the `keys.gamepad` setting at start (setEnabled changes it)
 * @param {() => number} [o.now]  ms (performance.now)
 * @returns {{ start(): void, stop(): void, setEnabled(on: boolean): void,
 *             readonly supported: boolean, readonly polling: boolean, poll(): void }}
 *   poll() runs one frame by hand (tests; the loop calls it).
 */
export function createGamepad({
  win = globalThis.window, doc = globalThis.document, enabled = true,
  now = () => (globalThis.performance ? performance.now() : Date.now()),
} = {}) {
  const nav = win && win.navigator;
  const supported = !!nav && typeof nav.getGamepads === "function";
  const repeater = createRepeater();
  let on = !!enabled;
  let started = false;
  let frame = null;
  let last = new Set();
  const perPad = new Map();      // pad index → its last controls (stick hysteresis)

  function pads() {
    try { return Array.from(nav.getGamepads() || []).filter((p) => p && p.connected !== false); }
    catch { return []; }
  }

  function send(type, key, repeat) {
    const target = (doc.activeElement && doc.activeElement !== doc.documentElement ? doc.activeElement : null) || doc.body;
    if (!target) return;
    const KE = win.KeyboardEvent || globalThis.KeyboardEvent;
    const ev = new KE(type, { key, code: /^Gamepad/.test(key) ? "" : key, bubbles: true, cancelable: true, composed: true, repeat });
    try { Object.defineProperty(ev, "fromPad", { value: true }); } catch { /* frozen event: input-mode then reads the key */ }
    target.dispatchEvent(ev);
    if (type === "keydown" && !ev.defaultPrevented) {
      try { applyDefault(doc, target, key); } catch (e) { report(e); }
    }
  }

  function poll() {
    if (!on || !supported) return;
    if (doc.hidden) { repeater.reset(); last = new Set(); return; }
    const all = new Set();
    const seen = new Set();
    for (const p of pads()) {
      const c = controlsOf(p, perPad.get(p.index) || new Set());
      perPad.set(p.index, c);
      seen.add(p.index);
      for (const x of c) all.add(x);
    }
    for (const i of [...perPad.keys()]) if (!seen.has(i)) perPad.delete(i);
    const { presses, releases } = repeater.step(now(), all);
    for (const r of releases) send("keyup", keyFor(r), false);
    for (const p of presses) send("keydown", keyFor(p.control), p.repeat);
    last = all;
  }

  function loop() {
    frame = null;
    if (!started || !on) return;
    poll();
    if (pads().length || last.size) frame = win.requestAnimationFrame(loop);   // idle until a pad connects
  }

  function wake() {
    if (started && on && supported && frame == null) frame = win.requestAnimationFrame(loop);
  }

  function onConnect() { wake(); }
  function onDisconnect() { wake(); }   // one more frame releases whatever the pad held

  return {
    start() {
      if (started || !supported) return;
      started = true;
      win.addEventListener("gamepadconnected", onConnect);
      win.addEventListener("gamepaddisconnected", onDisconnect);
      wake();                            // a pad connected before this page loaded
    },
    stop() {
      if (!started) return;
      started = false;
      win.removeEventListener("gamepadconnected", onConnect);
      win.removeEventListener("gamepaddisconnected", onDisconnect);
      if (frame != null) { win.cancelAnimationFrame(frame); frame = null; }
      repeater.reset(); last = new Set(); perPad.clear();
    },
    setEnabled(v) {
      on = !!v;
      if (!on) { repeater.reset(); last = new Set(); perPad.clear(); }
      else wake();
    },
    poll,
    get supported() { return supported; },
    get polling() { return frame != null; },
  };
}
