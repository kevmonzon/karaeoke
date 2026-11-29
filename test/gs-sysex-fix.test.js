/*
 * gs-sysex-fix.test.js — the GS TVA-depth correction handed to the synth (src/js/gs-sysex-fix.js).
 * Every file here is made up in the test: a header, one track, and the events each case needs.
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { fixGsSysex, gsTvaDepthToEngine, MAX_TREMOLO_SWING_DB } from "../src/js/gs-sysex-fix.js";

// ---------------------------------------------------------------- building made-up files

const vlq = (n) => {
  const out = [n & 0x7f];
  while ((n >>= 7)) out.unshift((n & 0x7f) | 0x80);
  return out;
};
const gsSum = (bytes) => (128 - (bytes.reduce((a, b) => a + b, 0) % 128)) % 128;
/** A GS DT1 message as an SMF SysEx event (delta 0): F0 len 41 10 42 12 <addr+data> cs F7. */
function gs(addrData, { checksum } = {}) {
  const cs = checksum ?? gsSum(addrData);
  const body = [0x41, 0x10, 0x42, 0x12, ...addrData, cs, 0xf7];
  return [0x00, 0xf0, ...vlq(body.length), ...body];
}
/** One complete SMF: MThd (format 0, 1 track, 120 ppq) + MTrk holding `events` + end of track. */
function smf(events, trailer = []) {
  const track = [...events, 0x00, 0xff, 0x2f, 0x00];
  const len = track.length;
  return new Uint8Array([
    0x4d, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0, 120,
    0x4d, 0x54, 0x72, 0x6b, (len >>> 24) & 255, (len >>> 16) & 255, (len >>> 8) & 255, len & 255,
    ...track, ...trailer,
  ]).buffer;
}
const NOTES = [0x00, 0x95, 60, 100, 0x3c, 64, 90, 0x83, 0x60, 0x85, 60, 0];   // note-on, running status, note-off
const bytes = (buf) => Array.from(new Uint8Array(buf));
/** Index of the first occurrence of `needle` in `hay` (arrays of bytes). */
const find = (hay, needle) => hay.findIndex((_, i) => needle.every((b, k) => hay[i + k] === b));

// ---------------------------------------------------------------- the mapping

test("TVA depth mapping: 0 % is the engine's zero (64), 100 % is capped, and it never goes down", () => {
  assert.equal(gsTvaDepthToEngine(0), 64);
  assert.equal(gsTvaDepthToEngine(10), 64);       // ~8 %: under the engine's 15 cB step, no tremolo
  assert.equal(gsTvaDepthToEngine(64), 66);       // 50 %: a 6 dB swing → ±30 cB
  assert.equal(gsTvaDepthToEngine(90), 68);       // 71 %: an 11 dB swing → ±60 cB
  assert.equal(gsTvaDepthToEngine(127), 64 + Math.round((MAX_TREMOLO_SWING_DB * 5 * 64) / 960));
  let prev = 64;
  for (let v = 0; v <= 127; v++) {
    const b = gsTvaDepthToEngine(v);
    assert.ok(b >= prev && b >= 64 && b <= 127, `value ${v} → ${b}`);
    prev = b;
  }
  assert.equal(gsTvaDepthToEngine(-5), 64);
  assert.equal(gsTvaDepthToEngine(500), gsTvaDepthToEngine(127));
});

// ---------------------------------------------------------------- the rewrite

test("a part's mod-wheel LFO1 TVA depth is rewritten, with a valid checksum, on a copy", () => {
  const src = smf([...gs([0x40, 0x26, 0x06, 0x0a]), ...gs([0x40, 0x27, 0x06, 0x5a]), ...NOTES]);
  const before = bytes(src);
  const { buffer, changed } = fixGsSysex(src);
  assert.equal(changed, 2);
  assert.notEqual(buffer, src);
  assert.deepEqual(bytes(src), before, "the caller's bytes are untouched");
  const out = bytes(buffer);
  const a = find(out, [0x40, 0x26, 0x06]);
  assert.deepEqual(out.slice(a, a + 5), [0x40, 0x26, 0x06, 64, gsSum([0x40, 0x26, 0x06, 64])]);
  const b = find(out, [0x40, 0x27, 0x06]);
  assert.deepEqual(out.slice(b, b + 5), [0x40, 0x27, 0x06, 68, gsSum([0x40, 0x27, 0x06, 68])]);
  assert.equal(out.length, before.length, "same length — only value and checksum bytes move");
});

test("every part, every controller source and LFO2 are covered; pitch / filter depths are not", () => {
  const events = [];
  for (let part = 0; part < 16; part++) events.push(...gs([0x40, 0x20 | part, 0x06, 0x0a]));  // mod wheel, LFO1
  events.push(...gs([0x40, 0x23, 0x26, 0x0a]));   // channel aftertouch → LFO1 TVA
  events.push(...gs([0x40, 0x23, 0x3a, 0x0a]));   // poly aftertouch → LFO2 TVA
  events.push(...gs([0x40, 0x23, 0x16, 0x0a]));   // bend → LFO1 TVA
  events.push(...gs([0x40, 0x23, 0x04, 0x0a]));   // LFO1 pitch depth — read correctly already
  events.push(...gs([0x40, 0x23, 0x05, 0x7f]));   // LFO1 TVF depth — read correctly already
  events.push(...gs([0x40, 0x23, 0x46, 0x0a]));   // source 4 does not exist: the engine ignores it
  const { buffer, changed } = fixGsSysex(smf([...events, ...NOTES]));
  assert.equal(changed, 19);
  const out = bytes(buffer);
  assert.deepEqual(out.slice(find(out, [0x40, 0x23, 0x04]), find(out, [0x40, 0x23, 0x04]) + 4), [0x40, 0x23, 0x04, 0x0a]);
  assert.deepEqual(out.slice(find(out, [0x40, 0x23, 0x05]), find(out, [0x40, 0x23, 0x05]) + 4), [0x40, 0x23, 0x05, 0x7f]);
  assert.deepEqual(out.slice(find(out, [0x40, 0x23, 0x46]), find(out, [0x40, 0x23, 0x46]) + 4), [0x40, 0x23, 0x46, 0x0a]);
});

test("GS's own default, 0 (no tremolo), becomes the engine's zero — it read 0 as its deepest setting", () => {
  const { buffer, changed } = fixGsSysex(smf([...gs([0x40, 0x21, 0x06, 0x00]), ...NOTES]));
  assert.equal(changed, 1);
  const out = bytes(buffer);
  assert.equal(out[find(out, [0x40, 0x21, 0x06]) + 3], 64);
});

test("a message with a bad checksum is still corrected (the engine ignores checksums) and leaves valid", () => {
  const { buffer, changed } = fixGsSysex(smf([...gs([0x40, 0x26, 0x06, 0x0a], { checksum: 0x33 }), ...NOTES]));
  assert.equal(changed, 1);
  const out = bytes(buffer);
  const i = find(out, [0x40, 0x26, 0x06]);
  assert.deepEqual(out.slice(i, i + 5), [0x40, 0x26, 0x06, 64, gsSum([0x40, 0x26, 0x06, 64])]);
});

test("nothing to fix → the SAME buffer back, changed 0", () => {
  for (const events of [
    [...NOTES],
    [...gs([0x40, 0x00, 0x7f, 0x00]), ...NOTES],                         // GS reset
    [0x00, 0xf0, 0x05, 0x7e, 0x7f, 0x09, 0x01, 0xf7, ...NOTES],          // GM on (a universal SysEx, not GS)
  ]) {
    const src = smf(events);
    const r = fixGsSysex(src);
    assert.equal(r.changed, 0);
    assert.equal(r.buffer, src);
  }
});

test("the same bytes inside a lyric, or after the last track (a trailer), are never touched", () => {
  // Starts with a zero delta, so a walker that stepped INTO the lyric would read a real SysEx event.
  const look = [0x00, 0xf0, 0x0a, 0x41, 0x10, 0x42, 0x12, 0x40, 0x26, 0x06, 0x0a, 0x0a, 0xf7];
  const lyric = [0x00, 0xff, 0x05, ...vlq(look.length), ...look];
  // A non-track chunk with a proper length (some files carry one): walked as a track, it would match.
  const chunk = [0x58, 0x46, 0x49, 0x48, 0, 0, 0, look.length, ...look];
  const src = smf([...lyric, ...NOTES], chunk);
  const r = fixGsSysex(src);
  assert.equal(r.changed, 0);
  assert.equal(r.buffer, src);
});

test("files it cannot walk come back as they are; a broken track keeps fixes made before the break", () => {
  for (const junk of [new ArrayBuffer(0), new Uint8Array([1, 2, 3]).buffer, new Uint8Array(40).buffer]) {
    const r = fixGsSysex(junk);
    assert.equal(r.buffer, junk);
    assert.equal(r.changed, 0);
  }
  // A data byte with no running status ends the walk of that track; the earlier fix stays.
  const src = smf([...gs([0x40, 0x26, 0x06, 0x0a]), 0x00, 0x3c, 0x40, ...gs([0x40, 0x27, 0x06, 0x0a])]);
  const r = fixGsSysex(src);
  assert.equal(r.changed, 1);
  // A file cut short inside a SysEx event is left alone from that event on.
  const cut = bytes(smf([...gs([0x40, 0x26, 0x06, 0x0a]), ...NOTES])).slice(0, 30);
  assert.equal(fixGsSysex(new Uint8Array(cut).buffer).changed, 0);
});
