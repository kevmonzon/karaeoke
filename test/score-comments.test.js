// Scoring modes S1 — the comment under the score: four pools (English / Filipino × family / trash),
// the tiers, the shuffled deck and the deny-list (src/js/score-comments.js).
// Run with: node --test
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  COMMENTS, COMMENT_TIERS, COMMENT_LANGS, COMMENT_TONES,
  toneOf, langOf, tierFor, createCommentDeck,
} from "../src/js/score-comments.js";
import { mulberry32 } from "../src/js/fun-score.js";
import { scoreBand } from "../src/js/scoring.js";

const MIN_LINES = 5;          // per tier — Rae can drop lines in review without breaking a test
const MIN_JACKPOT_LINES = 3;
const MAX_LINE_CHARS = 60;    // the longest reviewed line is 51; the card wraps to two lines at most

const pools = () => COMMENT_LANGS.flatMap((lang) => COMMENT_TONES.map((tone) => [lang, tone, COMMENTS[lang][tone]]));
const allLines = () => pools().flatMap(([, , pool]) => COMMENT_TIERS.flatMap((tier) => pool[tier]));

// Whole words no line may contain, in either language: swearing, insults aimed at the person,
// remarks on looks / body / age, and self-harm or violence wording (even as an idiom).
const DENY = [
  // English
  "fuck", "shit", "damn", "hell", "bitch", "ass", "crap", "bastard", "stupid", "idiot", "dumb", "moron",
  "loser", "ugly", "fat", "old", "kill", "killed", "die", "dead", "death", "suicide", "murder", "slay",
  "cry for help", "sexy",
  // Filipino
  "puta", "putang", "tangina", "gago", "gaga", "tanga", "bobo", "boba", "ulol", "tarantado", "leche",
  "punyeta", "pakshet", "kupal", "inutil", "panget", "pangit", "taba", "mataba", "tanda", "matanda",
  "patay", "mamatay", "papatayin",
];
const DENY_RE = new RegExp(`\\b(${DENY.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})\\b`, "i");

// --- the pools ----------------------------------------------------------------------------------

test("every language × tone pool has every tier with enough lines, no blanks, no repeats", () => {
  assert.deepEqual(Object.keys(COMMENTS).sort(), [...COMMENT_LANGS].sort());
  for (const [lang, tone, pool] of pools()) {
    assert.deepEqual(Object.keys(pool).sort(), [...COMMENT_TIERS].sort(), `${lang}/${tone}`);
    const seen = new Set();
    for (const tier of COMMENT_TIERS) {
      const lines = pool[tier];
      const min = tier === "jackpot" ? MIN_JACKPOT_LINES : MIN_LINES;
      assert.ok(lines.length >= min, `${lang}/${tone}/${tier}: ${lines.length} lines`);
      for (const line of lines) {
        assert.equal(typeof line, "string");
        assert.ok(line.length > 0 && line === line.trim(), `${lang}/${tone}/${tier}: ${JSON.stringify(line)}`);
        assert.ok(!seen.has(line), `${lang}/${tone}: repeated line ${JSON.stringify(line)}`);
        seen.add(line);
      }
    }
  }
});

test("the pools are frozen", () => {
  assert.ok(Object.isFrozen(COMMENTS) && Object.isFrozen(COMMENTS.fil.trash) && Object.isFrozen(COMMENTS.en.family.ok));
  assert.throws(() => COMMENTS.en.family.ok.push("x"), TypeError);   // modules are strict
});

test("today's band labels stay in the English family pool, so the default still sounds like today", () => {
  for (const score of [100, 90, 75, 60]) {
    const band = scoreBand(score);
    assert.ok(COMMENTS.en.family[band.tier].includes(band.label), `${band.tier}: ${band.label}`);
  }
});

test("no line is longer than the card can hold", () => {
  for (const line of allLines()) assert.ok([...line].length <= MAX_LINE_CHARS, `${[...line].length}: ${line}`);
});

test("deny-list: the scanner catches planted words in both languages (positive control)", () => {
  for (const planted of ["You killed it!", "Gago ka talaga", "Ang tanga!", "So ugly", "Patay na", "What the HELL"]) {
    assert.ok(DENY_RE.test(planted), `missed: ${planted}`);
  }
  for (const clean of ["Hello, superstar!", "Pass the mic. Please.", "Bold choices.", "Classic!", "Ang galing!"]) {
    assert.ok(!DENY_RE.test(clean), `false hit: ${clean}`);
  }
});

test("deny-list: no line in any pool, in either language, contains a banned word", () => {
  const hits = allLines().filter((line) => DENY_RE.test(line));
  assert.deepEqual(hits, []);
});

// --- settings and tiers -------------------------------------------------------------------------

test("toneOf / langOf: a bad tone reads as family, a bad language as English", () => {
  assert.equal(toneOf(true), "trash");
  for (const v of [false, "true", 1, null, undefined, {}]) assert.equal(toneOf(v), "family");
  assert.equal(langOf("fil"), "fil");
  assert.equal(langOf("en"), "en");
  for (const v of ["tl", "FIL", "__proto__", null, undefined, 3]) assert.equal(langOf(v), "en");
});

test("tierFor: the boundaries, 50 is the floor tier, and a jackpot wins over the score", () => {
  const table = [
    [100, "excellent"], [96, "excellent"], [95.6, "excellent"], [95, "good"], [86, "good"],
    [85, "ok"], [71, "ok"], [70, "meh"], [51, "meh"], [50, "floor"], [0, "floor"], [-3, "floor"],
    [NaN, "floor"], ["x", "floor"], [undefined, "floor"], ["88", "good"],
  ];
  for (const [score, want] of table) assert.equal(tierFor(score), want, `tierFor(${score})`);
  assert.equal(tierFor(100, { jackpot: true }), "jackpot");
  assert.equal(tierFor(50, { jackpot: true }), "jackpot");
  assert.equal(tierFor(100, { jackpot: "yes" }), "excellent");
});

// --- the deck -----------------------------------------------------------------------------------

test("deck: the same seed deals the same order", () => {
  const deal = (seed) => {
    const d = createCommentDeck({ rng: mulberry32(seed) });
    return Array.from({ length: 40 }, (_, i) => d.next(i % 2 ? "fil" : "en", i % 3 ? "trash" : "family", COMMENT_TIERS[i % 6]));
  };
  assert.deepEqual(deal(7), deal(7));
  assert.notDeepEqual(deal(7), deal(8));
});

test("deck: every line of a tier is shown once before any line repeats, in every pool", () => {
  const d = createCommentDeck({ rng: mulberry32(2026) });
  for (const [lang, tone, pool] of pools()) {
    for (const tier of COMMENT_TIERS) {
      const lines = pool[tier];
      for (let round = 0; round < 3; round++) {
        const dealt = Array.from({ length: lines.length }, () => d.next(lang, tone, tier));
        assert.deepEqual([...dealt].sort(), [...lines].sort(), `${lang}/${tone}/${tier} round ${round}`);
      }
    }
  }
});

test("deck: a fresh shuffle never starts with the line that was just shown", () => {
  for (let seed = 1; seed <= 300; seed++) {
    const d = createCommentDeck({ rng: mulberry32(seed) });
    const n = COMMENTS.en.trash.meh.length;
    let prev = null;
    for (let k = 0; k < n * 6; k++) {
      const line = d.next("en", "trash", "meh");
      assert.notEqual(line, prev, `seed ${seed}, deal ${k}`);
      prev = line;
    }
  }
});

test("deck: pools and tiers keep separate decks", () => {
  const d = createCommentDeck({ rng: mulberry32(3) });
  const n = COMMENTS.en.family.good.length;
  const good = [];
  for (let k = 0; k < n; k++) {
    good.push(d.next("en", "family", "good"));
    d.next("fil", "trash", "good");     // other pools' dealing must not disturb this deck
    d.next("en", "family", "excellent");
  }
  assert.deepEqual([...good].sort(), [...COMMENTS.en.family.good].sort());
});

test("deck: bad arguments fall back (English, family, ok), and a broken rng still deals lines", () => {
  const d = createCommentDeck({ rng: mulberry32(1) });
  for (let k = 0; k < 20; k++) {
    assert.ok(COMMENTS.en.family.ok.includes(d.next("__proto__", "rude", "nope")));
    assert.ok(COMMENTS.en.trash.floor.includes(d.next(undefined, "trash", "floor")));
  }
  const broken = createCommentDeck({ rng: () => NaN });
  const n = COMMENTS.fil.family.jackpot.length;
  const dealt = Array.from({ length: n }, () => broken.next("fil", "family", "jackpot"));
  assert.deepEqual([...dealt].sort(), [...COMMENTS.fil.family.jackpot].sort());
  // No rng at all: a crypto-seeded deck.
  assert.ok(COMMENTS.en.family.excellent.includes(createCommentDeck().next("en", "family", "excellent")));
});
