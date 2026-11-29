/*
 * unit.test.js — a small set of tests for the pure functions (no browser needed).
 * Run with:  node --test    (or  npm test)
 *
 * Covers the logic most worth locking in: melody/key detection, pitch snapping,
 * the SMF parser, and the catalog URL builder. Rendering/audio classes (PitchGuide,
 * AudioEngine, MicEngine, LyricsEngine) need the DOM/Web Audio and aren't tested here.
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { snapNote, detectKey, keyName, extractMelody } from "../src/js/melody.js";
import { parseMidi, makeTickToSeconds, buildLines, buildLyrics } from "../src/js/lyrics.js";
import {
  STAGE, makeBeatAt, prepareStageLines, buildCountdowns, countdownAt, makeStagePlan, pageAt,
  wipeWidth, wrapRows, alignX, animFrame, easeInOut, stageBaseline, STAGE_POSITIONS,
} from "../src/js/lyric-pager.js";
import { detectChords, chordLabel, simplifySuffix, diatonicThird, simplifiedSuffix } from "../src/js/chords.js";
import { Catalog } from "../src/js/catalog.js";
import { channelInfo } from "../src/js/midi-mixer.js";
import { matchesQuery } from "../src/js/settings-ui.js";
import { pickRemoteBaseUrl, clampRemoteSetting, REMOTE_SETTABLE_PATHS } from "../src/js/remote-host.js";
import { parseLrc, parseVtt, parseSrt, parsePlainText, linesFromLyricFile, distributeLineTimes } from "../src/js/lyrics-formats.js";
import { syncClock, clockTime, SNAP_SEC } from "../src/js/sync-clock.js";
import { fairInsertIndex, countBy, queueEta, formatEta, DEFAULT_SONG_SEC } from "../src/js/queue-order.js";
import { yinPitch, MAX_HZ } from "../src/js/pitch-yin.js";
import { MediaEngineBase } from "../src/js/media-engine.js";
import { jsonStore, collectAppData, restoreAppData, clearAppData, listAppKeys, APP_PREFIX } from "../src/js/store.js";
import {
  foldSemitones, pitchCredit, markGolden, curveScore, scoreBand, Scorer,
} from "../src/js/scoring.js";
import { REACTIONS, createReactions } from "../src/js/reactions.js";
import { createDurationHints, DURATIONS_KEY } from "../src/js/duration-hints.js";
import { createScorePresentation, bonusBand, SCORES_KEY } from "../src/js/score-presentation.js";
import { createQueue, queueItemMatches } from "../src/js/queue.js";
import { createSession, SESSION_KEY } from "../src/js/session.js";
import { createLibraryView, mergeSearchRows, emptyHint, EMPTY_LIBRARY, FAVORITES_KEY, YOUTUBE_KEY } from "../src/js/library-view.js";
import { createRemoteGlue, REMOTE_SETTABLE, HOST_ROOM_KEY } from "../src/js/remote-glue.js";
import { resolveSongRef } from "../src/js/catalog.js";
import { readFileSync } from "node:fs";
import { SAMPLE_SONGBOOKS } from "./sample-songbooks.js";

// --- snapNote ---------------------------------------------------------------
test("snapNote: chromatic rounds to the nearest semitone", () => {
  assert.equal(snapNote(60.4, { mode: "chromatic" }), 60);
  assert.equal(snapNote(60.7, { mode: "chromatic" }), 61);
});

test("snapNote: scale snaps into the key", () => {
  assert.equal(snapNote(61.3, { mode: "scale", key: 0, scale: "major" }), 62); // C#→D in C major
  assert.equal(snapNote(60.2, { mode: "scale", key: 0, scale: "major" }), 60); // C stays
});

test("snapNote: melody snaps to the nearest octave of the target pitch class", () => {
  assert.equal(snapNote(69.2, { mode: "melody", targetMidi: 72 }), 72); // pulled toward C
  assert.equal(snapNote(69.2, { mode: "melody", targetMidi: null }), 69.2); // no target → untouched
});

// --- keyName ----------------------------------------------------------------
test("keyName: full and short forms", () => {
  assert.equal(keyName(2, "major"), "D major");
  assert.equal(keyName(9, "minor", true), "A min");
});

// --- detectKey --------------------------------------------------------------
test("detectKey: trusts an explicit (non-default) key signature", () => {
  const k = detectKey({ keySig: { sf: 2, mi: 0 }, noteEvents: [] }); // 2 sharps, major = D
  assert.equal(k.keyPc, 2);
  assert.equal(k.mode, "major");
  assert.equal(k.source, "metadata");
});

test("detectKey: falls back to histogram analysis without a meta", () => {
  const notes = [];
  let tick = 0;
  const cmaj = [60, 62, 64, 65, 67, 69, 71, 72];
  for (const n of cmaj) {
    notes.push({ tick, chan: 0, note: n, on: true });
    notes.push({ tick: tick + 480, chan: 0, note: n, on: false });
    tick += 480;
  }
  for (let i = 0; i < 6; i++) { // extra tonic weight
    notes.push({ tick, chan: 0, note: 60, on: true });
    notes.push({ tick: tick + 480, chan: 0, note: 60, on: false });
    tick += 480;
  }
  const k = detectKey({ keySig: null, noteEvents: notes });
  assert.equal(k.source, "analysis");
  assert.ok(k.confidence > 0.5, `confidence ${k.confidence} should be > 0.5`);
});

// --- extractMelody ----------------------------------------------------------
test("extractMelody: picks the named, monophonic melody track", () => {
  const noteEvents = [];
  for (let i = 0; i < 24; i++) { // accompaniment on ch0/track0, low notes
    noteEvents.push({ tick: i * 240, track: 0, chan: 0, note: 48, on: true });
    noteEvents.push({ tick: i * 240 + 240, track: 0, chan: 0, note: 48, on: false });
  }
  for (let i = 0; i < 24; i++) { // melody on ch1/track1, vocal range, mono
    const n = 64 + (i % 5);
    noteEvents.push({ tick: i * 240, track: 1, chan: 1, note: n, on: true });
    noteEvents.push({ tick: i * 240 + 200, track: 1, chan: 1, note: n, on: false });
  }
  const parsed = { noteEvents, trackNames: ["Accomp", "Melody"], lyricEvents: [] };
  const mel = extractMelody(parsed, (t) => t / 480, -1);
  assert.equal(mel.hasMelody, true);
  assert.equal(mel.channel, 1);
});

// --- parseMidi --------------------------------------------------------------
test("parseMidi: reads ppqn, tempo, a lyric, and a note", () => {
  const p = parseMidi(buildMinimalMidi());
  assert.equal(p.ppqn, 480);
  assert.ok(p.tempoMap.length >= 1);
  assert.equal(p.lyricEvents.length, 1);
  assert.equal(p.lyricEvents[0].text, "la");
  assert.ok(p.noteEvents.some((e) => e.on && e.note === 60));
});

test("makeTickToSeconds: tick 0 → 0, later ticks advance", () => {
  const p = parseMidi(buildMinimalMidi());
  const t2s = makeTickToSeconds(p);
  assert.equal(t2s(0), 0);
  assert.ok(t2s(480) > 0);
});

// --- parseMidi: program change ----------------------------------------------
test("parseMidi: records the first program change per channel", () => {
  const p = parseMidi(buildProgramMidi());
  assert.equal(p.programByChannel[0], 40); // ch0: first program (40) wins over a later 41
  assert.equal(p.programByChannel[9], 24); // ch9 program captured independently
  assert.equal(p.programByChannel[1], null); // untouched channel stays null
});

// --- channelInfo (MIDI mixer) -----------------------------------------------
test("channelInfo: flags active channels, tags drums, names by GM family", () => {
  const parsed = {
    noteEvents: [
      { on: true, chan: 0 }, { on: true, chan: 0 }, { on: false, chan: 0 },
      { on: true, chan: 9 },
    ],
    programByChannel: [24, null, null, null, null, null, null, null, null, null,
                       null, null, null, null, null, null], // ch0 → Guitar family
  };
  const info = channelInfo(parsed);
  assert.equal(info.length, 16);
  assert.equal(info[0].active, true);
  assert.equal(info[0].noteCount, 2);      // note-offs don't count
  assert.equal(info[0].name, "Guitar");    // program 24 >> 3 = family 3
  assert.equal(info[9].active, true);
  assert.equal(info[9].name, "Drums");     // channel 9 is always percussion
  assert.equal(info[5].active, false);     // no notes
  assert.equal(info[5].name, "Ch 6");      // no program → 1-based fallback label
});

test("channelInfo: tolerates a parsed object with no note/program data", () => {
  const info = channelInfo({});
  assert.equal(info.length, 16);
  assert.ok(info.every((c) => c.active === false));
});

// --- matchesQuery (settings search) -----------------------------------------
test("matchesQuery: empty query matches everything", () => {
  assert.equal(matchesQuery("Reverb mix Microphone", ""), true);
  assert.equal(matchesQuery("anything", "   "), true);
});

test("matchesQuery: case-insensitive substring hit on label and section", () => {
  const text = "Reverb mix Microphone & voice effect hall space";
  assert.equal(matchesQuery(text, "reverb"), true);   // label
  assert.equal(matchesQuery(text, "MICRO"), true);    // section, partial + case-fold
  assert.equal(matchesQuery(text, "hall"), true);     // keyword synonym
});

test("matchesQuery: all tokens must be present (AND), else miss", () => {
  const text = "Offset Lyrics latency delay sync";
  assert.equal(matchesQuery(text, "offset latency"), true);   // both present
  assert.equal(matchesQuery(text, "offset reverb"), false);   // second token absent
  assert.equal(matchesQuery(text, "zzz"), false);
});

// --- Catalog.fileUrl --------------------------------------------------------
test("Catalog.fileUrl: percent-encodes each path segment", () => {
  assert.equal(Catalog.fileUrl({ file: "song/1 - A & B.mid" }), "/song/1%20-%20A%20%26%20B.mid");
  assert.equal(Catalog.fileUrl({ file: null }), null);
});

test("Catalog.fileUrl: a video's song/ path encodes the same way", () => {
  assert.equal(
    Catalog.fileUrl({ file: "song/9001 - A - B - International - VIDEO.mp4" }),
    "/song/9001%20-%20A%20-%20B%20-%20International%20-%20VIDEO.mp4",
  );
});

// --- Catalog.load (song-catalog.json, stable ids) ---------------------------
// Stub global fetch so load() can be exercised without a server.
// The catalogue as data/song-catalog.json holds it (song packs M5): one "files" entry per record,
// in the order given (kind from `type`, filename = the base name of `file`).
function songCatalog(...lists) {
  const files = lists.flat().map((r, i) => ({
    kind: String(r.type || "MIDI").toLowerCase(), filename: r.file.split("/").pop(),
    ...(r.lyrics ? { lyrics: r.lyrics.split("/").pop() } : {}),
    from: 0, rev: `r${i}`, code: r.code === "" ? null : r.code, name: r.name,
    artistName: r.artistName ?? "", langName: r.langName ?? "",
    ...("source" in r ? { source: r.source } : {}), song: null,
  }));
  return { format: 1, built: "2026-11-29T12:00:00+08:00", phase: 1, sources: [], songbooks: { books: SAMPLE_SONGBOOKS }, files,
           songs: null, artists: null, notices: [] };
}
function stubFetch(map) {
  const prev = global.fetch;
  global.fetch = async (url) => {
    const key = String(url);
    if (key in map) return { ok: true, json: async () => map[key] };
    return { ok: false, status: 404, json: async () => [] };
  };
  return () => { global.fetch = prev; };
}

test("Catalog.load: MIDI + video files, tagged kind/id (collision-safe)", async () => {
  const restore = stubFetch({
    "/song-catalog.json": songCatalog([
      { code: 1, name: "A", artistName: "X", langName: "OPM", type: "MIDI", file: "song/1.mid" },
      { code: 1, name: "V", artistName: "Y", langName: "Intl", type: "VIDEO", file: "song/1.mp4" },
    ]),
  });
  const c = new Catalog();
  const n = await c.load();
  restore();
  assert.equal(n, 2);
  assert.equal(c.getById("midi:1.mid").name, "A");
  assert.equal(c.getById("video:1.mp4").name, "V");
  assert.equal(c.getById("midi:1.mid").kind, "midi");
  assert.equal(c.getById("video:1.mp4").kind, "video");
  assert.equal(c.get(1).kind, "midi"); // first match wins on a shared code
});

test("Catalog.load: blank-code videos get distinct file-based ids (no clobber)", async () => {
  const restore = stubFetch({
    "/song-catalog.json": songCatalog([
      { code: "", name: "Clip A", artistName: "", langName: "", type: "VIDEO", file: "song/Clip A.mp4" },
      { code: "", name: "Clip B", artistName: "", langName: "", type: "VIDEO", file: "song/Clip B.mp4" },
    ]),
  });
  const c = new Catalog();
  const n = await c.load();
  restore();
  assert.equal(n, 2);
  assert.equal(c.getById("video:Clip A.mp4").name, "Clip A");
  assert.equal(c.getById("video:Clip B.mp4").name, "Clip B");
  assert.notEqual(c.songs[0].id, c.songs[1].id); // distinct despite both blank codes
  assert.equal(c.get(""), undefined); // blank codes aren't dialable
});

test("Catalog.load: songs that SHARE a dial code are all kept, with distinct ids", async () => {
  const restore = stubFetch({
    "/song-catalog.json": songCatalog([
      { code: 5, name: "A", type: "MIDI", file: "song/5 - X - A.mid" },
      { code: 5, name: "B", type: "MIDI", file: "song/5 - Y - B.mid" },
    ]),
  });
  const c = new Catalog();
  const n = await c.load();
  restore();
  assert.equal(n, 2);                            // BOTH kept — no drop on a shared code
  assert.equal(c.search("5").length, 2);         // both searchable by that code
  assert.equal(c.getById("midi:5 - X - A.mid").name, "A");   // ids are kind + filename (M5)
  assert.equal(c.getById("midi:5 - Y - B.mid").name, "B");   // so a shared code never collides
  assert.notEqual(c.songs[0].id, c.songs[1].id); // distinct → highlight/favorites/session work
  assert.equal(c.get(5).name, "A");              // numeric dial-search resolves to the first match
});

// --- Catalog.search (token-AND across fields + ranking) ---------------------
async function loadCatalog(songs) {
  const restore = stubFetch({ "/song-catalog.json": songCatalog(songs) });
  const c = new Catalog();
  await c.load();
  restore();
  return c;
}

test("Catalog.search: token-AND matches across fields, order-independent (beer itchyworms)", async () => {
  const c = await loadCatalog([
    { code: 10, name: "Beer", artistName: "The Itchyworms", langName: "OPM", type: "MIDI", file: "song/10.mid" },
    { code: 11, name: "Pariwara", artistName: "The Itchyworms", langName: "OPM", type: "MIDI", file: "song/11.mid" },
    { code: 12, name: "Beer Belly", artistName: "Someone Else", langName: "Intl", type: "MIDI", file: "song/12.mid" },
  ]);
  assert.equal(c.search("beer itchyworms").length, 1);          // spans title + artist
  assert.equal(c.search("beer itchyworms")[0].name, "Beer");
  assert.equal(c.search("itchyworms beer").length, 1);          // word order doesn't matter
  assert.equal(c.search("itchy beer")[0].name, "Beer");         // partial tokens
  assert.equal(c.search("itchyworms").length, 2);               // artist-only → both Itchyworms songs
  assert.equal(c.search("beer nomatch").length, 0);             // every token must hit
});

test("Catalog.search: ranks exact/prefix title above looser matches", async () => {
  const c = await loadCatalog([
    { code: 1, name: "Better Days", artistName: "X", type: "MIDI", file: "song/1.mid" },
    { code: 2, name: "Bet", artistName: "Y", type: "MIDI", file: "song/2.mid" },
    { code: 3, name: "You Bet Your Life", artistName: "Z", type: "MIDI", file: "song/3.mid" },
  ]);
  const r = c.search("bet");
  assert.equal(r.length, 3);          // all contain "bet"
  assert.equal(r[0].name, "Bet");     // exact title ranked first
});

test("Catalog.search: numeric query is a dial-code prefix; empty → all", async () => {
  const c = await loadCatalog([
    { code: 5, name: "Five", artistName: "A", type: "MIDI", file: "song/5.mid" },
    { code: 51, name: "FiftyOne", artistName: "B", type: "MIDI", file: "song/51.mid" },
  ]);
  assert.equal(c.search("5").length, 2);              // prefix 5 → 5 and 51
  assert.equal(c.search("51")[0].name, "FiftyOne");
  assert.equal(c.search("").length, 2);               // empty → all
});

test("Catalog.load: a library of one kind loads; a missing song catalog throws a 404", async () => {
  // (M5: the three catalogues, two of them optional, are one required document now.)
  let restore = stubFetch({
    "/song-catalog.json": songCatalog([{ code: 5, name: "Solo", type: "MIDI", file: "song/5.mid" }]),
  }); // no video or audio files
  const c = new Catalog();
  const n = await c.load();
  restore();
  assert.equal(n, 1);
  assert.equal(c.getById("midi:5.mid").id, "midi:5.mid");
  restore = stubFetch({}); // not built yet → 404
  await assert.rejects(c.load(), (e) => e.status === 404);
  restore();
  assert.equal(c.songs.length, 1, "a failed load keeps the songs it had");
});

// --- Catalog.makeYoutubeRecord + addExternal --------------------------------
test("Catalog.makeYoutubeRecord: builds a tagged youtube record from a search item", () => {
  const rec = Catalog.makeYoutubeRecord({ videoId: "abc123", title: "Song (Karaoke)", channelTitle: "Some Channel" });
  assert.equal(rec.kind, "youtube");
  assert.equal(rec.id, "youtube:abc123");
  assert.equal(rec.videoId, "abc123");
  assert.equal(rec.name, "Song (Karaoke)");
  assert.equal(rec.artistName, "Some Channel");
  assert.equal(rec.code, "");            // no dial code → excluded from numeric search / byCode
  assert.equal(rec.type, "YOUTUBE");
});

test("Catalog.makeYoutubeRecord: returns null without a videoId", () => {
  assert.equal(Catalog.makeYoutubeRecord({ title: "no id" }), null);
  assert.equal(Catalog.makeYoutubeRecord(null), null);
});

test("Catalog.addExternal: resolvable by id, but NOT in the browse list", () => {
  const c = new Catalog();
  const rec = Catalog.makeYoutubeRecord({ videoId: "xyz", title: "T", channelTitle: "C" });
  c.addExternal(rec);
  assert.equal(c.getById("youtube:xyz"), rec); // favorites/recent/queue can resolve it
  assert.equal(c.songs.length, 0);             // …but it never pollutes the default song list
  assert.equal(c.search("").length, 0);        // and it isn't returned by search
});

// ---------------------------------------------------------------------------
// A minimal, valid Standard MIDI File: format 0, 1 track, division 480, with a
// tempo, a lyric ("la"), and a C4 note.
function buildMinimalMidi() {
  const bytes = [];
  const str = (s) => { for (const c of s) bytes.push(c.charCodeAt(0)); };
  str("MThd"); bytes.push(0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xe0); // len6, fmt0, 1 trk, div 480

  const trk = [
    0x00, 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20, // tempo 500000
    0x00, 0xff, 0x05, 0x02, 0x6c, 0x61,       // lyric "la"
    0x00, 0x90, 0x3c, 0x64,                   // note on  C4 v100
    0x83, 0x60, 0x80, 0x3c, 0x00,             // +480: note off C4
    0x00, 0xff, 0x2f, 0x00,                   // end of track
  ];
  str("MTrk");
  const len = trk.length;
  bytes.push((len >> 24) & 255, (len >> 16) & 255, (len >> 8) & 255, len & 255);
  for (const b of trk) bytes.push(b);
  return new Uint8Array(bytes).buffer;
}

// A one-track MIDI with program changes on ch0 (twice) and ch9, plus a note on each.
function buildProgramMidi() {
  const bytes = [];
  const str = (s) => { for (const c of s) bytes.push(c.charCodeAt(0)); };
  str("MThd"); bytes.push(0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xe0); // fmt0, 1 trk, div 480

  const trk = [
    0x00, 0xc0, 0x28,             // program change ch0 → 40 (first — should win)
    0x00, 0xc9, 0x18,             // program change ch9 → 24
    0x00, 0xc0, 0x29,             // program change ch0 → 41 (ignored; first wins)
    0x00, 0x90, 0x3c, 0x64,       // note on  ch0
    0x00, 0x99, 0x24, 0x64,       // note on  ch9
    0x81, 0x00, 0x80, 0x3c, 0x00, // +128: note off ch0
    0x00, 0xff, 0x2f, 0x00,       // end of track
  ];
  str("MTrk");
  const len = trk.length;
  bytes.push((len >> 24) & 255, (len >> 16) & 255, (len >> 8) & 255, len & 255);
  for (const b of trk) bytes.push(b);
  return new Uint8Array(bytes).buffer;
}

// --- chords -----------------------------------------------------------------
// chordLabel: pitch-class → name, with live transpose (the Key control).
test("chordLabel: names roots in sharps and transposes", () => {
  assert.equal(chordLabel(0, ""), "C");
  assert.equal(chordLabel(2, "m"), "Dm");
  assert.equal(chordLabel(9, "7"), "A7");
  assert.equal(chordLabel(0, "", 2), "D");   // +2 semitones
  assert.equal(chordLabel(11, "", 1), "C");  // B +1 wraps to C
  assert.equal(chordLabel(2, "", -2), "C");  // D −2
});

// simplifySuffix: collapse extensions to the strummer's triad, keep minor.
test("simplifySuffix: 7/sus4/'' → '' ; m stays", () => {
  assert.equal(simplifySuffix("7"), "");
  assert.equal(simplifySuffix("sus4"), "");
  assert.equal(simplifySuffix(""), "");
  assert.equal(simplifySuffix("m"), "m");
});

// detectChords: block chords on one channel (harmony) + a monophonic line on
// another (the melody, which detection excludes) → the right roots come out.
function chordTestParsed() {
  const ppqn = 480, bar = ppqn * 4; // 4/4 → 1920 ticks/bar
  const noteEvents = [];
  const span = (chan, note, start, end) => {
    noteEvents.push({ tick: start, track: 0, chan, note, on: true });
    noteEvents.push({ tick: end, track: 0, chan, note, on: false });
  };
  // ch0 harmony: bar0 = C major (C4 E4 G4 + bass C2), bar1 = G major (G3 B3 D4 + bass G2)
  for (const n of [60, 64, 67, 36]) span(0, n, 0, bar);
  for (const n of [55, 59, 62, 43]) span(0, n, bar, bar * 2);
  // ch1 melody: 8 monophonic quarter notes (so extractMelody picks ch1, not the chords)
  const mel = [72, 74, 76, 77, 79, 77, 76, 74];
  mel.forEach((n, i) => span(1, n, i * ppqn, (i + 1) * ppqn));
  return {
    ppqn, isSmpte: false,
    tempoMap: [{ tick: 0, usPerQuarter: 500000 }],
    noteEvents, trackNames: [], keySig: null, timeSig: { num: 4, den: 4 },
  };
}

test("detectChords: recovers C then G from a two-bar harmony", () => {
  const { chords } = detectChords(chordTestParsed());
  assert.ok(chords.length >= 2, `expected ≥2 chords, got ${chords.length}`);
  assert.equal(chordLabel(chords[0].root, chords[0].suf), "C");
  assert.equal(chordLabel(chords[1].root, chords[1].suf), "G");
  // times are seconds, ascending (500000 µs/qn @ 480 ppqn → bar = 2.0 s)
  assert.ok(chords[1].time > chords[0].time);
});

test("detectChords: no notes → empty, no throw", () => {
  const { chords } = detectChords({
    ppqn: 480, isSmpte: false, tempoMap: [{ tick: 0, usPerQuarter: 500000 }],
    noteEvents: [], trackNames: [], keySig: null, timeSig: null,
  });
  assert.deepEqual(chords, []);
});

// diatonicThird: the third the key implies for a root.
test("diatonicThird: reads major/minor from the key set", () => {
  const D = new Set([2, 4, 6, 7, 9, 11, 1]); // D major {D E F# G A B C#}
  assert.equal(diatonicThird(9, D), "");   // A in D major → major (V)
  assert.equal(diatonicThird(4, D), "m");  // E in D major → minor (ii)
  assert.equal(diatonicThird(6, D), "m");  // F# in D major → minor (iii)
  assert.equal(diatonicThird(3, D), null); // D# is non-diatonic → unknown
});

// simplifiedSuffix: corrects a thirdless power chord via the key; else collapses.
test("simplifiedSuffix: power chord → diatonic triad (confident key)", () => {
  const D = new Set([2, 4, 6, 7, 9, 11, 1]);
  // a bare E power chord mis-labelled sus4, in confident D major → Em (the ii)
  assert.equal(simplifiedSuffix({ root: 4, suf: "sus4", powerless: true }, D, 0.95), "m");
  // a real minor chord (not powerless) keeps m — the faint-key path isn't taken
  assert.equal(simplifiedSuffix({ root: 4, suf: "m", powerless: false }, D, 0.95), "m");
  // low key confidence → no correction, plain collapse (7 → "")
  assert.equal(simplifiedSuffix({ root: 4, suf: "7", powerless: true }, D, 0.5), "");
});

// The default (faithful) chord list must be unaffected by the simplify machinery:
// detectChords still emits the same root/suf, now carrying a `powerless` flag + key set.
test("detectChords: still emits roots + now a key set / confidence", () => {
  const ppqn = 480, bar = ppqn * 4;
  const noteEvents = [];
  const span = (chan, note, s, e) => {
    noteEvents.push({ tick: s, track: 0, chan, note, on: true });
    noteEvents.push({ tick: e, track: 0, chan, note, on: false });
  };
  for (const n of [60, 64, 67, 36]) span(0, n, 0, bar);      // C major
  for (const n of [55, 59, 62, 43]) span(0, n, bar, bar * 2); // G major
  [72, 74, 76, 77, 79, 77, 76, 74].forEach((n, i) => span(1, n, i * ppqn, (i + 1) * ppqn));
  const r = detectChords({
    ppqn, isSmpte: false, tempoMap: [{ tick: 0, usPerQuarter: 500000 }],
    noteEvents, trackNames: [], keySig: null, timeSig: { num: 4, den: 4 },
  });
  assert.equal(chordLabel(r.chords[0].root, r.chords[0].suf), "C");
  assert.equal(chordLabel(r.chords[1].root, r.chords[1].suf), "G");
  assert.ok(r.keySet instanceof Set && r.keySet.size === 7); // a 7-note diatonic set
  assert.ok(r.keyConf > 0 && r.keyConf <= 1);
  assert.ok("powerless" in r.chords[0]); // flag present for the simplify path
});

// --- pickRemoteBaseUrl (phone-remote QR base URL) ---------------------------
test("pickRemoteBaseUrl: explicit override wins and is trimmed", () => {
  assert.equal(
    pickRemoteBaseUrl("https://karaoke.example.com/", "http://127.0.0.1:8080", "http://192.168.1.5:8080"),
    "https://karaoke.example.com");
});
test("pickRemoteBaseUrl: a non-loopback page origin is used (LAN IP / cloudflared)", () => {
  assert.equal(pickRemoteBaseUrl("", "http://192.168.1.20:8080", "http://192.168.1.5:8080"),
    "http://192.168.1.20:8080");
  assert.equal(pickRemoteBaseUrl("", "https://abc.trycloudflare.com", "http://192.168.1.5:8080"),
    "https://abc.trycloudflare.com");
});
test("pickRemoteBaseUrl: loopback page origin falls back to the server LAN URL", () => {
  assert.equal(pickRemoteBaseUrl("", "http://127.0.0.1:8080", "http://192.168.1.5:8080"),
    "http://192.168.1.5:8080");
  assert.equal(pickRemoteBaseUrl("", "http://localhost:8080", "http://10.0.0.2:8080"),
    "http://10.0.0.2:8080");
  assert.equal(pickRemoteBaseUrl("  ", "http://[::1]:8080", "http://10.0.0.2:8080"),
    "http://10.0.0.2:8080");
});
test("pickRemoteBaseUrl: loopback + no LAN URL yields empty string", () => {
  assert.equal(pickRemoteBaseUrl("", "http://localhost:8080", ""), "");
});

// --- clampRemoteSetting (a guest `setting` command's VALUE, not just its path) ------
// The phone UI clamps client-side; a raw POST from anything else on the LAN does not, and
// audio.volume goes straight to a GainNode. `undefined` is the reject sentinel because 0,
// false and -12 are all legitimate stored values.
test("clampRemoteSetting: clamps each path to its own range", () => {
  assert.equal(clampRemoteSetting("audio.volume", 1e6), 1);      // the deafen-the-room case (cap 100 %)
  assert.equal(clampRemoteSetting("audio.volume", -5), 0);
  assert.equal(clampRemoteSetting("audio.volume", 0.75), 0.75);  // in range → untouched
  assert.equal(clampRemoteSetting("audio.key", 999999999), 12);
  assert.equal(clampRemoteSetting("audio.key", -99), -12);
  assert.equal(clampRemoteSetting("audio.tempo", 40), 1.5);
  assert.equal(clampRemoteSetting("audio.tempo", 0.1), 0.5);
  assert.equal(clampRemoteSetting("lyrics.offsetMs", 99999), 2000);
  assert.equal(clampRemoteSetting("lyrics.offsetMs", -99999), -2000);
});
test("clampRemoteSetting: integer paths round, and legitimate zero/false survive", () => {
  assert.equal(clampRemoteSetting("audio.key", 3.7), 4);
  assert.equal(clampRemoteSetting("lyrics.offsetMs", -50.4), -50);
  assert.equal(clampRemoteSetting("audio.key", 0), 0);          // not rejected
  assert.equal(clampRemoteSetting("audio.volume", 0), 0);       // not rejected
  assert.equal(clampRemoteSetting("guide.vocal.mute", false), false);
  assert.equal(clampRemoteSetting("guide.vocal.mute", true), true);
});
test("clampRemoteSetting: rejects unknown paths and junk values with undefined", () => {
  assert.equal(clampRemoteSetting("mic.volume", 1), undefined);        // not allowlisted
  assert.equal(clampRemoteSetting("__proto__", 1), undefined);
  assert.equal(clampRemoteSetting("audio.volume", "loud"), undefined); // wrong type
  assert.equal(clampRemoteSetting("audio.volume", NaN), undefined);
  assert.equal(clampRemoteSetting("audio.volume", Infinity), undefined);
  assert.equal(clampRemoteSetting("audio.volume", null), undefined);
  assert.equal(clampRemoteSetting("guide.vocal.mute", "yes"), undefined); // bool path, string value
  assert.equal(clampRemoteSetting("guide.vocal.mute", 1), undefined);
});
test("clampRemoteSetting: every allowlisted path is actually validatable", () => {
  // Guards the allowlist and the range table against drifting apart — a path with no range
  // would silently become un-settable, a range with no path would be dead code.
  for (const p of REMOTE_SETTABLE_PATHS) {
    const v = clampRemoteSetting(p, p === "guide.vocal.mute" ? true : 0);
    assert.notEqual(v, undefined, `${p} should accept a legal value`);
  }
});

// --- Catalog.lyricsUrl (AUDIO sidecar) --------------------------------------
test("Catalog.lyricsUrl: percent-encodes the sidecar path; null when absent", () => {
  assert.equal(
    Catalog.lyricsUrl({ lyrics: "song/9700 - Adele - Hello.lrc" }),
    "/song/9700%20-%20Adele%20-%20Hello.lrc",
  );
  assert.equal(Catalog.lyricsUrl({ file: "song/x.mp3" }), null); // no lyrics field
  assert.equal(Catalog.lyricsUrl({ lyrics: null }), null);
});

// --- Catalog.load: audio files -----------------------------------------------
test("Catalog.load: audio files, tagged kind/id audio:<filename>, keep their lyrics", async () => {
  const restore = stubFetch({
    "/song-catalog.json": songCatalog([
      { code: 1, name: "M", type: "MIDI", file: "song/1.mid" },
      { code: 1, name: "A", type: "AUDIO", file: "song/1.mp3", lyrics: "song/1.lrc" },
    ]),
  });
  const c = new Catalog();
  const n = await c.load();
  restore();
  assert.equal(n, 2);
  assert.equal(c.getById("audio:1.mp3").kind, "audio");
  assert.equal(c.getById("audio:1.mp3").lyrics, "song/1.lrc");
  assert.equal(c.getById("midi:1.mid").name, "M");   // MIDI + AUDIO share code 1, distinct ids
  assert.equal(c.get(1).kind, "midi");           // MIDI still wins numeric lookup
});

// --- lyrics-formats: LRC ----------------------------------------------------
test("parseLrc: line timestamps become timed lines (synced)", () => {
  const { lines, synced } = parseLrc("[ti:x]\n[00:12.00]hello world\n[00:15.50]next line");
  assert.equal(synced, true);
  assert.equal(lines.length, 2);
  assert.equal(lines[0].start, 12);
  assert.equal(lines[0].syllables[0].text, "hello world");
  assert.equal(lines[1].start, 15.5);
});

test("parseLrc: enhanced <mm:ss.xx> word timing → per-word syllables", () => {
  const { lines } = parseLrc("[00:10.00]<00:10.00>I <00:10.50>was <00:11.00>here");
  assert.equal(lines[0].syllables.length, 3);
  assert.equal(lines[0].syllables[0].time, 10);
  assert.equal(lines[0].syllables[1].time, 10.5);
  assert.equal(lines[0].syllables[2].text, "here");
});

test("parseLrc: [offset] shifts every time exactly once", () => {
  const { lines } = parseLrc("[offset:+200]\n[00:12.00]hi");
  assert.equal(Math.round(lines[0].start * 1000), 12200);
  assert.equal(Math.round(lines[0].syllables[0].time * 1000), 12200);
});

test("parseLrc: one line, multiple timestamps → repeated lines", () => {
  const { lines } = parseLrc("[00:05.00][00:09.00]chorus");
  assert.equal(lines.length, 2);
  assert.deepEqual(lines.map((l) => l.start), [5, 9]);
});

// --- lyrics-formats: VTT / SRT ----------------------------------------------
test("parseVtt: cue start times, tags stripped", () => {
  const { lines, synced } = parseVtt("WEBVTT\n\n00:00:12.000 --> 00:00:15.000\nHello <b>there</b>");
  assert.equal(synced, true);
  assert.equal(lines.length, 1);
  assert.equal(lines[0].start, 12);
  assert.equal(lines[0].syllables[0].text, "Hello there");
});

test("parseSrt: comma-millis timing + mm:ss forms", () => {
  const { lines } = parseSrt("1\n00:00:12,000 --> 00:00:15,000\nline one\n\n2\n00:00:15,500 --> 00:00:18,000\nline two");
  assert.deepEqual(lines.map((l) => l.start), [12, 15.5]);
  assert.equal(lines[1].syllables[0].text, "line two");
});

// --- lyrics-formats: plain text + dispatch ----------------------------------
test("parsePlainText: keeps non-empty lines, flags synced:false", () => {
  const { lines, synced } = parsePlainText("one\n\n  two  \nthree");
  assert.equal(synced, false);
  assert.deepEqual(lines.map((l) => l.syllables[0].text), ["one", "two", "three"]);
});

test("linesFromLyricFile: dispatches by extension (leading dot optional)", () => {
  assert.equal(linesFromLyricFile("lrc", "[00:01.00]x").synced, true);
  assert.equal(linesFromLyricFile(".srt", "1\n00:00:01,000 --> 00:00:02,000\nx").synced, true);
  assert.equal(linesFromLyricFile("txt", "a\nb").synced, false);
  assert.equal(linesFromLyricFile("unknown", "a\nb").synced, false); // fallback → plain text
});

// --- buildLines exported (lyrics-only .kar/.mid sidecar path) ----------------
test("buildLines: groups KAR syllables into a timed line", () => {
  const t2s = (tick) => tick / 1000; // trivial tick→sec for the test
  const events = [
    { tick: 0, type: 0x05, text: "Hel" },
    { tick: 500, type: 0x05, text: "lo" },
    { tick: 1000, type: 0x05, text: "/world" },
  ];
  const lines = buildLines(events, t2s);
  assert.equal(lines.length, 2);
  assert.deepEqual(lines[0].syllables.map((s) => s.text), ["Hel", "lo"]);
  assert.equal(lines[1].syllables[0].text, "world");
});

// --- distributeLineTimes (unsynced .txt pacing; shared host ↔ phone) ---------
test("distributeLineTimes: paces unsynced lines across the duration", () => {
  const { lines } = parsePlainText("a\nb\nc\nd");
  distributeLineTimes(lines, 100);
  const lead = Math.min(3, 100 * 0.05);              // 3 s lead-in
  assert.equal(lines[0].start, lead);
  assert.equal(lines[0].syllables[0].time, lead);    // the syllable rides the line
  assert.ok(lines[3].start > lines[2].start && lines[3].start < 100);
  const gaps = [1, 2, 3].map((i) => lines[i].start - lines[i - 1].start);
  assert.ok(Math.max(...gaps) - Math.min(...gaps) < 1e-9); // evenly spread
});

test("distributeLineTimes: falls back to ~1 s/line without a duration", () => {
  const { lines } = parsePlainText("a\nb\nc");
  distributeLineTimes(lines, 0);
  assert.ok(lines[2].start > lines[0].start && lines[2].start < 3);
  distributeLineTimes([], 100);                      // empty input must not throw
});

// --- sync-clock (the phone's lyric clock; see src/js/sync-clock.js) ----------
test("syncClock: first sample corrects the position by the snapshot's age", () => {
  const c = syncClock(null, { position: 10, age: 0.4, paused: false, rate: 1, songId: "midi:1", at: 1000 });
  assert.equal(c.base, 10.4);                        // the snapshot was already 0.4 s stale
  assert.equal(clockTime(c, 1000), 10.4);
  assert.ok(Math.abs(clockTime(c, 2000) - 11.4) < 1e-9); // free-runs a second later
});

test("clockTime: extrapolation follows the playback rate, and freezes when paused", () => {
  const fast = syncClock(null, { position: 10, age: 0, paused: false, rate: 1.5, songId: "s", at: 0 });
  assert.ok(Math.abs(clockTime(fast, 2000) - 13) < 1e-9);   // 2 s wall × 1.5 = 3 s of song
  const held = syncClock(null, { position: 10, age: 5, paused: true, rate: 1, songId: "s", at: 0 });
  assert.equal(held.base, 10);                              // a paused host doesn't age forward
  assert.equal(clockTime(held, 99999), 10);
});

test("syncClock: small drift is eased, not snapped (no visible stutter)", () => {
  const a = syncClock(null, { position: 10, age: 0, paused: false, rate: 1, songId: "s", at: 0 });
  // One second later the host reports 10.9 — 100 ms behind our free-running 11.0.
  const b = syncClock(a, { position: 10.9, age: 0, paused: false, rate: 1, songId: "s", at: 1000 });
  const now = clockTime(b, 1000);
  assert.ok(now < 11 && now > 10.9, `eased toward the target, got ${now}`);
});

test("syncClock: a seek, a song change or a pause flip snaps immediately", () => {
  const a = syncClock(null, { position: 10, age: 0, paused: false, rate: 1, songId: "s", at: 0 });
  const seek = syncClock(a, { position: 90, age: 0, paused: false, rate: 1, songId: "s", at: 0 });
  assert.equal(seek.base, 90);                              // > SNAP_SEC error → snap
  assert.ok(SNAP_SEC > 0 && SNAP_SEC < 1);
  const swap = syncClock(a, { position: 0, age: 0, paused: false, rate: 1, songId: "other", at: 0 });
  assert.equal(swap.base, 0);                               // new song → no easing from the old one
  const paused = syncClock(a, { position: 10.2, age: 0, paused: true, rate: 1, songId: "s", at: 0 });
  assert.equal(paused.base, 10.2);
});

test("syncClock: junk input can't fling the clock", () => {
  const c = syncClock(null, { position: 5, age: -3, paused: false, rate: 0, songId: "s", at: 0 });
  assert.equal(c.base, 5);      // negative age ignored
  assert.equal(c.rate, 1);      // a 0/absent rate falls back to 1×
  const d = syncClock(null, { position: undefined, age: undefined, paused: false, at: 0 });
  assert.equal(d.base, 0);
  assert.equal(clockTime(null, 123), 0);
});

// --- scoring (the videoke score) --------------------------------------------
// The maths that decides whether a room cheers. The behaviours pinned here are the ones
// that make it FEEL right, not just compute — see the rationale block in scoring.js.
test("foldSemitones: the octave does not matter", () => {
  assert.equal(foldSemitones(60, 60), 0);
  assert.equal(foldSemitones(72, 60), 0);      // an octave up is still the right note
  assert.equal(foldSemitones(48, 60), 0);      // …and an octave down
  assert.equal(foldSemitones(61, 60), 1);
  assert.equal(foldSemitones(59, 60), -1);
  assert.equal(foldSemitones(67, 60), -5);     // folded to the near side (a fifth up = 5 down)
  assert.equal(Math.abs(foldSemitones(66, 60)), 6);
});

test("pitchCredit: full inside the window, decaying to zero — never a cliff", () => {
  assert.equal(pitchCredit(0), 1);
  assert.equal(pitchCredit(0.5), 1);
  assert.equal(pitchCredit(-0.5), 1);
  assert.equal(pitchCredit(2.5), 0);
  assert.equal(pitchCredit(9), 0);
  const mid = pitchCredit(1.5);
  assert.ok(mid > 0 && mid < 1);
  assert.ok(pitchCredit(1) > pitchCredit(2));  // monotonic decay
});

test("markGolden: the longest notes become the hooks", () => {
  const notes = [
    { note: 60, start: 0, end: 0.2 },
    { note: 62, start: 1, end: 4 },   // longest
    { note: 64, start: 5, end: 5.2 },
    { note: 65, start: 6, end: 6.1 },
  ];
  const g = markGolden(notes, 0.25);
  assert.deepEqual(g, [false, true, false, false]);
  assert.deepEqual(markGolden([], 0.5), []);
  assert.deepEqual(markGolden(notes, 0), [false, false, false, false]);
});

test("curveScore + scoreBand: generous in the middle, cheering bands", () => {
  assert.equal(curveScore(0), 0);
  assert.equal(curveScore(1), 100);
  assert.ok(curveScore(0.5) > 50);            // the curve lifts an honest amateur
  assert.equal(curveScore(-1), 0);            // clamped
  assert.equal(curveScore(9), 100);
  assert.equal(scoreBand(100).tier, "excellent");
  assert.equal(scoreBand(96).tier, "excellent");
  assert.equal(scoreBand(90).tier, "good");
  assert.equal(scoreBand(75).tier, "ok");
  assert.equal(scoreBand(40).tier, "meh");
  assert.equal(scoreBand(0).tier, "none");
});

test("Scorer: perfect singing scores 100, an octave off still scores 100", () => {
  const notes = [{ note: 60, start: 0, end: 1 }, { note: 62, start: 1, end: 2 }];
  const perfect = new Scorer(notes, { golden: false });
  for (let t = 0; t < 1; t += 0.1) perfect.addFrame(t, 60);
  for (let t = 1; t < 2; t += 0.1) perfect.addFrame(t, 62);
  assert.equal(perfect.finish().score, 100);

  const octave = new Scorer(notes, { golden: false });
  for (let t = 0; t < 1; t += 0.1) octave.addFrame(t, 48);
  for (let t = 1; t < 2; t += 0.1) octave.addFrame(t, 74);
  assert.equal(octave.finish().score, 100);
});

test("Scorer: silence is neutral, but a note never sung still costs you", () => {
  const notes = [{ note: 60, start: 0, end: 1 }, { note: 62, start: 1, end: 2 }];
  const s = new Scorer(notes, { golden: false });
  for (let t = 0; t < 1; t += 0.1) s.addFrame(t, 60);   // first note nailed
  for (let t = 1; t < 2; t += 0.1) s.addFrame(t, null); // breathed through the second
  const res = s.finish();
  assert.equal(res.sung, 1);
  assert.ok(res.score > 40 && res.score < 100);          // half the song → not a zero, not a win
  // A frame of silence must not be counted as a wrong note on the FIRST note either.
  assert.equal(s.noteRatio(0), 1);
});

test("Scorer: unvoiced-only or no melody yields no result at all", () => {
  const notes = [{ note: 60, start: 0, end: 1 }];
  const quiet = new Scorer(notes);
  for (let t = 0; t < 1; t += 0.1) quiet.addFrame(t, null);
  assert.equal(quiet.finish(), null);                    // nobody sang → no card
  assert.equal(new Scorer([]).finish(), null);
  assert.equal(new Scorer(null).hasMelody, false);
});

test("Scorer: golden notes are worth double", () => {
  // Two notes of equal length; the scorer is told note 0 is golden by making it longest.
  const notes = [{ note: 60, start: 0, end: 3 }, { note: 62, start: 3, end: 4 }];
  const hitLong = new Scorer(notes, { goldenFraction: 0.5 });
  for (let t = 0; t < 3; t += 0.1) hitLong.addFrame(t, 60);   // the golden note, nailed
  for (let t = 3; t < 4; t += 0.1) hitLong.addFrame(t, 70);   // the other, badly missed
  const hitShort = new Scorer(notes, { goldenFraction: 0.5 });
  for (let t = 0; t < 3; t += 0.1) hitShort.addFrame(t, 70);  // golden note missed
  for (let t = 3; t < 4; t += 0.1) hitShort.addFrame(t, 62);  // the other nailed
  assert.ok(hitLong.finish().score > hitShort.finish().score);
});

test("Scorer: noteIndexAt finds the note, and gaps between phrases score nothing", () => {
  const s = new Scorer([{ note: 60, start: 0, end: 1 }, { note: 62, start: 5, end: 6 }]);
  assert.equal(s.noteIndexAt(0.5), 0);
  assert.equal(s.noteIndexAt(5.5), 1);
  assert.equal(s.noteIndexAt(3), -1);        // instrumental gap
  assert.equal(s.noteIndexAt(-1), -1);
  assert.equal(s.addFrame(3, 60), -1);       // singing over the gap is neither rewarded nor punished
  assert.equal(s.attempted, false);
});

test("Scorer: the live score only counts notes that have gone by", () => {
  const notes = [{ note: 60, start: 0, end: 1 }, { note: 62, start: 100, end: 101 }];
  const s = new Scorer(notes, { golden: false });
  for (let t = 0; t < 1; t += 0.1) s.addFrame(t, 60);
  assert.equal(s.liveScore(), 100);          // not dragged down by a note 99 s away
  assert.ok(s.finish().score < 100);         // the final tally does include it
});

test("Scorer: windowRatio rates a lyric line, and returns null for an instrumental one", () => {
  const s = new Scorer([{ note: 60, start: 0, end: 1 }], { golden: false });
  for (let t = 0; t < 1; t += 0.1) s.addFrame(t, 60);
  assert.equal(s.windowRatio(0, 1), 1);
  assert.equal(s.windowRatio(20, 30), null); // no melody in that window → don't rate the singer
});

// --- queue-order (fair play + "how long until mine?") -----------------------
test("fairInsertIndex: round-robin — everyone sings once before anyone sings twice", () => {
  // Alice, Bob, Alice already queued → rounds [0, 0, 1]. Carl's first song jumps the
  // second Alice song, because Carl hasn't had a turn at all yet.
  assert.equal(fairInsertIndex(["alice", "bob", "alice"], "carl"), 2);
  // Bob's second song goes after Alice's second (both round 1), not before it.
  assert.equal(fairInsertIndex(["alice", "bob", "alice"], "bob"), 3);
  // An empty queue is an empty queue.
  assert.equal(fairInsertIndex([], "alice"), 0);
  // The host ("") is just another singer: its 2nd song waits behind everyone's 1st.
  assert.equal(fairInsertIndex(["", "alice"], ""), 2);          // round 1 → the back
  assert.equal(fairInsertIndex(["", "alice", ""], "bob"), 2);   // Bob's 1st jumps the host's 2nd
  // A newcomer joins the BACK of the current round, not the front of it.
  assert.equal(fairInsertIndex(["", "alice"], "bob"), 2);
  assert.equal(fairInsertIndex(null, "x"), 0);
});

test("fairInsertIndex: never reorders the existing queue, only chooses an insert point", () => {
  // Whatever it returns must be a valid splice index into the current list.
  const q = ["a", "b", "a", "c", "a"];
  for (const who of ["a", "b", "c", "d", ""]) {
    const at = fairInsertIndex(q, who);
    assert.ok(at >= 0 && at <= q.length, `${who} → ${at}`);
  }
});

test("countBy: counts one singer's pending reservations", () => {
  assert.equal(countBy(["a", "b", "a"], "a"), 2);
  assert.equal(countBy(["a", "b", "a"], "z"), 0);
  assert.equal(countBy(["", "a"], ""), 1);     // host-added songs count as their own singer
  assert.equal(countBy(undefined, "a"), 0);
});

test("queueEta: sums known lengths and falls back to an average for unplayed songs", () => {
  assert.equal(queueEta(60, [180, 200], 0), 60);            // next up = whatever's left of now
  assert.equal(queueEta(60, [180, 200], 1), 240);
  assert.equal(queueEta(60, [180, 200], 2), 440);
  assert.equal(queueEta(0, [null, undefined], 2), DEFAULT_SONG_SEC * 2); // never played → estimate
  assert.equal(queueEta(-5, [], 3), 0);                      // junk clamps rather than throwing
});

test("formatEta: reads like a person would say it", () => {
  assert.equal(formatEta(0), "now");
  assert.equal(formatEta(44), "now");
  assert.equal(formatEta(240), "~4 min");
  assert.equal(formatEta(3600), "~1 h");
  assert.equal(formatEta(4200), "~1 h 10 min");
});

// --- YIN pitch detection ----------------------------------------------------
// The point of YIN over plain autocorrelation is octave errors, so that's what's tested:
// a signal with a strong harmonic must still report the FUNDAMENTAL.
function tone(hz, rate, n, harmonics = [1]) {
  const b = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let v = 0;
    harmonics.forEach((amp, k) => { v += amp * Math.sin(2 * Math.PI * hz * (k + 1) * i / rate); });
    b[i] = v / harmonics.length;
  }
  return b;
}

test("yinPitch: recovers a pure tone to within a few cents", () => {
  const rate = 44100;
  for (const hz of [110, 220, 440, 660]) {
    const got = yinPitch(tone(hz, rate, 4096), rate);
    assert.ok(Math.abs(got - hz) / hz < 0.01, `${hz} Hz → ${got}`);
  }
});

test("yinPitch: a harmonic-rich tone still reports the fundamental, not an octave up", () => {
  const rate = 44100;
  // A vowel-ish spectrum: fundamental plus louder 2nd and 3rd harmonics — precisely the case
  // that makes naive autocorrelation jump an octave.
  const got = yinPitch(tone(196, rate, 4096, [0.6, 1.0, 0.8, 0.4]), rate);
  assert.ok(Math.abs(got - 196) / 196 < 0.03, `expected ~196 Hz, got ${got}`);
});

test("yinPitch: silence and noise are reported as unvoiced, not guessed at", () => {
  const rate = 44100;
  assert.equal(yinPitch(new Float32Array(2048), rate), -1);        // digital silence
  const quiet = tone(440, rate, 2048);
  for (let i = 0; i < quiet.length; i++) quiet[i] *= 0.0005;       // below the RMS floor
  assert.equal(yinPitch(quiet, rate), -1);
  assert.equal(yinPitch(new Float32Array(0), rate), -1);
  assert.equal(yinPitch(tone(440, rate, 2048), 0), -1);            // junk sample rate
});

test("yinPitch: refuses frequencies outside a plausible human range", () => {
  const rate = 44100;
  assert.equal(yinPitch(tone(30, rate, 8192), rate), -1);   // below MIN_HZ
  const high = yinPitch(tone(2000, rate, 4096), rate);
  assert.ok(high === -1 || high <= MAX_HZ);
});

// --- MediaEngineBase (the surface all four playback engines share) ----------
// Four hand-rolled copies of toggle()/restart() had already drifted; these pin the shared
// behaviour so the next engine added to the app inherits the same contract.
class FakeEngine extends MediaEngineBase {
  constructor(opts = {}) {
    super();
    this.calls = [];
    this._paused = true;
    this._canPlay = opts.canPlay !== false;
  }
  get canPlay() { return this._canPlay; }
  get paused() { return this._paused; }
  play() { this.calls.push("play"); this._paused = false; }
  pause() { this.calls.push("pause"); this._paused = true; }
  seek(s) { this.calls.push(`seek:${s}`); }
}

test("MediaEngineBase: toggle follows the engine's own paused state", () => {
  const e = new FakeEngine();
  e.toggle();
  assert.deepEqual(e.calls, ["play"]);
  e.toggle();
  assert.deepEqual(e.calls, ["play", "pause"]);
});

test("MediaEngineBase: restart seeks to 0 and plays — in that order", () => {
  const e = new FakeEngine();
  e.restart();
  assert.deepEqual(e.calls, ["seek:0", "play"]);
});

test("MediaEngineBase: an engine that isn't ready ignores transport commands", () => {
  // This is AudioEngine before its Sequencer exists — its old `this.seq && …` guard, kept.
  const e = new FakeEngine({ canPlay: false });
  e.toggle();
  e.restart();
  assert.deepEqual(e.calls, []);
});

test("MediaEngineBase: setOffset is a no-op unless a subclass means it", () => {
  const e = new FakeEngine();
  assert.equal(e.setOffset(500), undefined);
  assert.deepEqual(e.calls, []);
});

// --- store (the localStorage layer) ----------------------------------------
// This is the one module that can destroy a user's whole library state, so it gets a fake
// Storage and real tests rather than hope.
function fakeStorage(initial = {}) {
  const m = new Map(Object.entries(initial));
  return {
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: (k) => { m.delete(k); },
    _map: m,
  };
}

test("jsonStore: round-trips, and a missing key returns the fallback", () => {
  const s = fakeStorage();
  const store = jsonStore(`${APP_PREFIX}test.v1`, { a: 1 }, s);
  assert.deepEqual(store.read(), { a: 1 });          // fallback
  store.write({ a: 2 });
  assert.deepEqual(store.read(), { a: 2 });
  store.remove();
  assert.deepEqual(store.read(), { a: 1 });
});

test("jsonStore: corrupt JSON and a stored null both fall back instead of throwing", () => {
  const s = fakeStorage({ [`${APP_PREFIX}x`]: "{not json" });
  assert.deepEqual(jsonStore(`${APP_PREFIX}x`, [], s).read(), []);
  s.setItem(`${APP_PREFIX}x`, "null");
  assert.deepEqual(jsonStore(`${APP_PREFIX}x`, [], s).read(), []);
});

test("jsonStore: the fallback is copied, so a caller can't mutate the default", () => {
  const fallback = { list: [] };
  const store = jsonStore(`${APP_PREFIX}y`, fallback, fakeStorage());
  store.read().list.push("oops");
  assert.deepEqual(store.read(), { list: [] });
  assert.deepEqual(fallback, { list: [] });
});

test("jsonStore: a throwing storage (private mode / full quota) degrades quietly", () => {
  const boom = {
    get length() { throw new Error("denied"); },
    key() { throw new Error("denied"); },
    getItem() { throw new Error("denied"); },
    setItem() { throw new Error("denied"); },
    removeItem() { throw new Error("denied"); },
  };
  const store = jsonStore(`${APP_PREFIX}z`, "safe", boom);
  assert.equal(store.read(), "safe");
  assert.equal(store.write("x"), false);   // reports failure rather than throwing
  assert.doesNotThrow(() => store.remove());
  assert.deepEqual(listAppKeys(boom), []);
});

test("collectAppData / restoreAppData: a backup round-trips only karaeoke.* keys", () => {
  const src = fakeStorage({
    [`${APP_PREFIX}favorites.v1`]: '["midi:1"]',
    [`${APP_PREFIX}settings.v1`]: '{"audio":{"volume":1}}',
    "unrelated.other-app": "should not travel",
  });
  const payload = collectAppData(src);
  assert.equal(payload.app, "ka-rae-oke");
  assert.deepEqual(Object.keys(payload.data).sort(),
    [`${APP_PREFIX}favorites.v1`, `${APP_PREFIX}settings.v1`]);

  const dest = fakeStorage();
  assert.equal(restoreAppData(payload, dest), 2);
  assert.equal(dest.getItem(`${APP_PREFIX}favorites.v1`), '["midi:1"]');
  assert.equal(dest.getItem("unrelated.other-app"), null);
});

test("restoreAppData: a foreign or hostile file can't reach other origin state", () => {
  const dest = fakeStorage({ "someone.elses.token": "secret" });
  // Non-prefixed keys are dropped even when the file is otherwise well-formed.
  assert.throws(() => restoreAppData({ data: { "evil.key": "x" } }, dest), /no Ka-Rae-oke data/);
  assert.equal(dest.getItem("someone.elses.token"), "secret");
  assert.throws(() => restoreAppData(null, dest), /not a Ka-Rae-oke backup/);
  assert.throws(() => restoreAppData({ nope: 1 }, dest), /not a Ka-Rae-oke backup/);
  // Non-string values are ignored rather than stringified into nonsense.
  assert.throws(() => restoreAppData({ data: { [`${APP_PREFIX}a`]: { obj: 1 } } }, dest), /no Ka-Rae-oke data/);
});

test("clearAppData: wipes only this app's keys", () => {
  const s = fakeStorage({
    [`${APP_PREFIX}a`]: "1", [`${APP_PREFIX}b`]: "2", "other.app": "keep",
  });
  assert.equal(clearAppData(s), 2);
  assert.deepEqual(listAppKeys(s), []);
  assert.equal(s.getItem("other.app"), "keep");
});

// --- reactions --------------------------------------------------------------
// The allowlist is a security boundary: whatever it contains is rendered on a television
// from a stranger's phone. It must have exactly ONE definition, or the two ends can drift.
test("REACTIONS: one shared allowlist, no second copy in the phone or the host", () => {
  assert.ok(REACTIONS.length > 0);
  assert.ok(REACTIONS.every((e) => typeof e === "string" && e.length > 0));

  const literal = /REACTIONS\s*=\s*\[/;           // a re-declared array literal, anywhere
  for (const f of ["remote.js", "app.js"]) {
    const src = readFileSync(new URL(`../src/js/${f}`, import.meta.url), "utf8");
    assert.ok(!literal.test(src), `${f} re-declares the REACTIONS allowlist`);
  }
  const remote = readFileSync(new URL("../src/js/remote.js", import.meta.url), "utf8");
  assert.match(remote, /import\s*\{\s*REACTIONS\s*\}\s*from\s*"\.\/reactions\.js"/);
});

// The host gate + the applause throttle, which a browser can't show: without a user gesture
// the AudioContext never runs, so the audible half is invisible there but observable here.
function fakeReactionDeps(overrides = {}) {
  const calls = { ensure: 0 };
  const flags = { "reactions.enabled": true, "reactions.sound": true, ...overrides };
  const audio = {
    ctx: null,                                   // never "running" → applause stops after the throttle
    async ensureContext() { calls.ensure++; },
  };
  return { calls, deps: { settings: { get: (p) => flags[p] }, audio } };
}

test("reactions.handle: refuses anything off the allowlist, and obeys the enable flag", async () => {
  globalThis.document = { querySelector: () => null };   // float() no-ops without a stage
  try {
    const { deps } = fakeReactionDeps();
    const r = createReactions(deps);
    assert.equal(r.handle("👏"), true);
    assert.equal(r.handle("💀"), false);          // not on the list
    assert.equal(r.handle("<img src=x>"), false); // free text is never rendered
    assert.equal(r.handle(""), false);
    assert.equal(r.handle(undefined), false);

    const off = createReactions(fakeReactionDeps({ "reactions.enabled": false }).deps);
    assert.equal(off.handle("👏"), false);
  } finally { delete globalThis.document; }
});

test("reactions: applause is throttled, and only 👏 fires it", async () => {
  globalThis.document = { querySelector: () => null };
  try {
    const { calls, deps } = fakeReactionDeps();
    const r = createReactions(deps);
    r.handle("🎉");
    await new Promise((res) => setTimeout(res, 0));
    assert.equal(calls.ensure, 0, "only 👏 claps");

    r.handle("👏");
    r.handle("👏");                                // same tick — inside the 1.5 s gap
    await new Promise((res) => setTimeout(res, 0));
    assert.equal(calls.ensure, 1, "a rapid tapper can't machine-gun the applause");

    const muted = fakeReactionDeps({ "reactions.sound": false });
    createReactions(muted.deps).handle("👏");
    await new Promise((res) => setTimeout(res, 0));
    assert.equal(muted.calls.ensure, 0);
  } finally { delete globalThis.document; }
});

// --- duration hints ---------------------------------------------------------
test("durationHints: learns a length once per play and persists it", () => {
  const store = fakeStorage();
  const d = createDurationHints(store);
  d.load();
  const song = { id: "midi:1" }, other = { id: "midi:2" };

  d.arm();
  d.note(song, 214.6);
  assert.equal(d.get("midi:1"), 215, "rounded to whole seconds");
  assert.deepEqual(JSON.parse(store.getItem(DURATIONS_KEY)), { "midi:1": 215 });

  // Called every frame by the rAF loop: after the first hit it must stop writing.
  const writes = [];
  const spied = { ...store, setItem: (k, v) => { writes.push(k); store.setItem(k, v); } };
  const d2 = createDurationHints(spied);
  d2.load(); d2.arm(); d2.note(song, 100);
  for (let i = 0; i < 50; i++) d2.note(song, 100);
  assert.equal(writes.length, 1, "one write per play, not one per frame");

  // A second song in the same session is learned independently.
  d.arm(); d.note(other, 90);
  assert.equal(d.get("midi:2"), 90);
  assert.equal(d.get("midi:1"), 215);
});

test("durationHints: ignores junk, and a fresh library reports nothing", () => {
  const d = createDurationHints(fakeStorage());
  d.load(); d.arm();
  d.note(null, 100);
  d.note({ id: "x" }, 0);            // a song that never got a duration
  d.note({ id: "x" }, -5);
  d.note({ id: "x" }, NaN);
  assert.equal(d.get("x"), null);    // null, not 0 — queue-order.js falls back on null
  assert.equal(d.get("never-played"), null);
});

test("durationHints: survives a reload, and arm() re-opens the next song", () => {
  const store = fakeStorage();
  const first = createDurationHints(store);
  first.load(); first.arm(); first.note({ id: "midi:7" }, 180);

  const reloaded = createDurationHints(store);
  reloaded.load();
  assert.equal(reloaded.get("midi:7"), 180);

  // Same song again after a re-arm: a corrected length replaces the old one.
  reloaded.arm(); reloaded.note({ id: "midi:7" }, 200);
  assert.equal(reloaded.get("midi:7"), 200);
});

// --- score presentation -----------------------------------------------------
test("bonusBand: bands a finished line, and refuses to rate an instrumental one", () => {
  assert.equal(bonusBand(1).label, "Perfect!");
  assert.equal(bonusBand(0.9).label, "Perfect!");       // inclusive at the threshold
  assert.equal(bonusBand(0.899).label, "Great!");
  assert.equal(bonusBand(0.75).label, "Great!");
  assert.equal(bonusBand(0.5).label, "Good");
  assert.equal(bonusBand(0.25).label, "Almost");
  assert.equal(bonusBand(0).label, "Miss");
  assert.equal(bonusBand(null), null, "an unsung/instrumental line is not rated at all");
  assert.equal(bonusBand(undefined), null);
  assert.equal(bonusBand(NaN), null);
  // The chip's CSS class is part of the contract — only the extremes are coloured.
  assert.equal(bonusBand(0.95).cls, "perfect");
  assert.equal(bonusBand(0.6).cls, "");
});

const fakeScorer = (result) => ({ finish: () => result, windowRatio: () => null });
const fakeSettings = (over = {}) => {
  const f = { "score.enabled": true, "score.card": true, ...over };
  return { get: (p) => f[p] };
};

test("score.finish: records a personal best, and reports beating the old one", () => {
  const storage = fakeStorage();
  const settings = fakeSettings();
  const song = { id: "midi:1", name: "Tahan" };
  const sp = createScorePresentation({ settings, storage });

  const first = sp.finish(fakeScorer({ score: 72, band: { label: "Good job!", tier: "good" } }), song, "Rae");
  assert.equal(first.score, 72);
  assert.equal(first.isBest, true);
  assert.equal(first.previous, 0, "a first attempt has no previous best");
  assert.equal(first.by, "Rae");
  assert.equal(sp.best("midi:1"), 72);

  const worse = sp.finish(fakeScorer({ score: 65, band: {} }), song, "Mia");
  assert.equal(worse.isBest, false);
  assert.equal(worse.previous, 72);
  assert.equal(sp.best("midi:1"), 72, "a lower score must not overwrite the best");

  const better = sp.finish(fakeScorer({ score: 91, band: {} }), song, "Mia");
  assert.equal(better.isBest, true);
  assert.equal(better.previous, 72);
  assert.equal(JSON.parse(storage.getItem(SCORES_KEY))["midi:1"], 91);
});

test("score.finish: returns null rather than a zero when there is nothing to show", () => {
  const settings = fakeSettings();
  const sp = createScorePresentation({ settings, storage: fakeStorage() });
  const song = { id: "midi:1" };

  assert.equal(sp.finish(null, song, ""), null, "no melody / no scorer → no card");
  assert.equal(sp.finish(fakeScorer(null), song, ""), null, "nobody sang → no card, not a 0");

  const off = createScorePresentation({ settings: fakeSettings({ "score.enabled": false }), storage: fakeStorage() });
  assert.equal(off.finish(fakeScorer({ score: 90, band: {} }), song, ""), null);
});

test("score.finish: a song with no id still scores, it just isn't remembered", () => {
  const storage = fakeStorage();
  const sp = createScorePresentation({ settings: fakeSettings(), storage });
  const res = sp.finish(fakeScorer({ score: 80, band: {} }), null, "");
  assert.equal(res.score, 80);
  assert.equal(res.song, null);
  assert.equal(storage.getItem(SCORES_KEY), null, "nothing keyed on null");
});

// --- queue ------------------------------------------------------------------
const song = (id, name = id) => ({ id, name });

test("queueItemMatches: a stale index can't delete the wrong song", () => {
  const list = [song("midi:1"), song("midi:2"), song("midi:3")];
  assert.equal(queueItemMatches(list, 1, "midi:2"), true);
  assert.equal(queueItemMatches(list, 1, "midi:9"), false, "the queue moved under the guest");
  assert.equal(queueItemMatches(list, 1, undefined), true, "an older phone sends no id");
  // Out of range, including the negative index that splice() would count from the END.
  assert.equal(queueItemMatches(list, -1, undefined), false);
  assert.equal(queueItemMatches(list, 3, undefined), false);
  assert.equal(queueItemMatches(list, 1.5, undefined), false);
  assert.equal(queueItemMatches(list, "1", undefined), false);
  assert.equal(queueItemMatches(null, 0, undefined), false);
});

test("queue: add/remove/move keep the song and its singer in lockstep", () => {
  let changes = 0;
  const q = createQueue({ onChange: () => { changes++; } });

  q.add(song("a"), "Rae");
  q.add(song("b"), "Mia");
  q.add(song("c"), "");            // host-added
  assert.deepEqual(q.list.map((s) => s.id), ["a", "b", "c"]);
  assert.deepEqual(q.listBy, ["Rae", "Mia", ""]);
  assert.equal(q.length, 3);
  assert.equal(changes, 3);

  assert.equal(q.move(2, 0), true);
  assert.deepEqual(q.list.map((s) => s.id), ["c", "a", "b"]);
  assert.deepEqual(q.listBy, ["", "Rae", "Mia"], "attribution moves WITH the song");

  assert.equal(q.removeAt(1), true);
  assert.deepEqual(q.list.map((s) => s.id), ["c", "b"]);
  assert.deepEqual(q.listBy, ["", "Mia"]);
});

test("queue: an out-of-range remove or move does nothing at all", () => {
  let changes = 0;
  const q = createQueue({ onChange: () => { changes++; } });
  q.add(song("a"), "Rae"); q.add(song("b"), "Mia");
  changes = 0;

  for (const i of [-1, 2, 1.5, "1", null, undefined, NaN]) assert.equal(q.removeAt(i), false);
  assert.equal(q.move(0, 5), false);
  assert.equal(q.move(-1, 0), false);
  assert.equal(q.move(0, 0), false, "a no-op move is not a change");
  assert.equal(changes, 0, "a rejected mutation must not render, persist or push");
  assert.deepEqual(q.list.map((s) => s.id), ["a", "b"], "nothing moved");
});

test("queue: shift hands over the song AND its singer, and survives an empty queue", () => {
  let changes = 0;
  const q = createQueue({ onChange: () => { changes++; } });
  q.add(song("a"), "Rae");
  changes = 0;

  const taken = q.shift();
  assert.equal(taken.song.id, "a");
  assert.equal(taken.by, "Rae");
  assert.equal(q.length, 0);

  assert.equal(q.shift(), null, "a drained queue reports nothing, it does not throw");
  assert.equal(changes, 2, "the empty case still re-renders and clears the saved queue");
});

test("queue: fair play round-robins new songs; countBy drives the reservation cap", () => {
  const q = createQueue();
  q.add(song("a1"), "Rae", true);
  q.add(song("b1"), "Mia", true);
  q.add(song("a2"), "Rae", true);   // Rae's 2nd → after everyone's 1st
  q.add(song("c1"), "Cha", true);   // Cha's 1st → ahead of Rae's 2nd
  assert.deepEqual(q.list.map((s) => s.id), ["a1", "b1", "c1", "a2"]);

  assert.equal(q.countBy("Rae"), 2);
  assert.equal(q.countBy("Cha"), 1);
  assert.equal(q.countBy("nobody"), 0);

  // Fair play off appends, and never reorders what is already waiting.
  const plain = createQueue();
  plain.add(song("a1"), "Rae"); plain.add(song("b1"), "Mia"); plain.add(song("a2"), "Rae");
  assert.deepEqual(plain.list.map((s) => s.id), ["a1", "b1", "a2"]);
});

test("queue: restore is silent, and drops attribution", () => {
  let changes = 0;
  const q = createQueue({ onChange: () => { changes++; } });
  q.restore([song("a"), song("b")]);
  assert.equal(changes, 0, "loading a saved queue is not a change to persist or push");
  assert.deepEqual(q.list.map((s) => s.id), ["a", "b"]);
  assert.deepEqual(q.listBy, ["", ""], "who queued it last night is not restored");

  // The restored array must be the queue's own copy, not the caller's.
  const src = [song("x")];
  q.restore(src);
  src.push(song("y"));
  assert.equal(q.length, 1);
});

// --- session persistence ----------------------------------------------------
// A catalog stub with the two lookups a stored reference can use.
function fakeCatalog(songs) {
  const byId = new Map(songs.map((s) => [s.id, s]));
  const byCode = new Map();
  // Mirrors the real Catalog: the FIRST record with a code keeps it, so MIDI wins a
  // code shared with a video (§5.10).
  for (const s of songs) if (s.code != null && !byCode.has(String(s.code))) byCode.set(String(s.code), s);
  return { getById: (id) => byId.get(String(id)), get: (c) => byCode.get(String(c)) };
}
const CAT = [
  { id: "midi:1", code: 1, name: "Tahan" },
  { id: "midi:2", code: 2, name: "Beer" },
  { id: "video:1", code: 1, name: "My Way" },
];

test("resolveSongRef: stable ids win, and a bare code still means MIDI", () => {
  const cat = fakeCatalog(CAT);
  assert.equal(resolveSongRef(cat, "video:1").name, "My Way");
  assert.equal(resolveSongRef(cat, "midi:1").name, "Tahan");
  assert.equal(resolveSongRef(cat, 1).name, "Tahan", "an old bare code resolves as MIDI");
  assert.equal(resolveSongRef(cat, "1").name, "Tahan");
  assert.equal(resolveSongRef(cat, "midi:999"), undefined);
  assert.equal(resolveSongRef(null, "midi:1"), undefined);
});

test("session: the queue and recents round-trip a reload", () => {
  const storage = fakeStorage();
  const catalog = fakeCatalog(CAT);
  const s1 = createSession({ catalog, storage });

  s1.push({ id: "midi:1" });
  s1.push({ id: "video:1" });
  s1.save(["midi:2", "midi:1"]);
  assert.deepEqual(s1.recent, ["video:1", "midi:1"], "most recent first");

  const s2 = createSession({ catalog, storage });
  const out = s2.restore();
  assert.deepEqual(out.recent, ["video:1", "midi:1"]);
  assert.deepEqual(out.queue.map((x) => x.id), ["midi:2", "midi:1"]);
  assert.deepEqual(s2.recentSongs().map((x) => x.name), ["My Way", "Tahan"]);
});

test("session: a song that has left the library is dropped, not restored as a hole", () => {
  const storage = fakeStorage({
    [SESSION_KEY]: JSON.stringify({ queue: ["midi:1", "midi:404", "midi:2"], recent: ["midi:404", "video:1"] }),
  });
  const s = createSession({ catalog: fakeCatalog(CAT), storage });
  const out = s.restore();
  assert.deepEqual(out.queue.map((x) => x.id), ["midi:1", "midi:2"]);
  assert.deepEqual(out.recent, ["video:1"]);
});

test("session: restore tolerates a missing, empty or malformed store", () => {
  const catalog = fakeCatalog(CAT);
  assert.deepEqual(createSession({ catalog, storage: fakeStorage() }).restore(), { recent: [], queue: [] });
  const junk = fakeStorage({ [SESSION_KEY]: JSON.stringify({ queue: "nope", recent: 7 }) });
  assert.deepEqual(createSession({ catalog, storage: junk }).restore(), { recent: [], queue: [] });
});

test("session: recents de-duplicate, cap at 40, and ignore a song with no id", () => {
  const s = createSession({ catalog: fakeCatalog(CAT), storage: fakeStorage() });
  s.push({ id: "a" }); s.push({ id: "b" }); s.push({ id: "a" });
  assert.deepEqual(s.recent, ["a", "b"], "replaying a song moves it up, it doesn't duplicate");

  for (let i = 0; i < 60; i++) s.push({ id: `s${i}` });
  assert.equal(s.recent.length, 40);
  assert.equal(s.recent[0], "s59");

  const before = s.recent.length;
  s.push(null); s.push({}); s.push({ id: "" });
  assert.equal(s.recent.length, before);
});

// --- library view -----------------------------------------------------------
test("mergeSearchRows: YouTube results append AFTER the local hits, never interleaved", () => {
  const local = [{ id: "midi:1" }, { id: "midi:2" }];
  const yt = [{ id: "youtube:a" }];
  assert.deepEqual(mergeSearchRows(local, yt).map((s) => s.id), ["midi:1", "midi:2", "youtube:a"]);
  assert.equal(mergeSearchRows(local, []), local, "no YouTube rows → the local array itself");
  assert.equal(mergeSearchRows(local, null), local);
  assert.deepEqual(mergeSearchRows(null, yt).map((s) => s.id), ["youtube:a"]);
  assert.deepEqual(mergeSearchRows(null, null), []);
});

test("emptyHint: names the query that found nothing", () => {
  assert.match(emptyHint("tetoris").title, /tetoris/);
  assert.equal(emptyHint("  ").title, EMPTY_LIBRARY.title, "an empty search is not a failed search");
  assert.equal(emptyHint("").title, EMPTY_LIBRARY.title);
  assert.equal(emptyHint(undefined).title, EMPTY_LIBRARY.title);
});

// A DOM stub just wide enough for the view flags + favorites persistence.
function stubLibraryDom() {
  const nodes = new Map();
  const make = () => ({ classList: { _on: false, toggle(_c, v) { this._on = !!v; }, contains() { return this._on; } }, checked: false, value: "" });
  for (const id of ["btn-recent", "btn-favorites", "btn-youtube", "set-youtube", "search"]) nodes.set(id, make());
  globalThis.document = { getElementById: (id) => nodes.get(id) || null };
  return nodes;
}

test("libraryView: Recent and Favorites are mutually exclusive, and the flags are LIVE", () => {
  stubLibraryDom();
  try {
    const view = createLibraryView({
      catalog: fakeCatalog(CAT), settings: { get: () => false }, getLib: () => ({ renderList() {}, refresh() {} }),
      setStatus: () => {}, youtubeSupported: () => false,
      getQueueIds: () => [], getRecentIds: () => [], getRecentSongs: () => [], storage: fakeStorage(),
    });
    // A captured copy would go stale here; the getter must track.
    const readFlags = () => [view.recentMode, view.favoritesMode];
    assert.deepEqual(readFlags(), [false, false]);

    view.setRecentMode(true);
    assert.deepEqual(readFlags(), [true, false]);
    view.setFavoritesMode(true);
    assert.deepEqual(readFlags(), [false, true], "opening one closes the other");
    view.setRecentMode(true);
    assert.deepEqual(readFlags(), [true, false]);

    assert.equal(view.leaveSpecialViews(), true);
    assert.deepEqual(readFlags(), [false, false]);
    assert.equal(view.leaveSpecialViews(), false, "nothing to leave the second time");
  } finally { delete globalThis.document; }
});

test("libraryView: a starred YouTube song keeps its pointer even after leaving the queue", () => {
  stubLibraryDom();
  try {
    const storage = fakeStorage();
    const catalog = { ...fakeCatalog(CAT), addExternal() {}, search: () => [] };
    let queueIds = [];
    const view = createLibraryView({
      catalog, settings: { get: () => false }, getLib: () => ({ renderList() {}, refresh() {} }),
      setStatus: () => {}, youtubeSupported: () => false,
      // LIVE reads: capturing these at construction is the silent-failure trap.
      getQueueIds: () => queueIds, getRecentIds: () => [], getRecentSongs: () => [], storage,
    });

    const rec = { id: "youtube:abc", kind: "youtube", videoId: "abc", name: "Song" };
    view.registerYoutube(rec);
    queueIds = ["youtube:abc"];
    view.persistYoutubeCache();
    assert.ok(JSON.parse(storage.getItem(YOUTUBE_KEY))["youtube:abc"], "queued → kept");

    // Star it, then take it out of the queue: the pointer must survive on the favorite alone.
    view.toggleFavorite(rec);
    queueIds = [];
    view.persistYoutubeCache();
    assert.ok(JSON.parse(storage.getItem(YOUTUBE_KEY))["youtube:abc"], "starred → still kept");
    assert.deepEqual(JSON.parse(storage.getItem(FAVORITES_KEY)), ["youtube:abc"]);

    // Un-star it with nothing else referencing it → the pointer is dropped.
    view.toggleFavorite(rec);
    view.persistYoutubeCache();
    assert.deepEqual(JSON.parse(storage.getItem(YOUTUBE_KEY)), {}, "unreferenced → not persisted");
  } finally { delete globalThis.document; }
});

test("libraryView: the blocklist persists and hides a dead video from the next result", () => {
  stubLibraryDom();
  try {
    const storage = fakeStorage();
    const deps = {
      catalog: { ...fakeCatalog(CAT), addExternal() {}, search: () => [] },
      settings: { get: () => false }, setStatus: () => {}, youtubeSupported: () => false,
      getQueueIds: () => [], getRecentIds: () => [], getRecentSongs: () => [], storage,
    };
    const rows = [
      { id: "youtube:a", kind: "youtube", videoId: "a" },
      { id: "youtube:b", kind: "youtube", videoId: "b" },
      { id: "midi:1", kind: "midi" },
      { id: "youtube:c", kind: "youtube", videoId: "c" },
    ];
    const view = createLibraryView({ ...deps, getLib: () => ({ getList: () => rows, renderList() {}, refresh() {} }) });

    view.blockYoutube("b");
    assert.equal(view.isBlocked("b"), true);
    // The skip must jump PAST the blocked one, and past the non-YouTube row.
    assert.equal(view.nextYoutubeInList(rows[0]).id, "youtube:c");
    assert.equal(view.nextYoutubeInList(rows[3]), null, "nothing after the last one");
    assert.equal(view.nextYoutubeInList({ id: "not-in-list" }), null);

    // It survives a reload — the point of the blocklist.
    const reloaded = createLibraryView({ ...deps, getLib: () => ({ getList: () => rows, renderList() {}, refresh() {} }) });
    reloaded.loadBlocked();
    assert.equal(reloaded.isBlocked("b"), true);
    assert.equal(reloaded.blockedCount, 1);
  } finally { delete globalThis.document; }
});

// --- remote glue ------------------------------------------------------------
function glueHarness(over = {}) {
  const calls = [];
  const record = (name) => (...args) => calls.push([name, ...args]);
  const listBy = over.listBy || [];
  const glue = createRemoteGlue({
    settings: { get: (p) => (over.settings || {})[p] },
    catalog: { getById: (id) => (over.songs || {})[id] },
    queue: {
      list: over.list || [],
      listBy,
      countBy: (who) => listBy.filter((b) => b === who).length,
      matches: (i, id) => (over.list || [])[i] && (!id || over.list[i].id === id),
    },
    reactions: { handle: record("react") },
    libraryView: { registerYoutube: (r) => ({ ...r, registered: true }) },
    durations: { get: () => null },
    getNowPlaying: () => over.now || null,
    setStatus: record("status"),
    storage: over.storage || fakeStorage(),
    actions: {
      enqueue: record("enqueue"), removeFromQueue: record("remove"), reorderQueue: record("reorder"),
      play: record("play"), pause: record("pause"), next: record("next"),
      seek: record("seek"), setVolume: record("volume"), applySetting: record("setting"),
    },
  });
  return { glue, calls };
}

test("remoteGlue: the room code is stable per browser and shaped for reading aloud", () => {
  const storage = fakeStorage();
  const a = glueHarness({ storage }).glue.getHostRoom();
  assert.match(a, /^[A-CDEFGHJ-NP-Z2-9]{6}$/, "6 chars, no ambiguous 0/O or 1/I");
  assert.equal(storage.getItem(HOST_ROOM_KEY), a);

  // A second host object in the same browser adopts the SAME code — guests keep working.
  assert.equal(glueHarness({ storage }).glue.getHostRoom(), a);
  // A junk stored value is replaced rather than trusted.
  storage.setItem(HOST_ROOM_KEY, "nope!");
  const fixed = glueHarness({ storage }).glue.getHostRoom();
  assert.match(fixed, /^[A-Z0-9]{6}$/);
  assert.notEqual(fixed, "nope!");
});

test("remoteGlue: the snapshot carries the room, now-playing, queue and mirrored settings", () => {
  const now = { id: "midi:1", name: "Tahan", paused: false, position: 3, duration: 200 };
  const { glue } = glueHarness({
    now,
    list: [{ id: "midi:2", name: "Beer", artistName: "Itchyworms", kind: "midi", code: 2 }],
    listBy: ["Rae"],
    settings: { "audio.key": 2, "audio.tempo": 1, "audio.volume": 0.8, "lyrics.offsetMs": 0, "guide.vocal.mute": false },
  });
  const snap = glue.snapshot();
  assert.match(snap.room, /^[A-Z0-9]{6}$/);
  assert.deepEqual(snap.now, now);
  // `code` passes through as the catalog stores it (a number); only a MISSING code becomes "".
  assert.deepEqual(snap.queue, [{ id: "midi:2", name: "Beer", artist: "Itchyworms", kind: "midi", code: 2, by: "Rae", dur: null }]);
  assert.equal(glueHarness({ list: [{ id: "x" }], listBy: [""], settings: {} }).glue.snapshot().queue[0].code, "");
  // With none of the read-only host flags set, exactly the guest-settable allowlist is mirrored —
  // no more, no less. (M7's read-only mirror — remote.guestPlayNow / guestPriority / push,
  // queue.fairPlay — is covered in test/remote-v2.test.js.)
  assert.deepEqual(Object.keys(snap.settings).sort(), [...REMOTE_SETTABLE].sort());
});

test("remoteGlue: every command type reaches its action, once", () => {
  const { glue, calls } = glueHarness({
    songs: { "midi:1": { id: "midi:1" } },
    list: [{ id: "midi:1" }, { id: "midi:2" }],
    settings: { "queue.maxPerGuest": 0 },
  });
  glue.applyCommand({ type: "enqueue", id: "midi:1", by: "Rae" });
  glue.applyCommand({ type: "remove", index: 0, id: "midi:1" });
  glue.applyCommand({ type: "reorder", from: 0, to: 1, id: "midi:1" });
  glue.applyCommand({ type: "react", emoji: "👏" });
  glue.applyCommand({ type: "play" });
  glue.applyCommand({ type: "pause" });
  glue.applyCommand({ type: "next" });
  glue.applyCommand({ type: "seek", position: 42 });
  glue.applyCommand({ type: "volume", value: 1.5 });
  // "status": a guest's volume change is also toasted on the TV with their name (Rae, 2026-11-25).
  assert.deepEqual(calls.map((c) => c[0]),
    ["enqueue", "remove", "reorder", "react", "play", "pause", "next", "seek", "volume", "status"]);
  assert.equal(calls.at(-1)[1], "A guest: Volume 100%", "the toast shows the clamped value");
  assert.equal(calls.find((c) => c[0] === "seek")[1], 42);
  assert.equal(calls.find((c) => c[0] === "enqueue")[2], "Rae");
});

test("remoteGlue: a stale index, a junk seek and an unknown type all do nothing", () => {
  const { glue, calls } = glueHarness({ list: [{ id: "midi:1" }], settings: {} });
  glue.applyCommand({ type: "remove", index: 0, id: "midi:999" });   // the queue moved
  glue.applyCommand({ type: "remove", index: 5 });
  glue.applyCommand({ type: "reorder", from: 0, to: "x", id: "midi:1" });
  glue.applyCommand({ type: "seek", position: "end" });
  glue.applyCommand({ type: "volume", value: null });
  glue.applyCommand({ type: "definitely-not-a-command" });
  assert.deepEqual(calls, []);
});

test("remoteGlue: a guest setting is gated on BOTH the path and the value", () => {
  const { glue, calls } = glueHarness({ settings: {} });
  glue.applyCommand({ type: "setting", path: "audio.volume", value: 0.5 });
  glue.applyCommand({ type: "setting", path: "audio.volume", value: 1e6 });   // clamped to 1 (100 %)
  glue.applyCommand({ type: "setting", path: "mic.volume", value: 1 });       // NOT allowlisted
  glue.applyCommand({ type: "setting", path: "__proto__", value: 1 });
  glue.applyCommand({ type: "setting", path: 42, value: 1 });
  glue.applyCommand({ type: "setting", path: "audio.key", value: "loud" });
  // Each applied change is toasted on the TV; a refused one says nothing (Rae, 2026-11-25).
  assert.deepEqual(calls, [
    ["setting", "audio.volume", 0.5], ["status", "A guest: Volume 50%"],
    ["setting", "audio.volume", 1], ["status", "A guest: Volume 100%"],
  ]);
});

test("remoteGlue: the TV's toast names the guest and says what changed", () => {
  const { glue, calls } = glueHarness({ settings: { "guide.vocal.volume": 0.5, "guide.vocal.mute": false } });
  glue.applyCommand({ type: "setting", path: "audio.key", value: 2, by: "Kai" });
  glue.applyCommand({ type: "setting", path: "audio.tempo", value: 1.05, by: "Kai" });
  glue.applyCommand({ type: "setting", path: "guide.vocal.volume", value: 0.5, by: "Kai" });
  const said = calls.filter((c) => c[0] === "status").map((c) => c[1]);
  assert.deepEqual(said, ["Kai: Key +2", "Kai: Tempo 1.05×", "Kai: Melody 50%"]);
});

test("remoteGlue: the reservation cap refuses an over-quota guest with a visible reason", () => {
  const { glue, calls } = glueHarness({
    songs: { "midi:1": { id: "midi:1" } },
    listBy: ["Rae", "Rae"],
    settings: { "queue.maxPerGuest": 2 },
  });
  glue.applyCommand({ type: "enqueue", id: "midi:1", by: "Rae" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "status", "the guest is told, rather than silently ignored");
  assert.match(calls[0][1], /already has 2 songs reserved/);

  // Someone else is unaffected, and the host ("") is never capped.
  glue.applyCommand({ type: "enqueue", id: "midi:1", by: "Mia" });
  glue.applyCommand({ type: "enqueue", id: "midi:1", by: "" });
  assert.deepEqual(calls.slice(1).map((c) => c[0]), ["enqueue", "enqueue"]);
});

test("remoteGlue: a YouTube song a phone asks for is reconstructed and registered", () => {
  const { glue, calls } = glueHarness({ songs: {}, settings: {} });
  glue.applyCommand({ type: "enqueue", id: "youtube:abc", kind: "youtube", videoId: "abc", name: "T", artist: "C", by: "Rae" });
  const rec = calls[0][1];
  assert.equal(calls[0][0], "enqueue");
  assert.equal(rec.registered, true, "registered so it resolves after a reload");
  assert.equal(rec.kind, "youtube");

  // A song that resolves to nothing at all is dropped rather than queued as undefined.
  const b = glueHarness({ songs: {}, settings: {} });
  b.glue.applyCommand({ type: "enqueue", id: "midi:404", by: "Rae" });
  assert.deepEqual(b.calls, []);
});

test("remoteGlue: an over-long nickname is truncated before it reaches the queue", () => {
  const { glue, calls } = glueHarness({ songs: { "midi:1": { id: "midi:1" } }, settings: {} });
  glue.applyCommand({ type: "enqueue", id: "midi:1", by: "x".repeat(200) });
  assert.equal(calls[0][2].length, 24);
});

// --- count-in cues + singer tags in the shared lyric parser (lyrics.js) ------------
test("buildLyrics: '#' count-in cues are timing, not text, and don't drag the line start early", () => {
  const t2s = (tick) => tick / 1000;
  const events = [
    { tick: 1000, type: 0x05, text: "/" },
    ...[1000, 1500, 2000, 2500, 3000].map((tick) => ({ tick, type: 0x05, text: "#" })),
    { tick: 3500, type: 0x05, text: "Bar" },
    { tick: 4000, type: 0x05, text: "ce" },
    { tick: 4500, type: 0x05, text: "lo" },
    { tick: 5000, type: 0x05, text: "na" },
  ];
  const { lines, cues } = buildLyrics(events, t2s);
  assert.equal(lines.length, 1);
  assert.equal(lines[0].syllables.map((s) => s.text).join(""), "Barcelona");
  assert.equal(lines[0].start, 3.5);                 // was 1.0 — five beats early — with the '#'s as text
  assert.deepEqual(cues, [1, 1.5, 2, 2.5, 3]);
  assert.deepEqual(buildLines(events, t2s), lines);  // the old entry point gets the same fix
});

test("buildLyrics: a line break riding on a '#' cue (either side) still breaks the line", () => {
  const t2s = (tick) => tick / 1000;
  const { lines, cues } = buildLyrics([
    { tick: 0, type: 0x05, text: "one" },
    { tick: 1000, type: 0x05, text: "#/" },
    { tick: 2000, type: 0x05, text: "two" },
    { tick: 3000, type: 0x05, text: "/#" },
    { tick: 4000, type: 0x05, text: "three" },
  ], t2s);
  assert.deepEqual(lines.map((l) => l.syllables.map((s) => s.text).join("")), ["one", "two", "three"]);
  assert.deepEqual(cues, [1, 3]);
});

test("buildLyrics: @m/@w/@c and M:/F: tags set the singer; KAR @-metadata is still skipped", () => {
  const t2s = (tick) => tick / 1000;
  const { lines } = buildLyrics([
    { tick: 0, type: 0x05, text: "@TTitle of the song" },   // KAR title tag — metadata, not a singer
    { tick: 0, type: 0x05, text: "@LENG" },
    { tick: 100, type: 0x05, text: "@m" },
    { tick: 200, type: 0x05, text: "He " },
    { tick: 300, type: 0x05, text: "sings" },
    { tick: 400, type: 0x05, text: "/F: She " },
    { tick: 500, type: 0x05, text: "sings" },
    { tick: 600, type: 0x05, text: "/@c Both" },
  ], t2s);
  assert.deepEqual(lines.map((l) => l.singer), ["m", "w", "c"]);
  assert.deepEqual(lines.map((l) => l.syllables.map((s) => s.text).join("")), ["He sings", "She sings", "Both"]);
});

// --- lyric-pager.js: the stage view's timing + layout rules ------------------------
const L = (pairs, singer = "") => ({ singer, syllables: pairs.map(([time, text]) => ({ time, text })) });

test("prepareStageLines: (backing) syllables lose their brackets and are flagged; a bracket closes at line end", () => {
  const [a, b] = prepareStageLines([
    L([[0, "I "], [0.5, "(oh "], [1, "yeah) "], [1.5, "go"]]),
    L([[2, "(never "], [2.5, "closed"]]),
    L([[3, "plain"]]),
  ]);
  assert.deepEqual(a.syllables.map((s) => [s.text, s.paren]), [["I ", false], ["oh ", true], ["yeah ", true], ["go", false]]);
  assert.deepEqual(b.syllables.map((s) => s.paren), [true, true]);
  const c = prepareStageLines([L([[2, "(never "], [2.5, "closed"]]), L([[3, "plain"]])])[1];
  assert.equal(c.syllables[0].paren, false);
});

test("prepareStageLines: a syllable ends at the next one, a >4-beat gap is capped at 2 beats, the last gets 1 s", () => {
  const beat = () => 0.5;
  const [a, b] = prepareStageLines([L([[1, "Hel"], [1.5, "lo"]]), L([[20, "after"]])], beat);
  assert.equal(a.syllables[0].end, 1.5);
  assert.equal(a.syllables[1].end, 2.5);   // 18.5 s to the next syllable > 4 beats → 2 beats
  assert.equal(a.end, 2.5);
  assert.equal(b.syllables[0].end, 20 + STAGE.LAST_SYLLABLE);
});

test("prepareStageLines: the singer marker shows when the singer changes or after a 5 s gap", () => {
  const lines = prepareStageLines([
    L([[0, "a"]], "m"), L([[1.2, "b"]], "m"), L([[2.4, "c"]], "w"), L([[20, "d"]], "w"), L([[21.2, "e"]], ""),
  ]);
  assert.deepEqual(lines.map((l) => l.showSinger), [true, false, true, true, false]);
});

test("makeBeatAt: seconds per beat follow the tempo map", () => {
  const beatAt = makeBeatAt([{ tick: 0, usPerQuarter: 500000 }, { tick: 960, usPerQuarter: 1000000 }], (tick) => tick / 480 * 0.5);
  assert.equal(beatAt(0.5), 0.5);
  assert.equal(beatAt(1.5), 1);
  assert.equal(makeBeatAt([], () => 0)(3), STAGE.DEFAULT_BEAT);
});

// A small song: three close lines, a 14 s break, a final line. 120 bpm.
function stageSong() {
  const lines = prepareStageLines([
    L([[1, "Hel"], [1.5, "lo "], [2, "world"]]),
    L([[3, "Sec"], [3.5, "ond"]]),
    L([[4.5, "Third "], [5, "line"]]),
    L([[20, "Af"], [20.5, "ter"]]),
  ], () => 0.5);
  return makeStagePlan(lines, buildCountdowns(lines, [], () => 0.5));
}

test("buildCountdowns: first line after 3 s and any line >8 s after the previous END get four beats", () => {
  const plan = stageSong();
  assert.deepEqual(plan.countdowns.map((c) => c.line), [3]);           // line 0 starts at 1 s: no count-in
  assert.deepEqual(plan.countdowns[0].beats, [18, 18.5, 19, 19.5]);    // ends one beat before the line
  const late = prepareStageLines([L([[6, "late"]])]);
  assert.deepEqual(buildCountdowns(late)[0].beats, [4, 4.5, 5, 5.5]);
  // a gap of exactly 8 s from the previous line's END is not "longer than 8 s"
  const edge = prepareStageLines([L([[0, "a"]]), L([[9, "b"]])]);     // a ends at 1.0, b starts at 9.0
  assert.equal(buildCountdowns(edge).length, 0);
});

test("buildCountdowns: the file's own '#' cues win, attach to the next line, and count down from 5", () => {
  const lines = prepareStageLines([L([[12.5, "Bar"], [13, "ce"]])]);
  const [cd] = buildCountdowns(lines, [10, 10.5, 11, 11.5, 12]);
  assert.deepEqual(cd.beats, [10, 10.5, 11, 11.5, 12]);
  assert.equal(countdownAt(cd, 10.1).count, 5);
  assert.equal(countdownAt(cd, 12.2).count, 1);
});

test("countdownAt: 4-3-2-1 on the beats, then GO! for one beat, then nothing", () => {
  const cd = stageSong().countdowns[0];
  assert.equal(countdownAt(cd, 17.9), null);
  assert.deepEqual(countdownAt(cd, 18), { count: 4, phase: 0 });
  assert.equal(countdownAt(cd, 18.25).phase, 0.5);
  assert.equal(countdownAt(cd, 19.6).count, 1);
  assert.equal(countdownAt(cd, 20.1).count, 0);   // GO!
  assert.equal(countdownAt(cd, 20.6), null);
});

const rowsAt = (plan, t, rows = 2) => pageAt(plan, t, rows).slots.map((s) => (s ? `${s.index}:${s.state}` : "-"));

test("pageAt: the first line takes the top row with the next one previewed below", () => {
  const plan = stageSong();
  assert.deepEqual(rowsAt(plan, 0.5), ["0:1", "1:0"]);
  assert.equal(pageAt(plan, 0.5).intro, true);
  assert.deepEqual(rowsAt(plan, 1.2), ["0:1", "1:0"]);
});

test("pageAt: rows take turns, and the sung line stays until the new one passes its 2nd syllable", () => {
  const plan = stageSong();
  assert.deepEqual(rowsAt(plan, 3.2), ["0:2", "1:1"]);   // line 1 sings in the bottom row; line 0 stays, sung
  assert.deepEqual(rowsAt(plan, 3.6), ["2:0", "1:1"]);   // past its 2nd syllable → preview line 2 on top
  assert.deepEqual(rowsAt(plan, 4.6), ["2:1", "1:2"]);
});

test("pageAt: before a count-in the last line lingers 0.6 s, then the rows blank for the break", () => {
  const plan = stageSong();
  assert.deepEqual(rowsAt(plan, 5.2), ["2:1", "1:2"]);   // next line is behind a count-in → keep the previous
  assert.deepEqual(rowsAt(plan, 6.5), ["2:2", "1:2"]);   // line 2 ended at 6.0; lingering
  const gap = pageAt(plan, 6.7);
  assert.equal(gap.interlude, true);
  assert.deepEqual(gap.slots, [null, null]);
});

test("pageAt: the line after a count-in restarts at the TOP row, with the count running", () => {
  const plan = stageSong();
  const p = pageAt(plan, 18.2);
  assert.deepEqual(rowsAt(plan, 18.2), ["3:1", "-"]);     // by turns it would be the bottom row
  assert.deepEqual(p.countdown, { count: 4, phase: p.countdown.phase });
  assert.equal(pageAt(plan, 20.1).countdown.count, 0);    // GO!
});

test("pageAt: everything clears 0.5 s after the last line ends", () => {
  const plan = stageSong();                                // last line ends at 21.5
  assert.deepEqual(rowsAt(plan, 21.9), ["3:2", "-"]);
  assert.deepEqual(rowsAt(plan, 22.0), ["-", "-"]);
});

test("pageAt: four rows are a fixed ring — current, two previews, and the sung line until the 2nd syllable", () => {
  const lines = prepareStageLines([0, 2, 4, 6, 8, 10].map((t) => L([[t, "a"], [t + 0.5, "b"]])));
  const plan = makeStagePlan(lines, buildCountdowns(lines));
  assert.deepEqual(rowsAt(plan, 2.2, 4), ["0:2", "1:1", "2:0", "3:0"]);
  assert.deepEqual(rowsAt(plan, 2.6, 4), ["4:0", "1:1", "2:0", "3:0"]);
  assert.deepEqual(rowsAt(plan, 4.6, 4), ["4:0", "5:0", "2:1", "3:0"]);
});

test("pageAt: a seek lands on the same rows a straight play-through would (paging is stateless)", () => {
  const plan = stageSong();
  const straight = [0.5, 1.2, 3.2, 3.6, 4.6].map((t) => rowsAt(plan, t)).pop();
  assert.deepEqual(rowsAt(plan, 4.6), straight);
});

test("wipeWidth: linear inside a syllable, still in the gaps, whole syllables when not smooth", () => {
  const syl = [{ time: 0, end: 1, text: "ab" }, { time: 2, end: 3, text: "cd" }];
  const w = [100, 50];
  assert.equal(wipeWidth(syl, w, 0), 0);
  assert.equal(wipeWidth(syl, w, 0.5), 50);
  assert.equal(wipeWidth(syl, w, 1.5), 100);              // gap: holds
  assert.equal(wipeWidth(syl, w, 2.5), 125);
  assert.equal(wipeWidth(syl, w, 9), 150);
  assert.equal(wipeWidth(syl, w, 0.5, false), 100);
});

test("wrapRows: wraps greedily at word boundaries and never splits a word", () => {
  const syl = ["Hel", "lo ", "won", "der", "ful ", "world"].map((text) => ({ text }));
  const w = [30, 30, 30, 30, 30, 50];
  assert.deepEqual(wrapRows(syl, w, 200), [{ from: 0, to: 6, width: 200 }]);
  assert.deepEqual(wrapRows(syl, w, 150).map((r) => [r.from, r.to]), [[0, 5], [5, 6]]);
  assert.deepEqual(wrapRows(syl, w, 100).map((r) => [r.from, r.to]), [[0, 2], [2, 5], [5, 6]]);
  assert.deepEqual(wrapRows(syl, w, 10).map((r) => [r.from, r.to]), [[0, 2], [2, 5], [5, 6]]);  // too narrow: one word per row
  assert.equal(wrapRows(syl.slice(0, 2), w, 200, 40)[0].width, 100);                            // the marker counts on row 1
});

test("alignX: center, left-right split and close split", () => {
  assert.equal(alignX(200, 1000, "left", "center", 40), 400);
  assert.equal(alignX(200, 1000, "left", "split", 40), 40);
  assert.equal(alignX(200, 1000, "right", "split", 40), 760);
  assert.equal(alignX(200, 1000, "left", "close", 40), 300);
  assert.equal(alignX(200, 1000, "right", "close", 40), 500);
  assert.equal(alignX(900, 1000, "right", "close", 40), 60);   // never past the margin
});

test("animFrame: the six line-change animations", () => {
  assert.equal(easeInOut(0), 0);
  assert.equal(easeInOut(1), 1);
  assert.deepEqual(animFrame("none", 0.3).new, { alpha: 1, scaleY: 1, reveal: 1 });
  const cf = animFrame("crossfade", 0.5);
  assert.ok(Math.abs(cf.old.alpha + cf.new.alpha - 1) < 1e-9);
  assert.equal(animFrame("fade", 0.2).old, null);
  assert.ok(animFrame("wipe", 0.5).new.reveal > 0.4 && animFrame("wipe", 0.5).new.reveal < 0.6);
  assert.equal(animFrame("flip", 0.25).new, null);                // first half: the old line folds away
  assert.equal(animFrame("flip", 0.25).old.scaleY, 0.5);
  const peak = Math.max(...[0.2, 0.25, 0.29, 0.33].map((p) => animFrame("bounce", p).new.scaleY));
  assert.ok(peak > 1.2, `bounce overshoots (${peak})`);
  assert.ok(Math.abs(animFrame("bounce", 1).new.scaleY - 1) < 1e-9);
});

// ---- stage lyrics: vertical position (Rae, 2026-11-24) ---------------------------------------
{
  // a 2-row page: rows step 60 + 10; a row is 40 above + 12 below its baseline
  const G = { ch: 600, rows: 2, lineH: 60, gap: 10, ascent: 40, descent: 12, bottom: 30, top: 50 };
  const block = (base, rows = 2) => ({ top: base - (rows - 1) * 70 - 40, bottom: base + 12 });

  test("stage position: bottom is the videoke layout whatever the screen", () => {
    assert.deepEqual([...STAGE_POSITIONS], ["bottom", "center"]);
    assert.equal(stageBaseline({ ...G }), 570);
    assert.equal(stageBaseline({ ...G, position: "bottom", mid: 100 }), 570);
    assert.equal(stageBaseline({ ...G, position: "sideways" }), 570, "an unknown value is the bottom layout");
  });

  test("stage position: center puts the block's middle on the screen's middle", () => {
    const base = stageBaseline({ ...G, position: "center", mid: 280 });
    const b = block(base);
    assert.equal((b.top + b.bottom) / 2, 280);
    // no screen middle given: the canvas middle
    const c = block(stageBaseline({ ...G, position: "center" }));
    assert.equal((c.top + c.bottom) / 2, 300);
    // four rows centre as a block too
    const f = block(stageBaseline({ ...G, rows: 4, position: "center", mid: 300 }), 4);
    assert.equal((f.top + f.bottom) / 2, 300);
  });

  test("stage position: center stays inside the canvas, with the count-in's room on top", () => {
    // the screen's middle is above the canvas (a tall guide): the block keeps `top` free
    const hi = block(stageBaseline({ ...G, position: "center", mid: -200 }));
    assert.equal(hi.top, 50);
    // the screen's middle is below the canvas foot: never lower than the bottom layout
    assert.equal(stageBaseline({ ...G, position: "center", mid: 2000 }), 570);
    // a canvas too short for both: the bottom layout
    assert.equal(stageBaseline({ ...G, ch: 120, position: "center", mid: 60 }), 90);
  });
}


// R14 (review, 2026-11-24): Remote on → off while the LAN address is still being fetched must not
// leave the QR showing.
test("remote glue: refreshQr does not draw the QR when Remote was turned off during its fetch", async () => {
  const saved = { document: globalThis.document, fetch: globalThis.fetch, location: globalThis.location, window: globalThis.window };
  const box = { cls: new Set(), classList: { add: (c) => box.cls.add(c), remove: (c) => box.cls.delete(c) } };
  const room = { textContent: "" };
  globalThis.document = { getElementById: (id) => (id === "remote-qr" ? box : id === "remote-room" ? room : null) };
  globalThis.location = { origin: "http://127.0.0.1:8080" };
  globalThis.window = {};
  let release;
  globalThis.fetch = () => new Promise((r) => { release = () => r({ json: async () => ({ lanUrl: "http://192.168.1.5:8080" }) }); });
  try {
    const settings = { "remote.enabled": true };
    const { glue } = glueHarness({ settings });
    const first = glue.refreshQr(true);      // fetching /api/remote/info…
    settings["remote.enabled"] = false;
    await glue.refreshQr(false);             // …the user turned Remote off
    release();
    await first;
    assert.equal(box.cls.has("show"), false, "the QR block stays hidden");
    assert.equal(room.textContent, "", "no room code drawn");
    // Control: on, with the address now known, it does draw.
    settings["remote.enabled"] = true;
    await glue.refreshQr(true);
    assert.equal(box.cls.has("show"), true);
    assert.match(room.textContent, /^[A-Z0-9]{6}$/);
  } finally {
    Object.assign(globalThis, saved);
    if (saved.document === undefined) delete globalThis.document;
    if (saved.location === undefined) delete globalThis.location;
    if (saved.window === undefined) delete globalThis.window;
  }
});
