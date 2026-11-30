/*
 * stage-footer.js — the stage footer (§5.43, §5.49): the status line (the song count while idle, else
 * the song on the stage, then VOL · KEY · TEMPO · MELODY · OFFSET, each between a − and a +), its
 * steps, ⏭, and the seek bar along the bottom edge. Moved out of app.js (I10).
 *
 * It writes no playback state (§5.29 rule 1). What the status line shows arrives as call-time
 * arguments — status({ song, playing, loading, key }), from app.js whenever one of them changes
 * (I15: never every frame) — and the settings are read when it draws. A step changes a setting and
 * says so (actions.showAdjust); app.js's onSettingChanged then redraws the line. ⏭ and every seek
 * are `actions` app.js implements, with the guards only it can check (the end-of-song hand-off, a
 * song still loading).
 *
 * The seek bar is a slider too (I13): focusable (Tab, or the D-pad's ↓ from the footer), ← / →
 * step it 5 s, Home / End go to the start / the end, and a screen reader hears where the song is
 * ("1:23 of 4:05"). On a TV the arrows are the D-pad, so it takes ← / → (and Home / End) ONLY while
 * it has focus, and prevents them whether or not a seek is possible then — a key it owns never
 * moves focus off it. ↑ / ↓ are left alone: spatial navigation takes focus up into the footer.
 *
 * No DOM access at import time.
 */

import { keyName } from "./melody.js";
import { melodyLevel, melodyLevelSettings, nextMelodyLevel, melodyLevelLabel } from "./music-fx.js";

/** − / + on VOL and the volumeUp / volumeDown keys: 5 %. */
export const VOLUME_STEP = 0.05;
/** 0–100 % (Rae: no boost past 100; song loudness is evened out already). Phones are capped too. */
export const VOLUME_MAX = 1;
/** − / + on TEMPO and the tempo keys. */
export const TEMPO_STEP = 0.05;
/** − / + on OFFSET and the offset keys: 10 ms a press (Rae, 2026-11-24). */
export const OFFSET_STEP_MS = 10;

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
/** audio.volume as the engines play it: 0…VOLUME_MAX. */
export const volumeOf = (settings) => clamp(Number(settings.get("audio.volume")) || 0, 0, VOLUME_MAX);
/** The melody guide's level, 0–4 (Off · 25 · 50 · 75 · 100 %, music-fx.js). */
export const melodyOf = (settings) => melodyLevel(settings.get("guide.vocal.volume"), settings.get("guide.vocal.mute"));
/** A transpose as the status line and the toast write it: "+2", "0", "-3". */
export const fmtKey = (s) => (s > 0 ? "+" : "") + s;
// The detected root ("F", "Am" for a minor key).
const keyRoot = (pc, mode) => keyName(pc, mode, true).split(" ")[0] + (mode === "minor" ? "m" : "");

/**
 * What the status line shows for this state — pure; the settings it reads are STATUS_SETTINGS.
 * KEY: the detected root, "F → G" once transposed; without a detected key (audio, video, nothing
 * loaded) the transpose alone, "+2" / "0".
 * @param {{get(path:string):*}} settings
 * @param {{song?:object|null, playing?:boolean, loading?:boolean, key?:object|null, songText?:string}} st
 *   song: the song on the stage (null: none) · playing: it plays now · loading: a play* has not taken
 *   the stage yet · key: its detected key ({keyPc, mode, source}) · songText: the idle line
 */
export function statusTexts(settings, { song = null, playing = false, loading = false, key = null, songText = "" } = {}) {
  const semis = Number(settings.get("audio.key")) || 0;
  let keyText = fmtKey(semis);
  if (song && key && key.source !== "none") {
    const orig = keyRoot(key.keyPc, key.mode);
    keyText = semis ? `${orig} → ${keyRoot(key.keyPc + semis, key.mode)}` : orig;
  }
  const title = song ? [song.name || "(untitled)", song.artistName].filter(Boolean).join(" — ") : "";
  const k = melodyOf(settings);
  const off = Number(settings.get("lyrics.offsetMs")) || 0;
  return {
    idle: !song && !loading,
    songs: songText,
    now: song ? `${playing ? "▶" : "❚❚"} ${title}` : "",
    volume: String(Math.round(volumeOf(settings) * 100)),
    key: keyText,
    tempo: `${(Number(settings.get("audio.tempo")) || 1).toFixed(2)}×`,
    melody: k ? String(k * 25) : "Off",
    offset: `${off > 0 ? "+" : ""}${off}`,
  };
}

/**
 * The settings the status line shows (VOL · KEY · TEMPO · MELODY · OFFSET). It is redrawn when one
 * of them changes, never every frame (I15) — app.js onSettingChanged asks showsOnStatusLine(path).
 */
export const STATUS_SETTINGS = Object.freeze([
  "audio.volume", "audio.key", "audio.tempo", "guide.vocal.volume", "guide.vocal.mute", "lyrics.offsetMs",
]);

/** Does a change at `path` reach the status line? "*" (a reset), one of STATUS_SETTINGS, or an
 *  object above or below one ("guide.vocal" set whole). */
export function showsOnStatusLine(path) {
  if (path === "*") return true;
  if (typeof path !== "string" || !path) return false;
  return STATUS_SETTINGS.some((p) => p === path || p.startsWith(`${path}.`) || path.startsWith(`${p}.`));
}

/** One ← / → step of the slider, and of the seekBack / seekForward shortcuts (keymap.js). */
export const SEEK_STEP_SEC = 5;
/** aria-valuenow / -valuetext are rewritten at most this often while the song plays (and at once on a seek). */
export const SEEK_ARIA_MS = 1000;

/** Seconds → "m:ss" ("h:mm:ss" from an hour). Negative, NaN or missing → "0:00". */
export function fmtClock(sec) {
  const s = Number.isFinite(sec) && sec > 0 ? Math.floor(sec) : 0;
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  const ss = String(r).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** The slider's aria-valuetext: "1:23 of 4:05"; the position alone while the length is unknown. */
export function seekText(t, d) {
  return Number.isFinite(d) && d > 0 ? `${fmtClock(t)} of ${fmtClock(d)}` : fmtClock(t);
}

/**
 * What a key does on the focused slider: -1 / +1 (a step back / forward), "start", "end", or null
 * (not the slider's key). A Ctrl / ⌘ / Alt chord is never the slider's (Alt+← is the browser's Back).
 */
export function seekKeyStep(ev) {
  if (!ev || ev.ctrlKey || ev.metaKey || ev.altKey) return null;
  switch (ev.key) {
    case "ArrowLeft": return -1;
    case "ArrowRight": return 1;
    case "Home": return "start";
    case "End": return "end";
    default: return null;
  }
}

const clamp01 = (f) => (Number.isFinite(f) ? Math.max(0, Math.min(1, f)) : 0);

/**
 * @param {object} o
 * @param {HTMLElement} o.el    #seek-track (role="slider", tabindex="0")
 * @param {HTMLElement} [o.bar] #seekbar, the filled part
 * @param {object} o.actions    app.js: { canSeek() → bool, seekBy(sec), seekFraction(0..1) } — each
 *                              checks the playback guards itself and does nothing when it cannot seek
 * @param {Document} [o.doc]
 * @param {() => number} [o.now]  wall clock in ms (injected for tests)
 * @returns {{ wire(), show(t, d, opts?), clear(), leave(), readonly dragging: boolean }}
 */
export function createSeekBar({ el, bar = null, actions = {}, doc = globalThis.document, now = () => Date.now() } = {}) {
  if (!el) throw new TypeError("createSeekBar: el is required");
  const can = () => { try { return !!(actions.canSeek && actions.canSeek()); } catch { return false; } };
  let wired = false;
  let dragging = false;
  let shownWidth = null;      // the width last written (the bar moves every frame: write only a change)
  let ariaAt = -Infinity;     // when aria-valuenow / -valuetext were last written
  const aria = { max: null, now: null, text: null };

  function setAttr(name, key, value) {
    if (aria[key] === value) return;
    aria[key] = value;
    el.setAttribute(name, value);
  }

  function writeAria(t, d) {
    // valuenow stays inside 0…valuemax: with no length yet both are 0 and the text says where it is.
    const max = Number.isFinite(d) && d > 0 ? Math.floor(d) : 0;
    const pos = max > 0 && Number.isFinite(t) && t > 0 ? Math.min(max, Math.floor(t)) : 0;
    setAttr("aria-valuemax", "max", String(max));
    setAttr("aria-valuenow", "now", String(pos));
    setAttr("aria-valuetext", "text", seekText(t, d));
  }

  /**
   * The song is at `t` of `d` seconds (the rAF loop, every frame; a seek, with force). The bar's width
   * is written when it changed; the aria values at most every SEEK_ARIA_MS, or at once with `force`.
   */
  function show(t, d, { force = false } = {}) {
    if (bar && Number.isFinite(d) && d > 0) {
      const w = `${(Math.min(100, Math.max(0, t / d) * 100)).toFixed(2)}%`;
      if (w !== shownWidth) { shownWidth = w; bar.style.width = w; }
    }
    const ms = now();
    if (force || ms - ariaAt >= SEEK_ARIA_MS) { ariaAt = ms; writeAria(t, d); }
  }

  /** The stage cleared: back to the start, nothing to seek. */
  function clear() {
    if (bar && shownWidth !== "0%") { shownWidth = "0%"; bar.style.width = "0%"; }
    ariaAt = -Infinity;
    writeAria(0, 0);
  }

  /** The stage went idle (the bar hides): focus on it goes to #stage, never <body>. */
  function leave() {
    if (!doc || doc.activeElement !== el) return;
    const stage = doc.getElementById("stage");
    if (stage && typeof stage.focus === "function") {
      try { stage.focus({ preventScroll: true }); } catch { /* detached */ }
    }
  }

  function fractionAt(e) {
    const r = el.getBoundingClientRect();
    return clamp01((e.clientX - r.left) / (r.width || 1));
  }

  function wire() {
    if (wired) return;
    wired = true;
    // A press or a drag anywhere along the bottom edge.
    el.addEventListener("pointerdown", (e) => {
      if (!can()) return;
      dragging = true;
      el.classList.add("dragging");
      try { el.setPointerCapture(e.pointerId); } catch { /* not capturable */ }
      actions.seekFraction(fractionAt(e));
    });
    el.addEventListener("pointermove", (e) => { if (dragging) actions.seekFraction(fractionAt(e)); });
    const end = () => { dragging = false; el.classList.remove("dragging"); };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    // Its keys while focused: prevented, so the key router (and spatial navigation) never sees them.
    el.addEventListener("keydown", (e) => {
      if (e.defaultPrevented || e.isComposing) return;
      const how = seekKeyStep(e);
      if (how === null) return;
      e.preventDefault();
      if (how === "start") actions.seekFraction(0);
      else if (how === "end") actions.seekFraction(1);
      else actions.seekBy(how * SEEK_STEP_SEC);
    });
  }

  return { wire, show, clear, leave, get dragging() { return dragging; } };
}

/**
 * The footer: the status line, its − + steps, ⏭ and the seek bar.
 * @param {object} o
 * @param {{get(path:string):*, set(path:string, v:*):void}} o.settings
 * @param {object} o.actions  app.js: { showAdjust(text), next(), canSeek(), seekBy(sec), seekFraction(0..1) }
 * @param {Document} [o.doc]
 * @param {() => number} [o.now]  wall clock in ms (the seek bar's aria pace; injected for tests)
 * @returns {{ wire(), status(st), setSongCount(n), setSongText(text), adjustVolume(d), adjustKey(d),
 *   adjustTempo(d), nudgeOffset(d), stepMelody(), stepMelodyBy(d), readonly seekBar }}
 *   Each step returns true (handled, for the key router's actions).
 */
export function createStageFooter({ settings, actions = {}, doc = globalThis.document, now = () => Date.now() } = {}) {
  if (!settings) throw new TypeError("createStageFooter: settings is required");
  const $ = (id) => (doc && typeof doc.getElementById === "function" ? doc.getElementById(id) : null);
  const say = (text) => { if (typeof actions.showAdjust === "function") actions.showAdjust(text); };
  let songText = "Loading…";   // the idle line: "Loading…", "Building the song list…", "12,345 songs"
  let wired = false;
  let seekBar = null;

  const putText = (id, text) => { const el = $(id); if (el && el.textContent !== text) el.textContent = text; };
  const putHidden = (id, hidden) => { const el = $(id); if (el && el.hidden !== hidden) el.hidden = hidden; };

  /** Draw the status line for this state (every write change-guarded). */
  function status(st = {}) {
    const t = statusTexts(settings, { ...st, songText });
    putHidden("st-songs", !t.idle);
    putText("st-songs", t.songs);
    putHidden("st-now", !st.song);
    putText("st-now", t.now);
    putHidden("st-next", !st.song);   // ⏭ only while a song is loaded
    putText("st-volume", t.volume);
    putText("st-key", t.key);
    putText("st-tempo", t.tempo);
    putText("st-melody", t.melody);
    putText("st-offset", t.offset);
  }

  // The steps: each writes its setting (→ app.js onSettingChanged: the engines and the status line)
  // and says the new value in the adjust toast.
  function adjustVolume(delta) {
    const v = Math.round(clamp(volumeOf(settings) + delta, 0, VOLUME_MAX) * 100) / 100;
    settings.set("audio.volume", v);
    say(`Volume ${Math.round(v * 100)}%`);
    return true;
  }
  function adjustKey(delta) {
    const k = clamp((Number(settings.get("audio.key")) || 0) + delta, -12, 12);
    settings.set("audio.key", k);
    say(`Key ${fmtKey(k)}`);
    return true;
  }
  function adjustTempo(delta) {
    // 0.5–1.5, rounded to the hundredth so steps never drift (0.95 + 0.05 is 1, not 0.9999…).
    const rate = Math.round(clamp((Number(settings.get("audio.tempo")) || 1) + delta, 0.5, 1.5) * 100) / 100;
    settings.set("audio.tempo", rate);
    say(`Tempo ${rate.toFixed(2)}×`);
    return true;
  }
  function nudgeOffset(delta) {
    const v = clamp((Number(settings.get("lyrics.offsetMs")) || 0) + delta, -2000, 2000);
    settings.set("lyrics.offsetMs", v);   // → app.js applyVisualSettings moves ⚙'s slider and its label
    say(`Lyrics offset ${v > 0 ? "+" : ""}${v} ms`);
    return true;
  }
  function setMelody(k) {
    for (const [key, v] of Object.entries(melodyLevelSettings(k))) settings.set(`guide.vocal.${key}`, v);
    say(`Melody ${melodyLevelLabel(k)}`);
    return true;
  }
  /** F2 / M / Blue: the next of the five levels (round). */
  const stepMelody = () => setMelody(nextMelodyLevel(melodyOf(settings)));
  /** − / + on MELODY and the melodyUp / melodyDown keys: one level (25 %), clamped. */
  const stepMelodyBy = (d) => setMelody(clamp(melodyOf(settings) + d, 0, 4));

  /** The − + steps, ⏭ and the seek bar. Installed with the shell, so they work while the catalogue loads. */
  function wire() {
    if (wired) return;
    wired = true;
    const on = (id, fn) => { const el = $(id); if (el) el.addEventListener("click", () => fn()); };
    on("st-volume-down", () => adjustVolume(-VOLUME_STEP));
    on("st-volume-up", () => adjustVolume(VOLUME_STEP));
    on("st-key-down", () => adjustKey(-1));
    on("st-key-up", () => adjustKey(1));
    on("st-tempo-down", () => adjustTempo(-TEMPO_STEP));
    on("st-tempo-up", () => adjustTempo(TEMPO_STEP));
    on("st-melody-down", () => stepMelodyBy(-1));
    on("st-melody-up", () => stepMelodyBy(1));
    on("st-offset-down", () => nudgeOffset(-OFFSET_STEP_MS));
    on("st-offset-up", () => nudgeOffset(OFFSET_STEP_MS));
    on("st-next", () => { if (typeof actions.next === "function") actions.next(); });   // the N key's skip + toast
    // The seek bar: a press or a drag, and the slider's keys. Every seek is app.js's (canSeek: A10).
    const track = $("seek-track");
    if (track) {
      seekBar = createSeekBar({
        el: track, bar: $("seekbar"), doc, now,
        actions: { canSeek: actions.canSeek, seekBy: actions.seekBy, seekFraction: actions.seekFraction },
      });
      seekBar.wire();
      seekBar.clear();
    }
  }

  return {
    wire, status,
    /** The idle line, as a count of songs (drawn by the next status()). */
    setSongCount(n) { songText = `${Number(n || 0).toLocaleString()} songs`; },
    /** The idle line, as words ("Building the song list…", "No catalogue"). */
    setSongText(text) { songText = String(text ?? ""); },
    adjustVolume, adjustKey, adjustTempo, nudgeOffset, stepMelody, stepMelodyBy,
    /** The seek bar (createSeekBar), once wired; null before. */
    get seekBar() { return seekBar; },
  };
}
