/*
 * a11y-labels.test.js — the names a screen reader reads for controls whose text names nothing
 * (I14 / R41): the mixer's M and S buttons say which channel, and the status line is a group.
 * The queue row's ✕ is tested with the queue list (queue-ops.test.js).
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { createMidiMixer } from "../src/js/midi-mixer.js";

// Just enough DOM for the mixer's constructor: each row is built from an innerHTML template, and
// its parts are looked up by class (the stubs only take listeners and classes).
function withFakeDocument(fn) {
  const saved = globalThis.document;
  const stub = () => ({ addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} }, style: {} });
  globalThis.document = {
    createElement: (tag) => ({ tagName: String(tag).toUpperCase(), className: "", innerHTML: "", querySelector: stub }),
  };
  try { return fn(); } finally { globalThis.document = saved; }
}

test("I14: every mixer row's M and S buttons name their channel; the tooltips stay", () => {
  const rows = [];
  withFakeDocument(() => createMidiMixer({ container: { appendChild: (el) => rows.push(el) }, audio: {} }));
  assert.equal(rows.length, 16);
  rows.forEach((row, ch) => {
    const n = ch + 1;
    assert.match(row.innerHTML, new RegExp(`<button class="mx-btn mx-mute" title="Mute" aria-label="Mute channel ${n}">M</button>`), `channel ${n} mute`);
    assert.match(row.innerHTML, new RegExp(`<button class="mx-btn mx-solo" title="Solo" aria-label="Solo channel ${n}">S</button>`), `channel ${n} solo`);
    assert.match(row.innerHTML, new RegExp(`aria-label="Channel ${n} volume"`), "the slider's own name is unchanged");
  });
});

test("I14: the status line is a named group (role=group, aria-label kept)", () => {
  const html = readFileSync(new URL("../src/index.html", import.meta.url), "utf8");
  assert.match(html, /<div id="status" class="status" role="group" aria-label="Status">/);
});
