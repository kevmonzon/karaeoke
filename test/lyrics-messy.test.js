// Sidecar lyric parsers fed MESSY files: BOM, CRLF / lone CR, stray spaces, odd "-->" spacing,
// missing cue numbers, every fraction width, stacked and mid-line LRC stamps, [offset:±N].
// (lyrics-formats-edge.test.js holds the whitespace-separator and indented-line cases.)
import { test } from "node:test";
import assert from "node:assert/strict";

import { parseSrt, parseVtt, parseLrc, linesFromLyricFile } from "../src/js/lyrics-formats.js";

const texts = (r) => r.lines.map((l) => l.syllables.map((s) => s.text).join(""));
const starts = (r) => r.lines.map((l) => l.start);
const near = (a, b) => Math.abs(a - b) < 1e-9;
const assertStarts = (r, want) => {
  assert.equal(r.lines.length, want.length, JSON.stringify(starts(r)));
  want.forEach((w, i) => assert.ok(near(r.lines[i].start, w), `line ${i}: ${r.lines[i].start} != ${w}`));
};

// ---- BOM -------------------------------------------------------------------------------

test("a UTF-8 BOM at the start of the file does not hide the first line", () => {
  assert.deepEqual(texts(parseLrc("﻿[00:01.00]a\n[00:02.00]b")), ["a", "b"]);
  assert.deepEqual(texts(parseVtt("﻿WEBVTT\n\n00:01.000 --> 00:02.000\nA\n")), ["A"]);
  assert.deepEqual(texts(parseSrt("﻿1\n00:00:01,000 --> 00:00:02,000\nA\n")), ["A"]);
});

test("a BOM before an [offset:] header still lets the offset apply", () => {
  assertStarts(parseLrc("﻿[offset:500]\n[00:01.00]a"), [1.5]);
});

// ---- line ends -------------------------------------------------------------------------

test("srt / vtt: lone CR line ends split rows and cues", () => {
  const srt = "1\r00:00:01,000 --> 00:00:02,000\rA\r\r2\r00:00:03,000 --> 00:00:04,000\rB\r";
  assert.deepEqual(texts(parseSrt(srt)), ["A", "B"]);
  const vtt = "WEBVTT\r\r00:01.000 --> 00:02.000\rA\r\r00:03.000 --> 00:04.000\rB";
  assert.deepEqual(texts(parseVtt(vtt)), ["A", "B"]);
});

test("srt: mixed CRLF, LF and CR in one file", () => {
  const srt = "1\r\n00:00:01,000 --> 00:00:02,000\nA\r\r2\n00:00:03,000 --> 00:00:04,000\r\nB\n\r\n3\r00:00:05,000 --> 00:00:06,000\nC";
  assert.deepEqual(texts(parseSrt(srt)), ["A", "B", "C"]);
});

test("lrc: CRLF, CR and LF mixed", () => {
  assert.deepEqual(texts(parseLrc("[00:01.00]a\r[00:02.00]b\r\n[00:03.00]c\n[00:04.00]d")), ["a", "b", "c", "d"]);
});

test("lrc: CRLF leaves no stray carriage return in the words", () => {
  const r = parseLrc("[00:01.00]a b\r\n[00:02.00]c <00:02.50>d\r\n");
  for (const l of r.lines) for (const s of l.syllables) assert.ok(!/[\r\n]/.test(s.text), JSON.stringify(s.text));
});

// ---- spaces, tabs, cue shape -----------------------------------------------------------

test("vtt / srt: trailing spaces on every row", () => {
  const vtt = "WEBVTT  \n  \n00:01.000 --> 00:02.000   \nA  \n\n00:03.000 --> 00:04.000\t\nB \t \n";
  assert.deepEqual(texts(parseVtt(vtt)), ["A", "B"]);
  const srt = "1  \n00:00:01,000 --> 00:00:02,000  \nA  \n\n2 \n00:00:03,000 --> 00:00:04,000\nB\n";
  assert.deepEqual(texts(parseSrt(srt)), ["A", "B"]);
});

test("cues without numbers or ids", () => {
  const srt = "00:00:01,000 --> 00:00:02,000\nA\n\n00:00:03,000 --> 00:00:04,000\nB";
  assert.deepEqual(texts(parseSrt(srt)), ["A", "B"]);
  const vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nA\n\n00:03.000 --> 00:04.000\nB";
  assert.deepEqual(texts(parseVtt(vtt)), ["A", "B"]);
});

test("cues with non-numeric ids; a NOTE block mentioning --> is not a cue", () => {
  const vtt = "WEBVTT\n\nNOTE a --> b\n\nintro\n00:03.000 --> 00:04.000\n<c.hi>C</c>\n";
  const r = parseVtt(vtt);
  assert.deepEqual(texts(r), ["C"]);
  assertStarts(r, [3]);
});

test("'-->' with no spaces, many spaces, or tabs", () => {
  const srt = "00:00:01,000-->00:00:02,000\nA\n\n00:00:03,000   -->   00:00:04,000\nB\n\n00:00:05,000\t-->\t00:00:06,000\nC\n\n00:00:07,000 -->00:00:08,000\nD";
  const r = parseSrt(srt);
  assert.deepEqual(texts(r), ["A", "B", "C", "D"]);
  assertStarts(r, [1, 3, 5, 7]);
});

test("vtt: cue settings after the end time, and a leading-space start, are ignored", () => {
  const r = parseVtt("WEBVTT\n\n00:01.000 --> 00:02.000 align:start line:90%  \nA\n\n 00:03.000 --> 00:04.000\nB");
  assert.deepEqual(texts(r), ["A", "B"]);
  assertStarts(r, [1, 3]);
});

test("a cue with a bad timestamp is skipped, the rest survive", () => {
  const srt = "1\nxx:yy --> 00:00:02,000\nBAD\n\n2\n00:00:03,000 --> 00:00:04,000\nOK\n";
  assert.deepEqual(texts(parseSrt(srt)), ["OK"]);
});

test("a cue with no text is dropped", () => {
  const srt = "1\n00:00:01,000 --> 00:00:02,000\n\n2\n00:00:03,000 --> 00:00:04,000\nB\n";
  assert.deepEqual(texts(parseSrt(srt)), ["B"]);
});

test("a blank line inside a cue ends it: the text after it is not a cue and is dropped", () => {
  const vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nA\n\nB\n\n00:03.000 --> 00:04.000\nC";
  assert.deepEqual(texts(parseVtt(vtt)), ["A", "C"]);
});

test("cues given out of order come back sorted by start", () => {
  const srt = "1\n00:00:05,000 --> 00:00:06,000\nlate\n\n2\n00:00:01,000 --> 00:00:02,000\nearly\n";
  assert.deepEqual(texts(parseSrt(srt)), ["early", "late"]);
});

test("styling tags are stripped, multi-row cue text is joined with a space", () => {
  const vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\n<i>one</i>\n<b>two</b>\n";
  assert.deepEqual(texts(parseVtt(vtt)), ["one two"]);
});

// ---- fraction widths -------------------------------------------------------------------

test("srt: 1, 2 and 3 digit fractions, and none", () => {
  const srt = "00:00:01,5 --> 00:00:02\nA\n\n00:00:03,25 --> 00:00:04\nB\n\n00:00:05,125 --> 00:00:06\nC\n\n00:00:07 --> 00:00:08\nD";
  assertStarts(parseSrt(srt), [1.5, 3.25, 5.125, 7]);
});

test("vtt: 1, 2 and 3 digit fractions, a dot or a comma, and an hours field", () => {
  const vtt = "WEBVTT\n\n00:01.5 --> 00:02\nA\n\n00:03.25 --> 00:04\nB\n\n00:05,125 --> 00:06\nC\n\n01:00:07.5 --> 01:00:08\nD";
  assertStarts(parseVtt(vtt), [1.5, 3.25, 5.125, 3607.5]);
});

test("lrc: 1, 2 and 3 digit fractions, none, and a colon before the fraction", () => {
  const r = parseLrc("[00:01.5]a\n[00:02.25]b\n[00:03.125]c\n[00:04]d\n[00:05:50]e\n[10:00.00]f");
  assert.deepEqual(texts(r), ["a", "b", "c", "d", "e", "f"]);
  assertStarts(r, [1.5, 2.25, 3.125, 4, 5.5, 600]);
});

// ---- several stamps, word stamps -------------------------------------------------------

test("lrc: stacked stamps repeat the line, and the result is sorted", () => {
  const r = parseLrc("[00:10.00][00:05.00]chorus\n[00:07.50]verse\n");
  assert.deepEqual(texts(r), ["chorus", "verse", "chorus"]);
  assertStarts(r, [5, 7.5, 10]);
});

test("lrc: stacked stamps with spaces or indentation before the first", () => {
  const r = parseLrc("   [00:03.00][00:01.00]hey\n");
  assertStarts(r, [1, 3]);
});

test("lrc: a stack of stamps over an enhanced line carries the word times on each copy", () => {
  const r = parseLrc("[00:01.00][00:11.00]a <00:01.50>b\n");
  assert.equal(r.lines.length, 2);
  assert.deepEqual(r.lines[0].syllables.map((s) => s.text), ["a ", "b"]);
  assert.ok(near(r.lines[0].syllables[1].time, 1.5));
  assert.ok(near(r.lines[1].start, 11));
});

test("lrc: a line stamp after the first word is text, not a new line", () => {
  const r = parseLrc("[00:01.00]hello [00:02.00]world\n");
  assert.equal(r.lines.length, 1);
  assert.equal(texts(r)[0], "hello [00:02.00]world");
});

test("lrc: word stamps give one syllable per word, times at the stamps", () => {
  const r = parseLrc("[00:01.00]one <00:01.50>two <00:02.25>three\n");
  assert.deepEqual(r.lines[0].syllables.map((s) => s.text), ["one ", "two ", "three"]);
  assert.deepEqual(r.lines[0].syllables.map((s) => s.time), [1, 1.5, 2.25]);
  assert.ok(near(r.lines[0].end, 2.25));
});

test("lrc: a word stamp straight after the line stamp adds no empty syllable", () => {
  const r = parseLrc("[00:01.00]<00:01.00>one <00:01.50>two\n");
  assert.deepEqual(r.lines[0].syllables.map((s) => s.text), ["one ", "two"]);
});

test("lrc: metadata, blank, whitespace-only and stamp-only lines are skipped", () => {
  const r = parseLrc("[ti:Title]\n[ar:Artist]\n\n   \n[00:01.00]\n[00:02.00]   \n[00:03.00]  real  \n");
  assert.deepEqual(texts(r), ["real"]);
});

test("lrc: a line with a four-digit fraction is not a stamped line", () => {
  assert.deepEqual(texts(parseLrc("[00:01.1234]nope\n[00:02.00]yes")), ["yes"]);
});

// ---- offset ----------------------------------------------------------------------------

test("lrc: [offset:+N], [offset:N] and [offset:-N]", () => {
  const plus = parseLrc("[offset:+500]\n[00:10.00]a");
  const bare = parseLrc("[offset:500]\n[00:10.00]a");
  const minus = parseLrc("[offset:-500]\n[00:10.00]a");
  assert.ok(near(plus.lines[0].start, bare.lines[0].start));
  assert.ok(!near(minus.lines[0].start, plus.lines[0].start));
  // symmetric around the unshifted time, whichever way the sign is read
  assert.ok(near(plus.lines[0].start - 10, 10 - minus.lines[0].start));
  assert.ok(near(Math.abs(plus.lines[0].start - 10), 0.5));
});

test("lrc: the offset moves every word stamp by the same amount as the line", () => {
  const base = parseLrc("[00:10.00]a <00:11.00>b");
  const shifted = parseLrc("[offset:-250]\n[00:10.00]a <00:11.00>b");
  const d = shifted.lines[0].start - base.lines[0].start;
  assert.ok(near(Math.abs(d), 0.25));
  assert.ok(near(shifted.lines[0].syllables[1].time - base.lines[0].syllables[1].time, d));
});

test("lrc: an offset that would go negative clamps times at 0", () => {
  const dir = parseLrc("[offset:+9000]\n[00:01.00]a").lines[0].start;
  const big = dir > 1 ? "-9000" : "+9000"; // pick the sign that moves earlier, whichever way it is read
  const r = parseLrc(`[offset:${big}]\n[00:01.00]a\n[00:00.50]b`);
  assert.deepEqual(starts(r), [0, 0]);
});

test("lrc: spaces and case inside the offset tag", () => {
  assert.ok(near(parseLrc("[OFFSET: -500 ]\n[00:10.00]a").lines[0].start,
                 parseLrc("[offset:-500]\n[00:10.00]a").lines[0].start));
});

test("lrc: no offset tag means no shift", () => {
  assertStarts(parseLrc("[00:10.00]a"), [10]);
});

// ---- dispatch --------------------------------------------------------------------------

test("linesFromLyricFile: the same messy text through the extension dispatch", () => {
  assert.deepEqual(texts(linesFromLyricFile(".LRC", "﻿[00:01.00]a\r\n")), ["a"]);
  assert.deepEqual(texts(linesFromLyricFile("srt", "1\r\n00:00:01,000-->00:00:02,000\r\nA\r\n \r\n")), ["A"]);
  const t = linesFromLyricFile("txt", "﻿ one \r\n\r\n two\r");
  assert.equal(t.synced, false);
  assert.deepEqual(texts(t), ["one", "two"]);
});
