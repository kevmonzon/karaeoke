/*
 * synth-quality.js — pure: how heavy the MIDI synth may be on this device (⚙ → Music → Synth quality).
 *
 * In Chromium, once a page has an AudioWorklet the WHOLE audio graph renders on one realtime thread:
 * SpessaSynth's voices, its 16 per-channel outputs into the mixer's meters, the EQ, the limiter. On a
 * slow TV box (4 small cores, 32-bit, measured 2026-12-09) that thread could not keep up with a dense
 * MIDI song: the AudioContext clock ran at 0.21× real time, so the song stuttered and dragged.
 * Measured on that box, one change at a time, on the same song: 24 kHz alone → 0.54×; the synth settings
 * alone at 48 kHz → 0.68×; 32 kHz + the synth settings → 0.89×; 32 kHz + the synth settings + no
 * per-channel outputs → 1.08× (real time). LIGHT_SYNTH is that last combination.
 *
 * "auto" picks Light inside the Android app (a WebView — "; wv)" in the user agent) on a chip with 4 or
 * fewer cores; a phone with more cores, a desktop browser or an unknown core count gets Full.
 */

export const SYNTH_QUALITIES = Object.freeze(["auto", "full", "light"]);

/** What Light changes. Full is SpessaSynth's own defaults (48 kHz or the device's, hermite, 350 voices). */
export const LIGHT_SYNTH = Object.freeze({
  sampleRate: 32000,          // the AudioContext's rate: every voice and node costs per sample
  interpolationType: 0,       // SpessaSynth: 0 linear · 1 nearest neighbour · 2 hermite (its default)
  voiceCap: 64,               // its default is 350; past the cap the oldest notes are released
  effects: false,             // no reverb / chorus processors, sends at 0
  channelMeters: false,       // no 16 per-channel outputs → the MIDI mixer's level meters stay at zero
});

/** Inside the Android app on a chip with at most 4 cores? An unknown count is never "weak". */
export function isWeakDevice({ userAgent = "", hardwareConcurrency = 0 } = {}) {
  const ua = String(userAgent);
  const cores = Number(hardwareConcurrency);
  return /\bAndroid\b/.test(ua) && /; wv\)/.test(ua) && Number.isFinite(cores) && cores > 0 && cores <= 4;
}

/** The setting ("auto" | "full" | "light"; anything else reads as "auto") → the quality to run: "full" | "light". */
export function resolveSynthQuality(setting, env = {}) {
  if (setting === "full" || setting === "light") return setting;
  return isWeakDevice(env) ? "light" : "full";
}
