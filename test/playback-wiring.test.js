/*
 * playback-wiring.test.js — the playback state machine's guards in app.js (2026-11-29: A2, A3, A7,
 * A9, A10).
 *
 * app.js cannot be imported in Node (it boots on load), so its guards are pinned by its TEXT, as
 * shell-wiring.test.js does for the song wiring. The state machine itself (playNow, endOfSong,
 * songHasEnded, skipCurrent, onSongFailed, stopSong, remotePlay) moved to playback.js on 2026-11-30
 * and is driven for real in playback.test.js; its pins below read playback.js, and the app.js
 * guards that read its getters (playback.endGuard / .loadingSong) stay pinned here. A pin proves the
 * guard is there and in the right place; it does not prove the browser behaviour (the report lists
 * the browser checks). The end-of-song DECISION is tested for real in playback-end.test.js.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
const pb = readFileSync(new URL("../src/js/playback.js", import.meta.url), "utf8");

/** The text of a function inside createPlayback (indented two spaces), up to its closing brace. */
function method(name) {
  const at = pb.search(new RegExp(`\\n  (?:async )?function ${name}\\(`));
  assert.ok(at >= 0, `${name} is defined in playback.js`);
  const end = pb.indexOf("\n  }\n", at);
  assert.ok(end > at, `${name} ends`);
  return pb.slice(at, end);
}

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
  assert.match(pb, /import \{ songHasEnded as endDecision \} from "\.\/song-end\.js";/);
  const f = method("songHasEnded");
  assert.match(f, /const current = state\.current, media = state\.media;\n\s*if \(!current \|\| !media\) return false;/);
  for (const arg of ["loading: loadingSong,", "midi: media === synth,", "ended: !!media.ended,",
    "paused: media.paused,", "t: media.currentTime,", "d: media.duration,"]) {
    assert.ok(f.includes(arg), `passes ${arg}`);
  }
  // The MIDI engine the predicate compares with is app.js's synth, and the songHasEnded / endOfSong
  // app.js calls are the machine's.
  assert.match(app, /\n  synth: audio,\n/);
  assert.match(app, /const \{ [^}]*\bendOfSong\b[^}]*\bsongHasEnded\b[^}]*\} = playback;/);
  // Both clocks still ask the same function (§5.23).
  assert.match(app, /if \(songHasEnded\(\)\) endOfSong\(\);\n  \} else \{/, "the rAF loop");
  assert.match(app, /setInterval\(\(\) => \{ countPlayTick\(\); if \(songHasEnded\(\)\) endOfSong\(\); \}, 1000\);/, "the watchdog");
});

test("A3: a failed song stops the active engine first, whichever branch follows", () => {
  const f = method("onSongFailed");
  before(f, "media.stop();", "current = null;", "onSongFailed");
  before(f, "media.stop();", "if (queue.length) skipCurrent();", "onSongFailed: the queued branch");
  before(f, "media.stop();", "ui.setIdle(true)", "onSongFailed: the empty branch");
  // The precedent it copies is still there.
  before(method("advanceQueue"), "media.stop();", "ui.setIdle(true);", "advanceQueue's empty branch");
  // …and the machine's idle IS the shell's home layer (the seek bar, hiding with it, gives up focus first).
  assert.match(app, /setIdle: \(on\) => \{ if \(on && seekBar\) seekBar\.leave\(\); shell\.setIdle\(on\); \},/);
});

test("A7: YouTube's own end event is ignored while another song loads", () => {
  assert.match(app, /youtube\.onEnded = \(\) => \{ if \(media === youtube && !playback\.loadingSong\) endOfSong\(\); \};/);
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
  assert.match(r, /if \(!current \|\| !media \|\| playback\.loadingSong \|\| playback\.endGuard\) return false;/);
  before(r, "endGuard) return false;", "media.restart();", "restartSong");

  const phone = block("    seek: (position) => {");
  // The phone's seek asks the TV's canSeek too: not in the hand-off, not while a song loads.
  before(phone, "if (!canSeek()) return;", "media.seek(", "the phone's seek");

  // The TV seek bar — a press, a drag, its keys (I13) — and the seekBack / seekForward shortcuts all
  // seek through seekTo, which asks canSeek first (stage-footer.js never sees `media`).
  assert.match(body("canSeek"), /return !!\(current && media && !playback\.endGuard && !playback\.loadingSong && media\.duration > 0\);/, "the TV seek bar");
  before(body("seekTo"), "if (!canSeek()) return null;", "media.seek(", "the TV seek bar");
  assert.match(app, /const seekBy = \(delta\) => \(canSeek\(\) \? seekTo\(/);
  assert.match(app, /const seekFraction = \(f\) => \(canSeek\(\) \? seekTo\(/);
  assert.match(app, /actions: \{ showAdjust, next: \(\) => nextKey\(\), canSeek, seekBy, seekFraction \},/, "the footer's only ways to seek");
  const footer = readFileSync(new URL("../src/js/stage-footer.js", import.meta.url), "utf8");
  assert.match(footer, /actions: \{ canSeek: actions\.canSeek, seekBy: actions\.seekBy, seekFraction: actions\.seekFraction \},/, "…handed on to the bar");
  assert.doesNotMatch(footer, /\.seek\(|\bmedia\b/, "stage-footer.js never touches an engine");
  assert.equal((app.match(/media\.seek\(/g) || []).length, 2, "two seeks in app.js: seekTo and the phone's");

  // R12's guards, unchanged.
  assert.match(body("playPauseKey"), /if \(playback\.endGuard\) return true;/);
  assert.match(method("remotePlay"), /if \(endGuard\) return;/);
  assert.match(body("remotePause"), /if \(playback\.endGuard\) return;/);
  // The guard app.js reads is the machine's live flag, not a copy.
  assert.match(pb, /get endGuard\(\) \{ return endGuard; \}/);
});

test("a seek never lands on the very end: the MIDI engine froze there instead of ending the song", () => {
  // Verified in a headless browser: End on the seek bar froze a MIDI song for good; half a second
  // short, it plays out and the queue moves on. app.js cannot be imported in Node, so the clamp is
  // pinned by text: one margin above zero, used by the TV's seek and the phone's alike.
  const m = app.match(/const SEEK_END_MARGIN_S = ([\d.]+);/);
  assert.ok(m, "SEEK_END_MARGIN_S is declared");
  assert.ok(Number(m[1]) > 0, "the margin is above zero");
  assert.match(app, /const clampSeek = \(t, d\) => Math\.max\(0, Math\.min\(Math\.max\(0, d - SEEK_END_MARGIN_S\), Number\(t\) \|\| 0\)\);/);
  assert.match(body("seekTo"), /const to = clampSeek\(t, d\);/);
  assert.match(app, /media\.seek\(clampSeek\(position, media\.duration\)\)/);
  assert.doesNotMatch(app, /media\.seek\(Math\.max\(0, Math\.min\(media\.duration/, "no seek clamps to the duration itself");
});
