/*
 * scoring.js — the videoke score. PURE (no DOM, no timers, no audio) → unit-tested.
 *
 * In a Filipino living room the score IS the event: the fanfare, the 96, and the argument
 * about whether the machine is lying. The score needs a per-note reference melody, and
 * `melody.js extractMelody()` derives exactly that shape from the KAR file's guide track — no
 * song needs a hand-made note chart. Feed it frames from the mic pitch detector and it scores.
 *
 * The design is all about FEEL:
 *
 *   1. OCTAVE-INVARIANT. Singing the right pitch class an octave down is correct singing.
 *      A naive absolute comparison punishes every man singing a woman's line and vice versa,
 *      which is most of the room.
 *   2. DECAY, NOT A THRESHOLD. Credit falls off smoothly with distance instead of a binary
 *      hit/miss. Thresholds feel punishing and make the number twitchy.
 *   3. PER NOTE, TIME-WEIGHTED. A note's score is the mean credit of its frames, and long
 *      notes count for more — so holding a pitch beats stabbing at it and drifting off.
 *   4. SILENCE IS NEUTRAL. Frames with no detected pitch score neither for nor against; you
 *      must be allowed to breathe. (A note you never sing at all still scores 0 — that part
 *      is fair.)
 *   5. GOLDEN NOTES. The hooks count double: the longest notes of the melody, the held notes a
 *      room hears.
 *   6. GENEROUS CURVE, HIGH CEILING. The raw ratio is bent upward before display, and the
 *      band messages (scoreBand) cheer. Videoke rewards participation; a scoring system
 *      that makes people feel bad is a broken scoring system, however accurate it is.
 *
 * M9 adds DIFFICULTY (three built-in levels; "normal" IS the constants below, so the default
 * scores exactly as before) and per-note TIME-WEIGHTED stats for the verdicts (verdicts.js).
 * The stats sit beside the frame mean; they never change the score on those three levels.
 *
 * Scoring modes S2 adds a fourth level, PRO, scored by POINTS instead: each judged note earns
 * its verdict's points (VERDICT_POINTS), time-weighted with golden notes ×2, and there is no
 * generous curve. On Hard a singer who holds every note 40 cents flat scores 97 while every
 * verdict is MISS; on Pro the number and the verdicts can never disagree. The verdict rule
 * itself (judgeStats) lives here so the Scorer can use it; verdicts.js wraps it.
 *
 * S11 (Rae's pick, 2026-12-04): Pro judges each note by its CENTRE — the time-weighted mean signed
 * error over the note (`bias`) — instead of the time spent within the tolerance. Vibrato swings
 * both ways and averages out, so it is not an error; being steadily off pitch costs points in
 * steps (10 / 20 / 30 / 45 cents: PERFECT / EXCELLENT / GREAT / GOOD). Under the old rule a normal
 * ±50-cent vibrato, or a typical amateur, scored the floor (a simulation through the mic's
 * smoothing: private/2026-12-04-scoring-browser-rig/2026-12-04-pro-strictness-sim.mjs).
 */

/** Full credit within this many semitones of the target. */
export const PERFECT_SEMIS = 0.5;
/** No credit at or beyond this many semitones. Linear decay in between. */
export const ZERO_AT_SEMIS = 2.5;
/** Share of notes (longest first) treated as "golden" hooks. */
export const GOLDEN_FRACTION = 0.15;
/** Weight multiplier for a golden note. */
export const GOLDEN_WEIGHT = 2;
/** The score curve's exponent (the "normal" difficulty's curve). */
export const CURVE_EXPONENT = 0.72;
/** A frame's time weight is capped here, so a stall or a forward seek adds at most this. */
export const MAX_FRAME_SEC = 0.1;

/**
 * The built-in difficulty levels (plan §5.16). `perfectSemis` is the tolerance (full credit, and
 * "on pitch" for the verdicts), `zeroAtSemis` where credit reaches 0, `clear` the on-pitch share
 * a note needs to avoid a MISS (the verdicts), and `curve` the exponent curveScore bends the raw
 * ratio with. "normal" is today's numbers. `points: true` (Pro) scores each note by its verdict
 * (VERDICT_POINTS) instead of by the frame credit; its curve of 1 is a straight line.
 */
export const DIFFICULTIES = Object.freeze({
  easy: Object.freeze({ perfectSemis: 0.75, zeroAtSemis: 3, clear: 0.40, curve: 0.60 }),
  normal: Object.freeze({ perfectSemis: PERFECT_SEMIS, zeroAtSemis: ZERO_AT_SEMIS, clear: 0.55, curve: CURVE_EXPONENT }),
  hard: Object.freeze({ perfectSemis: 0.35, zeroAtSemis: 2, clear: 0.70, curve: 0.90 }),
  pro: Object.freeze({ perfectSemis: 0.25, zeroAtSemis: 1.5, clear: 0.75, curve: 1, points: true, judge: "centre" }),
});

/** Notes shorter than this are scored (on credit levels) but never judged or shown. */
export const MIN_NOTE_SEC = 0.12;
/** Float slack on every verdict threshold (see judgeStats). */
const VERDICT_EPS = 1e-9;
/** What each verdict is worth on a points level (Pro), out of 100. */
export const VERDICT_POINTS = Object.freeze({ perfect: 100, excellent: 90, great: 75, good: 50, miss: 0 });

const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const isLevel = (d) => !!d && typeof d === "object"
  && Number.isFinite(d.perfectSemis) && d.perfectSemis > 0
  && Number.isFinite(d.zeroAtSemis) && d.zeroAtSemis > d.perfectSemis
  && Number.isFinite(d.clear) && d.clear >= 0 && d.clear <= 1
  && Number.isFinite(d.curve) && d.curve > 0;

/**
 * A difficulty by name ("easy" | "normal" | "hard"), or an entry object as-is. Anything else —
 * an unknown name, "__proto__"/"constructor" (own-property lookup only), a malformed object,
 * null — is "normal", so a bad stored setting can never break scoring.
 */
export function difficultyOf(name) {
  if (typeof name === "string") return own(DIFFICULTIES, name) ? DIFFICULTIES[name] : DIFFICULTIES.normal;
  return isLevel(name) ? name : DIFFICULTIES.normal;
}

const finite = (v) => (Number.isFinite(v) ? v : 0);

/** The centre rule's limits (`judge: "centre"`, Pro): |mean signed error| / perfectSemis. */
export const CENTRE_LIMITS = Object.freeze({ perfect: 0.4, excellent: 0.8, great: 1.2, good: 1.8 });

/**
 * The verdict rule (verdicts.js judgeNote is this with a difficulty NAME resolved first). From a
 * note's time-weighted stats { len, voiced, on, err, bias } and a RESOLVED level { perfectSemis, clear }:
 *   cov = voiced / len   on = on-pitch time / voiced   err = (err / voiced) / perfectSemis
 *   MISS       cov < 0.15  or  on < clear          (voiced 0 → MISS)
 *   PERFECT    cov ≥ 0.5, on ≥ 0.90, err ≤ 0.40
 *   EXCELLENT  cov ≥ 0.5, on ≥ 0.80, err ≤ 0.70
 *   GREAT      on ≥ min(0.99, clear + 0.20)
 *   GOOD       otherwise (cleared)
 * A level with `judge: "centre"` (Pro) judges the note's CENTRE instead — c = |bias / voiced| /
 * perfectSemis, the mean signed error in tolerance units (vibrato averages out):
 *   MISS       cov < 0.15  or  c > 1.8            (voiced 0 → MISS)
 *   PERFECT    cov ≥ 0.5, c ≤ 0.4     EXCELLENT  cov ≥ 0.5, c ≤ 0.8
 *   GREAT      c ≤ 1.2                GOOD       c ≤ 1.8
 * null when there are no stats or the note is shorter than MIN_NOTE_SEC. Every comparison allows
 * VERDICT_EPS of float slack, so a share that lands exactly on a threshold gets the better verdict
 * (0.7 + 0.2 is 0.8999999999999999 in floating point; "hard" must still reach GREAT at 90 %).
 * @returns {"perfect"|"excellent"|"great"|"good"|"miss"|null}
 */
export function judgeStats(stats, lvl) {
  if (!stats) return null;
  const len = Number(stats.len);
  if (!(len >= MIN_NOTE_SEC)) return null;          // also NaN / missing: not judged
  const voiced = finite(stats.voiced);
  if (!(voiced > 0)) return "miss";                 // never sung
  const cov = voiced / len;
  const E = VERDICT_EPS;
  if (lvl.judge === "centre") {
    const c = Math.abs(finite(stats.bias) / voiced) / lvl.perfectSemis;
    const L = CENTRE_LIMITS;
    if (cov < 0.15 - E || c > L.good + E) return "miss";
    if (cov >= 0.5 - E && c <= L.perfect + E) return "perfect";
    if (cov >= 0.5 - E && c <= L.excellent + E) return "excellent";
    if (c <= L.great + E) return "great";
    return "good";
  }
  const on = finite(stats.on) / voiced;
  const err = finite(stats.err) / voiced / lvl.perfectSemis;
  if (cov < 0.15 - E || on < lvl.clear - E) return "miss";
  if (cov >= 0.5 - E && on >= 0.90 - E && err <= 0.40 + E) return "perfect";
  if (cov >= 0.5 - E && on >= 0.80 - E && err <= 0.70 + E) return "excellent";
  if (on >= Math.min(0.99, lvl.clear + 0.20) - E) return "great";
  return "good";
}

/** The name a difficulty is reported under: its DIFFICULTIES key, else "custom". */
function levelName(requested, level) {
  if (typeof requested === "string" && own(DIFFICULTIES, requested)) return requested;
  for (const k of Object.keys(DIFFICULTIES)) if (DIFFICULTIES[k] === level) return k;
  return "custom";
}

/**
 * Signed semitone error between a sung note and a target, folded to ±6 so the octave
 * doesn't matter. e.g. singing C3 against C5 → 0.
 */
export function foldSemitones(sungMidi, targetMidi) {
  let d = (sungMidi - targetMidi) % 12;
  if (d > 6) d -= 12;
  else if (d < -6) d += 12;
  return d === 0 ? 0 : d;   // normalise -0 (an exact octave gives -12 % 12 === -0)
}

/**
 * Credit for one frame: 1 inside the perfect window, decaying linearly to 0. `d` is a
 * difficulty (an entry or a name, see difficultyOf); omitted it is "normal" = the old numbers.
 */
export function pitchCredit(errSemis, d = DIFFICULTIES.normal) {
  return creditFor(Math.abs(errSemis), difficultyOf(d));
}

function creditFor(e, d) {
  if (!Number.isFinite(e)) return 0;
  if (e <= d.perfectSemis) return 1;
  if (e >= d.zeroAtSemis) return 0;
  return 1 - (e - d.perfectSemis) / (d.zeroAtSemis - d.perfectSemis);
}

/**
 * Pick the "golden" notes — the hooks worth double: the longest notes of a melody (held notes are
 * what a room hears).
 * Returns an array of booleans aligned to `notes`.
 */
export function markGolden(notes, fraction = GOLDEN_FRACTION) {
  const out = new Array(notes.length).fill(false);
  if (!notes.length || fraction <= 0) return out;
  const n = Math.max(1, Math.min(Math.floor(notes.length / 2), Math.round(notes.length * fraction)));
  const byLen = notes
    .map((note, i) => ({ i, len: note.end - note.start }))
    .sort((a, b) => b.len - a.len || a.i - b.i);
  for (let k = 0; k < n; k++) out[byLen[k].i] = true;
  return out;
}

/**
 * Bend the raw 0–1 ratio into a 0–100 score. Deliberately generous below the top: an
 * exponent under 1 lifts the middle, so an honest amateur lands in the 70s–80s and feels
 * invited back, while the 96+ band still has to be earned. `exponent` is a difficulty's
 * `curve`; omitted (or not a positive number) it is 0.72, the curve every score used before M9.
 */
export function curveScore(raw, exponent = CURVE_EXPONENT) {
  const r = Math.max(0, Math.min(1, Number(raw) || 0));
  const k = Number.isFinite(exponent) && exponent > 0 ? exponent : CURVE_EXPONENT;
  return Math.round(Math.pow(r, k) * 100);
}

/**
 * The band message under a score: one cheering line per band, so a 90 always reads the same.
 */
export function scoreBand(score) {
  const s = Math.max(0, Math.min(100, Math.round(Number(score) || 0)));
  if (s >= 96) return { tier: "excellent", label: "Excellent singing!" };
  if (s >= 86) return { tier: "good", label: "Good job!" };
  if (s >= 71) return { tier: "ok", label: "Not bad!" };
  if (s >= 10) return { tier: "meh", label: "You need more effort" };
  return { tier: "none", label: "Try singing?" };
}

/**
 * Accumulates frames against a melody. One instance per song.
 *
 * Frames arrive from the rAF loop at whatever rate the display runs, which is close enough
 * to uniform that a plain mean over a note's frames IS the time-weighted mean. Notes are
 * weighted by their own duration, so the aggregate is time-weighted across the song too.
 *
 * The verdicts need more than "close enough": a note's on-pitch TIME and its coverage. So each
 * voiced frame also adds its real elapsed time (dt since the previous frame, capped at
 * MAX_FRAME_SEC) to per-note sums — see noteStats(). Those sums are separate from the frame
 * mean above, which is what every score is still computed from.
 */
export class Scorer {
  /**
   * @param {{note:number,start:number,end:number}[]} notes  the guide melody (extractMelody)
   * @param {{golden?:boolean, goldenFraction?:number, difficulty?:string|object, floor?:number}} opts
   *   difficulty: a DIFFICULTIES name or entry (default "normal" = the pre-M9 score exactly).
   *   floor: the lowest score ever shown, 0–100 (default 0 = no floor). Rae's "lowest score is 50"
   *   (scoring modes S3): app.js passes score.floor. finish() and liveScore() never go under it;
   *   finish() keeps the honest number as `rawScore`. Inside the Scorer, so no consumer (the card,
   *   the Rankings, the phone's live ★) can forget it.
   */
  constructor(notes, opts = {}) {
    const o = opts || {};
    this.notes = (Array.isArray(notes) ? notes : [])
      .filter((n) => n && Number.isFinite(n.note) && n.end > n.start)
      .sort((a, b) => a.start - b.start);
    this.golden = o.golden === false
      ? new Array(this.notes.length).fill(false)
      : markGolden(this.notes, o.goldenFraction);
    const requested = o.difficulty === undefined ? "normal" : o.difficulty;
    this._d = difficultyOf(requested);
    this._dName = levelName(requested, this._d);
    this._points = this._d.points === true;   // Pro: each note scores its verdict's points
    const fl = typeof o.floor === "number" ? o.floor : NaN;
    this._floor = Number.isFinite(fl) ? Math.min(100, Math.max(0, Math.round(fl))) : 0;
    this._sum = new Float64Array(this.notes.length);
    this._cnt = new Float64Array(this.notes.length);
    this._voiced = new Float64Array(this.notes.length);   // seconds with a detected pitch
    this._on = new Float64Array(this.notes.length);       // …of which within perfectSemis
    this._err = new Float64Array(this.notes.length);      // Σ |folded error| · dt (semitone-seconds)
    this._bias = new Float64Array(this.notes.length);     // Σ folded error · dt, signed: the note's centre
    this._voicedFrames = 0;
    this._lastT = 0;
    this._prevT = null;   // the previous frame's time (any frame, voiced or not); null = none yet
  }

  get hasMelody() { return this.notes.length > 0; }
  /** True once the singer has actually produced pitch on at least one melody note. */
  get attempted() { return this._voicedFrames > 0; }
  /** The difficulty this scorer scores with — a frozen DIFFICULTIES entry (or a custom one). */
  get difficulty() { return this._d; }
  /** Its name: "easy" | "normal" | "hard" | "pro" (an unknown name fell back to "normal"), or "custom". */
  get difficultyName() { return this._dName; }
  /** True on a points level (Pro): the score is the verdicts' points, not the frame credit. */
  get byPoints() { return this._points; }
  /** The lowest score this scorer shows (0 = none). */
  get floor() { return this._floor; }

  /** Index of the melody note covering time `t`, or -1 between phrases. Binary search. */
  noteIndexAt(t) {
    const a = this.notes;
    let lo = 0, hi = a.length - 1, best = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (a[mid].start <= t) { best = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return best >= 0 && t <= a[best].end ? best : -1;
  }

  /**
   * Fold one frame in. `micMidi` may be null/undefined for an unvoiced frame — that still
   * advances the clock (so the live score keeps up) but scores nothing either way.
   * A voiced frame on a note also adds dt = clamp(t − previous frame's t, 0, MAX_FRAME_SEC) to
   * that note's time-weighted stats (a backward seek adds 0; a stall or forward seek ≤ 0.1 s).
   * @returns the note index credited, or -1.
   */
  addFrame(t, micMidi) {
    let dt = 0;
    if (Number.isFinite(t)) {
      if (this._prevT !== null) dt = Math.min(MAX_FRAME_SEC, Math.max(0, t - this._prevT));
      this._prevT = t;
      this._lastT = t;
    }
    if (micMidi == null || !Number.isFinite(micMidi)) return -1;
    const i = this.noteIndexAt(t);
    if (i < 0) return -1;
    const d = foldSemitones(micMidi, this.notes[i].note);
    const e = Math.abs(d);
    this._voicedFrames++;
    this._cnt[i]++;
    this._sum[i] += creditFor(e, this._d);
    this._voiced[i] += dt;
    if (e <= this._d.perfectSemis) this._on[i] += dt;
    this._err[i] += e * dt;
    this._bias[i] += d * dt;
    return i;
  }

  /** Mean credit on one note (0 when it was never sung). */
  noteRatio(i) { return this._cnt[i] ? this._sum[i] / this._cnt[i] : 0; }

  /**
   * Time-weighted stats of one note, for its verdict (verdicts.js judgeNote):
   * `len` = end − start, `voiced` = seconds sung (with a detected pitch) while it was the
   * note, `on` = of those, seconds within the difficulty's perfectSemis, `err` = Σ |folded
   * error| · dt in semitone-seconds (err / voiced = the mean absolute error), `bias` = the same
   * SIGNED (bias / voiced = the note's centre: + sharp, − flat; the Pro rule). An index with no
   * note gives all zeros. A fresh object each call.
   */
  noteStats(i) {
    const n = this.notes[i];
    if (!n) return { len: 0, voiced: 0, on: 0, err: 0, bias: 0 };
    return { len: n.end - n.start, voiced: this._voiced[i], on: this._on[i], err: this._err[i], bias: this._bias[i] };
  }

  /** Note i's verdict under this scorer's own level (judgeStats), or null when it is too short. */
  noteVerdict(i) { return judgeStats(this.noteStats(i), this._d); }

  /** Note i's points as a 0–1 share (VERDICT_POINTS / 100), or null when it is too short to judge. */
  notePoints(i) {
    const v = this.noteVerdict(i);
    return v === null ? null : VERDICT_POINTS[v] / 100;
  }

  _weight(i) {
    const n = this.notes[i];
    return (n.end - n.start) * (this.golden[i] ? GOLDEN_WEIGHT : 1);
  }

  /** The time of the last frame folded in (song seconds, already shifted by the mic latency). A
   *  per-line rating waits for this to pass the line's end, or the line's last notes are unscored. */
  get clock() { return this._lastT; }

  /**
   * Weighted ratio over notes that have already gone by (`upTo`, default the last frame's
   * time). Live scoring must not divide by the whole song or the number crawls up from 0
   * all night; the final score passes Infinity to include everything.
   * On a points level (Pro) it is the weighted points of the notes already OVER (a verdict needs
   * the whole note, as the verdict feed waits for it), skipping notes too short to judge.
   */
  ratio(upTo = this._lastT) {
    if (this._points) return this._pointsRatio(upTo);
    let num = 0, den = 0;
    for (let i = 0; i < this.notes.length; i++) {
      if (this.notes[i].start > upTo) break;   // notes are sorted
      const w = this._weight(i);
      den += w;
      num += w * this.noteRatio(i);
    }
    return den ? num / den : 0;
  }

  _pointsRatio(upTo) {
    let num = 0, den = 0;
    for (let i = 0; i < this.notes.length; i++) {
      const n = this.notes[i];
      if (n.start > upTo) break;                  // notes are sorted
      if (n.end > upTo) continue;                 // still being sung: not judged yet
      const p = this.notePoints(i);
      if (p === null) continue;                   // too short to judge: not part of a points score
      const w = this._weight(i);
      den += w;
      num += w * p;
    }
    return den ? num / den : 0;
  }

  /** Live 0–100 for the on-screen readout, never under the floor. */
  liveScore() { return Math.max(this._floor, curveScore(this.ratio(), this._d.curve)); }

  /**
   * Mean credit over the notes inside a time window — the per-line bonus. Returns null when
   * the window contains no melody (an instrumental break shouldn't rate the singer). It is the
   * frame credit on every level, Pro included: the line chips are a rating, not the score.
   */
  windowRatio(from, to) {
    let num = 0, den = 0;
    for (let i = 0; i < this.notes.length; i++) {
      const n = this.notes[i];
      if (n.end < from) continue;
      if (n.start > to) break;
      if (!this._cnt[i]) { den += this._weight(i); continue; } // sung nothing here → counts as 0
      const w = this._weight(i);
      den += w;
      num += w * this.noteRatio(i);
    }
    return den ? num / den : null;
  }

  /**
   * Final result for the score card. `null` when there is nothing worth showing.
   * `difficulty` is the level actually scored with (its name — see difficultyName).
   */
  finish() {
    if (!this.hasMelody || !this.attempted) return null;
    const raw = this.ratio(Infinity);
    const rawScore = curveScore(raw, this._d.curve);   // the honest number, before the floor
    const score = Math.max(this._floor, rawScore);
    let sung = 0;
    for (let i = 0; i < this.notes.length; i++) if (this._cnt[i]) sung++;
    return {
      score,
      raw,
      rawScore,
      band: scoreBand(score),
      notes: this.notes.length,
      sung,
      golden: this.golden.filter(Boolean).length,
      difficulty: this._dName,
      floor: this._floor,   // the lowest score shown (0 = none): the card's count-up starts here
    };
  }
}
