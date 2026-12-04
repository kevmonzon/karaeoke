/*
 * scoring-settings.test.js — scoring modes S4: the score.* defaults, the ⚙ → Singing → Score controls
 * and their bindings, and the Rankings store by mode.
 *
 * settings-ui.js builds its panel against the real DOM, so its schema rows and the show / hide of the
 * fun rows are pinned by TEXT (as playback-wiring.test.js pins app.js); the markup is read from
 * index.html. The browser check is S6.
 * Run with:  node --test
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { DEFAULT_CONFIG } from "../src/config.js";
import { DIFFICULTIES } from "../src/js/scoring.js";
import { SCORE_MODES, MAX_RANDOMNESS, MAX_JACKPOT, DEFAULT_RANDOMNESS, DEFAULT_JACKPOT, SCORE_FLOOR } from "../src/js/fun-score.js";
import { COMMENT_LANGS } from "../src/js/score-comments.js";
import { createRankings, RANKING_MODES } from "../src/js/rankings.js";
import { REMOTE_CONTROL_IDS } from "../src/js/settings-ui.js";

const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
const html = read("../src/index.html");
const ui = read("../src/js/settings-ui.js");
const app = read("../src/js/app.js");

/** The <select id=…>'s option values, in order. */
function options(id) {
  const at = html.indexOf(`<select id="${id}">`);
  assert.ok(at > 0, `#${id} exists`);
  const end = html.indexOf("</select>", at);
  return [...html.slice(at, end).matchAll(/<option value="([^"]*)"/g)].map((m) => m[1]);
}
/** The attributes of the <input id=…>. */
function input(id) {
  const m = html.match(new RegExp(`<input id="${id}"([^>]*)/>`));
  assert.ok(m, `#${id} exists`);
  return Object.fromEntries([...m[1].matchAll(/(\w+)="([^"]*)"/g)].map((a) => [a[1], a[2]]));
}

test("config: the new score.* defaults (real mode, 50 % randomness, 3 % jackpot, family friendly, English, floor 50)", () => {
  const s = DEFAULT_CONFIG.score;
  assert.equal(s.mode, "real", "F1a: today's behaviour until Rae switches");
  assert.equal(s.randomness, DEFAULT_RANDOMNESS);
  assert.equal(s.jackpot, DEFAULT_JACKPOT);
  assert.equal(s.trashTalk, false);
  assert.equal(s.commentLang, "en");
  assert.equal(s.floor, SCORE_FLOOR);
  assert.equal(s.difficulty, "normal");
  assert.equal(s.funLabel, true, "S5: fun cards say 🎲 by default");
  assert.equal(s.reveal, true, "S5: the count-up is on by default");
});

test("markup: every option is one the code knows, and the ranges match the dice's limits", () => {
  assert.deepEqual(options("set-score-mode"), [...SCORE_MODES]);
  assert.deepEqual(options("set-score-difficulty"), Object.keys(DIFFICULTIES), "Pro is selectable");
  assert.deepEqual(options("set-score-lang"), [...COMMENT_LANGS]);
  const r = input("set-score-randomness");
  assert.deepEqual([+r.min, +r.max, +r.step, +r.value], [0, MAX_RANDOMNESS, 10, DEFAULT_RANDOMNESS]);
  const j = input("set-score-jackpot");
  assert.deepEqual([+j.min, +j.max, +j.step, +j.value], [0, MAX_JACKPOT, 1, DEFAULT_JACKPOT]);
  assert.equal(input("set-score-trash").type, "checkbox");
});

test("markup: the dice's knobs sit in #set-score-fun, hidden at load; the hint has an id to rewrite", () => {
  const fun = html.indexOf('<div id="set-score-fun" hidden>');
  assert.ok(fun > 0);
  const end = html.indexOf("</div>", fun);
  for (const id of ["set-score-randomness", "set-score-jackpot", "set-score-funlabel"]) {
    const at = html.indexOf(`id="${id}"`);
    assert.ok(at > fun && at < end, `${id} inside #set-score-fun`);
  }
  for (const id of ["set-score-mode", "set-score-trash", "set-score-lang", "set-score-reveal"]) {
    const at = html.indexOf(`id="${id}"`);
    assert.ok(at > 0 && (at < fun || at > end), `${id} shows in every mode`);
  }
  assert.match(html, /<div id="set-score-hint" class="hint sub">/);
});

test("settings-ui: each control is bound to its score.* path, reaches the phone's Host tab, and is searchable", () => {
  const rows = [
    ['set-score-mode', 'score.mode', 'select'], ['set-score-randomness', 'score.randomness', 'range'],
    ['set-score-jackpot', 'score.jackpot', 'range'], ['set-score-trash', 'score.trashTalk', 'check'],
    ['set-score-lang', 'score.commentLang', 'select'], ['set-score-funlabel', 'score.funLabel', 'check'],
    ['set-score-reveal', 'score.reveal', 'check'],
  ];
  for (const [id, path, type] of rows) {
    assert.match(ui, new RegExp(`\\{ id: "${id}", path: "${path.replace(".", "\\.")}", type: "${type}"`), id);
    assert.ok(path.split(".")[1] in DEFAULT_CONFIG.score, `${path} has a default`);
    assert.equal(REMOTE_CONTROL_IDS[id], true, `${id} on the phone's Host tab`);
    assert.match(ui, new RegExp(`"${id}": "[^"]+"`), `${id} has search words`);
  }
  assert.match(ui, /"set-score-lang": "[^"]*\btaglish\b[^"]*"/);
  assert.match(ui, /"set-score-trash": "[^"]*\bfamily friendly\b[^"]*"/);
  // S8: the fun knobs hide in Real mode, so a search for them must find the select that shows them.
  assert.match(ui, /"set-score-mode": "[^"]*\bjackpot\b[^"]*\brandomness\b[^"]*"/);
});

test("settings-ui: the fun rows hide in Real mode, the hint follows the mode, on every sync and on a change", () => {
  const fn = ui.slice(ui.indexOf("function updateScoreMode()"), ui.indexOf("// M11 Background → Category:"));
  assert.match(fn, /const mode = scoreModeOf\(settings\.get\("score\.mode"\)\);/);
  assert.match(fn, /if \(fun\) fun\.hidden = mode === "real";/);
  assert.match(fn, /if \(hint\) hint\.textContent = SCORE_HINTS\[mode\];/);
  for (const m of SCORE_MODES) assert.match(ui, new RegExp(`\\n    ${m}: "[^"]{40,}",`), `a hint for ${m}`);
  const sync = ui.slice(ui.indexOf("function syncSettingsUI()"), ui.indexOf("// --- the phone's Host tab"));
  assert.match(sync, /updateScoreMode\(\);/);
  assert.match(ui, /scoreMode\.addEventListener\("change", updateScoreMode\);/);
});

test("rankings store: modes present, and players / difficulties of one mode", () => {
  const mem = new Map();
  const store = createRankings({ storage: { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, v), removeItem: (k) => mem.delete(k) } });
  assert.deepEqual(RANKING_MODES, ["real", "fun"]);
  assert.deepEqual(store.modes(), []);
  const row = (over) => ({ player: "Rae", songId: "midi:1", song: "S", artist: "A", score: 80, difficulty: "normal", at: 1, ...over });
  store.add(row({ player: "Rae", difficulty: "hard" }));
  assert.deepEqual(store.modes(), ["real"]);
  store.add(row({ player: "Kai", difficulty: "easy", mode: "fun", score: 99 }));
  assert.deepEqual(store.modes(), ["real", "fun"]);
  assert.deepEqual(store.players({ mode: "real" }), ["Rae"]);
  assert.deepEqual(store.players({ mode: "fun" }), ["Kai"]);
  assert.deepEqual(store.players(), ["Kai", "Rae"], "no mode: everyone, as before");
  assert.deepEqual(store.difficulties({ mode: "fun" }), ["easy"]);
  assert.deepEqual(store.difficulties(), ["easy", "hard"]);
});

test("app.js: the Rankings view asks for one mode, and Clear says when it empties both", () => {
  assert.match(app, /getRankings: \(\{ player = "", difficulty = "", mode = "real" \} = \{\}\) => \(\{/);
  assert.match(app, /rows: rankings\.top\(\{ player, difficulty, mode, limit: 50 \}\),/);
  assert.match(app, /players: rankings\.players\(\{ mode \}\),/);
  assert.match(app, /difficulties: rankings\.difficulties\(\{ mode \}\),/);
  assert.match(app, /modes: rankings\.modes\(\),/);
  assert.match(app, /const both = rankings\.modes\(\)\.length > 1 \? " \(real and fun\)" : "";/);
});
