/*
 * playback-wiring.test.js — the playback state machine's guards in app.js (2026-11-29: A2, A3, A7,
 * A9, A10).
 *
 * app.js cannot be imported in Node (it boots on load), and §5.29 keeps the state machine in it on
 * purpose, so these guards are pinned by its TEXT, as shell-wiring.test.js does for the song wiring.
 * A pin proves the guard is there and in the right place; it does not prove the browser behaviour
 * (the report lists the browser checks). The end-of-song DECISION is tested for real in
 * playback-end.test.js; here only its wiring is pinned.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");

/** The text of a top-level `function name(` … up to its closing brace at column 0. */
function body(name) {
  const at = app.search(new RegExp(`\\n(?:async )?function ${name}\\(`));
  assert.ok(at >= 0, `${name} is defined`);
  const end = app.indexOf("\n}\n", at);
  assert.ok(end > at, `${name} ends`);
  return app.slice(at, end);
}

/** Like body(), for an arrow function assigned at a known spot (`label` is its first line). */
function block(label, close = "\n    },") {
  const at = app.indexOf(label);
  assert.ok(at >= 0, `found: ${label}`);
  const end = app.indexOf(close, at);
  assert.ok(end > at, `the end of: ${label}`);
  return app.slice(at, end);
}

/** `a` occurs in `text`, before `b`. */
function before(text, a, b, msg) {
  const i = text.indexOf(a), j = text.indexOf(b);
  assert.ok(i >= 0, `${msg}: has ${a}`);
  assert.ok(j >= 0, `${msg}: has ${b}`);
  assert.ok(i < j, `${msg}: ${a} comes before ${b}`);
}

test("A2: songHasEnded hands the active engine's song-scoped `ended` to the one pure predicate", () => {
  assert.match(app, /import \{ songHasEnded as endDecision \} from "\.\/song-end\.js";/);
  const f = body("songHasEnded");
  assert.match(f, /if \(!current \|\| !media\) return false;/);
  for (const arg of ["loading: loadingSong,", "midi: media === audio,", "ended: !!media.ended,",
    "paused: media.paused,", "t: media.currentTime,", "d: media.duration,"]) {
    assert.ok(f.includes(arg), `passes ${arg}`);
  }
  // Both clocks still ask the same function (§5.23).
  assert.match(app, /if \(songHasEnded\(\)\) endOfSong\(\);\n  \} else \{/, "the rAF loop");
  assert.match(app, /setInterval\(\(\) => \{ countPlayTick\(\); if \(songHasEnded\(\)\) endOfSong\(\); \}, 1000\);/, "the watchdog");
});

test("A3: a failed song stops the active engine first, whichever branch follows", () => {
  const f = body("onSongFailed");
  before(f, "media.stop();", "current = null;", "onSongFailed");
  before(f, "media.stop();", "if (queue.length) skipCurrent();", "onSongFailed: the queued branch");
  before(f, "media.stop();", "shell.setIdle(true)", "onSongFailed: the empty branch");
  // The precedent it copies is still there.
  before(body("advanceQueue"), "media.stop();", "shell.setIdle(true);", "advanceQueue's empty branch");
});

test("A7: YouTube's own end event is ignored while another song loads", () => {
  assert.match(app, /youtube\.onEnded = \(\) => \{ if \(media === youtube && !loadingSong\) endOfSong\(\); \};/);
});

test("A9: the end of a MIDI title-card hold does not overrule a pause made during it", () => {
  const f = body("playMidi");
  const start = f.indexOf("const startPlayback = async () => {");
  assert.ok(start > 0, "startPlayback");
  const sp = f.slice(start, f.indexOf("\n  };", start));
  before(sp, "if (stalePlay(gen)) return;", "if (!userPaused) await audio.play();", "startPlayback");
  assert.ok(!/\n\s*await audio\.play\(\);/.test(sp), "no unconditional audio.play() left");
  // The pause that counts is one made for THIS song: reset once its file is in, before the hold.
  before(f, "audio.loadSong(buf);", "userPaused = false;\n  const tcSecs", "playMidi");
  before(f, "userPaused = false;\n  const tcSecs", "const startPlayback", "playMidi");
});

test("A10: restart and seeks are refused during the end-of-song hand-off, as play/pause are (R12)", () => {
  const r = body("restartSong");
  assert.match(r, /if \(!current \|\| !media \|\| loadingSong \|\| endGuard\) return false;/);
  before(r, "endGuard) return false;", "media.restart();", "restartSong");

  const phone = block("    seek: (position) => {");
  before(phone, "if (endGuard) return;", "media.seek(", "the phone's seek");

  const tv = block("  const seekTo = (e) => {", "\n  };");
  assert.match(tv, /if \(!current \|\| !media \|\| endGuard \|\| media\.duration <= 0\) return;/, "the TV seek bar");
  before(tv, "endGuard", "media.seek(", "the TV seek bar");

  // R12's guards, unchanged.
  assert.match(body("playPauseKey"), /if \(endGuard\) return true;/);
  assert.match(body("remotePlay"), /if \(endGuard\) return;/);
  assert.match(body("remotePause"), /if \(endGuard\) return;/);
});
