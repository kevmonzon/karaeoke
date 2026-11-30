// A copy that will not play gives way to the song's next copy, and a file at fault is written down
// (Rae, 2026-11-30 — CLAUDE.md §5.60): song-groups.js nextCopy, unplayable.js, audio.js's load
// answers, and the app.js wiring (app.js is not importable in Node: pinned by text, as
// playback-wiring.test.js does).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as nodeModule from "node:module";

import { nextCopy } from "../src/js/song-groups.js";
import { readFailureIsFile, mediaFailureIsFile, unplayableBody, reportUnplayable, UNPLAYABLE_REASON_MAX } from "../src/js/unplayable.js";

// audio.js imports the bare "spessasynth_lib" (an import map in the browser): map it to a stub, as
// music-fx.test.js does. These tests never call init(), so the stub's classes are never built.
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

const copy = (id) => ({ id });
const A = copy("midi:a"), B = copy("audio:b"), C = copy("midi:c"), D = copy("midi:d");
const COPIES = [A, B, C, D];

// --- nextCopy ------------------------------------------------------------------------------------
test("nextCopy: the copy after the failed one, wrapping round", () => {
  assert.equal(nextCopy(COPIES, B, new Set(["audio:b"])), C);
  assert.equal(nextCopy(COPIES, D, new Set(["midi:d"])), A, "wraps to the top");
  assert.equal(nextCopy(COPIES, A, new Set(["midi:a"])), B);
});

test("nextCopy: copies already tried are skipped; none left → null", () => {
  assert.equal(nextCopy(COPIES, B, new Set(["audio:b", "midi:c"])), D);
  assert.equal(nextCopy(COPIES, D, new Set(["midi:d", "midi:a", "audio:b"])), C);
  assert.equal(nextCopy(COPIES, C, new Set(["midi:a", "audio:b", "midi:c", "midi:d"])), null);
  assert.equal(nextCopy([A], A, new Set(["midi:a"])), null, "a song with one copy");
});

test("nextCopy: the failed copy itself is never the answer, even when `tried` forgot it", () => {
  assert.equal(nextCopy(COPIES, C, new Set()), D);
  assert.equal(nextCopy([C], C, new Set()), null);
});

test("nextCopy: a failed copy not in the list starts from the top; junk input → null", () => {
  assert.equal(nextCopy(COPIES, copy("midi:z"), new Set()), A);
  assert.equal(nextCopy(null, A, new Set()), null);
  assert.equal(nextCopy([], A, new Set()), null);
  assert.equal(nextCopy([null, { id: 5 }, B], A, undefined), B, "a copy without a string id is skipped");
});

// --- whose fault -----------------------------------------------------------------------------------
test("readFailureIsFile: a 404/410 and unreadable bytes are the file's; the server and the network are not", () => {
  const http = (status) => Object.assign(new Error(`Fetch failed ${status}`), { status });
  assert.equal(readFailureIsFile(http(404)), true);
  assert.equal(readFailureIsFile(http(410)), true);
  assert.equal(readFailureIsFile(http(500)), false);
  assert.equal(readFailureIsFile(http(503)), false);
  assert.equal(readFailureIsFile(new TypeError("Failed to fetch")), false, "the network");
  assert.equal(readFailureIsFile(new Error("invalid stored block lengths")), true, "the bytes would not inflate");
  assert.equal(readFailureIsFile("incorrect header check"), true, "pako throws a bare string");
  assert.equal(readFailureIsFile(null), false);
});

test("mediaFailureIsFile: DECODE and SRC_NOT_SUPPORTED only", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5].map(mediaFailureIsFile), [false, false, false, true, true, false]);
});

test("unplayableBody: the filename, the kind, a clean short reason — or nothing to report", () => {
  assert.deepEqual(unplayableBody({ filename: "x.kar", kind: "midi" }, "the synth\nrefused it\u0000"),
    { filename: "x.kar", kind: "midi", reason: "the synth refused it" });
  assert.equal(unplayableBody({ filename: "x.kar", kind: "midi" }, "z".repeat(500)).reason.length, UNPLAYABLE_REASON_MAX);
  assert.equal(unplayableBody({ filename: "x.kar", kind: "midi" }).reason, "");
  for (const s of [null, {}, { filename: "", kind: "midi" }, { filename: "v", kind: "youtube" }, { filename: 5, kind: "midi" }]) {
    assert.equal(unplayableBody(s, "r"), null, JSON.stringify(s));
  }
});

test("reportUnplayable posts once, never throws, resolves false on any failure", async () => {
  const sent = [];
  const ok = await reportUnplayable({ filename: "x.kar", kind: "midi" }, "why", async (url, init) => { sent.push([url, JSON.parse(init.body), init.method]); return { ok: true }; });
  assert.equal(ok, true);
  assert.deepEqual(sent, [["/api/unplayable", { filename: "x.kar", kind: "midi", reason: "why" }, "POST"]]);
  assert.equal(await reportUnplayable({ filename: "x.kar", kind: "midi" }, "", async () => { throw new TypeError("down"); }), false);
  assert.equal(await reportUnplayable({ filename: "x.kar", kind: "midi" }, "", () => { throw new Error("sync"); }), false);
  assert.equal(await reportUnplayable({ filename: "x.kar", kind: "midi" }, "", async () => ({ ok: false })), false);
  assert.equal(await reportUnplayable({ kind: "youtube" }, "", () => { throw new Error("never called"); }), false);
});

// --- audio.js: each answer of the synth names its load ------------------------------------------------
function engineWithEvents() {
  const handlers = {};
  const seq = {
    loaded: 0,
    eventHandler: { addEvent(name, id, cb) { (handlers[name] ||= new Map()).set(id, cb); } },
    loadNewSongList() { this.loaded++; },
  };
  const e = new AudioEngine();
  e.synth = { transposeChannel() {}, controllerChange() {}, lockController() {} };
  e.seq = seq;
  e.ready = true;
  e._listenForLoadAnswers(seq);
  const fire = (name, data) => { for (const cb of (handlers[name] || new Map()).values()) cb(data); };
  return { e, fire };
}

test("a refusal names its own load, and a load the synth took is never failed", () => {
  const { e, fire } = engineWithEvents();
  const errors = [];
  e.onLoadError = (n, why) => errors.push([n, why]);
  const first = e.loadSong(new ArrayBuffer(8));
  const second = e.loadSong(new ArrayBuffer(8));
  assert.deepEqual([first, second], [1, 2]);
  fire("songChange", {});                                     // the synth took song 1
  fire("midiError", new TypeError("Cannot set properties of undefined (setting 'isDrum')"));
  assert.deepEqual(errors, [[2, "Cannot set properties of undefined (setting 'isDrum')"]], "the refusal is load 2's");
  fire("midiError", "late");                                  // nothing waiting: nobody is failed
  assert.equal(errors.length, 1);
  const third = e.loadSong(new ArrayBuffer(8));
  fire("midiError", "Error: bad header");
  assert.deepEqual(errors[1], [third, "bad header"]);
});

test("two loads waiting: a refusal is the OLDER one's, never the newest song's", () => {
  const { e, fire } = engineWithEvents();
  const errors = [];
  e.onLoadError = (n) => errors.push(n);
  const older = e.loadSong(new ArrayBuffer(8));
  const newer = e.loadSong(new ArrayBuffer(8));   // picked before the synth answered the first
  fire("midiError", "refused");
  assert.deepEqual(errors, [older], "the newer song is not failed by its predecessor's refusal");
  fire("songChange", {});
  assert.deepEqual(errors, [older]);
  assert.ok(newer > older);
});

test("a throwing onLoadError never breaks the engine, and an engine without events still loads", () => {
  const { e, fire } = engineWithEvents();
  e.onLoadError = () => { throw new Error("app bug"); };
  e.loadSong(new ArrayBuffer(8));
  const err = console.error; console.error = () => {};
  try { assert.doesNotThrow(() => fire("midiError", "x")); } finally { console.error = err; }
  const plain = new AudioEngine();
  assert.doesNotThrow(() => plain._listenForLoadAnswers({}));
  assert.doesNotThrow(() => plain._listenForLoadAnswers(null));
});

// --- app.js / playback.js wiring ----------------------------------------------------------------------
// onSongFailed, nextCopyOf and playNow moved to playback.js (2026-11-30; driven for real in
// playback.test.js): their pins read it. The rest is still app.js's.
const APP = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
const PB = readFileSync(new URL("../src/js/playback.js", import.meta.url), "utf8");
/** A function inside createPlayback (indented two spaces), up to its closing brace. */
const body = (name) => {
  const at = PB.indexOf(`\n  function ${name}(`);
  assert.ok(at >= 0, name);
  return PB.slice(at, PB.indexOf("\n  }\n", at) + 4);
};

test("onSongFailed reports a file at fault, then plays the next copy BEFORE the queue moves on", () => {
  const f = body("onSongFailed");
  const order = ["media.stop();", "if (song && fault) reportUnplayable(song, reason);", "const next = song ? nextCopyOf(song) : null;",
    "playNow(next, by, { fallback: true });", "if (queue.length) skipCurrent();"];
  let last = -1;
  for (const step of order) {
    const at = f.indexOf(step);
    assert.ok(at > last, `in order: ${step}`);
    last = at;
  }
  assert.equal((f.match(/skipCurrent\(/g) || []).length, 1, "one way on to the queue…");
  assert.ok(f.indexOf("skipCurrent(") > f.indexOf("playNow(next, by, { fallback: true });"), "…and only when no copy is left");
  assert.match(f, /const by = state\.currentBy;/, "the singer is read before clearStage forgets them");
  assert.ok(f.indexOf("const by = state.currentBy;") < f.indexOf("clearStage();"));
});

test("a new pick starts a fresh set of tries; a fallback keeps it", () => {
  assert.match(PB, /async function playNow\(song, by = "", \{ fallback = false \} = \{\}\) \{\n    if \(!fallback\) copyTries = null;/);
  const n = body("nextCopyOf");
  assert.match(n, /const info = songInfo\(song\);/);
  const wiring = APP.slice(APP.indexOf("const playback = createPlayback({"), APP.indexOf("\n});\n", APP.indexOf("const playback = createPlayback({")));
  assert.match(wiring, /songInfo: \(s\) => libraryView\.songInfo\(s\),/, "the song sheet's own order");
  assert.match(n, /copyTries\.tried\.add\(song\.id\)/);
});

test("the synth's refusal fails only the MIDI song on stage", () => {
  assert.match(APP, /midiLoadNo = audio\.loadSong\(buf\);/);
  assert.match(APP, /audio\.onLoadError = \(loadNo, why\) => \{\n    if \(loadNo !== midiLoadNo \|\| media !== audio \|\| !current \|\| current\.kind !== "midi"\) return;/);
});

test("every failure says whether the file is at fault", () => {
  assert.match(APP, /fault: readFailureIsFile\(e\)/);
  assert.match(APP, /fault: mediaFailureIsFile\(code\)/);
  assert.match(PB, /fault: !\(e && e\.userMessage\)/, "an insecure page is not the file's fault (playNow's catch)");
  assert.match(APP, /video\.onError = \(why, code\) => onMediaError\("video", why, code\)/);
  assert.match(APP, /audioFile\.onError = \(why, code\) => onMediaError\("audio", why, code\)/);
  for (const f of ["../src/js/video.js", "../src/js/audiofile.js"]) {
    assert.match(readFileSync(new URL(f, import.meta.url), "utf8"), /err \? err\.code : 0\);/, f);
  }
  assert.match(readFileSync(new URL("../src/js/asset-cache.js", import.meta.url), "utf8"), /e\.status = res\.status;/);
});
