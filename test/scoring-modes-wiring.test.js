/*
 * scoring-modes-wiring.test.js — scoring modes S3: the floor of 50 inside the Scorer, the lyric-line
 * check participation uses, Rankings rows by mode, and app.js's wiring of real / fun / auto.
 *
 * app.js cannot be imported in Node (it boots on load), so its wiring is pinned by TEXT, as
 * playback-wiring.test.js does. A pin proves the wiring is there and in the right place; it does not
 * prove the browser behaviour (S6 checks that in a browser). The decisions themselves are pure and
 * tested for real: resolveScoreMode and funScore (fun-score.test.js), tierFor and the deck
 * (score-comments.test.js), the card and the toast (verdict-ui.test.js, playback.test.js).
 * Run with:  node --test
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { Scorer } from "../src/js/scoring.js";
import { inLineAt, lineEndAt, floorOf, SCORE_FLOOR, LINE_MIN_SEC, LINE_MAX_SEC } from "../src/js/fun-score.js";
import { addRanking, topRankings, createRankings } from "../src/js/rankings.js";

const raw = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
/** app.js with every run of whitespace as one space, so the pins survive a reformat (S9). */
const flat = (text) => text.replace(/\s+/g, " ");
const app = flat(raw);

/** The text of a top-level `function name(` … up to its closing brace at column 0, flattened. */
function body(name) {
  const at = raw.search(new RegExp(`\\n(?:async )?function ${name}\\(`));
  assert.ok(at >= 0, `${name} is defined`);
  const end = raw.indexOf("\n}\n", at);
  assert.ok(end > at, `${name} ends`);
  return flat(raw.slice(at, end));
}

// --- the floor (F9a) ----------------------------------------------------------------------------

const MELODY = Array.from({ length: 8 }, (_, k) => ({ note: 60 + (k % 5), start: k * 1.5, end: k * 1.5 + 1.2 }));
function sung(difficulty, offSemis, floor) {
  const s = new Scorer(MELODY, { difficulty, floor });
  for (let k = 0; k <= 12 * 60; k++) {
    const t = k / 60;
    const i = s.noteIndexAt(t);
    s.addFrame(t, i < 0 ? null : s.notes[i].note + offSemis);
  }
  return s;
}

test("floor: a score under the floor shows as the floor, keeps its honest number, and bands as meh", () => {
  const plain = sung("hard", 1.5).finish();
  assert.ok(plain.score < SCORE_FLOOR, `hard 1.5 semitones off scores ${plain.score} without a floor`);
  const floored = sung("hard", 1.5, SCORE_FLOOR).finish();
  assert.equal(floored.score, SCORE_FLOOR);
  assert.equal(floored.rawScore, plain.score);
  assert.equal(floored.raw, plain.raw);
  assert.equal(floored.band.tier, "meh");
  // A Pro singer 60 cents flat on every note (each note's centre past GOOD): 0 honest, 50 shown.
  const pro = sung("pro", -0.6, SCORE_FLOOR).finish();
  assert.deepEqual([pro.score, pro.rawScore], [SCORE_FLOOR, 0]);
});

test("floor: every score at or above the floor is exactly what it was", () => {
  for (const [d, off] of [["normal", 0], ["normal", 0.8], ["hard", 0.8], ["easy", 1.5], ["pro", 0.2]]) {
    const plain = sung(d, off).finish();
    const floored = sung(d, off, SCORE_FLOOR).finish();
    assert.ok(plain.score >= SCORE_FLOOR, `${d} ${off}: ${plain.score}`);
    assert.equal(floored.score, plain.score, `${d} ${off}`);
    assert.equal(floored.rawScore, plain.score);
  }
});

test("floor: the live number never shows under it, from the first frame", () => {
  const s = new Scorer(MELODY, { difficulty: "hard", floor: SCORE_FLOOR });
  assert.equal(s.liveScore(), SCORE_FLOOR, "nothing sung yet");
  assert.equal(s.floor, SCORE_FLOOR);
  for (let k = 0; k <= 12 * 60; k++) {
    const t = k / 60;
    const i = s.noteIndexAt(t);
    s.addFrame(t, i < 0 ? null : s.notes[i].note + 2);
    assert.ok(s.liveScore() >= SCORE_FLOOR);
  }
});

test("floor: no option or a junk one is no floor (every existing caller unchanged); out of range is clamped", () => {
  for (const floor of [undefined, null, NaN, "50", {}]) assert.equal(new Scorer(MELODY, { floor }).floor, 0, String(floor));
  assert.equal(new Scorer(MELODY, { floor: -5 }).floor, 0);
  assert.equal(new Scorer(MELODY, { floor: 140 }).floor, 100);
  assert.equal(new Scorer(MELODY, { floor: 49.6 }).floor, 50);
  // The config value is cleaned by floorOf before it reaches the Scorer: never under 50.
  assert.equal(floorOf(undefined), SCORE_FLOOR);
  assert.equal(floorOf(0), SCORE_FLOOR);
});

// --- inLineAt -----------------------------------------------------------------------------------

test("inLineAt: inside a line, between lines, before the first, after the last; null without lines", () => {
  const lines = [{ start: 1, end: 3 }, { start: 5, end: 8 }, { start: 8, end: 9 }];
  const at = (t) => inLineAt(lines, t);
  // The last line (1 s) is shorter than LINE_MIN_SEC, so it runs to 8 + 1.5 = 9.5.
  assert.deepEqual([0, 1, 2, 3, 3.01, 4.99, 5, 8, 8.5, 9, 9.5, 9.6].map(at),
    [false, true, true, true, false, false, true, true, true, true, true, false]);
  for (const none of [[], null, undefined, "x"]) assert.equal(inLineAt(none, 2), null);
  assert.equal(inLineAt(lines, NaN), null);
  assert.equal(inLineAt([{ start: NaN, end: 4 }], 2), false, "a line with no start never counts");
});

test("lineEndAt (S8): a held last syllable counts; a line-timed line runs to the next one, capped", () => {
  // A MIDI line: its `end` is the last syllable's START; the syllable is held to 6.4.
  const midi = [{ start: 2, end: 5, syllables: [{ time: 2, end: 3 }, { time: 5, end: 6.4 }] }];
  assert.equal(lineEndAt(midi, 0), 6.4);
  // Line-timed sidecar lines (end === start, one syllable ending 0.9 s later): to the next line.
  const lrc = [{ start: 1, end: 1, syllables: [{ time: 1, end: 1.9 }] }, { start: 5, end: 5, syllables: [{ time: 5, end: 5.9 }] },
    { start: 30, end: 30 }];
  assert.equal(lineEndAt(lrc, 0), 5);
  assert.equal(lineEndAt(lrc, 1), 5 + LINE_MAX_SEC, "an instrumental gap after it is not line time");
  assert.equal(lineEndAt(lrc, 2), 30 + LINE_MIN_SEC, "the last one-point line");
  assert.equal(inLineAt(lrc, 4.9), true);
  assert.equal(inLineAt(lrc, 12), false);
});

// --- Rankings by mode (F4a) ---------------------------------------------------------------------

const row = (over = {}) => ({ player: "Rae", songId: "midi:1", song: "S", artist: "A", score: 80, difficulty: "normal", at: 1, ...over });

test("rankings: a row keeps its mode; no mode or a junk one is real", () => {
  const modes = [undefined, "real", "fun", "FUN", "dice", null, 3].map((mode) => addRanking([], row({ mode }))[0].mode);
  assert.deepEqual(modes, ["real", "real", "fun", "real", "real", "real", "real"]);
});

test("rankings: the table shows real singing by default, one mode on request, both with \"\"", () => {
  const list = [row({ score: 99, mode: "fun", at: 3 }), row({ score: 80, at: 1 }), row({ score: 70, mode: "real", at: 2 })];
  assert.deepEqual(topRankings(list).map((e) => e.score), [80, 70], "dice never sit above singing");
  assert.deepEqual(topRankings(list, { mode: "fun" }).map((e) => e.score), [99]);
  assert.deepEqual(topRankings(list, { mode: "" }).map((e) => e.score), [99, 80, 70]);
  const mem = new Map();
  const store = createRankings({ storage: { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, v), removeItem: (k) => mem.delete(k) } });
  for (const e of list) store.add(e);
  assert.deepEqual(store.top().map((e) => e.mode), ["real", "real"]);
  assert.deepEqual(JSON.parse(mem.get("karaeoke.rankings.v1")).map((e) => e.mode), ["fun", "real", "real"], "stored with its mode");
});

// --- app.js wiring (by text) --------------------------------------------------------------------

test("app.js: the mode and difficulty are read once per pick, for every song kind", () => {
  assert.match(app, /onPick: \(\) => \{ pendingUnsyncedLines = null; startSongScoring\(\); \}/);
  const start = body("startSongScoring");
  assert.match(start, /scoreModeNow = scoreModeOf\(settings\.get\("score\.mode"\)\);/);
  assert.match(start, /funDifficulty = settings\.get\("score\.difficulty"\);/);
  assert.match(start, /funPart = scoreModeNow === "real" \? null : createParticipation\(\);/);
});

test("app.js: the real scorer gets the floor from config, cleaned by floorOf", () => {
  assert.match(body("loadMelody"), /new Scorer\(mel\.notes, \{ golden: settings\.get\("score\.golden"\), difficulty, floor: floorOf\(settings\.get\("score\.floor"\)\) \}\)/);
});

test("app.js: fun mode hides the real score while singing (guide, chips, phones)", () => {
  assert.match(app, /const scoringOn = mic\.enabled && settings\.get\("score\.enabled"\) && !!scorer && scoreModeNow !== "fun";/);
  assert.match(app, /score: scorer && mic\.enabled && settings\.get\("score\.enabled"\) && scoreModeNow !== "fun" && scorer\.attempted\s+\? scorer\.liveScore\(\) : null,/);
  // S8: and not before anyone has sung (with the floor the guide and the phones would say 50 all song).
  assert.match(app, /pitchGuide\.setScore\(scoringOn && scorer\.attempted \? scorer\.liveScore\(\) : null\)/);
});

test("app.js: participation is fed on every song kind, only with the mic on", () => {
  assert.match(app, /const funOn = funPart !== null && mic\.enabled && settings\.get\("score\.enabled"\);/);
  assert.match(app, /const wantDetect = mic\.enabled && \(autotuneOn \|\| scoringOn \|\| funOn \|\|/);
  assert.match(app, /if \(funOn\) funPart\.addFrame\(gt - lat, micMidi != null, inLineAt\(lyrics\.lines, gt - lat\)\);/);
  // The non-MIDI branch hangs off the MIDI block: audio / video / YouTube.
  assert.match(app, /\} else if \(funOn\) \{[\s\S]{0,400}funPart\.addFrame\(ft, mic\.getPitchMidi\(\) != null, isAudioFile \? inLineAt\(lyrics\.lines, ft\) : null\);/);
});

test("app.js: the end of a song is closeOutScore's decision (tested by behaviour in fun-score.test.js), then ranked by mode", () => {
  const fin = body("finishScoring");
  const close = fin.indexOf("const res = closeOutScore(scoreModeNow, { finishReal: finishRealScore, finishFun, comment: commentFor });");
  assert.ok(close > 0 && close < fin.indexOf("logRanking(res);"), "decided (with its comment) before the row is written");
  assert.match(body("finishRealScore"), /const real = score\.finish\(scorer, current, currentBy\);/);
  assert.match(body("commentFor"), /commentDeck\.next\(langOf\(settings\.get\("score\.commentLang"\)\), toneOf\(settings\.get\("score\.trashTalk"\)\),\s+tierFor\(res\.score, \{ jackpot: res\.jackpot === true \}\)\)/);
  assert.match(body("logRanking"), /mode: res\.mode === "fun" \? "fun" : "real",/);
  const fun = body("finishFun");
  assert.match(fun, /participation: funPart \? funPart\.share\(songSec\) : null,/);
  assert.match(fun, /return score\.finishFun\(fun, current, currentBy\);/);
});

test("floor: finish() reports the floor it showed against (the card's count-up starts there)", () => {
  assert.equal(sung("normal", 0, SCORE_FLOOR).finish().floor, SCORE_FLOOR);
  assert.equal(sung("normal", 0).finish().floor, 0);
});
