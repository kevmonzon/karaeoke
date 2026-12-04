/*
 * fun-score.js — the "just for fun" score: seeded dice. PURE (no DOM, no clock, no audio) → unit-tested.
 *
 * The videoke tradition: every song ends with a number, and half the fun is arguing whether the
 * number is real. The real score (scoring.js) needs a MIDI guide melody and a mic; this one works
 * on EVERY song — MIDI, video, YouTube, audio — mic on or off.
 *
 * Two knobs, the same two the real score has:
 *   - DIFFICULTY sets how generous the dice are: where scores centre and the lowest score possible.
 *   - RANDOMNESS (0–100 %) sets how wild they are: 0 = always the same number, 100 = anything
 *     between the floor and 99.
 *
 * With the mic on, PARTICIPATION (how much of the song you actually sang) pulls the score up or
 * down; the more randomness, the less singing counts. A silent singer drops towards the floor,
 * never below it. 100 is reserved for the JACKPOT, a rare roll that is its own event.
 *
 * Rae's rule: the lowest score ever shown is 50 (SCORE_FLOOR). Every level's floor is
 * max(its own floor, SCORE_FLOOR), so editing the table below can never break it.
 *
 *   r      = randomness 0..1
 *   p      = participation 0..1 with the mic on, else null
 *   w      = 25 · r                                         (dice half-width, points)
 *   anchor = p == null ? centre : lerp(floor + (99 − floor) · p, centre, r)
 *   dice   = (u1 + u2 − 1) · w                              (triangular: clusters near the anchor)
 *   score  = jackpot ? 100 : round(reflect(anchor + dice, floor, 99))
 *   (an overshoot past 99 or under the floor is reflected back inside — a plain clamp piled up to a
 *   sixth of Easy's rolls on exactly 99)
 *
 * Every random draw comes from an injected `rng` (mulberry32 seeded from crypto by default), so
 * tests replay exact rolls.
 */

import { MAX_FRAME_SEC } from "./scoring.js";

/** Rae's "lowest score is 50": no score below this is ever shown. Config: score.floor. */
export const SCORE_FLOOR = 50;
/** The highest dice score; 100 is the jackpot's alone. */
export const FUN_TOP = 99;
/** The jackpot's score. */
export const JACKPOT_SCORE = 100;
/** Dice half-width at randomness 100 %, in points. */
export const MAX_SPREAD = 25;
/** Randomness default and range, in percent. */
export const DEFAULT_RANDOMNESS = 50;
export const MAX_RANDOMNESS = 100;
/** Jackpot chance default and range, in percent. */
export const DEFAULT_JACKPOT = 3;
export const MAX_JACKPOT = 10;
/** Songs with no lyric timing: singing for this share of the song counts as full participation. */
export const SING_SHARE_FULL = 0.5;
/** Lyric-line windows for participation: a line shorter than LINE_MIN_SEC (a line-timed .lrc / .vtt /
 *  .srt line, a one-syllable MIDI line) runs on to the next line's start, at most LINE_MAX_SEC. */
export const LINE_MIN_SEC = 1.5;
export const LINE_MAX_SEC = 6;
/** Less lyric-line time than this is not enough to judge by lines: the song-length rule is used. */
export const LINE_SHARE_MIN_SEC = 1;

/**
 * Where the dice centre, and the lowest score each level can roll. The keys match scoring.js
 * DIFFICULTIES (plus "pro"), so one difficulty setting drives both modes.
 */
export const FUN_LEVELS = Object.freeze({
  easy: Object.freeze({ centre: 93, floor: 82 }),     // everyone's a star
  normal: Object.freeze({ centre: 86, floor: 68 }),   // the classic
  hard: Object.freeze({ centre: 76, floor: 50 }),     // it might roast you
  pro: Object.freeze({ centre: 70, floor: 50 }),      // brutal dice
});

/** The three score modes (config score.mode). */
export const SCORE_MODES = Object.freeze(["real", "fun", "auto"]);

const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

/** A stored number, or a numeric string from a form control; anything else is NaN. */
function num(v) {
  if (typeof v === "number") return v;
  if (typeof v === "string" && v.trim() !== "") return Number(v);
  return NaN;
}

/** A percent setting in [0, max]; anything else (NaN, junk, out of range) is the default. */
export function percentOf(v, def, max) {
  const n = num(v);
  return Number.isFinite(n) && n >= 0 && n <= max ? n : def;
}

/**
 * The score floor from config: a whole number in [SCORE_FLOOR, FUN_TOP]. It can be raised, never
 * lowered — NaN, 0, a negative or anything above 99 reads as SCORE_FLOOR.
 */
export function floorOf(v) {
  const n = num(v);
  return Number.isFinite(n) && n >= SCORE_FLOOR && n <= FUN_TOP ? Math.round(n) : SCORE_FLOOR;
}

/** A FUN_LEVELS name, own-property lookup only ("__proto__" → normal). Unknown → "normal". */
export function funLevelName(name) {
  return typeof name === "string" && own(FUN_LEVELS, name) ? name : "normal";
}

/** The score mode from config; anything unknown is "real" (today's behaviour). */
export function scoreModeOf(setting) {
  return SCORE_MODES.indexOf(setting) >= 0 ? setting : "real";
}

/**
 * Which score a finished song gets. `real` is the real scorer's result (null when the song could
 * not be scored: no melody, mic off, nothing sung, or not a MIDI song).
 *   real → "real" when there is a result, else null (no card, as today)
 *   fun  → "fun", always
 *   auto → "real" when there is a result, else "fun"
 */
export function resolveScoreMode(setting, { real = null } = {}) {
  const mode = scoreModeOf(setting);
  if (mode === "fun") return "fun";
  if (real) return "real";
  return mode === "auto" ? "fun" : null;
}

/**
 * The end of a song's scoring, as a decision (app.js finishScoring supplies the three actions):
 *   - the real result is computed ONLY outside fun mode — `finishReal` (score.finish) saves personal
 *     bests, and a dice night must never touch them;
 *   - resolveScoreMode then picks the real result, `finishFun()`, or nothing;
 *   - a result gets `comment(res)` once; no result, no comment.
 * @param {string} mode  score.mode as read at the song's pick
 * @param {{finishReal: () => object|null, finishFun: () => object|null, comment: (res: object) => string}} actions
 * @returns {object|null} the card's result
 */
export function closeOutScore(mode, { finishReal, finishFun, comment } = {}) {
  const m = scoreModeOf(mode);
  const real = m === "fun" || typeof finishReal !== "function" ? null : finishReal();
  const which = resolveScoreMode(m, { real });
  const res = which === "real" ? real : which === "fun" && typeof finishFun === "function" ? finishFun() : null;
  if (res && typeof comment === "function") res.comment = comment(res);
  return res || null;
}

/**
 * mulberry32: a tiny, fast, well-mixed 32-bit generator. Returns a function giving floats in
 * [0, 1). The same seed always gives the same sequence.
 */
export function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * A fresh 32-bit seed: crypto.getRandomValues (it works on a plain-http LAN page too), else
 * Math.random. `cryptoObj` is injectable for tests.
 */
export function newSeed(cryptoObj = globalThis.crypto) {
  try {
    if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
      const buf = new Uint32Array(1);
      cryptoObj.getRandomValues(buf);
      return buf[0] >>> 0;
    }
  } catch { /* fall through */ }
  return Math.floor(Math.random() * 4294967296) >>> 0;
}

/** One draw in [0, 1]; a broken rng (NaN, junk) gives the middle rather than breaking the score. */
function drawFrom(rng) {
  const x = rng();
  return Number.isFinite(x) ? clamp(x, 0, 1) : 0.5;
}

/**
 * Roll a fun score.
 * @param {{difficulty?:string, randomness?:number, participation?:number|null,
 *          jackpot?:number, floor?:number, rng?:() => number}} opts
 *   randomness and jackpot are percents (score.randomness, score.jackpot); participation is
 *   0..1 or null (mic off); floor is score.floor.
 * @returns {{score:number, jackpot:boolean, anchor:number, difficulty:string, floor:number}}
 *
 * Draw order is fixed — the jackpot roll, then the two dice — and all three are always drawn, so
 * a seed replays the same way whatever the settings.
 */
export function funScore(opts = {}) {
  const o = opts || {};
  const difficulty = funLevelName(o.difficulty);
  const level = FUN_LEVELS[difficulty];
  const floor = Math.max(level.floor, floorOf(o.floor));
  const centre = clamp(level.centre, floor, FUN_TOP);
  const r = percentOf(o.randomness, DEFAULT_RANDOMNESS, MAX_RANDOMNESS) / 100;
  const chance = percentOf(o.jackpot, DEFAULT_JACKPOT, MAX_JACKPOT) / 100;
  const pn = o.participation == null ? NaN : num(o.participation);
  const p = Number.isFinite(pn) ? clamp(pn, 0, 1) : null;
  const rng = typeof o.rng === "function" ? o.rng : mulberry32(newSeed());

  const roll = drawFrom(rng);
  const u1 = drawFrom(rng);
  const u2 = drawFrom(rng);

  const sung = p == null ? centre : floor + (FUN_TOP - floor) * p;
  const anchor = sung + (centre - sung) * r;
  const jackpot = chance > 0 && roll < chance;
  const dice = (u1 + u2 - 1) * MAX_SPREAD * r;
  let x = anchor + dice;
  if (x > FUN_TOP) x = 2 * FUN_TOP - x;   // reflect, not clamp: no pile-up on 99 or on the floor
  if (x < floor) x = 2 * floor - x;
  const score = jackpot ? JACKPOT_SCORE : clamp(Math.round(x), floor, FUN_TOP);
  return { score, jackpot, anchor, difficulty, floor };
}

/**
 * Where lyric line i ends for participation: the later of its own `end` and its last syllable's end
 * (a MIDI line's `end` is its last syllable's START, so a held ending would not count); a line still
 * shorter than LINE_MIN_SEC runs on to the next line's start, at most LINE_MAX_SEC after its own.
 */
export function lineEndAt(lines, i) {
  const l = lines[i];
  let end = Number.isFinite(l.end) ? l.end : l.start;
  const syl = Array.isArray(l.syllables) && l.syllables.length ? l.syllables[l.syllables.length - 1] : null;
  if (syl) {
    const se = Number.isFinite(syl.end) ? syl.end : syl.time;
    if (Number.isFinite(se) && se > end) end = se;
  }
  if (end - l.start < LINE_MIN_SEC) {
    const next = lines[i + 1];
    end = next && Number.isFinite(next.start) && next.start > l.start
      ? Math.min(next.start, l.start + LINE_MAX_SEC)
      : Math.max(end, l.start + LINE_MIN_SEC);
  }
  return end;
}

/**
 * Whether song time `t` is inside a lyric line: `lines` sorted by start, each { start, end,
 * syllables? } (the window is lineEndAt's). null when there are no lines (a video or YouTube song, a
 * MIDI file without lyrics), so createParticipation falls back to the song length. Binary search:
 * it runs every frame.
 */
export function inLineAt(lines, t) {
  if (!Array.isArray(lines) || lines.length === 0 || !Number.isFinite(t)) return null;
  let lo = 0, hi = lines.length - 1, best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const l = lines[mid];
    if (l && l.start <= t) { best = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  if (best < 0 || !Number.isFinite(lines[best].start)) return false;
  return t <= lineEndAt(lines, best);
}

/**
 * How much of the song the singer actually sang, from the same voiced / unvoiced frames the real
 * scorer reads. One instance per song.
 *
 *   addFrame(t, voiced, inLine)  t = song seconds; voiced = the mic heard a pitch; inLine = a lyric
 *                                line is on (true/false), or null when the song has no lyric timing
 *                                (video, YouTube).
 *   share(songSec)               0..1, or null when no frame ever arrived (the mic was off).
 *
 * With lyric timing: voiced time inside lines ÷ line time. Without it (or with less than
 * LINE_SHARE_MIN_SEC of line time seen — one frame on a line's edge must not decide the song):
 * voiced time ÷ (SING_SHARE_FULL × song length), capped at 1. Each frame adds its real
 * elapsed time, capped at MAX_FRAME_SEC like the real scorer, so a stall or a seek adds little.
 */
export function createParticipation() {
  let prevT = null;
  let frames = 0;
  let voicedSec = 0;
  let lineSec = 0;
  let lineVoicedSec = 0;
  return {
    addFrame(t, voiced, inLine) {
      if (!Number.isFinite(t)) return;
      const dt = prevT === null ? 0 : clamp(t - prevT, 0, MAX_FRAME_SEC);
      prevT = t;
      frames++;
      const v = voiced === true;
      if (v) voicedSec += dt;
      if (inLine === true) {
        lineSec += dt;
        if (v) lineVoicedSec += dt;
      }
    },
    share(songSec) {
      if (frames === 0) return null;
      if (lineSec >= LINE_SHARE_MIN_SEC) return clamp(lineVoicedSec / lineSec, 0, 1);
      const len = num(songSec);
      if (!(Number.isFinite(len) && len > 0)) return null;
      return clamp(voicedSec / (SING_SHARE_FULL * len), 0, 1);
    },
  };
}
