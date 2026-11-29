/*
 * gs-sysex-fix.js — corrects the one GS part setting the vendored SpessaSynth misreads,
 * on a copy of the song, before the sequencer sees it. Pure: no DOM, no Web Audio.
 *
 * THE BUG (spessasynth_core 4.0.18, also in the worklet build). A GS controller message
 *
 *   F0 41 <dev> 42 12  40 <2p> <s z> <value> <checksum> F7
 *
 * says how part p answers controller s (0 mod wheel, 1 bend, 2 channel aftertouch, 3 poly
 * aftertouch). For z = 6 (LFO1 TVA depth) and z = A (LFO2 TVA depth) GS defines the value as
 * UNSIGNED, 0–127 = 0–100 % amplitude depth (default 0). The engine reads both as SIGNED around 64:
 * 960 × (value − 64) / 64 cB. So "10" (a touch of tremolo) becomes −810 cB, and with the mod wheel
 * at 80 that part swings by about ±51 dB, chopping the note on and off. Pitch and filter depths
 * (z = 4, 5, 8, 9) already use the unsigned reading and are left alone.
 *
 * THE FIX. Rewrite the value into the engine's own signed encoding so it produces the depth GS
 * means: a d % amplitude dip is a −20·log10(1 − d) dB swing, i.e. ±(−100·log10(1 − d)) cB around
 * the note, since the engine applies the LFO as ±depth. Capped at a 30 dB swing: the engine scales
 * that depth in dB, linearly with the controller, while GS scales the percentage, so past ~30 dB
 * a half-raised wheel would already cut the note to silence. The checksum is rewritten to match.
 * `src/vendor/` stays verbatim (see its README); this is the app's side of the fence.
 */

/** GS sub-address low nibble → the depths the engine reads signed. */
const TVA_DEPTH_ADDRESSES = new Set([0x06, 0x0a]);
/** Largest swing we hand the engine, peak to trough (see the header). */
export const MAX_TREMOLO_SWING_DB = 30;
/** The engine's full scale for this setting: (byte − 64) / 64 × 960 cB. */
const ENGINE_FULL_SCALE_CB = 960;

/**
 * Pure: a GS TVA depth byte (0–127 = 0–100 %) → the byte that makes the engine produce that depth.
 * Always 64–127; 64 is "no tremolo".
 */
export function gsTvaDepthToEngine(value) {
  const d = Math.min(Math.max(value, 0), 127) / 127;
  const swingDb = d >= 1 ? Infinity : -20 * Math.log10(1 - d);
  const halfSwingCb = (Math.min(swingDb, MAX_TREMOLO_SWING_DB) * 10) / 2;
  return Math.min(127, 64 + Math.round((halfSwingCb * 64) / ENGINE_FULL_SCALE_CB));
}

/** Read a MIDI variable-length quantity; returns [value, nextIndex] or null past `end`. */
function readVlq(u8, i, end) {
  let v = 0;
  for (let n = 0; n < 4; n++) {
    if (i >= end) return null;
    const b = u8[i++];
    v = (v << 7) | (b & 0x7f);
    if (!(b & 0x80)) return [v, i];
  }
  return null;
}

/**
 * If the SysEx body at u8[start, start+len) (bytes after F0) is a GS TVA-depth message the
 * engine would misread, return the index of its value byte; else -1. Matches the engine's own
 * test (any device id, model 42, DT1, address 40 2x / 40 6x, sources 0–3), not a stricter one:
 * the engine ignores the checksum, so a message with a bad one is still corrected.
 */
function tvaDepthValueIndex(u8, start, len) {
  if (len < 9) return -1;
  const a = (k) => u8[start + k];
  if (a(0) !== 0x41 || a(2) !== 0x42 || a(3) !== 0x12 || a(4) !== 0x40) return -1;
  if ((a(5) & 0x10) !== 0 || (a(5) & 0x20) === 0) return -1;
  if (a(6) >> 4 > 3 || !TVA_DEPTH_ADDRESSES.has(a(6) & 0x0f)) return -1;
  return start + 7;
}

/** Rewrite the GS checksum over address+data (body[4] .. the byte before the checksum). */
function writeGsChecksum(u8, start, len) {
  const end = u8[start + len - 1] === 0xf7 ? start + len - 1 : start + len; // F7 is optional
  const cs = end - 1;
  if (cs <= start + 7) return;
  let sum = 0;
  for (let k = start + 4; k < cs; k++) sum += u8[k];
  u8[cs] = (128 - (sum % 128)) % 128;
}

/**
 * Pure: returns { buffer, changed } — `buffer` is the input untouched when nothing needed fixing
 * (changed 0), otherwise a corrected copy. Never throws: a file it cannot walk is returned as-is,
 * and a track it cannot finish walking keeps whatever it had already fixed.
 */
export function fixGsSysex(arrayBuffer) {
  try {
    return walk(arrayBuffer);
  } catch {
    return { buffer: arrayBuffer, changed: 0 };
  }
}

function walk(arrayBuffer) {
  const src = new Uint8Array(arrayBuffer);
  let out = null; // copy on first write; offsets are identical
  let changed = 0;
  const chunkLen = (p) => ((src[p + 4] << 24) | (src[p + 5] << 16) | (src[p + 6] << 8) | src[p + 7]) >>> 0;
  const tag = (p) => String.fromCharCode(src[p], src[p + 1], src[p + 2], src[p + 3]);

  if (src.length < 14 || tag(0) !== "MThd") return { buffer: arrayBuffer, changed: 0 };
  let p = 8 + chunkLen(0);
  while (p + 8 <= src.length) {
    const len = chunkLen(p);
    const body = p + 8;
    const end = Math.min(body + len, src.length);
    if (tag(p) === "MTrk") {
      let i = body;
      let running = 0;
      while (i < end) {
        const dt = readVlq(src, i, end);
        if (!dt) break;
        i = dt[1];
        if (i >= end) break;
        const st = src[i];
        if (st === 0xff) {                                   // meta: FF type len data
          const ml = readVlq(src, i + 2, end);
          if (!ml) break;
          i = ml[1] + ml[0];
          continue;
        }
        if (st === 0xf0 || st === 0xf7) {                     // SysEx: F0|F7 len data
          const sl = readVlq(src, i + 1, end);
          if (!sl || sl[1] + sl[0] > end) break;
          const [sLen, sStart] = sl;
          if (st === 0xf0) {
            const vi = tvaDepthValueIndex(src, sStart, sLen);
            if (vi >= 0) {
              const want = gsTvaDepthToEngine(src[vi]);
              if (want !== src[vi]) {
                out ??= new Uint8Array(src);
                out[vi] = want;
                writeGsChecksum(out, sStart, sLen);
                changed++;
              }
            }
          }
          i = sStart + sLen;
          continue;
        }
        if (st & 0x80) { running = st; i++; }
        else if (!running) break;                           // data byte with no running status
        const hi = running & 0xf0;
        i += hi === 0xc0 || hi === 0xd0 ? 1 : 2;
      }
    }
    if (len === 0 && tag(p) !== "MTrk") break;              // not a chunk stream any more (trailer)
    p = body + len;
  }
  return out ? { buffer: out.buffer, changed } : { buffer: arrayBuffer, changed: 0 };
}
