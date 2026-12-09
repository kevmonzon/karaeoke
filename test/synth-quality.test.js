// Synth quality (synth-quality.js, audio.js, ⚙ → Music → Synth quality), 2026-12-09. On a slow 4-core
// TV box the MIDI synth ran at 0.21× real time (stutter + drag); Light (32 kHz, linear interpolation,
// 64 voices, no reverb / chorus processors, no per-channel outputs) measured 1.08× on the same song.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as nodeModule from "node:module";

import { SYNTH_QUALITIES, LIGHT_SYNTH, isWeakDevice, resolveSynthQuality } from "../src/js/synth-quality.js";
import { fxLevelToGain } from "../src/js/music-fx.js";

const WEBVIEW_TV = "Mozilla/5.0 (Linux; Android 11; TV Build/RD2A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/124.0 Mobile Safari/537.36";
const CHROME_ANDROID = "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36";
const DESKTOP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36";

// --- the pure rule ----------------------------------------------------------------------------------
test("the three settings, and what Light is", () => {
  assert.deepEqual([...SYNTH_QUALITIES], ["auto", "full", "light"]);
  assert.deepEqual({ ...LIGHT_SYNTH }, { sampleRate: 32000, interpolationType: 0, voiceCap: 64, effects: false, channelMeters: false });
});

test("auto: Light only inside the Android app on 4 cores or fewer", () => {
  assert.equal(isWeakDevice({ userAgent: WEBVIEW_TV, hardwareConcurrency: 4 }), true);
  assert.equal(isWeakDevice({ userAgent: WEBVIEW_TV, hardwareConcurrency: 2 }), true);
  assert.equal(isWeakDevice({ userAgent: WEBVIEW_TV, hardwareConcurrency: 8 }), false, "a phone with more cores");
  assert.equal(isWeakDevice({ userAgent: CHROME_ANDROID, hardwareConcurrency: 4 }), false, "Chrome, not the app's WebView");
  assert.equal(isWeakDevice({ userAgent: DESKTOP, hardwareConcurrency: 4 }), false);
  assert.equal(isWeakDevice({ userAgent: WEBVIEW_TV }), false, "an unknown core count is never weak");
  assert.equal(isWeakDevice({ userAgent: WEBVIEW_TV, hardwareConcurrency: "x" }), false);
  assert.equal(isWeakDevice(), false);
});

test("resolveSynthQuality: full / light are taken as they are; auto and junk follow the device", () => {
  const tv = { userAgent: WEBVIEW_TV, hardwareConcurrency: 4 }, phone = { userAgent: WEBVIEW_TV, hardwareConcurrency: 8 };
  assert.equal(resolveSynthQuality("full", tv), "full");
  assert.equal(resolveSynthQuality("light", phone), "light");
  assert.equal(resolveSynthQuality("auto", tv), "light");
  assert.equal(resolveSynthQuality("auto", phone), "full");
  for (const junk of [undefined, null, "", "LIGHT", 3, "__proto__"]) assert.equal(resolveSynthQuality(junk, tv), "light");
  assert.equal(resolveSynthQuality(undefined), "full");
});

// --- the engine, on a fake Web Audio graph -----------------------------------------------------------
const STUB = "data:text/javascript," + encodeURIComponent(
  "export class WorkletSynthesizer { constructor(ctx, config) { return globalThis.__sqFakeSynth(ctx, config); } }\n" +
  "export class Sequencer { constructor() { return { eventHandler: null }; } }\n");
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

class FakeParam { constructor(v) { this.value = v; } setValueAtTime(v) { this.value = v; } setTargetAtTime(v) { this.value = v; }
  linearRampToValueAtTime() {} cancelScheduledValues() {} }
class FakeNode { constructor(kind) { this.kind = kind; } connect(n) { return n; } disconnect() {} }
const contexts = [];
class FakeAudioContext {
  constructor(opts) {
    this.opts = opts; contexts.push(this);
    if (opts && opts.sampleRate && FakeAudioContext.refuseRate) throw new DOMException("rate", "NotSupportedError");
    this.sampleRate = (opts && opts.sampleRate) || 48000;
    this.currentTime = 0; this.state = "running"; this.destination = new FakeNode("destination");
    this.audioWorklet = { added: [], addModule: async (u) => { this.audioWorklet.added.push(u); } };
  }
  createGain() { const n = new FakeNode("gain"); n.gain = new FakeParam(1); return n; }
  createAnalyser() { const n = new FakeNode("analyser"); n.fftSize = 2048; n.getFloatTimeDomainData = (b) => b.fill(0); return n; }
  createBiquadFilter() { const n = new FakeNode("biquad"); n.frequency = new FakeParam(0); n.Q = new FakeParam(1); n.gain = new FakeParam(0); return n; }
  createDynamicsCompressor() {
    const n = new FakeNode("compressor");
    for (const k of ["threshold", "knee", "ratio", "attack", "release"]) n[k] = new FakeParam(0);
    return n;
  }
  async resume() {}
}
globalThis.AudioContext = FakeAudioContext;
// The SoundFont fetch: Node has no Cache Storage, so asset-cache.js streams it with fetch().
globalThis.fetch = async () => new Response(new Uint8Array([1, 2, 3]), { headers: { "content-length": "3" } });

function fakeSynth() {
  const s = { config: undefined, master: [], individual: 0, isReady: Promise.resolve(),
    soundBankManager: { addSoundBank: async () => {} },
    connect(n) { return n; },
    connectIndividualOutputs() { s.individual++; },
    setMasterParameter(k, v) { s.master.push([k, v]); } };
  return s;
}
let lastSynth = null;
globalThis.__sqFakeSynth = (ctx, config) => { lastSynth = fakeSynth(); lastSynth.config = config; return lastSynth; };
const master = (s, k) => s.master.filter(([key]) => key === k).map(([, v]) => v);

test("Light: a 32 kHz context, no effect processors, linear + 64 voices, sends at 0, no per-channel outputs", async () => {
  contexts.length = 0;
  const engine = new AudioEngine();
  engine.setSynthQuality("light");
  engine.setReverbLevel(4);                         // the stored level stays; light keeps the send at 0
  await engine.init();
  assert.deepEqual(contexts[0].opts, { sampleRate: 32000 });
  assert.equal(engine.ctx.sampleRate, 32000);
  assert.deepEqual(lastSynth.config, { initializeReverbProcessor: false, initializeChorusProcessor: false });
  assert.deepEqual(master(lastSynth, "interpolationType"), [0]);
  assert.deepEqual(master(lastSynth, "voiceCap"), [64]);
  assert.ok(master(lastSynth, "reverbGain").every((v) => v === 0) && master(lastSynth, "reverbGain").length > 0);
  assert.ok(master(lastSynth, "chorusGain").every((v) => v === 0));
  assert.equal(lastSynth.individual, 0, "no 16 per-channel outputs");
  assert.equal(engine._analysers, null);
  assert.equal(engine.reverbLevel, 4);
  engine.setReverbLevel(3);                         // a later change still keeps the send at 0
  assert.equal(master(lastSynth, "reverbGain").at(-1), 0);
  assert.equal(engine.synthQuality, "light");
});

test("Full: the device's own context, SpessaSynth's defaults, the sends follow the levels, meters connected", async () => {
  contexts.length = 0;
  const engine = new AudioEngine();
  engine.setSynthQuality("full");
  engine.setReverbLevel(3);
  await engine.init();
  assert.equal(contexts[0].opts, undefined);
  assert.equal(lastSynth.config, undefined);
  assert.deepEqual(master(lastSynth, "interpolationType"), []);
  assert.deepEqual(master(lastSynth, "voiceCap"), []);
  assert.equal(master(lastSynth, "reverbGain").at(-1), fxLevelToGain(3));
  assert.equal(lastSynth.individual, 1);
  assert.equal(engine._analysers.length, 16);
});

test("the quality is fixed once the context exists; junk reads as Full", async () => {
  const engine = new AudioEngine();
  assert.equal(engine.synthQuality, "full", "the default before anything sets it");
  engine.setSynthQuality("nonsense");
  assert.equal(engine.synthQuality, "full");
  engine.setSynthQuality("light");
  await engine.ensureContext();                     // the mic can build the context before any song
  engine.setSynthQuality("full");
  assert.equal(engine.synthQuality, "light", "a live context cannot change its sample rate");
});

test("Light on a browser that refuses 32 kHz falls back to its own rate", async () => {
  contexts.length = 0; FakeAudioContext.refuseRate = true;
  try {
    const engine = new AudioEngine();
    engine.setSynthQuality("light");
    await engine.ensureContext();
    assert.equal(contexts.length, 2);
    assert.equal(engine.ctx.sampleRate, 48000);
  } finally { FakeAudioContext.refuseRate = false; }
});

// --- the ⚙ row and the wiring (app.js is not importable in Node: pinned by text) ----------------------
test("config default, the ⚙ select's options, the settings row and app.js's start-up wiring", () => {
  const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
  assert.match(read("../src/config.js"), /synthQuality: "auto",/);
  const html = read("../src/index.html");
  const select = html.match(/<select id="set-synth-quality">([\s\S]*?)<\/select>/);
  assert.ok(select, "the select exists");
  assert.deepEqual([...select[1].matchAll(/value="([a-z]+)"/g)].map((m) => m[1]), [...SYNTH_QUALITIES]);
  assert.match(html, /id="set-synth-quality-now"/);
  assert.match(read("../src/js/settings-ui.js"), /\{ id: "set-synth-quality", path: "audio\.synthQuality", type: "select" \}/);
  const app = read("../src/js/app.js");
  const set = app.indexOf('audio.setSynthQuality(resolveSynthQuality(settings.get("audio.synthQuality"), navigator));');
  assert.ok(set > app.indexOf("const audio = new AudioEngine();"), "right after the engine is built");
  assert.ok(set < app.indexOf("const reactions = createReactions"), "before anything else can build the context");
});
