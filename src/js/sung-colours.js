/*
 * sung-colours.js — the Sung colour presets, shared by the TV's Settings (settings-ui.js, index.html
 * #set-stage-swatches) and the phone's You → This device (remote.js, remote.html #s-swatches), so the
 * two lists cannot drift apart (2026-11-30). Pure: no DOM.
 */

/** The presets, in the order both screens show them. Blue — the default sung colour — first. */
export const SUNG_COLOUR_PRESETS = Object.freeze([
  ["Blue", "#0000ff"], ["Red", "#e00000"], ["Pink", "#ff2d95"], ["Orange", "#ff8a00"],
  ["Yellow", "#ffd400"], ["Green", "#00b050"], ["Cyan", "#00c8ff"], ["Purple", "#8a2be2"],
].map(([name, color]) => Object.freeze({ name, color })));

/** A stored colour → "#rrggbb" lower-case (what an <input type=color> reports), or "" when it is not one. */
export function cleanColour(v) {
  const s = String(v ?? "").trim().toLowerCase();
  return /^#[0-9a-f]{6}$/.test(s) ? s : "";
}

/** Is `color` this preset's? (#rrggbb, any case, surrounding spaces ignored; empty never matches) */
export function isPresetColor(color, preset) {
  const a = cleanColour(color);
  return a !== "" && a === cleanColour(preset);
}
