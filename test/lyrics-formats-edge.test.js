// Sidecar lyric parsers, edge cases: whitespace-only separator lines in .srt / .vtt, and an
// indented .lrc line.
import { test } from "node:test";
import assert from "node:assert/strict";

import { parseSrt, parseVtt, parseLrc } from "../src/js/lyrics-formats.js";

const texts = (r) => r.lines.map((l) => l.syllables.map((s) => s.text).join(""));

test("srt: a separator line holding a space still ends the cue", () => {
  const srt = "1\r\n00:00:01,000 --> 00:00:02,000\r\nHi\r\n \r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nYo\r\n \r\n3\r\n00:00:05,000 --> 00:00:06,000\r\nBye\r\n";
  assert.deepEqual(texts(parseSrt(srt)), ["Hi", "Yo", "Bye"]);
});

test("srt: tabs, several blank lines and plain blank lines all separate cues", () => {
  const srt = "1\n00:00:01,000 --> 00:00:02,000\nA\n\t\n \t \n\n2\n00:00:03,000 --> 00:00:04,000\nB\n\n3\n00:00:05,000 --> 00:00:06,000\nC";
  assert.deepEqual(texts(parseSrt(srt)), ["A", "B", "C"]);
});

test("srt: a cue's own lines are still joined (no blank line inside)", () => {
  const srt = "1\n00:00:01,000 --> 00:00:02,000\nline one\n line two\n";
  assert.deepEqual(texts(parseSrt(srt)), ["line one line two"]);
});

test("vtt: a separator line holding a space still ends the cue", () => {
  const vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nA\n \n00:03.000 --> 00:04.000\nB\n";
  assert.deepEqual(texts(parseVtt(vtt)), ["A", "B"]);
});

test("lrc: a line indented before its stamp is kept", () => {
  const lrc = "[00:01.00]one\n  [00:02.00]two\n\t[00:03.00]three\n[00:04.00]four\n";
  assert.deepEqual(texts(parseLrc(lrc)).map((t) => t.trim()), ["one", "two", "three", "four"]);
});

test("lrc: an indented offset line is read, a mid-line stamp stays text", () => {
  const r = parseLrc("  [offset:500]\n[00:01.00]a [00:02.00] b\n");
  assert.equal(r.lines.length, 1);
  assert.ok(Math.abs(r.lines[0].start - 1.5) < 1e-9);
  assert.match(texts(r)[0], /\[00:02\.00\]/);
});
