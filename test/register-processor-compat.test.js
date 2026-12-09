// The AudioWorklet shim that lets older Chromium register SpessaSynth's processor
// (src/js/worklets/register-processor-compat.js, CLAUDE.md §5.1). Found on a 32-bit Android 11 TV box, 2026-12-09:
// WebView 124 refused the processor ("Property \"process\" doesn't exist") and no MIDI song could play.
import { test } from "node:test";
import assert from "node:assert/strict";
import * as nodeModule from "node:module";

import { installRegisterProcessorCompat } from "../src/js/worklets/register-processor-compat.js";

/** A worklet scope whose registerProcessor checks the prototype, as Chromium 124 does. */
function oldChromiumScope() {
  const registered = {};
  const scope = {
    registered,
    registerProcessor(name, ctor) {
      if (typeof ctor !== "function" || typeof ctor.prototype.process !== "function") {
        throw new TypeError(`Failed to execute 'registerProcessor' on 'AudioWorkletGlobalScope': Property "process" doesn't exist`);
      }
      registered[name] = ctor;
    },
  };
  return scope;
}

/** SpessaSynth's shape: `process` is a class field the constructor assigns. */
class FieldProcessor {
  process;
  constructor(answer) { this.process = (inputs, outputs, params) => ({ answer, inputs, outputs, params }); }
}

test("without the shim an old engine refuses a processor whose process is a class field", () => {
  const scope = oldChromiumScope();
  assert.throws(() => scope.registerProcessor("field", FieldProcessor), /Property "process" doesn't exist/);
});

test("with the shim the same processor registers, and process() runs the instance's own", () => {
  const scope = oldChromiumScope();
  assert.equal(installRegisterProcessorCompat(scope), true);
  class P extends FieldProcessor {}
  scope.registerProcessor("field", P);
  assert.equal(scope.registered.field, P);
  // An engine that caches prototype.process at registration still reaches the instance's function.
  const inst = new P(42);
  const viaPrototype = P.prototype.process.call(inst, ["in"], ["out"], { p: 1 });
  assert.deepEqual(viaPrototype, { answer: 42, inputs: ["in"], outputs: ["out"], params: { p: 1 } });
  // And an engine that looks process up on the instance finds the instance's own, unchanged.
  assert.equal(inst.process(["a"], ["b"], {}).answer, 42);
});

test("an instance whose process is not assigned yet keeps the node alive", () => {
  const scope = oldChromiumScope();
  installRegisterProcessorCompat(scope);
  class Late { }
  scope.registerProcessor("late", Late);
  assert.equal(Late.prototype.process.call(new Late(), [], [], {}), true);
});

test("a processor that already has prototype.process is left exactly as it is", () => {
  const scope = oldChromiumScope();
  installRegisterProcessorCompat(scope);
  class Own { process() { return "own"; } }
  const before = Own.prototype.process;
  scope.registerProcessor("own", Own);
  assert.equal(Own.prototype.process, before);
  assert.equal(new Own().process(), "own");
});

test("installing twice wraps once; a scope without registerProcessor is left alone", () => {
  const scope = oldChromiumScope();
  installRegisterProcessorCompat(scope);
  const wrapped = scope.registerProcessor;
  assert.equal(installRegisterProcessorCompat(scope), true);
  assert.equal(scope.registerProcessor, wrapped);
  const empty = {};
  assert.equal(installRegisterProcessorCompat(empty), false);
  assert.deepEqual(Object.keys(empty), []);
  assert.equal(installRegisterProcessorCompat(undefined), false);
});

test("the shim passes the engine the scope as receiver, and its return value through", () => {
  let receiver = null;
  const scope = { registerProcessor() { receiver = this; return "done"; } };
  installRegisterProcessorCompat(scope);
  const { registerProcessor } = scope;            // called bare, as a worklet module calls it
  assert.equal(registerProcessor("x", class { process() {} }), "done");
  assert.equal(receiver, scope);
});

// --- the REAL vendored processor under fake worklet globals ------------------------------------
async function loadRealProcessor(withShim, run) {
  const saved = {};
  for (const k of ["AudioWorkletProcessor", "registerProcessor", "sampleRate", "currentTime"]) saved[k] = globalThis[k];
  const scope = oldChromiumScope();
  globalThis.AudioWorkletProcessor = class { constructor() { this.port = { postMessage() {}, onmessage: null }; } };
  globalThis.registerProcessor = scope.registerProcessor;
  globalThis.sampleRate = 48000;
  globalThis.currentTime = 0;
  const quiet = console.info, quietLog = console.log;
  console.info = () => {}; console.log = () => {};
  try {
    if (withShim) installRegisterProcessorCompat(globalThis);
    await import(`../src/vendor/spessasynth_processor.min.js?run=${run}`);
    return scope.registered;
  } finally {
    console.info = quiet; console.log = quietLog;
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete globalThis[k]; else globalThis[k] = v;
    }
  }
}

test("the real SpessaSynth processor: an old engine refuses it without the shim", async () => {
  await assert.rejects(loadRealProcessor(false, "bare"), /Property "process" doesn't exist/);
});

test("the real SpessaSynth processor: with the shim it registers under its own name", async () => {
  const registered = await loadRealProcessor(true, "shim");
  const names = Object.keys(registered);
  assert.equal(names.length, 1);
  assert.match(names[0], /spessasynth/);
  assert.equal(typeof registered[names[0]].prototype.process, "function");
});

// --- audio.js adds the shim BEFORE the processor ------------------------------------------------
const STUB = "data:text/javascript," + encodeURIComponent(
  "export class WorkletSynthesizer { constructor() { throw new Error('stop after the worklets'); } }\nexport class Sequencer {}\n");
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
const { AudioEngine, PROCESSOR_COMPAT_URL } = await import("../src/js/audio.js");

test("audio.js: init adds the compat module first, then the SpessaSynth processor", async () => {
  const added = [];
  const engine = new AudioEngine();
  engine.ctx = { audioWorklet: { addModule: async (url) => { added.push(url); } } };
  await assert.rejects(engine.init(), /stop after the worklets/);
  assert.deepEqual(added, [PROCESSOR_COMPAT_URL, "./vendor/spessasynth_processor.min.js"]);
  assert.equal(PROCESSOR_COMPAT_URL, "./js/worklets/register-processor-compat.js");
});

test("audio.js: the compat URL names a file that exists", async () => {
  const { existsSync } = await import("node:fs");
  const path = new URL(`../src/${PROCESSOR_COMPAT_URL.slice(2)}`, import.meta.url);
  assert.ok(existsSync(path), String(path));
});
