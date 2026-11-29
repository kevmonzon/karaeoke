/*
 * playback-video-offset.test.js — a video song's sound under a POSITIVE lyric offset (A15, 2026-11-29).
 *
 * VideoEngine plays the picture and the sound from two elements, the sound's clock shifted:
 * soundTime = pictureTime − offset (§5.8). With offset > 0 the sound starts `offset` seconds into the
 * picture. Its target used to be clamped to 0 while the sound PLAYED, so the 400 ms drift timer
 * dragged it back to 0 again and again: the clip's first `offset` of sound stuttered. Now the sound
 * waits, paused at its top, until the picture reaches the offset, and starts aligned there — through
 * pauses, seeks and offset changes inside that lead-in.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { VideoEngine } from "../src/js/video.js";

/** A media element whose clock only moves when the test says (`advance`). Seeks are recorded. */
function fakeEl() {
  let time = 0;
  const el = {
    src: "", preload: "", volume: 1, playbackRate: 1, muted: false, playsInline: false, loop: false,
    readyState: 4, duration: 240, paused: true, ended: false, seeking: false,
    seeks: [], plays: 0,
    get currentTime() { return time; },
    set currentTime(v) { time = v; el.seeks.push(v); if (v < el.duration) el.ended = false; },
    play() { el.plays++; el.paused = false; return Promise.resolve(); },
    pause() { el.paused = true; },
    load() {},
    removeAttribute(k) { if (k === "src") el.src = ""; },
    addEventListener() {}, removeEventListener() {},
    /** Wall time passes: a playing element's clock moves on (no seek recorded). */
    advance(sec) { if (!el.paused) time += sec; },
  };
  return el;
}

function rig(t, offsetMs) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const pic = fakeEl(), sound = fakeEl();
  const eng = new VideoEngine(pic, sound, {});   // {} = no AudioContext: the key chain stays unwired
  eng.setOffset(offsetMs);
  eng.load("/song/clip.mp4");
  /** Let `ms` of wall time pass for both elements and the engine's timers, in 100 ms steps. */
  const pass = (ms) => {
    for (let left = ms; left > 0; left -= 100) {
      pic.advance(0.1); sound.advance(0.1);
      t.mock.timers.tick(100);
    }
  };
  return { eng, pic, sound, pass };
}

test("a positive offset: the sound waits paused at its top while the picture plays the lead-in", async (t) => {
  const { eng, pic, sound, pass } = rig(t, 2000);
  await eng.play();
  assert.equal(pic.paused, false, "the picture plays");
  assert.equal(sound.paused, true, "the sound waits");
  assert.equal(sound.currentTime, 0);
  const seeks = sound.seeks.length;
  pass(1900);
  assert.equal(sound.paused, true, "still waiting at 1.9 s of picture");
  assert.equal(sound.plays, 0);
  assert.equal(sound.seeks.length, seeks, "the drift timer never dragged the sound back to 0");
});

test("the sound starts, aligned, when the picture reaches the offset", async (t) => {
  const { eng, pic, sound, pass } = rig(t, 2000);
  await eng.play();
  pass(2000);
  assert.equal(sound.paused, false, "the sound plays from 2.0 s of picture");
  assert.equal(sound.plays, 1);
  assert.ok(Math.abs(sound.currentTime - (pic.currentTime - 2)) < 0.11, "sound = picture − offset");
  const seeks = sound.seeks.length;
  pass(2000);
  assert.equal(sound.seeks.length, seeks, "in step: no drift nudges once it plays");
  assert.equal(sound.plays, 1);
});

test("a pause in the lead-in keeps the sound held; play() picks the hold up again", async (t) => {
  const { eng, pic, sound, pass } = rig(t, 2000);
  await eng.play();
  pass(800);
  eng.pause();
  pass(5000);                                    // the hold's timer must not start a paused song
  assert.equal(pic.paused, true);
  assert.equal(sound.paused, true);
  assert.equal(sound.plays, 0);
  await eng.play();                              // resume at 0.8 s: 1.2 s of lead-in left
  assert.equal(sound.paused, true, "still in the lead-in");
  pass(1100);
  assert.equal(sound.plays, 0);
  pass(100);
  assert.equal(sound.plays, 1, "starts at 2.0 s of picture");
  assert.equal(sound.paused, false);
});

test("a seek past the lead-in starts the sound aligned; a seek back into it holds the sound again", async (t) => {
  const { eng, pic, sound, pass } = rig(t, 2000);
  await eng.play();
  eng.seek(5);
  assert.equal(sound.paused, false, "seeked past the offset → the sound plays");
  assert.equal(sound.currentTime, 3);
  eng.seek(1);
  assert.equal(sound.paused, true, "seeked back into the lead-in → the sound waits again");
  assert.equal(sound.currentTime, 0);
  pass(900);
  assert.equal(sound.paused, true);
  pass(100);
  assert.equal(sound.paused, false, "and starts when the picture reaches 2.0 s");
  assert.equal(pic.currentTime >= 2, true);
});

test("an offset change in the lead-in: raising it holds the sound, lowering it starts it aligned", async (t) => {
  const { eng, sound, pass } = rig(t, 0);
  await eng.play();
  assert.equal(sound.paused, false, "no offset: the sound plays with the picture");
  pass(1000);                                    // 1.0 s of picture and of sound
  eng.setOffset(3000);
  assert.equal(sound.paused, true, "the picture is back inside a 3 s lead-in");
  assert.equal(sound.currentTime, 0);
  eng.setOffset(500);
  assert.equal(sound.paused, false, "a 0.5 s offset: the sound is due");
  assert.ok(Math.abs(sound.currentTime - 0.5) < 1e-9, "at picture − offset");
});

test("zero or negative offset: the sound starts with the picture, and one that ended is never restarted", async (t) => {
  const { eng, pic, sound, pass } = rig(t, -1000);
  await eng.play();
  assert.equal(sound.paused, false);
  assert.equal(sound.currentTime, 1, "the sound leads by 1 s");
  assert.equal(sound.plays, 1);
  // The sound reaches its end first (it leads): the element pauses itself.
  sound.paused = true; sound.ended = true;
  pass(2000);
  assert.equal(sound.plays, 1, "the drift timer does not call play() on a sound that ended");
  eng.setOffset(-1010);                          // an offset nudge after it ended
  eng.seek(pic.currentTime);                     // …or a seek that keeps it past its end
  assert.equal(sound.plays, 1, "nor does an offset change or a seek: only a sound the engine held is started");
  assert.equal(pic.paused, false);
});
