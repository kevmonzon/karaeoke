// Scoring modes S2 — the Pro difficulty: scored by verdict points (src/js/scoring.js), and the
// regression pin that Easy, Normal and Hard score exactly as they did before Pro existed.
// Run with: node --test
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  DIFFICULTIES, difficultyOf, Scorer, judgeStats, VERDICT_POINTS, CENTRE_LIMITS, MIN_NOTE_SEC as SCORING_MIN_NOTE_SEC,
} from "../src/js/scoring.js";
import { judgeNote, createVerdictFeed, MIN_NOTE_SEC, VERDICTS } from "../src/js/verdicts.js";
import { addRanking, createRankings, DIFFICULTIES as RANK_DIFFICULTIES } from "../src/js/rankings.js";
import { DIFFICULTY_LABEL, difficultyLabel } from "../src/js/score-presentation.js";

// --- the singers --------------------------------------------------------------------------------

/** Twelve notes of 1.2–1.4 s, 0.3 s gaps (the 2 longest are golden by default). */
const MELODY = Array.from({ length: 12 }, (_, k) => ({ note: 60 + (k % 5), start: k * 1.5, end: k * 1.5 + 1.2 + (k % 3) * 0.1 }));

/** Each singer maps (note, t) → the sung MIDI pitch, or null for silence. */
const SINGERS = {
  perfect: (n) => n.note,
  sharp15: (n) => n.note + 0.15,
  flat40: (n) => n.note - 0.40,
  sharp80: (n) => n.note + 0.80,
  off150: (n) => n.note + 1.5,
  octave: (n) => n.note - 12,
  wobble: (n, t) => n.note + 0.6 * Math.sin(t * 9),
  halfSong: (n, t) => (t < 9 ? n.note + 0.1 : null),
  breathy: (n, t) => (Math.floor(t * 10) % 3 === 0 ? null : n.note + 0.3),
};

/** Sing a whole song at 60 fps; `onFrame(t, k)` runs after each frame. */
function sing(scorer, singer, { seconds = 18, onFrame } = {}) {
  for (let k = 0; k <= seconds * 60; k++) {
    const t = k / 60;
    const i = scorer.noteIndexAt(t);
    scorer.addFrame(t, i < 0 ? null : singer(scorer.notes[i], t));
    if (onFrame) onFrame(t, k);
  }
}

/** What the pre-Pro code (3e01978) gave for each level and singer: score, raw, live at 6 s, line 0–6 s. */
function result(difficulty, singer) {
  const s = new Scorer(MELODY, { difficulty });
  let live6 = null;
  sing(s, singer, { onFrame: (t, k) => { if (k === 360) live6 = s.liveScore(); } });
  const r = s.finish();
  return r && { score: r.score, raw: r.raw, live6, line: s.windowRatio(0, 6) };
}

// Recorded from scoring.js at 3e01978, before the Pro level, with the result() above.
const BEFORE_PRO = {
  "easy/perfect": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "easy/sharp15": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "easy/flat40": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "easy/sharp80": {"score": 99, "raw": 0.9777777777777793, "live6": 99, "line": 0.9777777777777791},
  "easy/off150": {"score": 78, "raw": 0.6666666666666661, "live6": 78, "line": 0.666666666666666},
  "easy/octave": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "easy/wobble": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "easy/halfSong": {"score": 72, "raw": 0.5760869565217392, "live6": 100, "line": 1},
  "easy/breathy": {"score": 100, "raw": 1, "live6": 90, "line": 1},
  "normal/perfect": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "normal/sharp15": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "normal/flat40": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "normal/sharp80": {"score": 89, "raw": 0.8500000000000011, "live6": 89, "line": 0.8500000000000011},
  "normal/off150": {"score": 61, "raw": 0.5, "live6": 61, "line": 0.5},
  "normal/octave": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "normal/wobble": {"score": 99, "raw": 0.987735571828863, "live6": 99, "line": 0.9876087712541185},
  "normal/halfSong": {"score": 67, "raw": 0.5760869565217392, "live6": 100, "line": 1},
  "normal/breathy": {"score": 100, "raw": 1, "live6": 88, "line": 1},
  "hard/perfect": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "hard/sharp15": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "hard/flat40": {"score": 97, "raw": 0.9696969696969693, "live6": 97, "line": 0.9696969696969693},
  "hard/sharp80": {"score": 75, "raw": 0.7272727272727281, "live6": 75, "line": 0.7272727272727282},
  "hard/off150": {"score": 34, "raw": 0.3030303030303034, "live6": 34, "line": 0.3030303030303034},
  "hard/octave": {"score": 100, "raw": 1, "live6": 100, "line": 1},
  "hard/wobble": {"score": 95, "raw": 0.9401149064843232, "live6": 96, "line": 0.9395642655022433},
  "hard/halfSong": {"score": 61, "raw": 0.5760869565217392, "live6": 100, "line": 1},
  "hard/breathy": {"score": 100, "raw": 1, "live6": 85, "line": 1}
};

// --- Easy, Normal, Hard unchanged ----------------------------------------------------------------

test("Easy, Normal and Hard give exactly the scores they gave before Pro (score, raw, live, line)", () => {
  for (const key of Object.keys(BEFORE_PRO)) {
    const [difficulty, name] = key.split("/");
    assert.deepEqual(result(difficulty, SINGERS[name]), BEFORE_PRO[key], key);
  }
  assert.equal(Object.keys(BEFORE_PRO).length, 27);
});

// --- the Pro level ------------------------------------------------------------------------------

test("Pro: the level's numbers, frozen, found by name, reported as pro", () => {
  assert.deepEqual({ ...DIFFICULTIES.pro }, { perfectSemis: 0.25, zeroAtSemis: 1.5, clear: 0.75, curve: 1, points: true, judge: "centre" });
  assert.deepEqual({ ...CENTRE_LIMITS }, { perfect: 0.4, excellent: 0.8, great: 1.2, good: 1.8 });
  assert.ok(Object.isFrozen(DIFFICULTIES.pro));
  assert.equal(difficultyOf("pro"), DIFFICULTIES.pro);
  const s = new Scorer(MELODY, { difficulty: "pro" });
  assert.equal(s.difficultyName, "pro");
  assert.equal(s.byPoints, true);
  for (const d of ["easy", "normal", "hard"]) assert.equal(new Scorer(MELODY, { difficulty: d }).byPoints, false, d);
  assert.deepEqual({ ...VERDICT_POINTS }, { perfect: 100, excellent: 90, great: 75, good: 50, miss: 0 });
  assert.deepEqual(Object.keys(VERDICT_POINTS).sort(), [...VERDICTS].sort());
});

test("Pro: a perfect singer scores 100, an octave off too", () => {
  for (const name of ["perfect", "octave"]) {
    const s = new Scorer(MELODY, { difficulty: "pro" });
    sing(s, SINGERS[name]);
    assert.equal(s.finish().score, 100, name);
  }
});

test("Pro: the steady 40-cent singer — Hard says 97 with every note MISS; Pro says 50 with every note GOOD", () => {
  const hard = new Scorer(MELODY, { difficulty: "hard" });
  const hardFeed = createVerdictFeed({ scorer: hard });
  sing(hard, SINGERS.flat40, { onFrame: (t) => hardFeed.update(t) });
  hardFeed.update(Infinity);
  assert.equal(hard.finish().score, 97);
  assert.equal(hardFeed.tally().miss, 12, "the mismatch Pro exists for");
  const pro = new Scorer(MELODY, { difficulty: "pro" });
  const feed = createVerdictFeed({ scorer: pro });
  sing(pro, SINGERS.flat40, { onFrame: (t) => feed.update(t) });
  feed.update(Infinity);
  const r = pro.finish();
  assert.equal(r.score, 50, "the number agrees with the tallies: twelve GOODs are 50 points");
  assert.equal(r.difficulty, "pro");
  assert.deepEqual(feed.tally(), { perfect: 0, excellent: 0, great: 0, good: 12, miss: 0 });
});

test("Pro (S11): vibrato is not an error — the note's centre is judged, not the swing", () => {
  const vibrato = (depth) => (n, t) => n.note + depth * Math.sin(2 * Math.PI * 5.5 * t);
  for (const depth of [0.3, 0.5, 0.8]) {
    const pro = new Scorer(MELODY, { difficulty: "pro" });
    sing(pro, vibrato(depth));
    assert.ok(pro.finish().score >= 95, `±${depth * 100} cents: ${pro.finish().score}`);
  }
  // A vibrato centred 25 cents flat is judged as 25 cents flat (GREAT, every note), not by its peaks. (Not 30:
  // that is the GREAT / GOOD limit itself, and the swing's few cents of leftover per note would decide it.)
  const flatVib = new Scorer(MELODY, { difficulty: "pro", golden: false });
  sing(flatVib, (n, t) => n.note - 0.25 + 0.5 * Math.sin(2 * Math.PI * 5.5 * t));
  assert.equal(flatVib.finish().score, 75);
});

test("Pro: the score is exactly the time-weighted points of the verdicts the card shows", () => {
  for (const [name, singer] of Object.entries(SINGERS)) {
    const s = new Scorer(MELODY, { difficulty: "pro" });
    const seen = [];
    const feed = createVerdictFeed({ scorer: s, onVerdict: (v, i) => seen.push([v, i]) });
    sing(s, singer, { onFrame: (t) => feed.update(t) });
    feed.update(Infinity);
    let num = 0, den = 0;
    for (const [v, i] of seen) {
      const w = (MELODY[i].end - MELODY[i].start) * (s.golden[i] ? 2 : 1);
      num += w * VERDICT_POINTS[v];
      den += w;
    }
    assert.equal(seen.length, MELODY.length, name);
    assert.equal(s.finish().score, Math.round(num / den), name);
  }
});

test("Pro: steps by the note's centre — a gradient: ≤ 10 c 100, 20 c 90, 30 c 75, 40 c 50, past 45 c 0 — and no curve", () => {
  const score = (singer) => { const s = new Scorer(MELODY, { difficulty: "pro" }); sing(s, singer); return s.finish().rawScore; };
  const cents = [0, 10, 20, 30, 40, 60];
  const got = cents.map((c) => score((n) => n.note + c / 100));
  assert.deepEqual(got, [100, 100, 90, 75, 50, 0]);   // PERFECT, PERFECT, EXCELLENT, GREAT, GOOD, MISS
  // A song half PERFECT and half MISS scores the weighted half, not a curved 70-something.
  const half = new Scorer(MELODY, { difficulty: "pro", golden: false });
  sing(half, (n, t) => (t < 9 ? n.note : n.note + 1));
  const w = (a, b) => MELODY.slice(a, b).reduce((acc, n) => acc + n.end - n.start, 0);
  assert.equal(half.finish().score, Math.round(100 * w(0, 6) / w(0, 12)));
});

test("Pro: golden notes count double", () => {
  const notes = [{ note: 60, start: 0, end: 1 }, { note: 62, start: 1.5, end: 2.5 }, { note: 64, start: 3, end: 6 }];
  const s = new Scorer(notes, { difficulty: "pro", goldenFraction: 0.34 });   // the 3 s note is golden
  assert.deepEqual(s.golden, [false, false, true]);
  sing(s, (n) => (n.note === 64 ? n.note + 1 : n.note), { seconds: 6 });   // the golden note is MISS
  assert.equal(s.finish().score, Math.round(100 * 2 / (2 + 3 * 2)));
});

test("Pro: notes too short to judge are left out of the score, as the card leaves them out", () => {
  assert.equal(MIN_NOTE_SEC, SCORING_MIN_NOTE_SEC);
  const notes = [{ note: 60, start: 0, end: 2 }, { note: 70, start: 2.5, end: 2.6 }];   // a 0.1 s note
  const s = new Scorer(notes, { difficulty: "pro", golden: false });
  sing(s, (n) => (n.note === 60 ? 60 : 75), { seconds: 3 });            // the short note sung way off
  assert.equal(s.notePoints(1), null);
  assert.equal(s.finish().score, 100);
});

test("Pro: the live number counts only notes that are over", () => {
  const s = new Scorer(MELODY, { difficulty: "pro" });
  const lives = {};
  // PERFECT on note 0, then silence: note 1 (1.5–2.8 s) is a MISS only once it is over.
  sing(s, (n, t) => (t < 1.5 ? n.note : null), { onFrame: (t, k) => { if (k === 60 || k === 120 || k === 180) lives[k] = s.liveScore(); } });
  assert.equal(lives[60], 0, "nothing over yet at 1 s");
  assert.equal(lives[120], 100, "note 0 over at 2 s, note 1 still running");
  assert.equal(lives[180], Math.round(100 * 1.2 / (1.2 + 1.3)), "note 1 over (MISS) at 3 s");
});

test("judgeNote is judgeStats with the level resolved — same verdict over a grid, every level", () => {
  for (const d of Object.keys(DIFFICULTIES)) {
    for (const len of [0.05, 0.12, 1]) for (const cov of [0, 0.1, 0.15, 0.5, 1]) for (const on of [0, 0.4, 0.7, 0.75, 0.8, 0.9, 1]) {
      for (const err of [0, 0.1, 0.2, 0.5]) {
        const voiced = len * cov;
        const stats = { len, voiced, on: voiced * on, err: voiced * err };
        assert.equal(judgeNote(stats, d), judgeStats(stats, DIFFICULTIES[d]), JSON.stringify({ d, ...stats }));
      }
    }
  }
  assert.equal(judgeNote(null, "pro"), null);
  assert.equal(judgeStats(undefined, DIFFICULTIES.pro), null);
});

test("the verdict limits sit exactly where the rule says (Pro's score depends on each one)", () => {
  // A 1 s note sung the whole time: cov 1. `on` and the error are shares; the error is in units of perfectSemis.
  const at = (d, { cov = 1, on = 1, err = 0 } = {}) => {
    const lvl = DIFFICULTIES[d];
    return judgeStats({ len: 1, voiced: cov, on: cov * on, err: cov * err * lvl.perfectSemis }, lvl);
  };
  for (const d of Object.keys(DIFFICULTIES).filter((k) => DIFFICULTIES[k].judge !== "centre")) {
    const c = DIFFICULTIES[d].clear;
    assert.equal(at(d, { err: 0.40 }), "perfect", `${d} err 0.40`);
    assert.equal(at(d, { err: 0.41 }), "excellent", `${d} err 0.41`);
    assert.equal(at(d, { err: 0.70 }), "excellent", `${d} err 0.70`);
    assert.equal(at(d, { err: 0.71 }), "great", `${d} err 0.71`);
    assert.equal(at(d, { on: 0.90 }), "perfect", `${d} on 0.90`);
    assert.equal(at(d, { on: 0.89 }), "excellent", `${d} on 0.89`);
    assert.equal(at(d, { on: 0.80 }), "excellent", `${d} on 0.80`);
    assert.equal(at(d, { cov: 0.5 }), "perfect", `${d} cov 0.5`);
    assert.equal(at(d, { cov: 0.49 }), "great", `${d} cov 0.49`);
    assert.equal(at(d, { cov: 0.15, on: c }), "good", `${d} cov 0.15`);
    assert.equal(at(d, { cov: 0.14 }), "miss", `${d} cov 0.14`);
    assert.equal(at(d, { on: c, err: 0.8 }), "good", `${d} on = clear`);
    assert.equal(at(d, { on: c - 0.01, err: 0.8 }), "miss", `${d} on under clear`);
    assert.equal(at(d, { on: Math.min(0.99, c + 0.2), err: 0.8 }), "great", `${d} on = clear + 0.2`);
  }
  // GREAT's 0.99 cap: no built-in level reaches it (Pro's clear + 0.2 is 0.95); a custom level does.
  const strict = { perfectSemis: 0.25, zeroAtSemis: 1.5, clear: 0.85, curve: 1 };
  assert.equal(judgeStats({ len: 1, voiced: 1, on: 0.97, err: 0.8 * 0.25 }, strict), "good");
  assert.equal(judgeStats({ len: 1, voiced: 1, on: 0.99, err: 0.8 * 0.25 }, strict), "great");
  assert.equal(judgeStats({ len: MIN_NOTE_SEC - 0.001, voiced: 0.1, on: 0.1, err: 0 }, DIFFICULTIES.pro), null);
  assert.equal(judgeStats({ len: MIN_NOTE_SEC, voiced: 0, on: 0, err: 0 }, DIFFICULTIES.pro), "miss");
});

test("the centre rule's limits (Pro) sit exactly where they say; time-on-pitch no longer matters there", () => {
  const pro = DIFFICULTIES.pro;
  // A 1 s note sung the whole time, its centre `cents` off (bias = centre · voiced). `on` / `err` are irrelevant.
  const at = (cents, { cov = 1, on = 0, err = 9 } = {}) => judgeStats({ len: 1, voiced: cov, on: cov * on, err: cov * err, bias: cov * cents / 100 }, pro);
  const unit = pro.perfectSemis * 100;   // cents per tolerance unit
  const L = CENTRE_LIMITS;
  assert.equal(at(L.perfect * unit), "perfect");
  assert.equal(at(L.perfect * unit + 0.5), "excellent");
  assert.equal(at(-L.excellent * unit), "excellent", "flat counts the same as sharp");
  assert.equal(at(L.excellent * unit + 0.5), "great");
  assert.equal(at(L.great * unit), "great");
  assert.equal(at(L.great * unit + 0.5), "good");
  assert.equal(at(L.good * unit), "good");
  assert.equal(at(L.good * unit + 0.5), "miss");
  assert.equal(at(0, { cov: 0.49 }), "great", "PERFECT and EXCELLENT need half the note sung");
  assert.equal(at(0, { cov: 0.14 }), "miss");
  assert.equal(judgeStats({ len: 1, voiced: 0, on: 0, err: 0, bias: 0 }, pro), "miss");
  assert.equal(judgeStats({ len: 1, voiced: 1, on: 1, err: 0 }, pro), "perfect", "no bias recorded reads as centred");
});

// --- labels and rankings ------------------------------------------------------------------------

test("Pro in the rankings and on the card", () => {
  assert.deepEqual(RANK_DIFFICULTIES, ["easy", "normal", "hard", "pro"]);
  const row = { player: "Rae", songId: "midi:a", song: "A", artist: "B", score: 50, difficulty: "pro", at: 1 };
  assert.equal(addRanking([], row)[0].difficulty, "pro");
  const mem = new Map();
  const storage = { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, String(v)), removeItem: (k) => mem.delete(k) };
  const store = createRankings({ storage });
  store.add({ ...row, difficulty: "pro" });
  store.add({ ...row, difficulty: "easy", at: 2 });
  assert.deepEqual(store.difficulties(), ["easy", "pro"]);
  assert.equal(DIFFICULTY_LABEL.pro, "Pro");
  assert.equal(difficultyLabel("pro"), "Pro");
});
