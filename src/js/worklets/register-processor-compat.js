/*
 * register-processor-compat.js — AudioWorklet shim, added BEFORE the SpessaSynth processor (audio.js).
 *
 * Older Chromium checks, inside registerProcessor(), that the class has a `process` method on its
 * PROTOTYPE, and throws `Property "process" doesn't exist` otherwise. Android System WebView 124 —
 * the newest 32-bit build an Android 11 TV box can take — still does. The vendored SpessaSynth
 * processor declares `process` as a class field its constructor assigns, which newer Chromium accepts
 * (it looks process() up on the instance when it runs), so on those boxes the synth never registers
 * and every MIDI fails with "Could not create the AudioWorkletNode".
 *
 * src/vendor stays verbatim (src/vendor/README.md), so the fix lives here: a class WITHOUT
 * prototype.process gets one that calls the instance's own `process`. A class that already has one
 * is left exactly as it is, so a newer engine sees no change at all.
 */

/** Given to a class that lacks a prototype process(): run the instance's own `process`. */
function delegateToOwnProcess(inputs, outputs, parameters) {
  const own = Object.getOwnPropertyDescriptor(this, "process");
  if (own && typeof own.value === "function") return own.value.call(this, inputs, outputs, parameters);
  return true;   // not assigned yet: keep the node alive rather than let the engine drop it
}

/**
 * Wrap `scope.registerProcessor` so a processor whose `process` exists only per instance also
 * registers on the older engines. Idempotent. A scope without registerProcessor (Node, the main
 * thread) is left alone.
 * @param {object} [scope] the AudioWorkletGlobalScope (globalThis inside a worklet)
 * @returns {boolean} true when the wrapper is in place
 */
export function installRegisterProcessorCompat(scope = globalThis) {
  const original = scope && scope.registerProcessor;
  if (typeof original !== "function") return false;
  if (original.karaeokeCompat === true) return true;
  const wrapped = function registerProcessor(name, processorCtor) {
    const proto = processorCtor && processorCtor.prototype;
    if (proto && typeof proto.process !== "function") {
      Object.defineProperty(proto, "process", { value: delegateToOwnProcess, configurable: true, writable: true });
    }
    return original.call(scope, name, processorCtor);
  };
  Object.defineProperty(wrapped, "karaeokeCompat", { value: true });
  scope.registerProcessor = wrapped;
  return true;
}

installRegisterProcessorCompat();
