// Scoring modes S1 — the fun score: seeded dice, the floor of 50, the jackpot, participation and
// the mode table (src/js/fun-score.js).
// Run with: node --test
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  SCORE_FLOOR, FUN_TOP, JACKPOT_SCORE, FUN_LEVELS, SCORE_MODES, DEFAULT_RANDOMNESS, DEFAULT_JACKPOT,
  percentOf, floorOf, funLevelName, scoreModeOf, resolveScoreMode, closeOutScore,
  mulberry32, newSeed, funScore, createParticipation,
} from "../src/js/fun-score.js";
import { MAX_FRAME_SEC } from "../src/js/scoring.js";

/** n seeded rolls with the given options (one generator across all of them). */
function rolls(n, opts, seed = 12345) {
  const rng = mulberry32(seed);
  return Array.from({ length: n }, () => funScore({ ...opts, rng }));
}
const mean = (xs) => xs.reduce((a, b) => a + b, 0) / xs.length;

// --- generator + seed ---------------------------------------------------------------------------

test("mulberry32: same seed, same sequence; different seeds differ; values in [0, 1)", () => {
  const a = mulberry32(42), b = mulberry32(42), c = mulberry32(43);
  const sa = Array.from({ length: 50 }, a), sb = Array.from({ length: 50 }, b), sc = Array.from({ length: 50 }, c);
  assert.deepEqual(sa, sb);
  assert.notDeepEqual(sa, sc);
  const g = mulberry32(7);
  for (let i = 0; i < 10000; i++) { const x = g(); assert.ok(x >= 0 && x < 1, `out of range: ${x}`); }
});

test("newSeed: reads crypto.getRandomValues, falls back when it is missing or throws", () => {
  const fake = { getRandomValues: (buf) => { buf[0] = 0xDEADBEEF; return buf; } };
  assert.equal(newSeed(fake), 0xDEADBEEF);
  for (const bad of [null, {}, { getRandomValues() { throw new Error("no"); } }]) {
    const s = newSeed(bad);
    assert.ok(Number.isInteger(s) && s >= 0 && s < 2 ** 32, `bad seed ${s}`);
  }
});

// --- settings cleaning --------------------------------------------------------------------------

test("percentOf / floorOf / funLevelName / scoreModeOf: bad settings fall back to the defaults", () => {
  assert.equal(percentOf(30, 50, 100), 30);
  assert.equal(percentOf("70", 50, 100), 70);
  for (const bad of [NaN, -1, 101, "", "x", null, undefined, {}, "__proto__"]) assert.equal(percentOf(bad, 50, 100), 50);

  assert.equal(floorOf(60), 60);
  assert.equal(floorOf(SCORE_FLOOR), SCORE_FLOOR);
  for (const bad of [NaN, 0, 49, -5, 100, 150, "x", null, undefined]) assert.equal(floorOf(bad), SCORE_FLOOR, `floorOf(${bad})`);

  for (const k of Object.keys(FUN_LEVELS)) assert.equal(funLevelName(k), k);
  for (const bad of ["__proto__", "constructor", "toString", "EASY", "", null, 3]) assert.equal(funLevelName(bad), "normal");

  for (const m of SCORE_MODES) assert.equal(scoreModeOf(m), m);
  for (const bad of ["__proto__", "FUN", "", null, undefined, 1]) assert.equal(scoreModeOf(bad), "real");
});

test("every level's floor is at least 50, and its centre sits between its floor and 99", () => {
  for (const [name, lv] of Object.entries(FUN_LEVELS)) {
    assert.ok(lv.floor >= SCORE_FLOOR, `${name} floor ${lv.floor}`);
    assert.ok(lv.centre >= lv.floor && lv.centre <= FUN_TOP, `${name} centre ${lv.centre}`);
  }
});

// --- the dice -----------------------------------------------------------------------------------

test("funScore: the same seed gives the same score", () => {
  const opts = { difficulty: "normal", randomness: 80, participation: 0.4, jackpot: 5 };
  assert.deepEqual(rolls(200, opts, 99), rolls(200, opts, 99));
  assert.notDeepEqual(rolls(200, opts, 99).map((x) => x.score), rolls(200, opts, 100).map((x) => x.score));
});

test("funScore: randomness 0 gives exactly the anchor — the centre with the mic off, the singing with it on", () => {
  for (const [name, lv] of Object.entries(FUN_LEVELS)) {
    for (const r of rolls(50, { difficulty: name, randomness: 0, jackpot: 0 })) {
      assert.equal(r.score, lv.centre, `${name} mic off`);
      assert.equal(r.anchor, lv.centre);
    }
    for (const p of [0, 0.25, 0.5, 1]) {
      const want = Math.round(lv.floor + (FUN_TOP - lv.floor) * p);
      for (const r of rolls(20, { difficulty: name, randomness: 0, jackpot: 0, participation: p })) {
        assert.equal(r.score, want, `${name} p=${p}`);
      }
    }
  }
});

test("funScore: 10 k draws stay within [floor, 99] at every level and randomness; 100 only on a jackpot", () => {
  for (const [name, lv] of Object.entries(FUN_LEVELS)) {
    for (const randomness of [0, 30, 50, 100]) {
      for (const participation of [null, 0, 1]) {
        for (const r of rolls(10000 / 12 | 0, { difficulty: name, randomness, participation, jackpot: 10 })) {
          if (r.jackpot) { assert.equal(r.score, JACKPOT_SCORE); continue; }
          assert.ok(r.score >= lv.floor && r.score <= FUN_TOP, `${name} r=${randomness} p=${participation}: ${r.score}`);
          assert.ok(r.score >= SCORE_FLOOR);
          assert.ok(Number.isInteger(r.score));
        }
      }
    }
  }
});

test("funScore: randomness 100 reaches both ends of the range", () => {
  const scores = rolls(10000, { difficulty: "normal", randomness: 100, jackpot: 0 }).map((r) => r.score);
  assert.equal(Math.min(...scores), FUN_LEVELS.normal.floor);
  assert.equal(Math.max(...scores), FUN_TOP);
});

test("funScore: the jackpot rate lands within ±1 point of its setting over 10 k draws; 0 % never hits", () => {
  for (const pct of [DEFAULT_JACKPOT, 10]) {
    const hits = rolls(10000, { jackpot: pct }).filter((r) => r.jackpot);
    assert.ok(Math.abs(hits.length / 100 - pct) <= 1, `${pct} % → ${hits.length / 100} %`);
    for (const h of hits) assert.equal(h.score, JACKPOT_SCORE);
  }
  assert.equal(rolls(10000, { jackpot: 0 }).filter((r) => r.jackpot).length, 0);
});

test("funScore: with the mic off the scores centre on the level's centre", () => {
  for (const [name, lv] of Object.entries(FUN_LEVELS)) {
    const m = mean(rolls(10000, { difficulty: name, randomness: DEFAULT_RANDOMNESS, jackpot: 0 }).map((r) => r.score));
    // Easy's centre (93) sits 6 under the top, so the clamp at 99 pulls its mean down a little.
    assert.ok(Math.abs(m - lv.centre) <= 1, `${name}: mean ${m.toFixed(2)} vs centre ${lv.centre}`);
  }
});

test("funScore: below randomness 100, more singing gives a higher mean; at 100 singing does not count", () => {
  for (const randomness of [0, 25, 50, 75]) {
    const at = (p) => mean(rolls(4000, { randomness, participation: p, jackpot: 0 }).map((r) => r.score));
    const lo = at(0), mid = at(0.5), hi = at(1);
    assert.ok(lo < mid && mid < hi, `r=${randomness}: ${lo.toFixed(1)} < ${mid.toFixed(1)} < ${hi.toFixed(1)}`);
  }
  const silent = rolls(500, { randomness: 100, participation: 0, jackpot: 0 }, 5).map((r) => r.score);
  const loud = rolls(500, { randomness: 100, participation: 1, jackpot: 0 }, 5).map((r) => r.score);
  assert.deepEqual(silent, loud);
});

test("funScore: a silent singer drops towards the floor, never below it", () => {
  for (const r of rolls(2000, { difficulty: "pro", randomness: 20, participation: 0, jackpot: 0 })) {
    assert.ok(r.score >= SCORE_FLOOR && r.score <= 61, `${r.score}`);
  }
});

test("funScore: bad settings fall back to the defaults (NaN, __proto__, out of range)", () => {
  const good = rolls(300, { difficulty: "normal", randomness: DEFAULT_RANDOMNESS, jackpot: DEFAULT_JACKPOT });
  const bad = rolls(300, { difficulty: "__proto__", randomness: NaN, jackpot: 55, participation: "loud", floor: 0 });
  assert.deepEqual(bad, good);
  assert.deepEqual(rolls(300, { randomness: -10, jackpot: -1 }), good);
  assert.deepEqual(rolls(300, { randomness: 250, jackpot: "lots" }), good);
  // No options at all, and a broken rng, still give a legal score.
  const r = funScore();
  assert.ok((r.score >= FUN_LEVELS.normal.floor && r.score <= FUN_TOP) || r.score === JACKPOT_SCORE);
  const broken = funScore({ rng: () => NaN, jackpot: 0 });
  assert.equal(broken.score, FUN_LEVELS.normal.centre);
});

test("funScore: the floor setting can raise the floor, never lower it below 50", () => {
  for (const r of rolls(3000, { difficulty: "hard", randomness: 100, floor: 70, jackpot: 0 })) {
    assert.ok(r.score >= 70, `${r.score}`);
    assert.equal(r.floor, 70);
  }
  for (const floor of [NaN, 0, 100, 1e9]) {
    for (const r of rolls(500, { difficulty: "pro", randomness: 100, floor, jackpot: 0 })) {
      assert.ok(r.score >= SCORE_FLOOR, `floor ${floor}: ${r.score}`);
      assert.equal(r.floor, SCORE_FLOOR);
    }
  }
});

// --- participation ------------------------------------------------------------------------------

/** Feed frames at 60 fps over [from, to). */
function feed(part, from, to, voicedAt, inLineAt) {
  const n = Math.round((to - from) * 60);
  for (let k = 0; k < n; k++) { const t = from + k / 60; part.addFrame(t, voicedAt(t), inLineAt(t)); }
}

test("participation: null when no frame arrived (the mic was off)", () => {
  const p = createParticipation();
  assert.equal(p.share(200), null);
});

test("participation: with lyric timing it is voiced time inside lines ÷ line time", () => {
  const p = createParticipation();
  // Lines on [0, 10) and [20, 30); the singer sings only the first line, and also hums in the gap.
  const inLine = (t) => (t < 10 || (t >= 20 && t < 30));
  feed(p, 0, 30, (t) => t < 15, inLine);
  const s = p.share(30);
  assert.ok(Math.abs(s - 0.5) < 0.01, `${s}`);
  const all = createParticipation();
  feed(all, 0, 30, () => true, inLine);
  assert.ok(all.share(30) > 0.99);
});

test("participation: without lyric timing it is voiced time ÷ half the song, capped at 1", () => {
  const p = createParticipation();
  feed(p, 0, 60, (t) => t < 15, () => null);
  assert.ok(Math.abs(p.share(120) - 0.25) < 0.01, `${p.share(120)}`);
  const loud = createParticipation();
  feed(loud, 0, 120, () => true, () => null);
  assert.equal(loud.share(120), 1);
  assert.equal(loud.share(NaN), null);
  assert.equal(loud.share(0), null);
});

test("participation: a stall or a seek adds at most MAX_FRAME_SEC; a backward seek adds nothing", () => {
  const p = createParticipation();
  p.addFrame(0, true, null);
  p.addFrame(50, true, null);   // a 50 s jump
  p.addFrame(10, true, null);   // back
  p.addFrame(NaN, true, null);  // junk
  assert.ok(Math.abs(p.share(1) - MAX_FRAME_SEC / 0.5) < 1e-9, `${p.share(1)}`);
});

// --- the mode table -----------------------------------------------------------------------------

test("resolveScoreMode: setting × real result", () => {
  const res = { score: 90 };
  const table = [
    ["real", res, "real"], ["real", null, null],
    ["fun", res, "fun"], ["fun", null, "fun"],
    ["auto", res, "real"], ["auto", null, "fun"],
    ["__proto__", res, "real"], ["junk", null, null], [undefined, null, null],
  ];
  for (const [setting, real, want] of table) assert.equal(resolveScoreMode(setting, { real }), want, `${setting} / ${!!real}`);
  assert.equal(resolveScoreMode("auto"), "fun");
  assert.equal(resolveScoreMode("real"), null);
});

test("participation (S8): less than a second of line time is not enough to judge by lines", () => {
  const p = createParticipation();
  // The frames brush a line for only 0.5 s (silent there) of a 60 s song; the singer sings 15 s elsewhere.
  // By lines that would be 0 / 0.5 s = 0; the song-length rule says 15 s of 30 s = 0.5.
  feed(p, 0, 60, (t) => t >= 20 && t < 35, (t) => (t >= 10 && t < 10.5 ? true : false));
  assert.ok(Math.abs(p.share(60) - 0.5) < 0.01, `${p.share(60)}`);
  const q = createParticipation();
  feed(q, 0, 60, (t) => t < 15, () => false);   // lyric lines exist but none is ever on
  assert.ok(Math.abs(q.share(60) - 0.5) < 0.01, `${q.share(60)}`);
});

test("funScore (S8): overshoots are reflected, not piled on 99 or on the floor", () => {
  const share = (opts, v) => rolls(10000, { jackpot: 0, ...opts }).filter((r) => r.score === v).length / 10000;
  assert.ok(share({ difficulty: "easy", randomness: 50 }, 99) < 0.08, `easy r50 on 99: ${share({ difficulty: "easy", randomness: 50 }, 99)}`);
  assert.ok(share({ difficulty: "easy", randomness: 100 }, 99) < 0.08);
  assert.ok(share({ difficulty: "easy", randomness: 100 }, 82) < 0.08);
  assert.ok(share({ difficulty: "normal", randomness: 100 }, 99) < 0.05);
});

// --- closing out a song (S9: app.js finishScoring's decision, tested by behaviour) ---------------

/** The three actions, recording what was called. */
function actions({ real = null, fun = { score: 88, mode: "fun" } } = {}) {
  const calls = [];
  return {
    calls,
    finishReal: () => { calls.push("real"); return real; },
    finishFun: () => { calls.push("fun"); return fun; },
    comment: (res) => { calls.push(`comment:${res.score}`); return `line for ${res.score}`; },
  };
}

test("closeOutScore: fun mode never computes the real score — personal bests stay real singing only", () => {
  const a = actions({ real: { score: 97, mode: "real" } });
  const res = closeOutScore("fun", a);
  assert.deepEqual(a.calls, ["fun", "comment:88"]);
  assert.equal(res.mode, "fun");
  assert.equal(res.comment, "line for 88");
});

test("closeOutScore: real mode — the real result, or nothing (no dice, no comment)", () => {
  const a = actions({ real: { score: 90, mode: "real" } });
  assert.equal(closeOutScore("real", a).score, 90);
  assert.deepEqual(a.calls, ["real", "comment:90"]);
  const none = actions({ real: null });
  assert.equal(closeOutScore("real", none), null);
  assert.deepEqual(none.calls, ["real"]);
});

test("closeOutScore: auto — real when the song could be scored, dice when it could not", () => {
  const scored = actions({ real: { score: 72, mode: "real" } });
  assert.equal(closeOutScore("auto", scored).score, 72);
  assert.deepEqual(scored.calls, ["real", "comment:72"]);
  const unscored = actions({ real: null });
  const res = closeOutScore("auto", unscored);
  assert.equal(res.mode, "fun");
  assert.deepEqual(unscored.calls, ["real", "fun", "comment:88"]);
});

test("closeOutScore: an unknown mode is real; scoring off (no fun result) is no card", () => {
  const a = actions({ real: null });
  assert.equal(closeOutScore("__proto__", a), null);
  assert.deepEqual(a.calls, ["real"]);
  const off = actions({ real: null, fun: null });
  assert.equal(closeOutScore("fun", off), null);
  assert.deepEqual(off.calls, ["fun"], "no result: no comment");
  assert.equal(closeOutScore("fun", {}), null, "no actions: no card, no throw");
});
