/*
 * playback-end.test.js — when a song has ended (A2, 2026-11-29).
 *
 * A media element pauses ITSELF at its end. The end-of-song predicate used to test `paused`
 * before anything else for video and audio songs, so it only caught an end that a check happened
 * to sample in the last 0.15 s while the element still played: a hidden host tab (rAF stopped,
 * only the 1 s watchdog left) or a seek to the very end stalled the queue. Now the predicate
 * (song-end.js, pure) reads the engines' own `ended` first, and the engines scope that flag to the
 * clip they loaded AND played (the §5.14 lesson: never let a previous song's end speak for this one).
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { songHasEnded } from "../src/js/song-end.js";
import { VideoEngine } from "../src/js/video.js";
import { AudioFileEngine } from "../src/js/audiofile.js";

// --- the predicate ----------------------------------------------------------------------------

const media = (o) => ({ loading: false, midi: false, ended: false, paused: false, t: 0, d: 200, ...o });

test("an element that ended and paused itself is a finished song (the 1 s watchdog's view of a hidden tab)", () => {
  assert.equal(songHasEnded(media({ ended: true, paused: true, t: 200, d: 200 })), true);
});

test("a seek to the very end: the element ends at once, paused, and that is the end of the song", () => {
  // No frame ever saw it playing inside the last 0.15 s.
  assert.equal(songHasEnded(media({ ended: true, paused: true, t: 200, d: 200 })), true);
  assert.equal(songHasEnded(media({ ended: false, paused: true, t: 200, d: 200 })), false,
    "without the element's own flag, paused-at-the-end still reads as a user pause");
});

test("a user pause never ends a song, even inside the last 0.15 s", () => {
  assert.equal(songHasEnded(media({ paused: true, t: 199.95, d: 200 })), false);
  assert.equal(songHasEnded(media({ paused: true, t: 10, d: 200 })), false);
});

test("a playing element sampled in its last 0.15 s still ends the song (the rAF path, unchanged)", () => {
  assert.equal(songHasEnded(media({ t: 199.9, d: 200 })), true);
  assert.equal(songHasEnded(media({ t: 199.8, d: 200 })), false);
  assert.equal(songHasEnded(media({ t: 0, d: 0 })), false, "no duration yet → never an end");
});

test("a song still loading is never over, whatever the previous song's engine says", () => {
  assert.equal(songHasEnded(media({ loading: true, ended: true, paused: true, t: 200, d: 200 })), false);
  assert.equal(songHasEnded(media({ loading: true, midi: true, ended: true, t: 200, d: 200 })), false);
  assert.equal(songHasEnded(media({ loading: true, t: 199.99, d: 200 })), false);
});

test("MIDI keeps its clock anchor: a stale ended flag on a just-loaded song is not an end (§5.14)", () => {
  assert.equal(songHasEnded(media({ midi: true, ended: true, paused: true, t: 215.657, d: 215.657 })), true);
  assert.equal(songHasEnded(media({ midi: true, ended: true, paused: true, t: 1.55, d: 179.46 })), false);
  assert.equal(songHasEnded(media({ midi: true, ended: false, paused: false, t: 179.4, d: 179.46 })), false,
    "MIDI never ends on the clock alone");
});

// --- the engines' song-scoped `ended` ---------------------------------------------------------

/** A media element: `ended` is a plain field the test sets (a real element derives it). */
function fakeEl() {
  const listeners = {};
  let time = 0;
  const el = {
    src: "", preload: "", volume: 1, playbackRate: 1, muted: false, playsInline: false, loop: false,
    preservesPitch: true, readyState: 4, duration: 200, paused: true, ended: false, seeking: false,
    get currentTime() { return time; },
    // A real element: a seek back from the end is no longer "ended".
    set currentTime(v) { time = v; if (v < el.duration) el.ended = false; },
    play() { el.paused = false; return Promise.resolve(); },
    pause() { el.paused = true; },
    load() {},
    removeAttribute(k) { if (k === "src") el.src = ""; },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener() {},
    fire(type) { for (const fn of listeners[type] || []) fn({ target: el }); },
    /** The element plays to its end: it pauses itself and raises `ended`. */
    reachEnd() { time = el.duration; el.paused = true; el.ended = true; },
  };
  return el;
}

const engines = [
  {
    name: "VideoEngine",
    make() {
      const pic = fakeEl(), sound = fakeEl();
      return { eng: new VideoEngine(pic, sound, {}), el: pic, load: async (e, u) => e.load(u) };
    },
  },
  {
    name: "AudioFileEngine",
    make() {
      const el = fakeEl();
      return { eng: new AudioFileEngine(el, {}), el, load: async (e, u) => e.load(u) };
    },
  },
];

// Node has no Cache Storage, so AudioFileEngine.load goes to fetch(): refuse it, and the engine
// falls back to streaming the URL (el.src = url), which is all these tests need.
// The video engine's drift timer is a setInterval: timers are mocked so nothing outlives a test.
async function withNoFetch(t, fn) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const saved = globalThis.fetch;
  globalThis.fetch = () => Promise.reject(new Error("no network in the tests"));
  try { return await fn(); } finally { globalThis.fetch = saved; }
}

for (const { name, make } of engines) {
  test(`${name}: ended is true once the loaded, played clip reaches its end`, (t) => withNoFetch(t, async () => {
    const { eng, el, load } = make();
    await load(eng, "/song/a.mp4");
    await eng.play();
    assert.equal(eng.ended, false, "playing");
    el.reachEnd();
    assert.equal(eng.paused, true, "the element paused itself");
    assert.equal(eng.ended, true);
  }));

  test(`${name}: a previous clip's end never speaks for a newly loaded one`, (t) => withNoFetch(t, async () => {
    const { eng, el, load } = make();
    await load(eng, "/song/a.mp4");
    await eng.play();
    el.reachEnd();
    assert.equal(eng.ended, true);
    // The next song is loaded. Even an element that kept its stale flag must not count until it plays.
    await load(eng, "/song/b.mp4");
    el.ended = true;
    assert.equal(eng.ended, false, "loaded, not yet played");
  }));

  test(`${name}: unload, stop and an error all clear ended; a restart reads the live element`, (t) => withNoFetch(t, async () => {
    const { eng, el, load } = make();
    await load(eng, "/song/a.mp4");
    await eng.play();
    el.reachEnd();
    eng.unload();
    el.ended = true;                          // whatever the element says
    assert.equal(eng.ended, false, "after unload");

    await load(eng, "/song/a.mp4");
    await eng.play();
    el.reachEnd();
    eng.stop();
    el.ended = true;
    assert.equal(eng.ended, false, "after stop");

    await load(eng, "/song/a.mp4");
    await eng.play();
    el.reachEnd();
    eng.restart();                            // seek(0) + play(): the element is no longer at its end
    await Promise.resolve();
    assert.equal(eng.ended, false, "after restart");

    await load(eng, "/song/c.mp4");
    await eng.play();
    el.fire("error");                         // a dead file: app.js skips it through onError
    el.reachEnd();
    assert.equal(eng.ended, false, "after an error");
  }));

  test(`${name}: a user pause is not an end`, (t) => withNoFetch(t, async () => {
    const { eng, el, load } = make();
    await load(eng, "/song/a.mp4");
    await eng.play();
    el.currentTime = el.duration - 0.05;
    eng.pause();
    assert.equal(eng.paused, true);
    assert.equal(eng.ended, false);
    assert.equal(songHasEnded({ loading: false, midi: false, ended: eng.ended, paused: eng.paused,
      t: eng.currentTime, d: eng.duration }), false);
  }));
}
