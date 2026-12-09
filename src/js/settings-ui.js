/*
 * settings-ui.js — the ⚙ settings panel, driven by a single control SCHEMA.
 *
 * Each panel control is described ONCE in SETTINGS_SCHEMA (its element id, the
 * settings path, its type, and — for ranges — a label formatter). That one entry
 * drives both directions:
 *   - autoBind()  attaches the change/input listener → settings.set (+ label)
 *   - autoSync()  pushes the stored value back onto the control (+ label)
 * So adding a setting is: config.js default + index.html control + one schema row
 * (+ optionally a branch in the player's onSettingChanged for its side effect).
 *
 * The mic-enable button is an action, not a setting, so it's wired by hand in
 * wireSettings() (as are the calibrate, backup and reset buttons; Settings → Library's
 * Rebuild is library-settings.js). What a setting change *does* still lives in the
 * player's onSettingChanged (Settings calls it on every change).
 */

import { getCacheStatus } from "./asset-cache.js";
import { melodyLevel, melodyLevelSettings } from "./music-fx.js";
// The dialog's own "why calibration cannot run" (pure), so the button says exactly what it says.
import { calibrateUnavailable } from "./ui/calibrate-ui.js";
import { SUNG_COLOUR_PRESETS, isPresetColor } from "./sung-colours.js";
import { scoreModeOf } from "./fun-score.js";

const $ = (id) => document.getElementById(id);
const pct = (v) => `${Math.round(v * 100)}%`;
const mb = (bytes) => `${(bytes / 1048576).toFixed(bytes < 10485760 ? 1 : 0)} MB`;
// M10: the music reverb / chorus level (0–4) by name, and an EQ band's gain. A stored value off the
// scale (a hand-edited or imported setting) shows as its number; a missing band shows as 0 dB.
const FX_LEVEL_NAMES = ["Off", "Low", "Normal", "High", "Max"];
const fxLevelLabel = (v) => FX_LEVEL_NAMES[v] ?? `${v}`;
const dbLabel = (v) => { const n = Number(v) || 0; return `${n > 0 ? "+" : ""}${n} dB`; };
const EQ_BAND_COUNT = 10;   // music-fx.js EQ_BANDS (31 Hz … 16 kHz); the rows are in index.html

// type: "range" (number) · "check" (boolean) · "select"/"text" (string)
// valId: label element id (defaults to `${id}-val`) · fmt: label text for ranges
// clean: optional (value) → value applied before the value is stored (and shown back in the control)
const SETTINGS_SCHEMA = [
  // overall font size (extra small/small/medium/large) + color theme
  { id: "set-fontsize", path: "ui.fontSize", type: "select" },
  { id: "set-theme", path: "ui.theme", type: "select" },
  // the stage: TV overscan inset + key hints (keys mode only)
  { id: "set-overscan", path: "ui.overscanPct", type: "range", fmt: (v) => `${+v}%` },
  { id: "set-key-hints", path: "ui.keyHints", type: "check" },
  // a game controller drives the app (2026-11-30)
  { id: "set-gamepad", path: "keys.gamepad", type: "check" },
  // lyrics
  { id: "set-offset", path: "lyrics.offsetMs", type: "range", fmt: (v) => `${v} ms` },
  { id: "set-bt", path: "bt.enabled", type: "check" }, // Lyrics → Timing in index.html

  { id: "set-smooth", path: "lyrics.smooth", type: "check" },
  { id: "set-lines", path: "lyrics.lineCount", type: "range", fmt: (v) => `${v}` },
  { id: "set-merge", path: "lyrics.mergeLines", type: "range", fmt: (v) => `${v}` },
  { id: "set-width", path: "lyrics.lineWidthPct", type: "range", fmt: (v) => `${v}%` },
  { id: "set-font", path: "lyrics.fontScale", type: "range", fmt: (v) => `${(+v).toFixed(2)}×` },
  { id: "set-tc", path: "titleCard.seconds", type: "range", fmt: (v) => `${(+v).toFixed(1)} s` },
  // lyric style + the stage style's look (lyrics-stage.js)
  { id: "set-lyric-style", path: "lyrics.style", type: "select" },
  { id: "set-stage-rows", path: "lyrics.stage.rows", type: "select" },
  { id: "set-stage-align", path: "lyrics.stage.align", type: "select" },
  { id: "set-stage-position", path: "lyrics.stage.position", type: "select" },
  { id: "set-stage-anim", path: "lyrics.stage.animation", type: "select" },
  { id: "set-stage-color", path: "lyrics.stage.color", type: "text" },   // <input type=color>: a string, on change
  { id: "set-stage-random", path: "lyrics.stage.randomColor", type: "check" },
  { id: "set-stage-outline", path: "lyrics.stage.outline", type: "range", fmt: (v) => `${(+v).toFixed(1).replace(/\.0$/, "")}` },
  { id: "set-stage-shadow", path: "lyrics.stage.shadow", type: "check" },
  { id: "set-stage-countdown", path: "lyrics.stage.countdown", type: "check" },
  { id: "set-stage-interlude", path: "lyrics.stage.interlude", type: "check" },
  // M11 the background behind the lyrics (plan §5.22). The category's options are the server's
  // folders (setBgCategories, from app.js); the Camera option is disabled on an insecure page.
  { id: "set-bg-mode", path: "bg.mode", type: "select" },
  { id: "set-bg-category", path: "bg.category", type: "select" },
  { id: "set-bg-dim", path: "bg.dim", type: "range", fmt: pct },
  { id: "set-bg-change", path: "bg.changeOnSong", type: "check" },
  { id: "set-bg-interval", path: "bg.photo.intervalSec", type: "range", fmt: (v) => `${+v} s` },
  { id: "set-bg-anim", path: "bg.photo.animation", type: "select" },
  { id: "set-bg-facing", path: "bg.camera.facing", type: "select" },
  { id: "set-bg-mirror", path: "bg.camera.mirror", type: "select" },
  // midi mode (channel mixer band)
  { id: "set-midimode", path: "midiMode.enabled", type: "check" },
  // M10 music sound (plan §5.18–§5.20): drums and the key, the synth's reverb / chorus, the music
  // EQ (ten Custom bands, shown only while the preset is Custom) and evening out song loudness
  { id: "set-transpose-drums", path: "audio.transposeDrums", type: "check" },
  { id: "set-music-reverb", path: "audio.reverb", type: "range", fmt: fxLevelLabel },
  { id: "set-music-chorus", path: "audio.chorus", type: "range", fmt: fxLevelLabel },
  { id: "set-synth-quality", path: "audio.synthQuality", type: "select" },   // read at start-up (synth-quality.js)
  { id: "set-eq-preset", path: "audio.eq.preset", type: "select" },
  // One row per band, each a nested array path: settings.set("audio.eq.gains.3", v) writes index 3
  // of the stored array in place (settings.js walks the dot path into arrays as it does objects).
  ...Array.from({ length: EQ_BAND_COUNT }, (_, i) => ({ id: `set-eq-${i}`, path: `audio.eq.gains.${i}`, type: "range", fmt: dbLabel })),
  { id: "set-loudness", path: "audio.loudness.enabled", type: "check" },
  { id: "set-loudness-target", path: "audio.loudness.targetDb", type: "range", fmt: (v) => `${+v} dB` },
  // key detection
  { id: "set-key-auto", path: "key.autoDetect", type: "check" },
  { id: "set-key-badge", path: "key.showBadge", type: "check" },
  // chords
  { id: "set-chords", path: "chords.enabled", type: "check" },
  { id: "set-chords-simplify", path: "chords.simplify", type: "check" },
  // pitch guide
  { id: "set-guide", path: "guide.enabled", type: "check" },
  { id: "set-guide-win", path: "guide.windowSec", type: "range", fmt: (v) => `${(+v).toFixed(1)} s` },
  // The band is sized in the stage's scale unit (16 px at the 1280×720 reference), so the label
  // shows rows of that unit, not pixels. The stored value and its range are unchanged.
  { id: "set-guide-h", path: "guide.height", type: "range", fmt: (v) => `${(v / 16).toFixed(1)} rows` },
  { id: "set-guide-ch", path: "guide.channel", type: "range", fmt: (v) => (v < 0 ? "auto" : `${+v + 1}`) },
  { id: "set-guide-mic", path: "guide.showMic", type: "check" },
  { id: "set-guide-trail", path: "guide.trail", type: "check" },
  { id: "set-guide-score", path: "guide.scoring", type: "check" },
  // score (videoke) — the engine itself; guide.scoring above is just the on-guide number
  { id: "set-score", path: "score.enabled", type: "check" },
  { id: "set-score-card", path: "score.card", type: "check" },
  { id: "set-score-golden", path: "score.golden", type: "check" },
  // M9: per-note / per-line chips while singing; the difficulty (applies from the next song)
  { id: "set-score-feedback", path: "score.feedback", type: "select" },
  { id: "set-score-difficulty", path: "score.difficulty", type: "select" },
  // scoring modes (2026-12-02): real / fun / auto, the dice's two knobs, the comment's tone + language
  { id: "set-score-mode", path: "score.mode", type: "select" },
  { id: "set-score-randomness", path: "score.randomness", type: "range", fmt: (v) => `${+v}%` },
  { id: "set-score-jackpot", path: "score.jackpot", type: "range", fmt: (v) => (+v ? `${+v}%` : "never") },
  { id: "set-score-trash", path: "score.trashTalk", type: "check" },
  { id: "set-score-lang", path: "score.commentLang", type: "select" },
  { id: "set-score-funlabel", path: "score.funLabel", type: "check" },
  { id: "set-score-reveal", path: "score.reveal", type: "check" },
  // the leaderboard (M6): record a row per scored song + the name a host-added song ranks under
  { id: "set-score-rankings", path: "score.rankings", type: "check" },
  { id: "set-score-host", path: "score.hostPlayer", type: "text", clean: cleanPlayerName },
  // queue fairness + reactions (party behaviour)
  { id: "set-fairplay", path: "queue.fairPlay", type: "check" },
  { id: "set-maxper", path: "queue.maxPerGuest", type: "range", fmt: (v) => (+v ? `${v}` : "off") },
  { id: "set-reactions", path: "reactions.enabled", type: "check" },
  { id: "set-reactions-sound", path: "reactions.sound", type: "check" },
  { id: "set-gv-solo", path: "guide.vocal.solo", type: "check" },
  { id: "set-foot-autohide", path: "ui.footer.autoHide", type: "check" },
  { id: "set-foot-hide", path: "ui.footer.hideSec", type: "range", fmt: (v) => `${(+v).toFixed(1)} s` },
  // microphone
  { id: "set-mic-vol", path: "mic.volume", type: "range", fmt: pct },
  { id: "set-mic-aec", path: "mic.echoCancellation", type: "check" },
  { id: "set-mic-ns", path: "mic.noiseSuppression", type: "check" },
  { id: "set-mic-agc", path: "mic.autoGainControl", type: "check" },
  { id: "set-mic-hp", path: "mic.highpass", type: "check" },
  { id: "set-mic-gate", path: "mic.gate", type: "check" },
  { id: "set-mic-gate-th", path: "mic.gateThresholdDb", type: "range", valId: "set-mic-gate-val", fmt: (v) => `${v} dB` },
  // M9: the voice's delay to the pitch detector — the scorer reads the melody this much earlier
  { id: "set-mic-latency", path: "mic.latencyMs", type: "range", fmt: (v) => `${v} ms` },
  { id: "set-mic-echo", path: "mic.echo.enabled", type: "check" },
  { id: "set-mic-echo-mix", path: "mic.echo.mix", type: "range", valId: "set-mic-echo-val", fmt: pct },
  { id: "set-mic-reverb", path: "mic.reverb.enabled", type: "check" },
  { id: "set-mic-reverb-mix", path: "mic.reverb.mix", type: "range", valId: "set-mic-reverb-val", fmt: pct },
  { id: "set-mic-chorus", path: "mic.chorus.enabled", type: "check" },
  { id: "set-mic-chorus-mix", path: "mic.chorus.mix", type: "range", valId: "set-mic-chorus-val", fmt: pct },
  { id: "set-mic-pitch", path: "mic.pitch.enabled", type: "check" },
  { id: "set-mic-pitch-semi", path: "mic.pitch.semitones", type: "range", valId: "set-mic-pitch-val", fmt: (v) => `${v > 0 ? "+" : ""}${v} st` },
  { id: "set-autotune", path: "mic.autotune.enabled", type: "check" },
  { id: "set-autotune-str", path: "mic.autotune.strength", type: "range", fmt: pct },
  { id: "set-autotune-mode", path: "mic.autotune.mode", type: "select" },
  { id: "set-autotune-key", path: "mic.autotune.key", type: "select" }, // keeps "auto" or "0".."11"
  { id: "set-autotune-scale", path: "mic.autotune.scale", type: "select" },
  // youtube search (BYOC) — also toggled by the 🌐 search-row pill
  { id: "set-youtube", path: "youtube.enabled", type: "check" },
  // 11 = the slider max = "always" (query YouTube regardless of local hit count) — see app.js scheduleYoutubeSearch
  { id: "set-youtube-threshold", path: "youtube.autoThreshold", type: "range", fmt: (v) => (+v >= 11 ? "always" : `< ${v} local hits`) },
  { id: "set-youtube-debounce", path: "youtube.debounceMs", type: "range", fmt: (v) => `${(+v / 1000).toFixed(1)} s` },
  { id: "set-youtube-max", path: "youtube.maxResults", type: "range", fmt: (v) => `${v}` },
  { id: "set-youtube-keyword", path: "youtube.keyword", type: "text" },
  // library search: close matches (typos), what Enter does
  { id: "set-search-fuzzy", path: "search.fuzzy", type: "check" },
  { id: "set-enter-action", path: "search.enterAction", type: "select" },
  // song numbers (M8): number keys open the search; a digit-opened panel's idle clear
  { id: "set-keypad", path: "keypad.enabled", type: "check" },
  { id: "set-keypad-idle", path: "keypad.idleSec", type: "range", fmt: (v) => `${+v} s` },
  // remote control (phones) — the QR in ⚙ → Phones & party → Remote (and on the stage, per qrOnStage) opens /remote
  { id: "set-remote", path: "remote.enabled", type: "check" },
  { id: "set-qr-stage", path: "remote.qrOnStage", type: "select" },
  { id: "set-remote-url", path: "remote.baseUrl", type: "text" },
  // M7: the push channel, and what a guest may do beyond Reserve (remote-glue.js gates both)
  { id: "set-remote-push", path: "remote.push", type: "check" },
  { id: "set-guest-playnow", path: "remote.guestPlayNow", type: "check" },
  { id: "set-guest-priority", path: "remote.guestPriority", type: "check" },
];

// Synonyms so intuitive words find a control whose visible label doesn't contain
// them. Keyed by the control's (or action button's) element id. Optional sugar —
// a control without an entry is still searchable by its label + section titles.
const SEARCH_KEYWORDS = {
  // R35 (review, 2026-11-24): the three reset / erase buttons are search hits too.
  "settings-reset": "reset defaults restore factory default settings start over",
  "erase-all": "erase delete clear wipe reset factory all data everything",
  "reset-offset": "reset offset lyrics timing zero",
  "set-fontsize": "font text size extra small medium large scale zoom big display readability",
  "set-overscan": "tv edge crop margin inset safe area border cut off",
  "set-key-hints": "keyboard remote arrows shortcuts help tips",
  "set-qr-stage": "phone qr code stage home idle corner always never guests",
  "set-theme": "dark light color theme appearance mode night day",
  "set-offset": "latency delay sync timing",
  "set-bt": "bluetooth latency",
  "set-tc": "title card intro",
  "set-lyric-style": "videoke karaoke stage scroll two rows machine look",
  "set-stage-rows": "lines portrait four two",
  "set-stage-align": "left right split center position",
  "set-stage-position": "vertical middle centre center bottom height up down place",
  "set-stage-anim": "animation transition fade flip bounce wipe crossfade",
  "set-stage-color": "highlight sung wipe colour color blue",
  "set-stage-swatch-row": "highlight sung wipe colour color preset swatch red pink orange yellow green cyan purple blue",
  "set-stage-random": "random colour color highlight",
  "set-stage-outline": "stroke border thickness",
  "set-stage-countdown": "count in countdown 4 3 2 1 go dots intro",
  "set-stage-interlude": "instrumental break interlude gap",
  "set-bg-mode": "background backdrop wallpaper video videos clip loop photo photos picture pictures slideshow camera webcam bgv bgphoto stage behind lyrics",
  "set-bg-category": "background folder category video photo slideshow",
  "set-bg-dim": "background dim darken dark brightness opacity contrast readability",
  "set-bg-change": "background next change shuffle new song clip photo",
  "set-bg-interval": "background photo slideshow interval seconds timer duration",
  "set-bg-anim": "background photo slideshow animation transition fade slide zoom pan",
  "set-bg-facing": "background camera webcam front back rear selfie facing",
  "set-bg-mirror": "background camera webcam mirror flip selfie",
  "set-midimode": "midi mode channel mixer volume mute solo vu levels",
  "set-transpose-drums": "drums drum kit percussion transpose key change pitch old behaviour behavior midi",
  "set-music-reverb": "music reverb hall room echo space ambience effect midi synth",
  "set-music-chorus": "music chorus thicken width effect midi synth",
  "set-eq-preset": "eq equalizer equaliser tone bass treble boost warm bright vocal clarity speakers tv small custom bands frequency sound",
  "set-loudness": "loudness volume normalize normalise even out level quiet loud match songs gain auto",
  "set-loudness-target": "loudness volume target level normalize normalise db gain",
  "set-key-auto": "transpose signature",
  "set-key-badge": "transpose signature",
  "set-chords": "guitar chord lane strum",
  "set-chords-simplify": "guitar chord triad",
  "set-guide": "melody piano roll pitch",
  "set-gv-level": "melody vocal guide volume level mute off quarter half",
  "set-gv-solo": "melody vocal isolate",
  "set-foot-autohide": "footer auto hide fade status line buttons seek bar controls idle",
  "set-foot-hide": "footer auto hide seconds timeout delay idle",
  "set-mic-vol": "microphone gain",
  "set-mic-aec": "feedback echo cancellation howl",
  "set-mic-gate": "noise feedback",
  "set-mic-echo": "effect delay slapback",
  "set-mic-reverb": "effect hall space",
  "set-mic-chorus": "effect thicken",
  "set-mic-pitch": "shift transpose octave",
  "set-autotune": "pitch correction tune snap",
  "set-youtube": "online stream byoc",
  "set-search-fuzzy": "fuzzy typo spelling misspelled approximate similar search",
  "set-enter-action": "enter key return reserve queue play now search",
  "set-keypad": "keypad number pad digits song number code dial remote keys 0 9 123",
  "set-keypad-idle": "keypad number digits idle timeout clear close seconds",
  "set-gamepad": "gamepad controller game pad joystick xbox steam deck buttons stick dpad d-pad",
  "set-remote": "phone qr code queue guest party mobile control",
  "set-remote-url": "phone qr url tunnel address host",
  "set-remote-push": "phone instant push realtime latency polling stream sse fast",
  "set-guest-playnow": "phone guest play now stop interrupt singer permission",
  "set-guest-priority": "phone guest play next priority jump front queue permission",
  "mic-enable": "microphone singing voice",
  "set-score": "points rating videoke sing grade",
  "set-score-card": "points rating result end of song",
  "set-score-golden": "hooks bonus double weight",
  "set-score-feedback": "verdict perfect excellent great good miss chip popup per note per line feedback",
  "set-score-difficulty": "level easy normal hard pro strict lenient tolerance pitch accuracy",
  "set-score-mode": "fun fake random dice party real auto mode just for fun every song video youtube jackpot randomness luck chance spread label",
  "set-score-randomness": "fun random dice luck spread wild party",
  "set-score-jackpot": "fun jackpot 100 perfect luck dice chance",
  "set-score-trash": "trash talk roast family friendly kids clean comments comment tone funny",
  "set-score-lang": "language filipino tagalog taglish english wika comments comment",
  "set-score-funlabel": "fun dice label mark hide guess real fake party trick",
  "set-score-reveal": "count up reveal roll animation number suspense drumroll",
  "set-mic-latency": "microphone delay lag offset timing sync calibrate calibration ms",
  "mic-calibrate": "calibrate calibration measure latency delay lag clicks loopback microphone timing gate noise",
  "set-score-rankings": "leaderboard ranking top scores high score history player",
  "set-score-host": "player singer name nickname leaderboard ranking host",
  "export-data": "backup save download favorites queue settings json",
  "import-data": "restore load upload backup json",
};

const CAT_STATE_KEY = "karaeoke.settingsUI.v1"; // transient UI: category open/closed

/** Pure: a singer name as the rankings store it — trimmed, inner whitespace collapsed, ≤ 24
 *  characters (code points, so an emoji is never cut in half). "" stays "" (rankings → "Host"). */
export function cleanPlayerName(v) {
  return [...String(v ?? "").replace(/\s+/g, " ").trim()].slice(0, 24).join("").trim();
}

/** Why the Camera background cannot be picked on this page (Q6: getUserMedia needs a secure context). */
export const BG_CAMERA_INSECURE = "Open the app on https or localhost to use the camera";

/**
 * Pure: the Background → Category options. "All" first, then each folder name once (the server
 * sends them sorted). A stored category the list does not have (its folder is gone, or it belongs
 * to the other kind) stays selectable as "<name> (not found)", so the control shows what is
 * really stored instead of a blank. A folder literally named "all" is covered by "All".
 * @param {string[]} names  the folders of the kind on show (bg.list.categories.videos | photos)
 * @param {string} stored   bg.category
 * @returns {{value:string, label:string}[]}
 */
export function bgCategoryOptions(names, stored) {
  const out = [{ value: "all", label: "All" }];
  const seen = new Set(["all", ""]);
  for (const n of Array.isArray(names) ? names : []) {
    const v = String(n ?? "");
    if (seen.has(v)) continue;
    seen.add(v);
    out.push({ value: v, label: v });
  }
  const s = stored == null || stored === "" ? "all" : String(stored);
  if (!seen.has(s)) out.push({ value: s, label: `${s} (not found)` });
  return out;
}

// ---------------------------------------------------------------------------
// The phone's Host tab (Rae, 2026-11-30 — CLAUDE.md §5.59). An unlocked phone sees this panel as
// DATA (remoteDescribe, published by remote-glue) and changes it by element id (remoteApply). The
// panel's own markup is the one source: labels, sections, ranges and options are read from the
// controls, so a control added to index.html + SETTINGS_SCHEMA reaches the phone with no more work.
// ---------------------------------------------------------------------------

/** Controls a phone may change: every SETTINGS_SCHEMA row, the melody level (one select, two
 *  settings, bound by hand) and the Reset offset button. Anything else — mic, calibration, backup,
 *  erase, library, shortcuts — needs the TV itself. A null-prototype map: an id off the network
 *  such as "__proto__" must look up to nothing (§5.22). */
export const REMOTE_CONTROL_IDS = Object.freeze(Object.assign(Object.create(null),
  Object.fromEntries([...SETTINGS_SCHEMA.map((c) => [c.id, true]), ["set-gv-level", true], ["reset-offset", true]])));
/** Shown on the phone but changed only on the TV: turning Remote off from a phone would cut the
 *  phone's own link, and nothing on the phone could turn it back on. */
export const REMOTE_LOCKED_IDS = Object.freeze(["set-remote"]);
const REMOTE_TEXT_MAX = 200;

/**
 * Pure: what kind of control `el` is and the values it accepts, read off the element (an
 * HTMLElement, or a plain object with the same fields in tests).
 * @returns {{type:"check"}|{type:"select", options:{v:string,t:string,off?:true}[]}|
 *   {type:"range", min:number, max:number, step:number}|{type:"color"}|{type:"text", maxLength:number}|
 *   {type:"button"}|null}
 */
export function describeControl(el) {
  if (!el) return null;
  const tag = String(el.tagName || "").toUpperCase();
  if (tag === "BUTTON") return { type: "button" };
  if (tag === "SELECT") {
    const options = [...(el.options || [])].map((o) => {
      const opt = { v: String(o.value), t: String(o.textContent || o.label || o.value).replace(/\s+/g, " ").trim() };
      if (o.disabled) opt.off = true;
      return opt;
    });
    return { type: "select", options };
  }
  if (tag !== "INPUT") return null;
  const type = String(el.type || "text").toLowerCase();
  if (type === "checkbox") return { type: "check" };
  if (type === "color") return { type: "color" };
  if (type === "range") {
    const num = (v, d) => (v === "" || v == null || !Number.isFinite(+v) ? d : +v);
    const min = num(el.min, 0), max = num(el.max, 100);
    const step = el.step === "any" ? 0 : Math.max(0, num(el.step, 1));
    return { type: "range", min, max: Math.max(min, max), step };
  }
  const ml = Number(el.maxLength);
  return { type: "text", maxLength: ml > 0 ? Math.min(ml, REMOTE_TEXT_MAX) : REMOTE_TEXT_MAX };
}

/**
 * Pure: the value a phone sent for a control, as that control would store it — or `undefined` when
 * it must be ignored (`undefined` is the only rejection sentinel: false, 0 and "" are real values).
 * The second gate after the server's token check, exactly as clampRemoteSetting is for guests.
 */
export function remoteControlValue(desc, value) {
  if (!desc || typeof desc !== "object") return undefined;
  switch (desc.type) {
    case "check": return typeof value === "boolean" ? value : undefined;
    case "select": {
      if (typeof value !== "string") return undefined;
      const o = (desc.options || []).find((x) => x.v === value);
      return o && !o.off ? value : undefined;
    }
    case "range": {
      if (typeof value !== "number" || !Number.isFinite(value)) return undefined;
      const { min, max, step } = desc;
      let v = Math.max(min, Math.min(max, value));
      if (step > 0) {
        const places = (String(step).split(".")[1] || "").length;
        v = +(min + Math.round((v - min) / step) * step).toFixed(Math.min(places + 2, 10));
        v = Math.max(min, Math.min(max, v));
      }
      return v;
    }
    case "color": return typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : undefined;
    case "text": {
      if (typeof value !== "string") return undefined;
      // No control characters: this text is drawn on the TV (a singer name, a keyword, a URL).
      return [...value.replace(/[\u0000-\u001f\u007f]/g, "")].slice(0, desc.maxLength || REMOTE_TEXT_MAX).join("");
    }
    case "button": return true;
    default: return undefined;
  }
}

/**
 * Pure token-AND substring match: every whitespace-separated token in `query`
 * must appear in `text` (case-insensitive). Empty query matches everything.
 * Exported for unit testing.
 */
// The Sung colour presets beside the picker (index.html #set-stage-swatches): one list for the TV and
// the phone (sung-colours.js). Re-exported for the tests that read them from here.
export { SUNG_COLOUR_PRESETS, isPresetColor };

export function matchesQuery(text, query) {
  const q = (query || "").trim().toLowerCase();
  if (!q) return true;
  const hay = (text || "").toLowerCase();
  return q.split(/\s+/).every((tok) => hay.includes(tok));
}

/**
 * @param {object} deps
 * @param {object} deps.settings   the Settings store
 * @param {object} deps.mic        the MicEngine (enable button + status)
 * @param {()=>Promise<void>} [deps.onToggleMic]  app-owned mic enable/disable (shared BT guard)
 * @param {()=>void} [deps.onCalibrate]  app-owned: open the calibration dialog (M9)
 * @returns {{ wireSettings, syncSettingsUI, updateMicBtn, updateCalibrateBtn, onOpen, setBgCategories,
 *   remoteDescribe, remoteApply }}
 *   onOpen: the overlay's open hook · updateCalibrateBtn(note?): re-evaluate "Calibrate…" ·
 *   setBgCategories(names): the Background → Category folders for the kind on show (M11) ·
 *   remoteDescribe() / remoteApply(id, value): the phone's Host tab (§5.59)
 */
export function createSettingsUI({ settings, mic, onToggleMic, onCalibrate, onEraseAll, onExportData, onImportData, confirmReset = null }) {
  const label = (c, v) => {
    if (c.type !== "range" || !c.fmt) return;
    const el = $(c.valId || `${c.id}-val`);
    if (el) el.textContent = c.fmt(v);
  };
  const readControl = (c, el) =>
    c.type === "check" ? el.checked : (c.type === "select" || c.type === "text") ? el.value : +el.value;

  function autoBind() {
    for (const c of SETTINGS_SCHEMA) {
      const el = $(c.id);
      if (!el) continue;
      const evt = (c.type === "check" || c.type === "select" || c.type === "text") ? "change" : "input";
      el.addEventListener(evt, () => {
        const val = c.clean ? c.clean(readControl(c, el)) : readControl(c, el);
        if (c.clean && el.value !== val) el.value = val;   // show what was actually kept
        settings.set(c.path, val);
        label(c, val);
      });
    }
  }

  function autoSync() {
    for (const c of SETTINGS_SCHEMA) {
      const el = $(c.id);
      if (!el) continue;
      const val = settings.get(c.path);
      if (c.type === "check") el.checked = val;
      else if (c.type === "select" || c.type === "text") el.value = String(val);
      else { el.value = val; label(c, val); }
    }
  }

  // --- searchable / collapsible settings ---
  // matchable controls + action buttons (the reset / erase buttons since R35, 2026-11-24)
  const LEAF_SEL = ".row, #mic-enable, #mic-calibrate, #export-data, #import-data, #settings-reset, #erase-all, #reset-offset";
  // A "section" for searching: the <section>s, and the danger zone (Erase all) that sits outside them.
  const SEC_SEL = "section, .danger-zone";
  let searchIndex = null;
  let catDefaults = {}; // each category's HTML-default open state, captured before restore

  function buildSearchIndex() {
    const root = document.querySelector(".settings-body");
    const cats = [...root.querySelectorAll(".set-cat")];
    const leaves = [];
    for (const cat of cats) {
      const catText = cat.querySelector("summary")?.textContent || "";
      for (const sec of cat.querySelectorAll(SEC_SEL)) {
        const secText = sec.querySelector("h4")?.textContent || "";
        for (const el of sec.querySelectorAll(LEAF_SEL)) {
          const ctrl = el.matches(".row") ? el.querySelector("input, select") : el;
          const kw = SEARCH_KEYWORDS[ctrl?.id || el.id] || "";
          leaves.push({ el, sec, cat, text: `${el.textContent} ${secText} ${catText} ${kw}` });
        }
      }
    }
    // pure dividers/descriptions to tuck away while searching (not the no-results line)
    const dividers = [...root.querySelectorAll(".sub-h, .hint")].filter((d) => d.id !== "set-no-results");
    return { root, cats, leaves, dividers };
  }

  const loadCatState = () => {
    try { return JSON.parse(localStorage.getItem(CAT_STATE_KEY)) || {}; } catch { return {}; }
  };
  const restoreCatState = () => {
    const st = loadCatState();
    for (const cat of searchIndex?.cats || []) {
      const v = st[cat.dataset.cat];
      if (typeof v === "boolean") cat.open = v;
    }
  };
  const saveCatState = () => {
    const st = {};
    for (const cat of searchIndex?.cats || []) st[cat.dataset.cat] = cat.open;
    try { localStorage.setItem(CAT_STATE_KEY, JSON.stringify(st)); } catch { /* ignore */ }
  };
  // Reset the panel's own layout (category open/closed) back to the HTML defaults and
  // forget the persisted state — the settings-UI half of "Reset to defaults".
  const resetCatState = () => {
    try { localStorage.removeItem(CAT_STATE_KEY); } catch { /* ignore */ }
    for (const cat of searchIndex?.cats || []) {
      const d = catDefaults[cat.dataset.cat];
      cat.open = typeof d === "boolean" ? d : false;
    }
  };

  function applyFilter(q) {
    if (!searchIndex) searchIndex = buildSearchIndex();
    const { root, cats, leaves, dividers } = searchIndex;
    const active = q.trim().length > 0;
    $("set-search-clear").classList.toggle("hidden", !active);

    if (!active) {
      for (const { el } of leaves) el.classList.remove("filtered-out");
      for (const d of dividers) d.classList.remove("filtered-out");
      root.querySelectorAll(SEC_SEL).forEach((s) => s.classList.remove("filtered-out"));
      for (const cat of cats) cat.classList.remove("filtered-out");
      restoreCatState();
      $("set-no-results").classList.add("hidden");
      return;
    }

    let anyVisible = false;
    for (const leaf of leaves) {
      const ok = matchesQuery(leaf.text, q);
      leaf.el.classList.toggle("filtered-out", !ok);
      anyVisible = anyVisible || ok;
    }
    for (const d of dividers) d.classList.add("filtered-out");
    root.querySelectorAll(SEC_SEL).forEach((sec) => {
      const has = [...sec.querySelectorAll(LEAF_SEL)].some((el) => !el.classList.contains("filtered-out"));
      sec.classList.toggle("filtered-out", !has);
    });
    for (const cat of cats) {
      const has = [...cat.querySelectorAll(SEC_SEL)].some((s) => !s.classList.contains("filtered-out"));
      cat.classList.toggle("filtered-out", !has);
      if (has) cat.open = true; // force-open categories with hits (don't persist — see toggle guard)
    }
    $("set-no-results").classList.toggle("hidden", anyVisible);
  }

  function wireSearch() {
    searchIndex = buildSearchIndex();
    // capture each category's HTML-default open state BEFORE restore overwrites the DOM
    for (const cat of searchIndex.cats) catDefaults[cat.dataset.cat] = cat.open;
    restoreCatState();
    const input = $("set-search");
    if (!input) return;
    input.addEventListener("input", () => applyFilter(input.value));
    // Escape in a field WITH text clears it and stops there; in an empty field it is left to
    // the page, where Back closes the panel (the overlay stack owns that).
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && input.value) {
        input.value = ""; applyFilter("");
        e.preventDefault(); e.stopPropagation();
      }
    });
    $("set-search-clear").onclick = () => { input.value = ""; applyFilter(""); input.focus(); };
    // persist manual open/close, but not the force-opens that happen mid-search
    for (const cat of searchIndex.cats) {
      cat.addEventListener("toggle", () => { if (!input.value.trim()) saveCatState(); });
    }
  }

  function updateMicBtn() {
    const btn = $("mic-enable");
    if (!btn) return;
    btn.textContent = mic.enabled ? "🎤 Disable microphone" : "🎤 Enable microphone";
    btn.classList.toggle("on", mic.enabled);
    // Q6: no microphone on an insecure page — disabled, with the reason as its title.
    const insecure = mic.secure === false;
    btn.disabled = insecure && !mic.enabled;
    btn.title = insecure ? (mic.unavailableReason || "") : "";
  }

  // "Calibrate…" (M9): DISABLED, with the reason beside it and as its title, on a page that is
  // not a secure context (a TV box on http://<LAN-IP> has no microphone at all — Q6) or while
  // Bluetooth mode is on. Re-evaluated on every sync (the panel opening, Reset, an import) and
  // by app.js when bt.enabled changes. When it can run, the line shows the last calibration's
  // outcome instead (`note`, e.g. "Mic latency set to 140 ms").
  let calNote = "";
  function updateCalibrateBtn(note) {
    if (typeof note === "string") calNote = note;
    const btn = $("mic-calibrate");
    if (!btn) return;
    const why = calibrateUnavailable({ mic, settings }) || "";
    btn.disabled = !!why;
    btn.title = why;
    const line = $("mic-calibrate-why");
    if (line) line.textContent = why || calNote;
  }

  // The panel is one overlay of the stage-first shell. Opening, closing, Escape/Back, the
  // inert page behind it, focus in and focus back all belong to the overlay stack
  // (ui/overlays-dom.js); #settings-close carries data-ov-close. What is left here is the part
  // only this module knows: bring every control up to date as the panel opens, because values
  // change from outside it (the 🎵 melody button, the steppers, a phone).
  function onOpen() {
    syncSettingsUI();
  }

  // M10: the ten Custom EQ bands show only while the preset is Custom (plan §5.19). They sit in a
  // plain <div hidden>: a .row's own display:flex would beat the UA's [hidden] rule on the rows.
  function updateEqCustom() {
    const wrap = $("set-eq-custom");
    if (wrap) wrap.hidden = settings.get("audio.eq.preset") !== "custom";
  }

  // Scoring modes: the dice's knobs show only in Fun / Auto (a plain <div hidden>, as the EQ bands),
  // and the hint under the section says what the chosen mode scores.
  const SCORE_HINTS = Object.freeze({
    real: "Scored per note against the song's own melody, octave-forgivingly. MIDI songs only, and the mic must be on. Your best per song is remembered, and every scored song gets a row in Songs → Rankings (under the guest's name, or the host singer name).",
    fun: "Just for fun: every song ends with a dice score (MIDI, audio, video and YouTube, mic on or off). With the mic on, singing more scores higher; Randomness sets how much is luck. Never below 50, and 100 only as a jackpot. Fun scores are ranked on their own and never set a best.",
    auto: "A MIDI song sung with the mic on gets its real score; every other song gets a fun dice score. Real and fun scores are ranked separately, and only real ones set a best.",
  });
  function updateScoreMode() {
    const mode = scoreModeOf(settings.get("score.mode"));
    const fun = $("set-score-fun");
    if (fun) fun.hidden = mode === "real";
    const hint = $("set-score-hint");
    if (hint) hint.textContent = SCORE_HINTS[mode];
  }

  // M11 Background → Category: app.js hands over the folder names of the kind on show (videos or
  // photos — the resolved bg.mode) whenever the list or the mode changes; every sync re-applies
  // them, because autoSync sets the select's value before the options it names may exist. The
  // options are rebuilt only when they change (a rebuild under an open select would close it).
  let bgCatNames = [];
  function setBgCategories(names) {
    bgCatNames = Array.isArray(names) ? names.slice() : [];
    updateBgCategories();
  }
  function updateBgCategories() {
    const sel = $("set-bg-category");
    if (!sel) return;
    const stored = settings.get("bg.category");
    const opts = bgCategoryOptions(bgCatNames, stored);
    const key = JSON.stringify(opts);
    if (sel.dataset.opts !== key) {
      sel.replaceChildren(...opts.map(({ value, label }) => {
        const o = document.createElement("option");
        o.value = value;
        o.textContent = label;   // folder names are text, never markup
        return o;
      }));
      sel.dataset.opts = key;
    }
    sel.value = stored == null || stored === "" ? "all" : String(stored);
  }

  // M11 (Q6): the Camera background needs a secure context, as the microphone does. On an insecure
  // page (a TV box on http://<LAN-IP>) the option is disabled, with the reason as its title and on
  // the line under the select. A stored "camera" still shows as selected (backgrounds.js reports
  // "insecure" and calls nothing).
  function updateBgCamera() {
    const insecure = !window.isSecureContext;
    const opt = $("set-bg-mode")?.querySelector('option[value="camera"]');
    if (opt) {
      opt.disabled = insecure;
      opt.title = insecure ? BG_CAMERA_INSECURE : "";
    }
    const why = $("set-bg-why");
    if (why) {
      why.textContent = insecure ? BG_CAMERA_INSECURE : "";
      why.hidden = !insecure;
    }
  }

  // The Sung colour presets: a swatch sets the picker's value and fires its "change" (autoBind saves it);
  // the swatch whose colour is the picker's is aria-pressed.
  function markSwatches() {
    const picker = $("set-stage-color");
    const box = $("set-stage-swatches");
    if (!picker || !box) return;
    for (const b of box.querySelectorAll(".swatch")) b.setAttribute("aria-pressed", String(isPresetColor(picker.value, b.dataset.color)));
  }
  function wireSwatches() {
    const picker = $("set-stage-color");
    const box = $("set-stage-swatches");
    if (!picker || !box) return;
    box.addEventListener("click", (e) => {
      const b = e.target && e.target.closest ? e.target.closest(".swatch") : null;
      if (!b || !b.dataset.color) return;
      picker.value = b.dataset.color;
      picker.dispatchEvent(new Event("change", { bubbles: true }));
    });
    picker.addEventListener("input", markSwatches);
    picker.addEventListener("change", markSwatches);
  }

  let wired = false;   // remoteApply waits for this: before it, a control's change has no listener to save it
  function wireSettings() {
    autoBind();
    wireSwatches();
    wireSearch();
    // autoBind's own listener ran first (registered first), so the setting is already stored.
    const eqPreset = $("set-eq-preset");
    if (eqPreset) eqPreset.addEventListener("change", updateEqCustom);
    const scoreMode = $("set-score-mode");
    if (scoreMode) scoreMode.addEventListener("change", updateScoreMode);
    // The melody's five levels (Rae, 2026-11-24): one select drives guide.vocal.mute + .volume.
    const gvLevel = $("set-gv-level");
    if (gvLevel) gvLevel.addEventListener("change", () => {
      for (const [k, v] of Object.entries(melodyLevelSettings(gvLevel.value))) settings.set(`guide.vocal.${k}`, v);
    });

    // --- action buttons (not settings) ---
    // Delegate to the app's single mic path (same Bluetooth-mode guard as the transport
    // button); fall back to a local toggle if no handler was injected.
    $("mic-enable").onclick = onToggleMic || (async () => {
      $("mic-status").textContent = mic.enabled ? "Stopping…" : "Requesting microphone…";
      if (mic.enabled) mic.disable();
      else await mic.enable();
      updateMicBtn();
    });

    // The calibration dialog is app.js's (it owns the overlays); a click re-checks the reason
    // first, so a state that changed since the last sync can never start it.
    const calBtn = $("mic-calibrate");
    if (calBtn && onCalibrate) {
      calBtn.onclick = () => {
        updateCalibrateBtn();
        if (!calBtn.disabled) onCalibrate();
      };
    }

    // Reset just the lyric offset to 0 (settings.set fans out to applyVisualSettings;
    // syncSettingsUI moves the slider + "0 ms" label back).
    const rOff = $("reset-offset");
    if (rOff) rOff.onclick = () => { settings.set("lyrics.offsetMs", 0); syncSettingsUI(); };

    // R35 (review, 2026-11-24): every setting at once — custom shortcuts, the calibrated mic latency
    // and the EQ included — so it asks first (app.js passes the confirm dialog; Back = Cancel).
    $("settings-reset").onclick = async () => {
      if (typeof confirmReset === "function") {
        let ok = false;
        try { ok = await confirmReset(); } catch (e) { console.error(e); }
        if (!ok) return;
      }
      settings.reset();                 // clears karaeoke.settings.v1 → re-applies defaults + syncs controls
      const s = $("set-search");
      if (s && s.value) { s.value = ""; applyFilter(""); } // drop any active search filter
      resetCatState();                  // clears karaeoke.settingsUI.v1 → default panel layout
    };

    // Backup / restore. Favorites, the queue and every setting exist ONLY in this browser, so
    // the panel must offer a way out that isn't the delete button. Import reloads: modules read
    // their stores at boot, so restoring underneath a live page would show stale state.
    const exp = $("export-data"), imp = $("import-data"), impFile = $("import-file"), st = $("data-status");
    if (exp && onExportData) {
      exp.onclick = () => {
        try {
          const n = onExportData();
          if (st) st.textContent = `Exported ${n} item${n === 1 ? "" : "s"}.`;
        } catch (e) { if (st) st.textContent = "Export failed: " + e.message; }
      };
    }
    if (imp && impFile && onImportData) {
      imp.onclick = () => impFile.click();   // the real <input type=file> stays visually hidden
      impFile.onchange = async () => {
        const file = impFile.files && impFile.files[0];
        impFile.value = "";                  // allow re-picking the same file after a failure
        if (!file) return;
        if (st) st.textContent = "Restoring…";
        try {
          const n = await onImportData(file);
          if (st) st.textContent = `Restored ${n} item${n === 1 ? "" : "s"} — reloading…`;
          setTimeout(() => location.reload(), 600);
        } catch (e) { if (st) st.textContent = "Import failed: " + e.message; }
      };
    }

    // "Erase all app data" — full factory reset (settings + library data + caches). Guarded
    // by a two-step confirm on the button itself (no native dialog, matches the app's style):
    // first click arms + warns, a second click within 4 s performs the irreversible wipe.
    const erase = $("erase-all");
    if (erase && onEraseAll) {
      const orig = erase.textContent;
      let armed = null; // timer handle while armed
      const disarm = () => { clearTimeout(armed); armed = null; erase.textContent = orig; erase.classList.remove("armed"); };
      erase.onclick = () => {
        if (armed) { disarm(); onEraseAll(); return; } // second click → wipe + reload
        erase.textContent = "Click again to erase everything";
        erase.classList.add("armed");
        armed = setTimeout(disarm, 4000);
      };
    }
    wired = true;
  }

  // How much the offline cache is holding, and — the part that matters — whether the browser
  // has started REFUSING writes. That used to fail silently, so repeat plays quietly went back
  // to re-downloading with nothing on screen to explain it.
  function updateCacheStatus() {
    const el = $("cache-status");
    if (!el) return;
    const s = getCacheStatus();
    if (!s.supported) { el.textContent = "Offline cache unavailable in this browser."; return; }
    const base = s.files
      ? `Cached offline: ${s.files} file${s.files === 1 ? "" : "s"}, ${mb(s.bytes)} of ${mb(s.budget)}.`
      : "Nothing cached offline yet.";
    el.textContent = s.quotaExceeded
      ? `${base} Storage is full — songs are re-downloading each play. Erase app data to reclaim it.`
      : base;
    el.classList.toggle("warn", s.quotaExceeded);
  }

  function syncSettingsUI() {
    autoSync();
    markSwatches();
    const gvLevel = $("set-gv-level");
    if (gvLevel) gvLevel.value = String(melodyLevel(settings.get("guide.vocal.volume"), settings.get("guide.vocal.mute")));
    updateEqCustom();
    updateScoreMode();
    updateBgCategories();   // after autoSync: it puts back the stored category's option and value
    updateBgCamera();
    updateMicBtn();
    updateCalibrateBtn();
    updateCacheStatus();
  }

  // --- the phone's Host tab (§5.59) ---
  const squash = (t) => String(t || "").replace(/\s+/g, " ").trim();
  const schemaById = Object.assign(Object.create(null), Object.fromEntries(SETTINGS_SCHEMA.map((c) => [c.id, c])));

  /** A control's label (and its muted note) from its row: the row's first <span>, without the live
   *  value (`…-val`). A button is its own label. */
  function controlLabel(el) {
    if (el.tagName === "BUTTON") return { label: squash(el.textContent), note: "" };
    const row = el.closest(".row");
    const span = row && row !== el ? row.querySelector(":scope > span") : null;
    if (!span) return { label: squash(el.getAttribute("aria-label") || el.id), note: "" };
    let label = "", note = "";
    for (const n of span.childNodes) {
      if (n.nodeType === 3) label += n.textContent;
      else if (n.nodeType === 1) {
        if (n.id && n.id.endsWith("-val")) continue;
        if (n.classList.contains("muted")) note += ` ${n.textContent}`;
        else label += n.textContent;
      }
    }
    return { label: squash(label), note: squash(note) };
  }

  /** What the control holds now, and the words the TV shows for it. */
  function controlValue(el, desc) {
    if (desc.type === "check") return { value: !!el.checked, text: el.checked ? "On" : "Off" };
    if (desc.type === "button") return { value: null, text: "" };
    if (desc.type === "select") {
      const o = el.options[el.selectedIndex];
      return { value: el.value, text: o ? squash(o.textContent) : el.value };
    }
    if (desc.type === "range") {
      const v = +el.value;
      const c = schemaById[el.id];
      return { value: v, text: c && c.fmt ? String(c.fmt(v)) : String(v) };
    }
    return { value: String(el.value), text: String(el.value) };
  }

  /** Hidden by the panel itself (the EQ bands outside Custom) — not by a search filter. */
  function hiddenInPanel(el, root) {
    for (let n = el; n && n !== root; n = n.parentElement) if (n.hidden) return true;
    return false;
  }

  /**
   * The ⚙ panel as data, in its own order: categories → sections → rows. Read from the live
   * controls, so the phone sees exactly what the TV's panel shows (values, labels, options).
   * @returns {{v:1, cats:{title:string, secs:{title:string, rows:object[]}[]}[]}}
   */
  function remoteDescribe() {
    const root = document.querySelector(".settings-body");
    const cats = [];
    if (!root) return { v: 1, cats };
    const locked = new Set(REMOTE_LOCKED_IDS);
    for (const cat of root.querySelectorAll(".set-cat")) {
      const secs = [];
      for (const sec of cat.querySelectorAll("section")) {
        const rows = [];
        let sub = null;   // a .sub-h waits until a control follows it
        for (const el of sec.querySelectorAll(".sub-h, input, select, button")) {
          if (el.classList.contains("sub-h")) { sub = { type: "sub", label: squash(el.textContent) }; continue; }
          if (!el.id || !REMOTE_CONTROL_IDS[el.id]) continue;
          const desc = describeControl(el);
          if (!desc) continue;
          const { label, note } = controlLabel(el);
          const row = { id: el.id, label, ...desc, ...controlValue(el, desc) };
          if (note) row.note = note;
          if (hiddenInPanel(el, root)) row.hidden = true;
          if (el.disabled || locked.has(el.id)) row.locked = true;
          if (sub) { rows.push(sub); sub = null; }
          rows.push(row);
        }
        if (rows.length) secs.push({ title: squash(sec.querySelector("h4")?.textContent), rows });
      }
      if (secs.length) cats.push({ title: squash(cat.querySelector(":scope > summary")?.textContent), secs });
    }
    return { v: 1, cats };
  }

  /**
   * A phone's change, applied through the control itself — its value set and the event the panel
   * listens to fired, so every listener runs exactly as for a change made on the TV (autoBind's
   * save and label, the EQ bands, the melody level's two settings, the swatches). A button is
   * clicked. Returns {id, label, text} for the TV's toast, or null when refused: not a phone
   * control, locked, disabled, or a value the control does not take.
   */
  function remoteApply(id, value) {
    if (!wired || typeof id !== "string" || !REMOTE_CONTROL_IDS[id] || REMOTE_LOCKED_IDS.includes(id)) return null;
    const el = $(id);
    if (!el || el.disabled) return null;
    const desc = describeControl(el);
    const v = remoteControlValue(desc, value);
    if (v === undefined) return null;
    const { label } = controlLabel(el);
    if (desc.type === "button") {
      el.click();
      return { id, label, text: "" };
    }
    if (desc.type === "check") el.checked = v;
    else el.value = String(v);
    if (desc.type === "select" && el.value !== v) return null;   // the option vanished meanwhile
    if (desc.type === "range") el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { id, label, text: controlValue(el, desc).text };
  }

  return { wireSettings, syncSettingsUI, updateMicBtn, updateCalibrateBtn, onOpen, setBgCategories,
    remoteDescribe, remoteApply };
}
