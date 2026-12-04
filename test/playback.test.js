/*
 * playback.test.js — the playback state machine (src/js/playback.js), driven in Node.
 *
 *   1. A song ends: the end-of-song hand-off (the card's hold, once), then the next queued song for
 *      its singer — or the home layer. Play now and Next inside the hold (R1, §5.23).
 *   2. Skip, stop and the phone's ▶ while a song is still loading (R37, R3) or in the hold (R12).
 *   3. A song that fails: the active engine stops first (A3); a refused copy gives way to the next
 *      copy, wrapping, never one already tried, else the queue moves on (§5.60).
 *   4. The end-of-song predicate: never while a song loads, and the synth's stale `isFinished`
 *      (audio.js `_started`) never ends a song that was not played.
 *
 * The engines, the play* paths, the timers and every effect on the screen are fakes that write one
 * ordered log; the queue is the real queue.js, and §4's last test drives the real AudioEngine. The fake
 * play* paths take the stage the way app.js's do: they write `current` / `media` before their file
 * is in, without pausing the song they replace, and bail at isStale(gen) after every await.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import * as nodeModule from "node:module";

import { createPlayback, END_HOLD_MS, songTitle } from "../src/js/playback.js";
import { createQueue } from "../src/js/queue.js";
import { SCORE_CARD_MS } from "../src/js/score-presentation.js";

// audio.js imports the bare "spessasynth_lib" (an import map in the browser): map it to a stub, as
// copy-fallback.test.js does. init() is never called, so the stub's classes are never built.
const STUB = "data:text/javascript," + encodeURIComponent("export class WorkletSynthesizer {}\nexport class Sequencer {}\n");
if (typeof nodeModule.registerHooks === "function") {
  nodeModule.registerHooks({
    resolve(specifier, context, next) {
      if (specifier === "spessasynth_lib") return { url: STUB, shortCircuit: true };
      return next(specifier, context);
    },
  });
} else {
  nodeModule.register("data:text/javascript," + encodeURIComponent(
    "export async function resolve(specifier, context, next) {\n" +
    `  if (specifier === "spessasynth_lib") return { url: ${JSON.stringify(STUB)}, shortCircuit: true };\n` +
    "  return next(specifier, context);\n}\n"));
}
const { AudioEngine } = await import("../src/js/audio.js");

// --- the rig ---------------------------------------------------------------------------------------

const song = (id, o = {}) => ({ id, name: id.toUpperCase(), kind: "midi", ...o });
const A = song("a"), B = song("b"), C = song("c"), Q = song("q");

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

/** setTimeout / clearTimeout on a clock that only moves when the test says so. */
function fakeTimers() {
  let now = 0, seq = 0;
  const due = new Map();
  return {
    setTimeout(fn, ms) { const id = ++seq; due.set(id, { at: now + ms, fn }); return id; },
    clearTimeout(id) { due.delete(id); },
    advance(ms) {
      const until = now + ms;
      for (;;) {
        let next = null;
        for (const [id, t] of due) if (t.at <= until && (!next || t.at < next[1].at)) next = [id, t];
        if (!next) break;
        due.delete(next[0]);
        now = next[1].at;
        next[1].fn();
      }
      now = until;
    },
    get pending() { return due.size; },
  };
}

function fakeEngine(name, say) {
  return {
    name, paused: true, ended: false, currentTime: 0, duration: 0,
    play() { say(`${name}.play`); this.paused = false; },
    pause() { say(`${name}.pause`); this.paused = true; },
    stop() { say(`${name}.stop`); this.paused = true; this.currentTime = 0; },
  };
}

/**
 * @param {object} [o]
 * @param {boolean} [o.scoreCard]  settings score.card
 * @param {() => object|null} [o.finish]  what the scoring close-out returns (the card's result)
 * @param {{group: string, copies: object[]}[]} [o.groups]  songs with several copies
 * @param {boolean} [o.engineStarts]  ensureEngine's answer
 * @param {object} [o.synth]  the MIDI engine (default: a fake)
 */
function rig({ scoreCard = true, finish = () => null, groups = [], engineStarts = true, synth = null, settingsOver = {} } = {}) {
  const log = [];
  const say = (s) => log.push(s);
  const timers = fakeTimers();
  const eng = {
    midi: synth || fakeEngine("synth", say), video: fakeEngine("video", say),
    audio: fakeEngine("audioFile", say), youtube: fakeEngine("youtube", say),
  };
  let current = null, currentBy = "", media = eng.midi, userPaused = false, autoAdvancing = false;
  // app.js's player state, as the accessors app.js hands in (plus a `media` setter for the fake
  // play* paths: in app.js they write the variable itself, and the machine gets no setter).
  const state = {
    get current() { return current; }, set current(v) { say(`current=${v ? v.id : null}`); current = v; },
    get currentBy() { return currentBy; }, set currentBy(v) { currentBy = v; },
    get media() { return media; }, set media(v) { media = v; },
    get userPaused() { return userPaused; }, set userPaused(v) { userPaused = v; },
    get autoAdvancing() { return autoAdvancing; }, set autoAdvancing(v) { autoAdvancing = v; },
  };
  // song id → { before, after: deferred (a rejected `after` is a failed await, e.g. the file's
  // download), throws: Error (before the stage is taken), refuse: true, hold: true (title card) }
  const script = new Map();
  const plays = [];
  const reports = [];
  const statuses = [];
  const copiesOf = new Map();
  for (const g of groups) for (const c of g.copies) copiesOf.set(c.id, g);
  const queue = createQueue();
  let pb;
  const player = (kind) => async (song, gen) => {
    plays.push(song.id);
    say(`play:${song.id}${state.currentBy ? ` for ${state.currentBy}` : ""}`);
    if (plays.length > 30) return;   // a runaway fallback ends the test, not the process
    const s = script.get(song.id) || {};
    // The engine start (the first MIDI song's soundfont): `current` is still the old song, or null.
    if (s.before) { await s.before.promise; if (pb.isStale(gen)) { say(`stale:${song.id}`); return; } }
    if (s.throws) throw s.throws;
    // Take the stage before the file is in, without pausing the song being replaced — as play* do.
    const e = eng[kind];
    state.media = e; state.current = song; state.userPaused = false; state.autoAdvancing = false;
    if (s.after) { await s.after.promise; if (pb.isStale(gen)) { say(`stale:${song.id}`); return; } }
    if (s.refuse) {   // the file is refused once its bytes are in (a read failure, the synth's refusal)
      await Promise.resolve();
      pb.onSongFailed({ song, fault: true, reason: "refused",
        message: `"${songTitle(song)}" could not be played — skipping.` });
      return;
    }
    if (typeof e.loadSong === "function") e.loadSong(new ArrayBuffer(8));   // the real synth: a new song
    else { e.ended = false; e.currentTime = 0; e.duration = 200; }
    if (s.hold) return;   // behind its title card: the music starts later, from a timer
    await e.play();
  };
  pb = createPlayback({
    state,
    synth: eng.midi,
    players: { youtube: player("youtube"), video: player("video"), audio: player("audio"), midi: player("midi") },
    ensureEngine: async () => { say("ensureEngine"); return engineStarts; },
    queue,
    songInfo: (s) => copiesOf.get(s.id) || null,
    reportUnplayable: (s, reason) => { reports.push([s.id, reason]); say(`report:${s.id}`); },
    counter: { start: (s) => say(`counter.start:${s.id}`), ended: () => say("counter.ended"), stop: () => say("counter.stop") },
    durations: { arm: () => say("durations.arm") },
    score: { hideCard: () => say("hideCard"), showCard: (res) => say(`showCard:${res.score}`) },
    finishSong: () => { say(`finish:${current && current.id}:${currentBy}`); return finish(); },
    settings: { get: (path) => (path === "score.card" ? scoreCard : settingsOver[path]) },
    onPick: () => say("onPick"),
    ui: {
      setIdle: (on) => say(`setIdle:${on}`),
      setStageKind: (k) => say(`stageKind:${k}`),
      clearStage: () => { currentBy = ""; say("clearStage"); },   // as app.js's: the singer goes with the stage
      setPlayIcon: () => say("setPlayIcon"),
      setStatus: (msg, o) => { statuses.push([msg, !!(o && o.error)]); say(`status:${msg}`); },
      showAdjust: (msg) => say(`adjust:${msg}`),
      push: () => say("push"),
    },
    timers,
    log: { error: (...a) => say(`log.error:${a[0]}`) },
  });
  const settle = async () => { for (let i = 0; i < 4; i++) await new Promise((r) => setImmediate(r)); };
  /** Pick `s` and let its play* finish: it owns the stage, playing. */
  const start = async (s, by = "") => { await pb.playNow(s, by); await settle(); };
  /** The active engine reaches its natural end. */
  const reachEnd = () => { const e = state.media; e.ended = true; e.paused = true; e.currentTime = e.duration = 200; };
  const clear = () => { log.length = 0; };
  return { pb, log, timers, eng, state, script, plays, reports, statuses, queue, settle, start, reachEnd, clear };
}

/** `steps` occur in `log` in this order (other entries may sit between them). */
function inOrder(log, steps, msg = "") {
  let at = -1;
  for (const step of steps) {
    const i = log.indexOf(step, at + 1);
    assert.ok(i > at, `${msg} ${JSON.stringify(step)} after ${JSON.stringify(steps[steps.indexOf(step) - 1])} in ${JSON.stringify(log)}`);
    at = i;
  }
}

// --- 1. a song ends --------------------------------------------------------------------------------

test("a song ends: scoring closes out for its singer, the stage clears, holds 700 ms, then the next queued song plays for ITS singer", async () => {
  const r = rig();
  await r.start(A, "Mia");
  r.queue.add(B, "Kai");
  r.clear();
  r.reachEnd();
  assert.equal(r.pb.songHasEnded(), true);
  r.pb.endOfSong();
  assert.deepEqual(r.log, ["counter.ended", "finish:a:Mia", "clearStage"], "scored while the singer is still known");
  assert.equal(r.pb.endGuard, true);
  assert.equal(r.state.current, A, "the ended song stays current through the hand-off");
  r.timers.advance(END_HOLD_MS - 1);
  assert.equal(r.queue.length, 1, "the stage holds");
  r.timers.advance(1);
  await r.settle();
  assert.equal(r.pb.endGuard, false);
  assert.equal(r.state.current, B);
  assert.equal(r.state.currentBy, "Kai");
  assert.equal(r.queue.length, 0);
  inOrder(r.log, ["setIdle:false", "counter.start:b", "play:b for Kai", "synth.play", "push"]);
});

test("a score card holds the stage SCORE_CARD_MS and says the score; without the card it is 700 ms and silent", async () => {
  const res = { score: 87, band: { label: "Great" }, song: A };
  const r = rig({ finish: () => res });
  await r.start(A);
  r.queue.add(B);
  r.reachEnd();
  r.pb.endOfSong();
  inOrder(r.log, ["clearStage", "showCard:87", "status:A: 87, Great"]);
  r.timers.advance(SCORE_CARD_MS - 1);
  assert.equal(r.queue.length, 1, "the card is still up");
  r.timers.advance(1);
  assert.equal(r.queue.length, 0, "the next song comes after the card");

  const quiet = rig({ finish: () => res, scoreCard: false });
  await quiet.start(A);
  quiet.queue.add(B);
  quiet.reachEnd();
  quiet.pb.endOfSong();
  assert.ok(quiet.log.includes("showCard:87"));
  assert.equal(quiet.statuses.length, 0, "no toast without the card");
  quiet.timers.advance(END_HOLD_MS);
  assert.equal(quiet.queue.length, 0);
});

test("the toast says the card's dealt comment when there is one, else the band label (scoring modes S3)", async () => {
  const r = rig({ finish: () => ({ score: 52, band: { label: "You need more effort" }, comment: "Rock bottom has a nice view.", song: A }) });
  await r.start(A);
  r.reachEnd();
  r.pb.endOfSong();
  assert.ok(r.log.includes("status:A: 52, Rock bottom has a nice view."), JSON.stringify(r.log));
  const plain = rig({ finish: () => ({ score: 52, band: { label: "You need more effort" }, comment: "", song: A }) });
  await plain.start(A);
  plain.reachEnd();
  plain.pb.endOfSong();
  assert.ok(plain.log.includes("status:A: 52, You need more effort"));
});

test("the end fires once: the rAF loop, the watchdog and YouTube's own event all calling it in one hold take ONE song", async () => {
  const r = rig();
  await r.start(A);
  r.queue.add(B); r.queue.add(C);
  r.reachEnd();
  r.pb.endOfSong(); r.pb.endOfSong(); r.pb.endOfSong();
  assert.equal(r.log.filter((l) => l.startsWith("finish:")).length, 1);
  assert.equal(r.timers.pending, 1);
  r.timers.advance(SCORE_CARD_MS * 2);
  await r.settle();
  assert.equal(r.state.current, B);
  assert.deepEqual(r.queue.list.map((s) => s.id), ["c"], "C still waits its turn");
});

test("the queue ran dry: the engine stops, then the stage clears and the home layer shows", async () => {
  const r = rig();
  await r.start(A);
  r.reachEnd();
  r.pb.endOfSong();
  r.clear();
  r.state.autoAdvancing = true;
  r.timers.advance(END_HOLD_MS);
  // …and the phones hear of the cleared stage at once (F1): no playNow follows to push for it.
  assert.deepEqual(r.log, ["synth.stop", "current=null", "clearStage", "setPlayIcon", "setIdle:true", "stageKind:", "push"]);
  assert.equal(r.state.autoAdvancing, false);
});

test("F1: the queue running dry at a song's end pushes the cleared stage to the phones, once", async () => {
  const r = rig();
  await r.start(A, "Mia");
  r.reachEnd();
  r.pb.endOfSong();
  r.clear();
  r.timers.advance(END_HOLD_MS);
  inOrder(r.log, ["current=null", "clearStage", "setIdle:true", "push"], "pushed after `current` is cleared");
  assert.equal(r.log.filter((l) => l === "push").length, 1);
  assert.equal(r.state.current, null);
});

test("F2: a scoring close-out that throws is logged; the hand-off still runs and the queue moves on", async () => {
  const r = rig({ finish: () => { throw new Error("scorer broke"); } });
  await r.start(A, "Mia");
  r.queue.add(B, "Kai");
  r.clear();
  r.reachEnd();
  assert.doesNotThrow(() => r.pb.endOfSong());
  inOrder(r.log, ["finish:a:Mia", "log.error:Could not close out the song's score:", "clearStage"]);
  assert.ok(!r.log.some((l) => l.startsWith("showCard")), "no card without a result");
  assert.equal(r.pb.endGuard, true, "the hand-off runs");
  r.timers.advance(END_HOLD_MS);   // no result: the short hold
  await r.settle();
  assert.equal(r.pb.endGuard, false, "…and ends: the guard is not stuck");
  assert.equal(r.state.current, B, "the next song plays");
  assert.equal(r.state.currentBy, "Kai");

  // Nothing queued: the home layer, and a later end still works.
  r.reachEnd();
  r.pb.endOfSong();
  r.timers.advance(END_HOLD_MS);
  assert.equal(r.pb.endGuard, false);
  assert.equal(r.state.current, null);
  assert.ok(r.log.includes("setIdle:true"));
});

test("R1: Play now inside the hand-off replaces it — the hold's end neither stops the new song nor swaps in the queue", async () => {
  for (const queued of [false, true]) {
    const r = rig({ finish: () => ({ score: 50, band: { label: "OK" }, song: A }) });
    await r.start(A);
    if (queued) r.queue.add(B);
    r.reachEnd();
    r.pb.endOfSong();
    r.timers.advance(1000);
    await r.start(C);
    assert.equal(r.pb.endGuard, false, "the new pick ends the hand-off");
    r.clear();
    r.timers.advance(SCORE_CARD_MS * 2);
    await r.settle();
    assert.equal(r.state.current, C, `queued=${queued}: the picked song keeps the stage`);
    assert.deepEqual(r.log, [], `queued=${queued}: nothing happens when the old hold would have ended`);
    assert.equal(r.queue.length, queued ? 1 : 0);
  }
});

// --- 2. skip, stop, the phone's ▶ -----------------------------------------------------------------

test("skip: nothing counts, the card goes, the next queued song plays; on an empty queue the home layer", async () => {
  const r = rig();
  await r.start(A);
  r.queue.add(B, "Kai");
  r.clear();
  r.pb.skipCurrent();
  await r.settle();
  inOrder(r.log, ["counter.stop", "hideCard", "play:b for Kai"]);
  assert.equal(r.state.current, B);
  r.clear();
  r.pb.skipCurrent();
  assert.deepEqual(r.log, ["counter.stop", "hideCard", "synth.stop", "current=null", "clearStage", "setPlayIcon",
    "setIdle:true", "stageKind:", "push"]);
});

test("Next inside the hand-off moves on ONCE: the hold's timer does not take a second song (§5.23)", async () => {
  const r = rig();
  await r.start(A);
  r.queue.add(B); r.queue.add(C);
  r.reachEnd();
  r.pb.endOfSong();
  r.pb.skipCurrent();
  await r.settle();
  assert.equal(r.state.current, B);
  r.timers.advance(SCORE_CARD_MS * 2);
  await r.settle();
  assert.equal(r.state.current, B);
  assert.deepEqual(r.queue.list.map((s) => s.id), ["c"]);

  // Nothing queued: no later song cancels the hold for the skip, so the skip itself must. The home
  // layer shows once; when the hold would have ended, nothing happens — a song that arrived in the
  // meantime without the auto-start (a restore) is not started by a dead hand-off.
  const e = rig();
  await e.start(A);
  e.reachEnd();
  e.pb.endOfSong();
  e.pb.skipCurrent();
  assert.equal(e.timers.pending, 0, "the hold's timer is gone");
  e.queue.add(B);
  e.clear();
  e.timers.advance(SCORE_CARD_MS * 2);
  await e.settle();
  assert.deepEqual(e.log, []);
  assert.equal(e.queue.length, 1);
});

test("R37: Next while a song is still loading, queue empty — the late song never takes the stage", async () => {
  const r = rig();
  const soundfont = deferred();
  r.script.set("a", { before: soundfont });
  const picked = r.pb.playNow(A);
  assert.equal(r.pb.loadingSong, true);
  r.pb.skipCurrent();
  assert.equal(r.pb.loadingSong, false);
  assert.ok(r.log.includes("setIdle:true"), "the home layer");
  soundfont.resolve();
  await picked;
  await r.settle();
  assert.ok(r.log.includes("stale:a"));
  assert.equal(r.state.current, null);
  assert.ok(!r.log.includes("synth.play"));
});

test("a newer pick owns `loadingSong`: the older play finishing does not release it", async () => {
  const r = rig();
  const fileA = deferred(), fileB = deferred();
  r.script.set("a", { before: fileA });
  r.script.set("b", { before: fileB });
  const pa = r.pb.playNow(A);
  const pbB = r.pb.playNow(B);
  fileA.resolve();
  await pa;
  assert.ok(r.log.includes("stale:a"));
  assert.equal(r.pb.loadingSong, true, "B is still on its way");
  fileB.resolve();
  await pbB;
  assert.equal(r.pb.loadingSong, false);
  assert.equal(r.state.current, B);
});

test("R3: the phone's ▶ while the first song waits for the soundfont does not pull the queue's head over it", async () => {
  const r = rig();
  const soundfont = deferred();
  r.script.set("a", { before: soundfont });
  r.queue.add(B);
  const picked = r.pb.playNow(A);
  assert.equal(r.state.current, null, "nothing on the stage yet");
  await r.pb.remotePlay();
  assert.equal(r.queue.length, 1, "B still waits");
  soundfont.resolve();
  await picked;
  await r.settle();
  assert.equal(r.state.current, A);
  assert.deepEqual(r.plays, ["a"]);
});

test("the phone's ▶: nothing on the stage starts the queue; in the hand-off it does nothing (R12)", async () => {
  const r = rig();
  r.queue.add(A, "Kai");
  await r.pb.remotePlay();
  await r.settle();
  assert.equal(r.state.current, A);
  r.queue.add(B);
  r.reachEnd();
  r.pb.endOfSong();
  r.clear();
  await r.pb.remotePlay();
  assert.deepEqual(r.log, [], "the ended song is not restarted, the queue not touched");
  assert.equal(r.queue.length, 1);
});

test("the phone's ▶ resumes a paused song and clears the user's pause; a MIDI song first needs its engine", async () => {
  const r = rig();
  await r.start(A);
  r.eng.midi.pause();
  r.state.userPaused = true;
  r.clear();
  await r.pb.remotePlay();
  assert.deepEqual(r.log, ["ensureEngine", "synth.play", "setPlayIcon"]);
  assert.equal(r.state.userPaused, false);

  const v = rig();
  await v.start(song("v", { kind: "video" }));
  v.eng.video.pause();
  v.clear();
  await v.pb.remotePlay();
  assert.deepEqual(v.log, ["video.play", "setPlayIcon"], "a video song does not wait for the synth");

  const dead = rig({ engineStarts: false });
  await dead.start(A);
  dead.eng.midi.pause();
  dead.state.userPaused = true;
  dead.clear();
  await dead.pb.remotePlay();
  assert.deepEqual(dead.log, ["ensureEngine"], "a synth that cannot start plays nothing");
  assert.equal(dead.state.userPaused, true);
});

test("stop: cancels the hold and a load, silences the engine, shows the home layer, keeps the queue", async () => {
  const r = rig();
  assert.equal(r.pb.stopSong(), false, "nothing to stop");
  assert.deepEqual(r.log, []);
  await r.start(A);
  r.queue.add(B);
  r.reachEnd();
  r.pb.endOfSong();
  r.state.userPaused = true;
  r.clear();
  assert.equal(r.pb.stopSong(), true);
  assert.deepEqual(r.log, ["hideCard", "counter.stop", "synth.stop", "current=null", "clearStage", "setPlayIcon",
    "setIdle:true", "stageKind:", "push", "adjust:Stopped"]);
  assert.equal(r.state.userPaused, false);
  r.timers.advance(SCORE_CARD_MS * 2);
  r.pb.idleAdvance();
  await r.settle();
  assert.equal(r.state.current, null, "neither the hold nor the idle advance starts the kept queue");
  assert.equal(r.queue.length, 1);

  const soundfont = deferred();
  r.script.set("c", { before: soundfont });
  const picked = r.pb.playNow(C);
  assert.equal(r.pb.stopSong(), true, "a song still loading can be stopped");
  assert.equal(r.pb.loadingSong, false);
  soundfont.resolve();
  await picked;
  assert.ok(r.log.includes("stale:c"));
  assert.equal(r.state.current, null);
});

test("the idle advance: never before the first pick (a restored queue), once per gap, not while the user paused", async () => {
  const r = rig();
  r.queue.add(A);
  r.pb.idleAdvance();
  assert.deepEqual(r.plays, [], "a restored queue waits for a gesture");
  r.queue.clear();

  await r.start(B);                 // the first pick arms it
  r.pb.skipCurrent();               // nothing queued: B goes, the stage is idle
  r.queue.add(A);                   // a song arrives without the auto-start (as a restore does)
  r.state.userPaused = true;
  r.pb.idleAdvance();
  assert.equal(r.queue.length, 1, "a deliberate pause holds the queue");
  r.state.userPaused = false;
  const fileA = deferred();
  r.script.set("a", { before: fileA });
  r.pb.idleAdvance(); r.pb.idleAdvance(); r.pb.idleAdvance();   // every frame of the gap
  assert.deepEqual(r.plays.filter((id) => id === "a"), ["a"], "one advance");
  assert.equal(r.state.autoAdvancing, true);
  fileA.resolve();
  await r.settle();
  assert.equal(r.state.current, A);
  assert.equal(r.state.autoAdvancing, false, "the play* path releases it");
});

test("a pick: the home layer gives way, the play is counted from here, the singer is set — then the play* path runs", async () => {
  const r = rig();
  await r.pb.playNow(A, "Kai");
  assert.deepEqual(r.log.slice(0, 6), ["setIdle:false", "counter.start:a", "durations.arm", "hideCard", "onPick", "play:a for Kai"]);
  assert.equal(r.log.at(-1), "push", "the phones hear of the new song once it is in");
  assert.equal(r.pb.loadingSong, false);
  await r.pb.playNow(B);
  assert.equal(r.state.currentBy, "", "a host pick has no singer");
});

// --- 3. a song that fails --------------------------------------------------------------------------

test("A3: a MIDI pick that fails stops the MIDI song it replaced, in both branches", async () => {
  for (const queued of [false, true]) {
    const r = rig();
    await r.start(A);                // A sounds on the synth
    if (queued) r.queue.add(C, "Zed");
    r.script.set("b", { refuse: true });
    r.clear();
    await r.pb.playNow(B);
    await r.settle();
    inOrder(r.log, ["current=b", "synth.stop", "current=null", "clearStage"], `queued=${queued}`);
    if (queued) {
      inOrder(r.log, ["synth.stop", "play:c for Zed"]);
      assert.equal(r.state.current, C);
    } else {
      assert.equal(r.eng.midi.paused, true, "A is silent under the home layer");
      inOrder(r.log, ["synth.stop", "status:\"B\" could not be played — skipping.", "setIdle:true"]);
      assert.equal(r.state.current, null);
    }
  }
});

test("a refused copy gives way to the NEXT copy for the same singer, wrapping round, never one already tried — then the queue", async () => {
  const A1 = song("a1"), A2 = song("a2"), A3 = song("a3");
  const r = rig({ groups: [{ group: "g:a", copies: [A1, A2, A3] }] });
  for (const c of [A1, A2, A3]) r.script.set(c.id, { refuse: true });
  r.queue.add(Q, "Zed");
  await r.pb.playNow(A2, "Kai");
  await r.settle();
  assert.deepEqual(r.plays, ["a2", "a3", "a1", "q"], "the next copy, wrapping to the top, then the queue");
  assert.ok(r.log.includes("play:a3 for Kai") && r.log.includes("play:a1 for Kai"), "the same singer for every copy");
  assert.ok(r.log.includes("play:q for Zed"));
  assert.deepEqual(r.reports, [["a2", "refused"], ["a3", "refused"], ["a1", "refused"]], "each file at fault is written down");
  assert.deepEqual(r.statuses.map(([m]) => m), [
    "Couldn't play this copy of \"A2\" — trying the next one.",
    "Couldn't play this copy of \"A3\" — trying the next one.",
    "\"A1\" could not be played — skipping.",
  ]);
  assert.ok(r.statuses.every(([, error]) => error), "errors, every one");
  assert.equal(r.state.current, Q);
  assert.equal(r.queue.length, 0);
});

test("every copy refused and nothing queued: the home layer, after the last copy", async () => {
  const A1 = song("a1"), A2 = song("a2");
  const r = rig({ groups: [{ group: "g:a", copies: [A1, A2] }] });
  r.script.set("a1", { refuse: true });
  r.script.set("a2", { refuse: true });
  await r.pb.playNow(A1);
  await r.settle();
  assert.deepEqual(r.plays, ["a1", "a2"]);
  inOrder(r.log, ["play:a2", "synth.stop", "current=null", "setIdle:true", "stageKind:", "push"]);
  assert.equal(r.state.current, null);
});

test("a new pick may try every copy again; a fallback that fails later still counts the copies tried", async () => {
  const A1 = song("a1"), A2 = song("a2"), A3 = song("a3");
  const r = rig({ groups: [{ group: "g:a", copies: [A1, A2, A3] }] });
  r.script.set("a1", { refuse: true });
  await r.pb.playNow(A1);
  await r.settle();
  assert.equal(r.state.current, A2, "the next copy plays");
  // The copy that took over is refused a moment later (the synth's own answer): A3, not A1 again.
  r.pb.onSongFailed({ song: A2, fault: true, reason: "late" });
  await r.settle();
  assert.equal(r.state.current, A3);
  // A new pick of the first copy: a fresh set of tries, so A2 is offered again.
  await r.pb.playNow(A1);
  await r.settle();
  assert.equal(r.state.current, A2);
  assert.deepEqual(r.plays, ["a1", "a2", "a3", "a1", "a2"]);
});

test("a failure with no copies to try (no group, or no song) is the old skip; a file not at fault is not reported", async () => {
  const r = rig();
  await r.start(A);
  r.queue.add(B);
  r.pb.onSongFailed({ song: A, fault: false, message: "Could not play \"A\" — skipping." });
  await r.settle();
  assert.equal(r.state.current, B);
  assert.deepEqual(r.reports, []);
  r.pb.onSongFailed();   // a bare call (YouTube's path): the song on the stage, nothing to fall back to
  assert.equal(r.state.current, null);
  assert.deepEqual(r.log.slice(-2), ["stageKind:", "push"], "the home layer, then the phones hear it (F3)");
});

test("a play* that throws fails its song: the file's fault unless the page cannot run the synth; a stale throw is ignored", async () => {
  const r = rig();
  r.script.set("a", { throws: new Error("bad bytes") });
  await r.pb.playNow(A);
  assert.deepEqual(r.reports, [["a", "bad bytes"]]);
  assert.deepEqual(r.statuses, [["Could not play \"A\" — skipping.", true]]);
  assert.equal(r.pb.loadingSong, false);

  const insecure = rig();
  insecure.script.set("a", { throws: Object.assign(new Error("x"), { userMessage: "this page cannot run the synth" }) });
  await insecure.pb.playNow(A);
  assert.deepEqual(insecure.reports, [], "not the file's fault");
  assert.deepEqual(insecure.statuses, [["Could not play \"A\": this page cannot run the synth.", true]]);

  // A's download fails AFTER B was picked: the await throws before any stale check could run.
  const stale = rig();
  const fileA = deferred();
  stale.script.set("a", { after: fileA });
  const pa = stale.pb.playNow(A);
  await stale.settle();
  await stale.start(B);
  stale.clear();
  fileA.reject(new Error("late"));
  await pa;
  assert.deepEqual(stale.log, ["log.error:Playback failed:", "push"], "logged, and nothing else");
  assert.deepEqual(stale.reports, []);
  assert.equal(stale.state.current, B, "B plays on");
  assert.equal(stale.eng.midi.paused, false);
});

// --- 4. the end-of-song predicate ------------------------------------------------------------------

test("songHasEnded: never with nothing on the stage, never while a song loads (the old engine still says ended)", async () => {
  const r = rig();
  assert.equal(r.pb.songHasEnded(), false, "nothing on the stage");
  await r.start(A);
  r.reachEnd();                                // A's engine reports its end…
  const file = deferred();
  r.script.set("b", { before: file });
  const pb = r.pb.playNow(B);                  // …while B is on its way
  assert.equal(r.pb.songHasEnded(), false, "B is judged by A's engine: not an end");
  file.resolve();
  await pb;
  await r.settle();
  assert.equal(r.pb.songHasEnded(), false, "B plays");
  r.reachEnd();
  assert.equal(r.pb.songHasEnded(), true);
});

test("songHasEnded: a video paused short of its end is not an end; its own `ended` is, paused or not", async () => {
  const r = rig();
  await r.start(song("v", { kind: "video" }));
  const v = r.eng.video;
  v.currentTime = 150; v.pause();
  assert.equal(r.pb.songHasEnded(), false);
  v.ended = true; v.currentTime = 200;
  assert.equal(r.pb.songHasEnded(), true);
});

test("the synth's stale `isFinished`: a MIDI song loaded after a finished one never ends until it is played (audio.js _started)", async () => {
  const seq = {
    paused: true, isFinished: false, currentTime: 0, duration: 179.46,
    eventHandler: { addEvent() {} },
    loadNewSongList() {},                               // the flag is NOT cleared on load (measured)
    play() { this.paused = false; this.isFinished = false; },
    pause() { this.paused = true; },
  };
  const synth = new AudioEngine();
  synth.synth = { transposeChannel() {}, controllerChange() {}, lockController() {} };
  synth.seq = seq; synth.ready = true; synth.ctx = { state: "running" };
  const r = rig({ synth });
  // The previous song played to its end: the flag is up, the clock on its duration.
  await synth.play();
  seq.isFinished = true; seq.paused = true; seq.currentTime = seq.duration;
  r.script.set("a", { hold: true });   // A is loaded and waits behind its title card
  await r.start(A);
  assert.equal(r.pb.loadingSong, false, "A owns the stage: only the flag could end it now");
  assert.equal(seq.isFinished, true, "the flag still describes the previous song");
  for (const t of [1.55, 179.46]) {
    seq.currentTime = t;
    assert.equal(r.pb.songHasEnded(), false, `t=${t}: the flag describes the previous song`);
  }
  // Played, then paused short of the end by the user: not an end either.
  await synth.play();
  seq.currentTime = 100; synth.pause();
  assert.equal(r.pb.songHasEnded(), false, "a pause is not an end");
  // The natural end: the Sequencer pauses itself, raises the flag, the clock lands on the duration.
  seq.isFinished = true; seq.paused = true; seq.currentTime = seq.duration;
  assert.equal(r.pb.songHasEnded(), true);
});

test("F3: a failure reported after playNow returned (nothing queued) pushes the cleared stage to the phones", async () => {
  // The synth's refusal, a media error and YouTube's dead end arrive on their own, after playNow has
  // finished — nothing else pushes then, so without its own push the phones showed the failed song.
  const r = rig();
  await r.start(A);
  r.clear();
  r.pb.onSongFailed({ song: A, fault: true, reason: "refused", message: "\"A\" could not be played — skipping." });
  await r.settle();
  inOrder(r.log, ["current=null", "clearStage", "setIdle:true", "push"], "pushed after the stage is cleared");
  assert.equal(r.log.filter((l) => l === "push").length, 1);
  assert.equal(r.state.current, null);
});

test("the toast marks a fun score with the card's 🎲 — unless the 🎲 is hidden (scoring modes S8)", async () => {
  const fun = { score: 91, band: { label: "Good job!" }, comment: "Encore!", mode: "fun", song: A };
  const r = rig({ finish: () => fun });
  await r.start(A); r.reachEnd(); r.pb.endOfSong();
  assert.ok(r.log.includes("status:A: 🎲 91, Encore!"), JSON.stringify(r.log));
  const hidden = rig({ finish: () => fun, settingsOver: { "score.funLabel": false } });
  await hidden.start(A); hidden.reachEnd(); hidden.pb.endOfSong();
  assert.ok(hidden.log.includes("status:A: 91, Encore!"));
  const real = rig({ finish: () => ({ ...fun, mode: "real" }) });
  await real.start(A); real.reachEnd(); real.pb.endOfSong();
  assert.ok(real.log.includes("status:A: 91, Encore!"));
});
