/*
 * playback-youtube-load.test.js — Next / Stop while the FIRST YouTube song is still coming up (A14,
 * 2026-11-29).
 *
 * The first YouTube song of a session waits for the IFrame API script, then for the new player's
 * onReady. Next or Stop in that window ends in clearStage() → youtube.unload(), which used to do
 * nothing while `this.player` was null: the player then appeared, autoplayed (its iframe src carries
 * autoplay=1) with nothing current, and no control could reach it. A load token now makes a
 * superseded load create nothing, silences a player that comes up unwanted, and makes a newer load
 * wait for a player still coming up before it sends it a video.
 *
 * The browser bits are faked: window / document / location, and YT.Player as a stand-in that only
 * takes commands once the test makes it ready (as the real one does). Each test imports its own copy
 * of youtube.js (a query string) so the module's memoised API promise starts fresh.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

let players = [];
let scripts = [];

/** Stand-in for YT.Player: commands throw until becomeReady(), like a player whose iframe is loading. */
class FakePlayer {
  constructor(iframe, opts) {
    this.iframe = iframe;
    this.events = opts.events;
    this.isReady = false;
    this.state = -1;
    this.videoId = (/\/embed\/([^?]+)/.exec(iframe.src) || [])[1] || null;
    this.calls = [];
    players.push(this);
  }
  _need() { if (!this.isReady) throw new TypeError("the player is not ready yet"); }
  _set(s) { this.state = s; this.events.onStateChange({ data: s, target: this }); }
  /** The iframe finished loading: onReady, then the src's autoplay starts the video. */
  becomeReady() {
    this.isReady = true;
    this.events.onReady({ target: this });
    if (/autoplay=1/.test(this.iframe.src)) this._set(1);
  }
  playVideo() { this._need(); this.calls.push("playVideo"); this._set(1); }
  pauseVideo() { this._need(); this.calls.push("pauseVideo"); this._set(2); }
  stopVideo() { this._need(); this.calls.push("stopVideo"); this._set(5); }
  loadVideoById(id) { this._need(); this.calls.push(`loadVideoById:${id}`); this.videoId = id; this._set(1); }
  seekTo() { this._need(); }
  setPlaybackRate() { this._need(); }
  setVolume() { this._need(); }
  unloadModule() { this._need(); }
  setOption() { this._need(); }
  getCurrentTime() { return 0; }
  getDuration() { return 0; }
}

let copy = 0;
/** A fresh youtube.js and a fresh fake page. `apiLoaded`: whether the IFrame API script is already in. */
async function setup(t, { apiLoaded }) {
  t.mock.timers.enable({ apis: ["setTimeout"] });   // the engine's 6 s "never hang" timer
  players = [];
  scripts = [];
  const saved = { window: globalThis.window, document: globalThis.document, location: globalThis.location, YT: globalThis.YT };
  globalThis.window = globalThis;
  globalThis.document = { createElement: () => ({}), head: { appendChild: (tag) => { scripts.push(tag); } } };
  globalThis.location = { origin: "http://127.0.0.1:52723" };
  if (apiLoaded) globalThis.YT = { Player: FakePlayer };
  else delete globalThis.YT;
  t.after(() => {
    for (const k of Object.keys(saved)) {
      if (saved[k] === undefined) delete globalThis[k];
      else globalThis[k] = saved[k];
    }
    delete globalThis.onYouTubeIframeAPIReady;
  });
  const { YouTubeEngine } = await import(`../src/js/youtube.js?copy=${++copy}`);
  const eng = new YouTubeEngine({ src: "" });
  /** The IFrame API script arrives. */
  const apiArrives = () => { globalThis.YT = { Player: FakePlayer }; globalThis.onYouTubeIframeAPIReady(); };
  return { eng, apiArrives };
}

const settle = () => new Promise((r) => setImmediate(r));   // run every pending promise reaction

/** What app.js does for a YouTube song: load, then await play() (playYoutube). */
function playYoutube(eng, id) {
  eng.load(id);
  return eng.play();
}

test("Next / Stop while the IFrame API is still loading: no player is made, nothing plays", async (t) => {
  const { eng, apiArrives } = await setup(t, { apiLoaded: false });
  const playing = playYoutube(eng, "aaaaaaaaaaa");
  await settle();
  assert.equal(scripts.length, 1, "the API script was asked for");
  eng.unload();                                   // Stop / Next → clearStage() → youtube.unload()
  apiArrives();
  await settle();
  for (const p of players) p.becomeReady();
  await settle();
  await playing;
  assert.equal(players.length, 0, "a load that was dropped before the player existed creates none");
  assert.equal(eng.paused, true);
});

test("Next / Stop while the new player comes up: it is silenced the moment it is ready", async (t) => {
  const { eng } = await setup(t, { apiLoaded: true });
  const playing = playYoutube(eng, "aaaaaaaaaaa");
  await settle();
  assert.equal(players.length, 1, "the player is being created");
  const p = players[0];
  eng.unload();                                   // cannot reach it yet: it takes no commands
  p.becomeReady();                                // …then it comes up and autoplays
  await settle();
  await playing;
  assert.notEqual(p.state, 1, "not playing");
  assert.ok(p.calls.includes("stopVideo"), "stopped once it could be");
  assert.ok(!p.calls.includes("playVideo"), "play() of the dropped song never started it");
  assert.equal(eng.paused, true);
});

test("Next to another YouTube song while the first player comes up: the player ends on the new song", async (t) => {
  const { eng } = await setup(t, { apiLoaded: true });
  const first = playYoutube(eng, "aaaaaaaaaaa");
  await settle();
  const p = players[0];
  const second = playYoutube(eng, "bbbbbbbbbbb"); // advanceQueue → playNow → playYoutube (no unload between)
  await settle();
  p.becomeReady();
  await settle();
  await first;
  await second;
  assert.equal(players.length, 1, "one player, reused");
  assert.equal(p.videoId, "bbbbbbbbbbb", "the new song is the one loaded");
  assert.equal(p.state, 1, "and it plays");
  assert.ok(!p.calls.includes("stopVideo"), "the first load's late wake-up did not stop the second song");
});

test("the ordinary path is unchanged: first song plays, the next is swapped in, unload stops it", async (t) => {
  const { eng } = await setup(t, { apiLoaded: true });
  const first = playYoutube(eng, "aaaaaaaaaaa");
  await settle();
  const p = players[0];
  p.becomeReady();
  await settle();
  await first;
  assert.equal(p.state, 1);
  assert.equal(eng.paused, false);
  await playYoutube(eng, "bbbbbbbbbbb");
  assert.equal(p.videoId, "bbbbbbbbbbb");
  assert.equal(p.state, 1);
  eng.unload();
  assert.equal(p.state, 5);
  assert.equal(eng.paused, true);
  await playYoutube(eng, "ccccccccccc");          // a later song after an unload plays normally
  assert.equal(p.videoId, "ccccccccccc");
  assert.equal(p.state, 1);
});
