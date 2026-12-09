/*
 * app.js — the player / orchestrator.
 *
 * Owns playback (queue, current song, load → synth + lyrics + guide), the
 * requestAnimationFrame loop (lyric sync, pitch guide, scoring, auto-tune), the
 * transport controls, and the "settings → app" glue (what each setting change
 * actually does). The page is ONE full-screen stage (its footer holds the panel buttons, the status
 * line and the seek bar); everything above it (Songs — with the queue as a tab — Mixer, Settings,
 * the song sheet, the dialogs, the adjust toast) is an overlay of one stack:
 *   - ui/overlay-stack.js : the stack's state (built here, shared by the two below)
 *   - ui/overlays-dom.js  : hidden / inert / scrim / focus / history for every overlay
 *   - ui/shell.js         : the footer's panel buttons, idle / kind, the toast's tick
 *   - ui/browse-ui.js     : the Songs panel's tabs (All · Artists · Rankings · Queue) and rankings table (M6)
 * The big UI surfaces are delegated:
 *   - library-ui.js  : song list (songs and artists), search results, queue rendering
 *   - settings-ui.js : the ⚙ panel (control ↔ Settings wiring)
 *   - backgrounds.js : the videos / photos / camera behind the lyrics (M11; app.js says when)
 *   - playback.js    : the playback state machine — a pick, the end-of-song hand-off, a failure and
 *                      its next copy, skip, stop, the phone's ▶ (the play* paths stay here)
 *   - stage-footer.js   : the status line, its − + steps and ⏭, the seek bar (a slider)
 *   - library-wiring.js : the list's rows and the song sheet's actions (Play now / Reserve / Play
 *                         next arrive here as actions: they need the playback state)
 * Everything else (audio, lyrics, melody/key, mic, settings store) lives in
 * its own module; this file wires them together.
 */

import { Catalog, digitsOnly, waitForSongList } from "./catalog.js";
import { AudioEngine } from "./audio.js";
import { EQ_BANDS, eqGainsFor } from "./music-fx.js";
import { resolveSynthQuality } from "./synth-quality.js";
import { createLoudnessMeter, createLoudnessStore, gainForDb, followGainDb } from "./loudness.js";
import { VideoEngine } from "./video.js";
import { YouTubeEngine } from "./youtube.js";
import { AudioFileEngine } from "./audiofile.js";
import { createPlayback, songTitle } from "./playback.js";
import { parseMidi, LyricsEngine, makeTickToSeconds } from "./lyrics.js";
import { StageLyricsEngine, LyricsSwitch } from "./lyrics-stage.js";
import { linesFromLyricFile, distributeLineTimes } from "./lyrics-formats.js";
import { ChordEngine } from "./chords.js";
import { Settings } from "./settings.js";
import { MicEngine } from "./mic.js";
import { extractMelody, PitchGuide, snapNote, detectKey, keyName } from "./melody.js";
import { createTitleCard, titleCardYields } from "./ui/title-card.js";
import { createPlayCounter } from "./play-counts.js";
// A file at fault is written down (§5.60); which copy plays next is playback.js's.
import { reportUnplayable, readFailureIsFile, mediaFailureIsFile } from "./unplayable.js";
import { Scorer } from "./scoring.js";
import { createVerdictFeed } from "./verdicts.js";
import { createParticipation, funScore, scoreModeOf, closeOutScore, floorOf, inLineAt } from "./fun-score.js";
import { createCommentDeck, toneOf, langOf, tierFor } from "./score-comments.js";
import { createLibraryWiring } from "./library-wiring.js";
import { createSettingsUI } from "./settings-ui.js";
import { createMidiMixer } from "./midi-mixer.js";
import { createReactions } from "./reactions.js";
import { createDurationHints } from "./duration-hints.js";
import { createScorePresentation } from "./score-presentation.js";
import { createQueue } from "./queue.js";
import { createSession } from "./session.js";
import { createLibraryView, enterDecision, watchForGroupedList, reresolveInPlace } from "./library-view.js";
import { createRankings } from "./rankings.js";
import { createSearchClient } from "./search-client.js";
import { createRemoteGlue } from "./remote-glue.js";
import { createRemoteHost } from "./remote-host.js";
import { buildLyricsDoc } from "./lyrics-doc.js";
import { cachedArrayBuffer, purgeStaleCaches, purgeAllCaches } from "./asset-cache.js";
import { collectAppData, restoreAppData, clearAppData } from "./store.js";
import { createOverlayStack, OVERLAY_DEFS } from "./ui/overlay-stack.js";
import { createOverlays } from "./ui/overlays-dom.js";
import { createShell } from "./ui/shell.js";
import { createBrowseUI } from "./ui/browse-ui.js";
import { createCalibrateUI } from "./ui/calibrate-ui.js";
import { keyToAction, resolveBindings, isFunctionKey } from "./ui/keymap.js";
import { createShortcutsUI } from "./ui/shortcuts-ui.js";
import { createInputMode } from "./ui/input-mode.js";
import { createGamepad } from "./ui/gamepad.js";
import { createNav } from "./ui/nav-dom.js";
import { createActions } from "./ui/actions.js";
import { createBackgrounds, resolveMode, shouldShow } from "./backgrounds.js";
import { setupKioskQuit } from "./kiosk.js";
import { initLibrarySettings } from "./library-settings.js";
import { installEasterEgg } from "./easter-egg.js";
import {
  createStageFooter, showsOnStatusLine, volumeOf, melodyOf, fmtClock,
  SEEK_STEP_SEC, VOLUME_STEP, VOLUME_MAX, TEMPO_STEP, OFFSET_STEP_MS,
} from "./stage-footer.js";

const $ = (id) => document.getElementById(id);
// Source-kind icon shown in the now-playing header (in place of the dial number).
const NP_ICON = { midi: "🎤", video: "🎞️", youtube: "🌐", audio: "🎵" };
const npIcon = (kind) => NP_ICON[kind] || "🎵";

// --- singletons -------------------------------------------------------------
const settings = new Settings();
const catalog = new Catalog();
const session = createSession({ catalog });
// The close-match (typo) index: a module Worker, or a sliced main-thread build without one.
// Built from the catalogue once it loads (buildSearchIndex); until then search is exact-only.
const searchClient = createSearchClient();
// The list's current VIEW (search / Recent / Favorites / YouTube append). It needs library-ui,
// which is built at boot, so it reaches it through a getter rather than a captured reference.
const libraryView = createLibraryView({
  catalog, settings,
  getLib: () => lib,
  setStatus: (m) => setStatus(m),
  youtubeSupported: () => YouTubeEngine.supported,
  getQueueIds: () => queue.list.map((s) => s.id),   // live: the keep-set spans three owners
  getRecentIds: () => session.recent,
  getRecentSongs: () => session.recentSongs(),
  warmYoutube: () => { if (youtube) youtube.warm(); },
  searchClient,
  getFuzzy: () => settings.get("search.fuzzy"),
  fuzzyBelow: () => settings.get("search.fuzzyBelow"),
  // M8: a number typed by a digit key is a song search — the All tab. The
  // switch (onBrowseTab) draws that tab from the field's text, so typeDigits does not draw again.
  showAllTab: () => {
    if (browseTab() === "all") return false;
    showBrowseTab("all");
    return true;
  },
});
const audio = new AudioEngine();
// Read once, before anything builds the AudioContext: Light changes its sample rate (synth-quality.js).
audio.setSynthQuality(resolveSynthQuality(settings.get("audio.synthQuality"), navigator));
{ const now = document.getElementById("set-synth-quality-now"); if (now) now.textContent = audio.synthQuality === "light" ? "Light" : "Full"; }
const reactions = createReactions({ settings, audio });
const durations = createDurationHints();
const score = createScorePresentation({ settings });
const rankings = createRankings();   // the leaderboard (karaeoke.rankings.v1), one row per scored song
// Play counts (play-counts.js; countPlayTick feeds it). Up here because the playback machine is
// handed it when it is built, below.
const playCounter = createPlayCounter();
// M10 (plan §5.20): each song's learned music loudness (karaeoke.loudness.v1) and the meter that
// learns it while the song plays. Driven by the loudness controller below (loudnessBegin / tick).
const loudStore = createLoudnessStore();
const loudMeter = createLoudnessMeter();
let lyrics, mic, pitchGuide, video, youtube, chordEngine, audioFile; // created at boot (need the DOM)
let lib, settingsUI, midiMixer, songSheet, titleCard, shortcutsUI;  // UI modules (created at boot)
let libWiring;                   // the list's rows and the song sheet (library-wiring.js; lib / songSheet are its)
let browseUI;                    // the Songs panel's tabs and the rankings view (created at boot)
let stack, overlays, shell; // the stage-first shell (created at boot — see buildShell)
let inputMode, nav, actions;     // keys and D-pad (created at boot — see buildKeys)
let gamepad = null;              // a game controller pressing the same keys (ui/gamepad.js, 2026-11-30)
let footer = null;               // the stage footer: status line, − + steps, ⏭ (stage-footer.js; buildShell)
let seekBar = null;              // …and its seek bar on the bottom edge, a slider (footer.seekBar)
// id → the element registered for that overlay, kept beside the overlays.register calls: the
// D-pad's scope is the top modal's element (nav.getOverlayEl).
const overlayEls = new Map();
let stageKind = "";              // the loaded song's kind as last told to the shell ("" = none)
// M11: the background behind the lyrics (backgrounds.js on #bg-layer). Created at boot; null when
// it could not be built — every caller checks, because a background must never break the player.
let bg = null;

let remoteHost;                  // host↔phone relay driver (created at boot)

// --- mutable player state ---------------------------------------------------
// The queue owns its own two parallel arrays (song + who reserved it); every mutation renders,
// persists and pushes to the phones through this one callback.
const queue = createQueue({
  onChange() {
    renderQueueView();
    saveSession();
    if (remoteHost) remoteHost.push();
  },
});
let current = null;
let currentBy = "";              // who queued the NOW-PLAYING song via the remote ("" if host-added)
let media = audio;    // the engine driving the current song (audio=MIDI, video=VIDEO, youtube=YOUTUBE, audioFile=AUDIO)
let userPaused = false;   // true only when the user paused (the auto-advance exception)
let autoAdvancing = false; // guard so the idle auto-advance fires once
let playDelayTimer = null; // delays music start until ~1s before the title card fades
let midiLoadNo = 0;        // the synth load of the MIDI song on stage (audio.loadSong) — its refusal fails THAT song (§5.60)
let lastParsed = null;
let currentKey = null;
let pendingUnsyncedLines = null; // AUDIO song: unsynced .txt lines awaiting duration-based timing
// The phones' lyric document (M7). `songRev` counts loaded songs: each play* bumps it once the
// song's lyrics are in, and it rides in getNowPlaying() so a phone knows to fetch the new
// document. `revSong` is the song it was bumped for — `current` is written BEFORE a play*'s
// first await, so for a moment it can name a song whose lyrics are not loaded yet.
let songRev = 0;
let revSong = null;
let songDocDur = -1;             // the duration the last published document carried (-1 = none sent)
let currentMelodyChannel = -1;
let scorer = null;               // scoring.js Scorer for the current MIDI song (null = nothing to score)
let verdictFeed = null;          // verdicts.js feed judging `scorer`'s notes (null whenever scorer is)
// Scoring modes (S3): score.mode and score.difficulty are read once per pick (startSongScoring), like
// the real scorer's difficulty. `funPart` measures how much was sung, on every song kind, while fun
// scoring is possible (mode fun / auto); null in real mode. One comment deck lives as long as the app,
// so no comment repeats until its tier has been used up.
let scoreModeNow = "real";
let funDifficulty = "normal";
let funPart = null;
const commentDeck = createCommentDeck();

// The playback state machine (playback.js): a pick, the end-of-song hand-off, a failure and its next
// copy, a skip, a stop, the phone's ▶. It owns the state only it writes (`loadingSong`, `endGuard`,
// the play ticket — read here as playback.loadingSong / .endGuard / .isStale). The player state
// above is written by the play* paths and the transport too, so it stays here and goes in as live
// accessors, read at call time (§5.29 rule 3).
const playback = createPlayback({
  state: {
    get current() { return current; }, set current(v) { current = v; },
    get currentBy() { return currentBy; }, set currentBy(v) { currentBy = v; },
    get media() { return media; },
    get userPaused() { return userPaused; }, set userPaused(v) { userPaused = v; },
    get autoAdvancing() { return autoAdvancing; }, set autoAdvancing(v) { autoAdvancing = v; },
  },
  synth: audio,
  players: { youtube: playYoutube, video: playVideo, audio: playAudio, midi: playMidi },
  ensureEngine,
  queue,
  songInfo: (s) => libraryView.songInfo(s),   // the song sheet's order of copies (§5.60)
  reportUnplayable,
  counter: playCounter,
  durations,
  score,
  finishSong: finishScoring,
  settings,
  onPick: () => { pendingUnsyncedLines = null; startSongScoring(); },   // an AUDIO song's unsynced lines wait for their own song
  ui: {
    // The shell is made in boot: read at call time. Idle hides the seek bar — focus on it goes first.
    setIdle: (on) => { if (on && seekBar) seekBar.leave(); shell.setIdle(on); },
    setStageKind, clearStage, setPlayIcon, setStatus, showAdjust,
    push: () => { if (remoteHost) remoteHost.push(); },
  },
});
const { playNow, advanceQueue, endOfSong, skipCurrent, onSongFailed, songHasEnded, stopSong, remotePlay } = playback;

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
async function boot() {
  document.body.classList.add("booting"); // hairline sweep across the top of the stage until the catalog lands
  purgeStaleCaches(); // drop the old service-worker cache; keep our asset cache

  // One lyric surface, two styles (lyrics.style): the smooth-scrolling column, or the
  // fixed-row videoke "stage" (lyrics-stage.js). LyricsSwitch keeps both loaded.
  lyrics = new LyricsSwitch(
    new LyricsEngine($("lyrics"), {
      lineCount: settings.get("lyrics.lineCount"),
      smooth: settings.get("lyrics.smooth"),
      mergeLines: settings.get("lyrics.mergeLines"),
    }),
    new StageLyricsEngine($("lyrics"), stageLyricOptions()),
    settings.get("lyrics.style"),
  );
  mic = new MicEngine(audio, settings);
  pitchGuide = new PitchGuide($("pitch-guide"), settings);
  chordEngine = new ChordEngine($("chords"), { simplify: settings.get("chords.simplify") });
  video = new VideoEngine($("kv"), $("kva"), audio); // VIDEO-song playback (picture + offset audio; key-shift via shared chain)
  youtube = new YouTubeEngine($("ytplayer")); // YOUTUBE-song playback (credentialless iframe)
  audioFile = new AudioFileEngine($("kaudio"), audio); // AUDIO-song playback (WebAudio + pitch-shift)
  youtube.onState = () => { if (media === youtube) setPlayIcon(); }; // keep transport icon in sync with YT state
  // Unload on end → no suggested-videos screen. Not while another song loads (A7): `media` stays
  // the YouTube engine until the next play* takes over (a cold-start MIDI song waits seconds for the
  // soundfont), and ending it then ran the hand-off over the song the user had just picked — the
  // queue head replaced it, or the home layer covered it. The same `loadingSong` rule songHasEnded keeps.
  youtube.onEnded = () => { if (media === youtube && !playback.loadingSong) endOfSong(); };
  youtube.onError = (code) => onYoutubeError(code);                  // embed-blocked/unavailable → skip + remember
  video.onError = (why, code) => onMediaError("video", why, code);   // missing/corrupt file → next copy / skip, don't hang
  audioFile.onError = (why, code) => onMediaError("audio", why, code);
  // The synth refused a MIDI song it was handed (§5.60): only the load on stage counts — a late answer
  // about an earlier song never fails the one playing now.
  audio.onLoadError = (loadNo, why) => {
    if (loadNo !== midiLoadNo || media !== audio || !current || current.kind !== "midi") return;
    console.warn("The synth refused the song:", why);
    onSongFailed({ song: current, fault: true, reason: `the synth refused it: ${why}`,
      message: `"${songTitle(current)}" could not be played — skipping.` });
  };
  // M11 (plan §5.22): videos, photos or the camera behind the lyrics. Its list is fetched once the
  // catalogue has loaded (startBackgrounds); until then it shows nothing.
  try {
    bg = createBackgrounds({
      el: $("bg-layer"),
      settings,
      fetchList: () => fetch("/api/backgrounds").then((r) => r.json()),
      onStatus: (m) => setStatus(m),   // "camera blocked", …
    });
  } catch (e) {
    bg = null;
    console.error("Backgrounds unavailable:", e);
  }

  // The song list and the song sheet (library-wiring.js, I10): a row opens the sheet, the sheet's
  // choice acts on the queue and the list. What needs the playback state is ours, as `actions`.
  libWiring = createLibraryWiring({
    libraryView, queue,
    ui: {
      openOverlay: (id, o) => overlays.open(id, o),   // the overlays are made in buildShell: read at call time
      closeOverlay: (id) => closeOverlay(id),
      isOpen: (id) => !!overlays && overlays.isOpen(id),
      queueTabShown: () => queueTabShown(),
      setStatus: (m) => setStatus(m),
    },
    actions: {
      playNow: (song, by) => playNow(song, by),
      enqueue: (song) => enqueue(song),
      playNext: (song, by) => playNextSong(song, by),
    },
  });
  lib = libWiring.lib;
  songSheet = libWiring.songSheet;
  // M6: the Songs panel's tabs (and the Queue tab's count) and the rankings table. It draws the
  // controls only; the list is still library-ui's, and what it shows is library-view's.
  browseUI = createBrowseUI({
    tabsEl: $("browse-tabs"), paneEl: $("browse-pane"),
    // mode: the Rankings view shows real OR fun scores (scoring modes S4); its players and
    // difficulties are that mode's own, and `modes` says whether the Real / Fun chips appear.
    getRankings: ({ player = "", difficulty = "", mode = "real" } = {}) => ({
      rows: rankings.top({ player, difficulty, mode, limit: 50 }),
      players: rankings.players({ mode }),
      difficulties: rankings.difficulties({ mode }),
      modes: rankings.modes(),
    }),
    onTab: onBrowseTab,
    onClearRankings: () => { clearRankingsAsk(); },
  });
  // Until the catalogue is in, the list says so (R36: the field and the panel work meanwhile).
  lib.renderList([], { title: "Loading the song list…", hint: "Type to search — the results appear once it is in." });
  titleCard = createTitleCard({ el: $("title-card") });   // the videoke-style intro card (Rae, 2026-11-24)
  settingsUI = createSettingsUI({
    settings, mic, onToggleMic: toggleMic, onCalibrate: openCalibration, onEraseAll: eraseAllData,
    onExportData: exportAppData, onImportData: importAppData,
    // R35: Reset to defaults asks first (Cancel focused, Back = Cancel).
    confirmReset: () => overlays.confirm({
      title: "Reset every setting?",
      text: "Every setting goes back to its default — custom shortcuts, the microphone latency and the EQ too.",
      okLabel: "Reset",
    }),
  });
  midiMixer = createMidiMixer({ container: $("midi-mixer"), audio });
  remoteHost = createRemoteHost({
    getSnapshot: () => remoteGlue.snapshot(),
    // Push the new state the moment a guest command lands (a pause, a refusal's notice) instead of
    // on the next ~1 s tick — the phone's round trip. Inside a POST this coalesces into ONE
    // follow-up POST, and that one acks the command, so it cannot loop.
    applyCommand: (cmd) => { remoteGlue.applyCommand(cmd); remoteHost.push(); },
    // Read after every accepted POST, so "Instant updates" off closes the event stream and on
    // opens it without rebuilding the host (its command-seq bookkeeping survives the change).
    push: () => !!settings.get("remote.push"),
    // The relay restarted or the room lapsed: it no longer holds this song's lyric document.
    onRelayReset: () => { publishCurrentSong(); remoteGlue.adminChanged(true); },
    onPushStatus: () => updatePushStatus(),   // "Phones: instant / polling" in ⚙ Remote and on the Queue tab
  });
  mic.onStatus = (m) => { $("mic-status").textContent = m; settingsUI.updateMicBtn(); };
  buildShell();          // the overlay stack, every overlay, the stage footer and the home layer

  applyVisualSettings();
  applyGuideSettings();
  applyChordSettings();
  applyMidiMode();
  applyRemoteMode();
  applyFontSize();       // set the text scale before first paint of the list/guide
  applyTheme();          // color theme: dark / light / auto (follows the OS)
  applyOverscan();       // TV overscan inset → --overscan
  applyKeyHints();
  applyKeypad();         // the home hint follows keypad.enabled
  settingsUI.syncSettingsUI();
  applyBluetoothMode();
  // M10: hand the engine the music-bus settings now. It keeps them until its context and synth
  // exist, so an audio or video song played before any MIDI song (no ensureEngine) gets the EQ.
  audio.setTransposeDrums(!!settings.get("audio.transposeDrums"));
  applyMusicFx();

  // Wired BEFORE the catalogue loads (R36: the search field and ⚙ used to do nothing until it
  // arrived — seconds on a TV box, a minute on a first build). Nothing here awaits, so no input
  // can land between buildShell's keys and these. What needs the catalogue waits for it
  // (catalogReady): typed text and ⟲ / ★ are drawn once it is in.
  wireUI();
  // The shortcut list goes in BEFORE settings-ui wires its search: that index is built once.
  shortcutsUI = createShortcutsUI({
    el: $("set-shortcuts"),
    getOverrides: () => settings.get("keys.bindings"),
    setOverrides: (o) => settings.set("keys.bindings", o),
  });
  shortcutsUI.render();
  settingsUI.wireSettings();
  settings.onChange(onSettingChanged);
  // The phone's Host tab (§5.59): any change, from the panel, a phone or a reset, re-describes it.
  settings.onChange(() => remoteGlue.adminChanged());

  try {
    await loadSongList();
    setSongCount(libraryView.songCount());   // M7: songs, not files, once the catalogue has them
    durations.load(); // learned song lengths → queue ETA on the phones
    // "Tonight's recap" was removed (Rae, 2026-11-24): forget its stored log once.
    try { localStorage.removeItem("karaeoke.recap.v1"); } catch { /* storage blocked */ }
    libraryView.loadYoutubeCache(); // re-register persisted YouTube songs so favorites/recent/queue resolve them
    libraryView.loadBlocked();      // hide videos that previously failed to embed
    libraryView.seedServerBlocklist();
    libraryView.loadFavorites();    // restore starred songs (resolved by id) before the first render
    renderBrowse();                 // the tabs (shown once a catalogue is in)
    catalogReady = true;
    // What was typed (or ⟲ / ★ pressed) while the list loaded is drawn now; else the whole library.
    const typed = $("search").value;
    if (typed.trim() || libraryView.recentMode || libraryView.favoritesMode) libraryView.showAll(typed);
    else libraryView.renderAll();
    loadSession(); // restore queue + recently-played (no auto-play)
    // Its own task, not awaited: the hand-off copies every title + artist, and should not
    // lengthen the task that paints the list. Close matches start once the index is ready.
    setTimeout(buildSearchIndex, 0);
    // M7 (A7): a list from the build's first phase (files only) — the songs follow in place.
    if (catalog.phase === 1) watchForSongs();
  } catch (e) {
    setStatus("Could not load the song list. Rebuild it in Settings → Library.", { error: true });
    console.error(e);
    footer.setSongText("No catalogue");   // the status line said "Loading…" for good (review R11)
    updateStatusLine();
    libraryView.renderCatalogError();
  } finally {
    document.body.classList.remove("booting");
  }
  startBackgrounds();    // M11: the background list, after the catalogue (never awaited)
  requestAnimationFrame(tick);
}

// ---------------------------------------------------------------------------
// The stage-first shell: one overlay stack, the DOM side of every overlay, the stage footer
// and the home layer. Ownership is split on purpose (each owner is the only writer):
//   - overlays-dom: `hidden`/`.open` on every overlay, `inert`, #scrim, focus, history,
//     body[data-ov] / body[data-panel];
//   - shell: the footer's panel buttons and its auto-hide (body.foot-hidden), body[data-idle] /
//     [data-kind];
//   - app.js: WHEN the stage is idle, what kind of song is loaded, whether it is playing.
// ---------------------------------------------------------------------------
function buildShell() {
  // The stack takes one onChange at construction, so changes fan out to every subscriber
  // (overlays-dom and the shell subscribe themselves).
  const stackSubs = new Set();
  stack = createOverlayStack({ onChange: (c) => { for (const fn of stackSubs) fn(c); } });
  stack.subscribe = (fn) => { stackSubs.add(fn); return () => stackSubs.delete(fn); };

  overlays = createOverlays({ stack });
  // The list sits in a panel that is display:none until it opens, so it can only measure its
  // rows (and fill its viewport) once the panel is laid out: re-measure on the next frame.
  const remeasure = () => requestAnimationFrame(() => lib.refresh());
  const first = (root, sel) => (root ? root.querySelector(sel) : null);
  const reg = (id, opts) => { overlayEls.set(id, opts.el || null); overlays.register(id, opts); };
  // Initial focus depends on the input mode (§4.2 table): a D-pad lands on a row / a category,
  // touch and mouse on the search field (so the keyboard comes up, or typing just works).
  const keysMode = () => !!inputMode && inputMode.mode === "keys";
  reg("search", {
    el: $("ov-search"),
    // Keys: the last focused row (the roving one — a song or, on the Artists tab, an artist),
    // else the first; an empty list → the field. The Rankings tab hides the list: its first
    // control, else the selected tab. Touch / mouse: the field. The Queue tab (2026-11-24): keys
    // → the first queue row (Enter opens the song sheet, never a removal); touch / mouse, or an
    // empty queue → the Queue tab itself (no keyboard popping up over the queue on a phone).
    initialFocus: () => {
      if (browseTab() === "queue") {
        if (keysMode() && lib.focusQueueRow(0)) return document.activeElement;
        return selectedTabEl() || $("search");
      }
      if (keysMode()) {
        if (browseTab() === "rankings") return rankingsFocusTarget() || $("search");
        if (lib.focusRow()) return document.activeElement;
      }
      return $("search");
    },
    // Opened for the queue (Q, Green, the queue count) → the Queue tab. Opened any other way (the
    // Songs button, F1, S, /, a digit) while it was left on the Queue tab → All: search means
    // search. Runs before the initial focus (overlays-dom focuses after onOpen).
    onOpen: () => {
      const want = songsOpenTab || (browseTab() === "queue" ? "all" : null);
      songsOpenTab = null;
      if (want) showBrowseTab(want);
      remeasure();
    },
    onClose: () => { digitOpened = false; songsOpenTab = null; },   // M8: only an open panel can be "opened by a digit"
  });
  reg("mixer", { el: $("ov-mixer"), initialFocus: () => first($("midi-mixer"), "input, button") });
  reg("settings", {
    el: $("settings-panel"),
    initialFocus: () => (keysMode() && first($("settings-panel"), ".set-cat:not(.filtered-out) > summary")) || $("set-search"),
    onOpen: settingsUI.onOpen,
  });
  // A sheet opens above a panel without closing it; Back closes it; focus starts on its first
  // action (library-wiring's openSheet renders the buttons before it opens the overlay).
  reg("song", { el: $("ov-song"), initialFocus: () => songSheet.firstButton() });
  reg("adjust", { el: $("ov-adjust") });
  // The calibration dialog (M9) is built on first use (openCalibration), hence the closures:
  // focus its step's first button; any close (Back, the scrim, Cancel) stops a measurement.
  reg("calibrate", {
    el: $("ov-calibrate"),
    initialFocus: () => (calibrateUI ? calibrateUI.firstButton() : null),
    onClose: () => { if (calibrateUI) calibrateUI.close(); },
  });
  reg("confirm", { el: $("ov-confirm"), initialFocus: () => $("ov-confirm-cancel") });
  overlays.wire();

  shell = createShell({ overlays, stack, settings, actions: { fullscreen: toggleFullscreen, queue: (el) => toggleQueueTab(el) } });
  shell.wire();
  // The stage footer (stage-footer.js, I10): the status line's − + steps, ⏭ and the seek bar (Rae,
  // 2026-11-24). It changes settings and asks for the rest: ⏭ and every seek are app.js's.
  footer = createStageFooter({
    settings,
    actions: { showAdjust, next: () => nextKey(), canSeek, seekBy, seekFraction },
  });
  footer.wire();
  seekBar = footer.seekBar;
  updateStatusLine();
  // Kiosk host (serve-lan.sh on a Steam Deck, Rae 2026-11-25): the footer's Exit button, shown only
  // when the server runs with --kiosk and this is its own screen. The launcher closes the browser.
  setupKioskQuit({
    button: $("btn-quit"),
    confirm: (opts, openOpts) => overlays.confirm(opts, openOpts),
    onStopped: () => {
      stopSong();
      const s = $("quit-screen");
      if (s) s.hidden = false;
    },
    onError: (msg) => setStatus(msg, { error: true }),
    closeWindow: () => { try { window.close(); } catch { /* not script-closable: the launcher closes it */ } },
  }).catch(() => {});
  initLibrarySettings();   // Settings → Library (song packs M4): the song list's status, Rebuild, the gear's dot

  buildKeys();   // input mode, D-pad navigation, the named actions, the one key router, media keys
  installEasterEgg();   // ↑↑↓↓←→←→ A B Enter (Rae, 2026-11-25): watches keys in the capture phase, routes none

  // An open or closing panel reflows the stage beside it (never over the lyrics), and the
  // overscan inset moves it in from the edges. The stage lyric canvas re-measures itself; the
  // pitch guide only did on a window resize, so watch its box too.
  if (typeof ResizeObserver === "function") {
    let raf = 0;
    const ro = new ResizeObserver(() => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => { if (pitchGuide) pitchGuide.resize(); });
    });
    const pg = $("pitch-guide");
    if (pg) ro.observe(pg);
    // The footer (status line, panel buttons, seek bar) sits over the bottom of the stage and
    // wraps by size. Publish its real height as --foot-h so the flow and the home layer keep that
    // strip clear: the lyrics never sit under it.
    const foot = $("stage-foot");
    if (foot) new ResizeObserver(() => {
      document.documentElement.style.setProperty("--foot-h", `${Math.ceil(foot.getBoundingClientRect().height)}px`);
    }).observe(foot);
  }
}

/** Close an overlay if it is open (a no-op otherwise). */
function closeOverlay(id) {
  if (overlays && overlays.isOpen(id)) overlays.close(id);
}

// ---------------------------------------------------------------------------
// Browse (M6, plan §5.6 / §5.9): the Songs panel's tabs (All · Artists · Rankings). browse-ui.js
// draws them and the rankings table; the list is still the one virtual list (library-ui), and what
// it shows is library-view's — every song, best match first (the songbook / type chips and the
// sort were removed on 2026-11-24). A reload starts on All.
// ---------------------------------------------------------------------------
const browseTab = () => (browseUI ? browseUI.tab : "all");
/** Switch the Songs panel to tab `id`; a no-op when it is already there (onBrowseTab does the work). */
function showBrowseTab(id) { if (browseUI && browseUI.tab !== id) browseUI.setTab(id); }
/** The Songs panel's selected tab button (null before the catalogue loads). */
function selectedTabEl() {
  const tabs = $("browse-tabs");
  return (tabs && !tabs.hidden && tabs.querySelector('[role="tab"][aria-selected="true"]')) || null;
}
/** The queue is on screen: the Songs panel is open on its Queue tab. */
const queueTabShown = () => overlays.isOpen("search") && browseTab() === "queue";

// The tab the next opening of the Songs panel lands on (openQueueTab sets it; onOpen reads it).
let songsOpenTab = null;
// The catalogue has loaded and the list has been drawn from it (boot). Until then the search field,
// a digit and ⟲ / ★ only record what was asked; boot draws it (R36).
let catalogReady = false;
/**
 * Show the queue — Q, the Green key, the "Open queue" shortcut and the queue count (Rae,
 * 2026-11-24: the queue is a tab of Songs, after Rankings). Closed → open on the Queue tab;
 * open on another tab → switch to it (keys: onto the first row). False under the song sheet or a
 * dialog (it would swap the panel the sheet was opened from).
 */
function openQueueTab(opener = null) {
  if (sheetOrDialogOnTop()) return false;
  if (overlays.isOpen("search")) {
    showBrowseTab("queue");
    if (inputMode && inputMode.mode === "keys" && !lib.focusQueueRow(0)) focusSelectedTab();
    return true;
  }
  songsOpenTab = "queue";
  overlays.open("search", opener ? { opener } : undefined);
  const ok = overlays.isOpen("search");
  if (!ok) songsOpenTab = null;
  return ok;
}
/** The queue count in the queue bar: the Queue tab, or closes the panel when that is what shows. */
function toggleQueueTab(opener) {
  if (queueTabShown() && stack.top() === "search") { overlays.close("search"); return; }
  openQueueTab(opener);
}

/** (Re)build the tabs — after the catalogue loads and after a rebuild. */
function renderBrowse() {
  if (browseUI) browseUI.render();
}

/** browse-ui's onTab: what the list shows on each tab. */
function onBrowseTab(id) {
  const list = $("song-list");
  const qv = $("queue-view");
  const q = $("search").value;
  cancelSearchDebounce();               // a keystroke's pending render belongs to the old tab
  libraryView.cancelYoutubeSearch();
  // The queue view shows on the Queue tab only; focus inside it when it goes moves to the tab.
  if (qv && id !== "queue" && !qv.hidden) {
    const had = qv.contains(document.activeElement);
    qv.hidden = true;
    if (had) focusSelectedTab();
  }
  if (id === "rankings" || id === "queue") {
    libraryView.leaveSpecialViews();    // Recent / Favorites are views of the All tab
    libraryView.showNone();             // nothing late (a close tier, YouTube) draws into the hidden list
    if (list) {
      const had = list.contains(document.activeElement);
      list.hidden = true;               // the rankings table (browse-pane) or the queue takes its place
      if (had) focusSelectedTab();
    }
    if (id === "queue" && qv) qv.hidden = false;
    return;
  }
  if (list) list.hidden = false;        // BEFORE drawing: the virtual window reads the list's height
  if (id === "artists") {
    libraryView.leaveSpecialViews();
    libraryView.showArtists(q);         // the field's text filters artist names on this tab
  } else {
    libraryView.showAll(q);             // the current search (or Recent / Favorites), re-run
  }
}

function focusSelectedTab() {
  const tabs = $("browse-tabs");
  const t = tabs && tabs.querySelector('[role="tab"][aria-selected="true"]');
  if (t) t.focus({ preventScroll: true });
}

/** Keys on the Rankings tab: the first control of the rankings view, else the selected tab. */
function rankingsFocusTarget() {
  const pane = $("browse-pane");
  const first = nav && pane && !pane.hidden ? nav.focusables(pane)[0] : null;
  const tabs = $("browse-tabs");
  return first || (tabs && tabs.querySelector('[role="tab"][aria-selected="true"]')) || null;
}

// "Clear" in the rankings view — behind the confirm dialog (Cancel first; Back = Cancel).
async function clearRankingsAsk() {
  const n = rankings.all().length;
  if (!n) return;
  // Clear empties both views: say so when fun scores exist, so a tap from the Fun view is not a surprise.
  const both = rankings.modes().length > 1 ? " (real and fun)" : "";
  const ok = await overlays.confirm({
    title: "Clear the rankings?",
    text: `${n} ${n === 1 ? "entry" : "entries"}${both} will be removed.`,
    okLabel: "Clear",
  });
  if (!ok) return;
  rankings.clear();
  if (browseUI) browseUI.refreshPane();
  setStatus("Rankings cleared");
  // The Clear button hides with the last row: never leave focus on <body> inside the open panel.
  const a = document.activeElement;
  if (overlays.isOpen("search") && (!a || a === document.body || !a.isConnected || (a.closest && a.closest("[hidden]")))) {
    const t = rankingsFocusTarget();
    if (t) t.focus({ preventScroll: true });
  }
}

// One leaderboard row per scored song (plan §5.9): the same condition as the score card (a
// result exists), plus score.rankings. It reads `current` / `currentBy`, so it runs BEFORE
// clearStage(). It must never throw: endOfSong has to reach the queue hand-off.
function logRanking(res) {
  if (!res || !current || !settings.get("score.rankings")) return;
  try {
    rankings.add({
      player: currentBy || settings.get("score.hostPlayer"),
      songId: current.id,
      song: current.name,
      artist: current.artistName,
      score: res.score,
      difficulty: res.difficulty || "normal",
      mode: res.mode === "fun" ? "fun" : "real",   // S3: the Rankings show real singing by default
      at: Date.now(),
    });
    if (browseUI) browseUI.refreshPane();
  } catch (e) {
    console.error("Could not record the ranking:", e);
  }
}

// ---------------------------------------------------------------------------
// Keys and D-pad (M4, plan §4.3). ONE keydown listener on the document, bubble phase, decides
// what a key means. The protocol is `defaultPrevented`: a widget that handles a key (the song
// list, the search fields, a native control) prevents it and the router ignores it; a widget
// that wants the router to take over (a list edge) does not. No key is handled twice.
// Installed from buildShell, so the keys work while the catalogue is still loading.
// ---------------------------------------------------------------------------
const DIALOGS = new Set(["calibrate", "confirm"]);
// The song sheet is modal too: a panel shortcut must not open (or swap) a panel beneath it.
const sheetOrDialogOnTop = () => { const t = stack.top(); return DIALOGS.has(t) || t === "song"; };
// A single-line text field: it releases ArrowUp / ArrowDown (a text field owns only Left/Right).
const LINE_TYPES = /^(text|search|url|email|tel|password)$/;
const isLineField = (el) => !!el && el.tagName === "INPUT" && LINE_TYPES.test(el.type);
const noMods = (e) => !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey;
// Is the caret (no selection) at the start (ArrowLeft) or end (ArrowRight) of a field's text?
// A type without the selection API (email) counts as at the edge, so it can never trap focus.
const caretAtEdge = (el, key) => {
  const s = el.selectionStart, end = el.selectionEnd;
  if (s == null || end == null) return true;
  if (s !== end) return false;
  return key === "ArrowLeft" ? s === 0 : s === el.value.length;
};

function buildKeys() {
  inputMode = createInputMode();   // html[data-input] = touch | mouse | keys (hints, the ring's grow)
  inputMode.wire();
  nav = createNav({
    stack,
    getOverlayEl: (id) => overlayEls.get(id) || null,
    // The footer is always on screen (the idle home has nothing to focus since its tiles went,
    // 2026-11-24): it is the bare stage's scope, and the D-pad enters it on Songs.
    getBarRoot: () => $("stage-foot"),
    // M11: while the background layer shows its "Tap to start camera" button (data-tap), a D-pad reaches it.
    // I13: the seek bar, the footer's sibling, is a slider: ↓ from the footer reaches it (nav-dom A12).
    getExtraRoots: () => {
      const l = $("bg-layer"), seek = $("seek-track");
      return [...(l && l.hasAttribute("data-tap") ? [l] : []), ...(seek ? [seek] : [])];
    },
    getBarEntry: () => $("toggle-lib"),
  });
  // A handler returns false for "not handled" (the key goes through); anything else = handled.
  // `bgNext` (M11) is handled only while a clip or a photo is on the stage, so otherwise the
  // Yellow key is never swallowed.
  actions = createActions({
    back: () => goBack(),
    digit: (d) => digitKey(d),                       // M8: a digit opens Songs with it in the search
    playPause: (arg) => playPauseKey(arg),
    next: () => nextKey(),
    restart: () => { if (!restartSong()) return false; showAdjust("Restart"); return true; },
    stop: () => stopSong(),
    keyUp: () => footer.adjustKey(1),
    keyDown: () => footer.adjustKey(-1),
    tempoUp: () => footer.adjustTempo(TEMPO_STEP),
    tempoDown: () => footer.adjustTempo(-TEMPO_STEP),
    seekBack: () => seekByKey(-SEEK_STEP_SEC),       // I13: j, Rewind, the pad's right stick ←
    seekForward: () => seekByKey(SEEK_STEP_SEC),
    offsetUp: () => footer.nudgeOffset(OFFSET_STEP_MS),
    offsetDown: () => footer.nudgeOffset(-OFFSET_STEP_MS),
    melodyToggle: () => footer.stepMelody(),          // F2 / M / Blue: the next of the five levels
    melodyUp: () => footer.stepMelodyBy(1),
    melodyDown: () => footer.stepMelodyBy(-1),
    volumeUp: () => footer.adjustVolume(VOLUME_STEP),
    volumeDown: () => footer.adjustVolume(-VOLUME_STEP),
    // F1: Songs open / closed. Under the song sheet or a dialog it does nothing (not beneath them).
    searchToggle: () => {
      if (sheetOrDialogOnTop()) return false;
      if (stack.top() === "search") overlays.close("search"); else overlays.open("search");
      return true;
    },
    // F8: the pitch-guide band on / off.
    guideToggle: () => {
      const on = !settings.get("guide.enabled");
      settings.set("guide.enabled", on);
      showAdjust(`Pitch guide ${on ? "on" : "off"}`);
      return true;
    },
    openSearch: () => {
      if (sheetOrDialogOnTop()) return false;       // a dialog / the song sheet is on top: not under it
      if (overlays.isOpen("search")) {
        if (browseTab() === "queue") showBrowseTab("all");   // search means search
        $("search").focus();
        return true;
      }
      overlays.open("search");
      return true;
    },
    openQueue: () => openQueueTab(),               // the Songs panel's Queue tab (2026-11-24)
    // A controller's Menu (2026-11-30): Settings open / closed. Not under the song sheet or a dialog.
    openSettings: () => {
      if (sheetOrDialogOnTop()) return false;
      if (stack.top() === "settings") overlays.close("settings"); else overlays.open("settings");
      return true;
    },
    fullscreen: () => { toggleFullscreen(); return true; },
    bgNext: () => {
      if (!bgNext()) return false;
      showAdjust("Next background");   // a key-driven change says what it did, as the others do
      return true;
    },
  });
  document.addEventListener("keydown", routeKey);
  // A game controller (Xbox, Steam Deck): its presses become the keys above (ui/gamepad.js).
  gamepad = createGamepad({
    enabled: settings.get("keys.gamepad") !== false,
    // ⚙ → Keys & controller: which controller the browser sees, and whether its layout is standard
    onStatus: (text) => { const el = $("set-gamepad-status"); if (el) el.textContent = text; },
  });
  gamepad.start();
  wireTypeToSearch();
  wireDigits();
  wireMediaSession();
}

// The effective key table: the defaults (ui/keymap.js) with the stored overrides (⚙ → Keyboard
// shortcuts) applied. Re-resolved when keys.bindings changes (onSettingChanged).
let keyTable = resolveBindings(settings.get("keys.bindings"));

function routeKey(e) {
  // 1. a widget already handled it (an IME composition is the field's too)
  if (e.defaultPrevented || e.isComposing) return;
  // 2. where focus is
  const a = document.activeElement;
  const ctx = {
    typing: !!a && ((/^(INPUT|TEXTAREA)$/.test(a.tagName) && !/^(range|checkbox|radio|button|color)$/.test(a.type)) || !!a.isContentEditable),
    // A5: only SONG rows own Space / "+" (select / queue). A queue row (a roving list since M5)
    // has no meaning for either, so Space there stays play/pause — keep this `.song` only.
    inList: !!(a && a.closest && a.closest(".song")),
    inSearch: !!(a && a.closest && a.closest("#ov-search")),
    modal: DIALOGS.has(stack.top()),
  };
  // 3. Enter = OK: a checkbox / radio / select / colour does not act on Enter natively
  if ((e.key === "Enter" || e.key === "NumpadEnter" || e.keyCode === 13) && nav.activate(a)) { e.preventDefault(); return; }
  // 4. (A8) a single-line text field releases Up / Down to spatial navigation; the key map maps
  //    nothing while typing, so the router does this itself. Shift+Up/Down still select text.
  if (ctx.typing && (e.key === "ArrowUp" || e.key === "ArrowDown") && noMods(e) && isLineField(a)) {
    if (nav.move(e.key === "ArrowUp" ? "up" : "down")) e.preventDefault();
    return;
  }
  //    (A11) …and Left / Right once the caret is already at that end of the text, so the
  //    buttons on the field's own line (the Songs panel's search row) are reachable by D-pad.
  if (ctx.typing && (e.key === "ArrowLeft" || e.key === "ArrowRight") && noMods(e) && isLineField(a) && caretAtEdge(a, e.key)) {
    if (nav.move(e.key === "ArrowLeft" ? "left" : "right", { release: true })) e.preventDefault();
    return;
  }
  //    Space on a focused form control (checkbox, radio, range, select, colour) keeps its
  //    native meaning, as it did before M4; play/pause is Space everywhere else.
  if (e.key === " " && a && (a.tagName === "INPUT" || a.tagName === "SELECT")) return;
  // 5.–7. the key map → spatial navigation or a named action
  const hit = keyToAction(e, ctx, keyTable);
  if (!hit) return;
  if (hit.action === "nav") { if (nav.move(hit.arg)) e.preventDefault(); return; }
  // An F-key is ours even when its action declines (Next with nothing queued, F1 under a dialog):
  // otherwise the browser's F1 help, F3 find, F5 reload or F6 address bar would fire.
  if (actions.run(hit.action, hit.arg) || isFunctionKey(e.key)) e.preventDefault();
}

// Back (§4.2 rule 3), one thing per press, first match wins.
function goBack() {
  const a = document.activeElement;
  // 1. a text field with content clears first. #search and #set-search do this themselves for
  //    the keys they know; this catches the rest (a TV remote's Back in #set-search, say).
  if (isLineField(a) && a.value) {
    a.value = "";
    a.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  }
  // 2. close the top modal overlay
  if (overlays.back()) return true;
  // 3. focus is in the footer (it never hides) and a song is on the stage → back to the stage
  const foot = $("stage-foot");
  if (foot && foot.contains(a) && document.body.dataset.idle !== "true") {
    const st = $("stage");
    if (st) st.focus({ preventScroll: true });
    return true;
  }
  // 4. nothing: the key goes through (and Back never stops the song)
  return false;
}

// Space / k / the media play-pause keys. MediaPlay and MediaPause carry "play" / "pause" and
// never toggle the wrong way. Nothing loaded: what ▶ does — play a song the user has selected.
function playPauseKey(arg) {
  const want = arg === "play" || arg === "pause" ? arg : "toggle";
  // The end-of-song hand-off: `current` is still the song that just ended (endOfSong keeps it for
  // the card, the ranking and the loudness learner; advanceQueue moves on). Toggling it would
  // restart a finished song under the card — the key is taken and does nothing (review R12).
  if (playback.endGuard) return true;
  if (!current) {
    if (playback.loadingSong) return true;      // a song is on its way: nothing to toggle yet
    if (want === "pause") return false;
    const sel = lib.getSelectedSong();
    if (!sel) return false;
    playNow(sel);
    return true;
  }
  const playing = isPlaying();
  if ((want === "play" && playing) || (want === "pause" && !playing)) return true;   // already so
  showAdjust(playing ? "Paused" : "Playing");
  setPlayback(want);
  return true;
}
async function setPlayback(want) {
  if (media === audio && !(await ensureEngine())) return;
  if (want === "play") { media.play(); userPaused = false; }
  else if (want === "pause") { media.pause(); userPaused = true; }
  else { media.toggle(); userPaused = media.paused; }   // a pause here is a deliberate hold
  setPlayIcon();
}

// n / MediaTrackNext: the same single "move on now" path as ⏭.
function nextKey() {
  if (!current && !queue.length) return false;
  const up = queue.list[0];
  skipCurrent();
  showAdjust(up ? `Next: ${up.name || "(untitled)"}` : "End of the queue");
  return true;
}

// MediaStop (stopSong) is playback.js's: stop and clear the stage; the queue is kept (§4.3).
// The key / tempo / volume / melody / offset steps are the footer's (stage-footer.js).

// The browse tabs are on screen (browse-ui unhides them once the catalogue loads).
const browseControlsShown = () => { const el = $("browse-tabs"); return !!el && !el.hidden; };

// Type-to-search (§4.3): on a song row, a printable key moves focus to the search field BEFORE
// the browser inserts the character, so the character lands there. Bubble phase on the panel:
// after the list's own handler (which prevents Space / "+" / "=" and its movement keys), before
// the document router. Digits included — the key map leaves them alone on a row in Songs.
function wireTypeToSearch() {
  const panel = $("ov-search"), field = $("search");
  if (!panel || !field) return;
  panel.addEventListener("keydown", (e) => {
    if (e.defaultPrevented || e.isComposing) return;
    // A song row, or (the Queue tab, 2026-11-24) a queue row: typing on either is a song search.
    const row = e.target && e.target.closest ? e.target.closest(".song, .qsong") : null;
    if (!row) return;
    // The list's top edge. The list released this key (listKeyPlan). Without the browse controls
    // the row above is the search row, where spatial navigation would have to pick between the
    // field and the filter pills on the same line — a tie decided by sub-pixel rounding — so the
    // panel takes it to the field, deterministically. M6: with the tabs between the list and the
    // field, the key goes on to the router, which moves up to them — otherwise the tabs could
    // never be reached with a D-pad (ArrowDown in the field still jumps straight to the list).
    if (e.key === "ArrowUp" && noMods(e) && row.dataset.index === "0" && row.classList.contains("song")) {
      if (browseControlsShown()) return;
      e.preventDefault();
      field.focus({ preventScroll: true });
      return;
    }
    if (typeof e.key !== "string" || e.key.length !== 1 || e.key === " " || e.ctrlKey || e.metaKey || e.altKey) return;
    field.focus({ preventScroll: true });
    const n = field.value.length;
    try { field.setSelectionRange(n, n); } catch { /* not a text type */ }
  });
}

// ---------------------------------------------------------------------------
// Song numbers (M8, plan §4.3 "Digits", §5.3). The search field IS the number entry — no buffer,
// no resolver, no sheet of its own: a number key on the stage (a TV remote) opens Songs with the
// digit in the field, and M2's number tier lists every songbook's match; Enter takes the top hit
// (takeTopHit). The on-screen 123 pad and guests' live digits were removed (Rae, 2026-11-24).
// ---------------------------------------------------------------------------
// The Songs panel was opened by a digit key: only such a panel idle-closes, and
// only while it holds nothing but digits. A word typed, or the user moving onto a row, clears it.
let digitOpened = false;
let lastSearchInput = 0;    // ms of the last key / pointer inside #ov-search
let focusedLast = null;     // the last element that took focus anywhere (see wireDigits)

const keypadOn = () => !!settings.get("keypad.enabled");
const digitChar = (d) => (/^[0-9]$/.test(String(d)) ? String(d) : null);
const isRow = (el) => !!(el && el.closest && el.closest(".song"));

/** Put `text` in the search field and run the search now (once the catalogue is in: until then
 *  the text waits in the field, and boot draws it — never "No matches" for a list not loaded yet). */
function typeIntoSearch(text) {
  cancelSearchDebounce();   // a keystroke's pending render must not draw the older text over this
  if (!catalogReady) {
    const f = $("search"), c = $("search-clear");
    if (f) f.value = String(text ?? "");
    if (c) c.classList.toggle("show", !!text);
    libraryView.leaveSpecialViews();
    return;
  }
  libraryView.typeDigits(text);
}

function focusSearchField() {
  const f = $("search");
  if (!f) return;
  f.focus({ preventScroll: true });
  const n = f.value.length;
  try { f.setSelectionRange(n, n); } catch { /* not a text type */ }
}

/**
 * The key router's `digit`: a digit on the stage, or in the Songs panel away from its field
 * (in the field it is typing; on a row type-to-search takes it). Closed → open Songs (a user
 * activation: its history entry, its initial focus) with the digit in the field and the caret
 * after it, marked digit-opened. Open → focus the field and append. False lets the key through:
 * number keys off, or the song sheet / a dialog on top (its buttons, not the field beneath).
 */
function digitKey(d) {
  if (!keypadOn() || sheetOrDialogOnTop()) return false;
  const ch = digitChar(d);
  if (ch === null || !$("search")) return false;
  lastSearchInput = Date.now();
  if (!overlays.isOpen("search")) {
    overlays.open("search");
    if (!overlays.isOpen("search")) return false;
    typeIntoSearch(ch);
    focusSearchField();
    // Marked AFTER the open and the render: the panel's initial focus (keys: a row) is not the
    // user moving onto a row.
    digitOpened = true;
    return true;
  }
  typeIntoSearch(libraryView.query + ch);
  focusSearchField();
  return true;
}

/** The 1 s idle check (§4.3 "Digits" 2): a digit-opened panel holding only digits (or emptied
 *  back to nothing) with no key or tap in it for keypad.idleSec clears and closes. */
function checkDigitIdle() {
  if (!digitOpened) return;
  if (!overlays.isOpen("search")) { digitOpened = false; return; }
  if (stack.top() !== "search") return;          // the song sheet / a dialog is up: not idle
  const q = libraryView.query;
  if (q.trim() && !digitsOnly(q)) { digitOpened = false; return; }
  const sec = Number(settings.get("keypad.idleSec"));
  const idleMs = (Number.isFinite(sec) ? Math.min(30, Math.max(3, sec)) : 8) * 1000;
  if (Date.now() - lastSearchInput < idleMs) return;
  digitOpened = false;
  if (q) clearSearch({ focus: false });
  closeOverlay("search");
}

/** keypad.enabled: the home hint; off also ends any digit entry. */
function applyKeypad() {
  const on = keypadOn();
  if (!on) digitOpened = false;
}

// Installed with the key router (buildKeys), so digits work while the catalogue loads.
function wireDigits() {
  const panel = $("ov-search"), field = $("search");
  if (!panel || !field) return;
  // Capture phase: a key a widget prevents (the list's arrows, the field's Enter) still counts.
  const local = (e) => {
    lastSearchInput = Date.now();
    if (digitOpened && isRow(e.target)) digitOpened = false;   // working the rows: browsing
  };
  panel.addEventListener("keydown", local, true);
  panel.addEventListener("pointerdown", local, true);
  // Focus moving onto a row (from anything that is not a row) clears the mark. A row the list
  // re-focuses after a re-render came from a row, so a re-render never clears it.
  document.addEventListener("focusin", (e) => {
    const t = e.target;
    if (digitOpened && isRow(t) && panel.contains(t) && !isRow(focusedLast)) digitOpened = false;
    focusedLast = t;
  }, true);
  // A non-digit typed into the field: a word search, never idle-closed.
  field.addEventListener("input", () => {
    if (digitOpened && field.value.trim() && !digitsOnly(field.value)) digitOpened = false;
  });
  setInterval(checkDigitIdle, 1000);
}

// Hardware media keys when the page is not focused (lock screen, another window): the same
// actions as the keys. Every piece is optional and guarded — headless browsers lack some.
function wireMediaSession() {
  const ms = typeof navigator !== "undefined" ? navigator.mediaSession : null;
  if (!ms || typeof ms.setActionHandler !== "function") return;
  const on = (name, action, arg) => {
    try { ms.setActionHandler(name, () => { actions.run(action, arg); }); } catch { /* unsupported action */ }
  };
  on("play", "playPause", "play");
  on("pause", "playPause", "pause");
  on("nexttrack", "next");
  on("previoustrack", "restart");
  on("stop", "stop");
}
// What the OS media surface shows: the song now on the stage (null clears it).
function announceMedia(song) {
  const ms = typeof navigator !== "undefined" ? navigator.mediaSession : null;
  if (!ms) return;
  try {
    ms.metadata = song && typeof MediaMetadata === "function"
      ? new MediaMetadata({ title: song.name || "", artist: song.artistName || "" })
      : null;
    if (!song) ms.playbackState = "none";
  } catch { /* metadata unsupported */ }
}

// Seeking: the seek bar (a press, a drag, its keys) and the seekBack / seekForward shortcuts. Not in
// the end-of-song hand-off (A10: the ended song is still `current`), nor while a song loads (its
// play* has not taken the stage: `media` may still be the song it replaces), nor before the engine
// knows the song's length.
function canSeek() {
  return !!(current && media && !playback.endGuard && !playback.loadingSong && media.duration > 0);
}
// A seek never lands ON the end: the MIDI engine told to go to exactly its duration stops where it
// was and never reports the end, so the song froze on the stage (End on the seek bar did it every
// time). Half a second short, the song plays out and ends as usual — for every engine.
const SEEK_END_MARGIN_S = 0.5;
const clampSeek = (t, d) => Math.max(0, Math.min(Math.max(0, d - SEEK_END_MARGIN_S), Number(t) || 0));
/** Seek the song on the stage to `t` seconds (clamped): the time sought to, or null when it cannot. */
function seekTo(t) {
  if (!canSeek()) return null;
  const d = media.duration;
  const to = clampSeek(t, d);
  media.seek(to);
  if (seekBar) seekBar.show(to, d, { force: true });   // the slider says where it went at once
  return to;
}
const seekBy = (delta) => (canSeek() ? seekTo(media.currentTime + delta) : null);
const seekFraction = (f) => (canSeek() ? seekTo(f * media.duration) : null);
// The shortcuts say what they did, as every key-driven change does; the slider's own keys move the
// bar they are on. Nothing to seek: the key goes through.
function seekByKey(delta) {
  const to = seekBy(delta);
  if (to === null) return false;
  showAdjust(`${delta < 0 ? "Back" : "Forward"} ${Math.abs(delta)} s · ${fmtClock(to)}`);
  return true;
}

function restartSong() {
  // Restart only means something with a song on the stage (and not mid-load). Not in the
  // end-of-song hand-off either (A10): `current` is still the song that ended, and restarting it
  // replayed it under the score card until the hold moved the queue on — as R12 found for ▶/❚❚.
  if (!current || !media || playback.loadingSong || playback.endGuard) return false;
  media.restart();
  userPaused = false;
  setPlayIcon();
  return true;
}
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else document.documentElement.requestFullscreen().catch(() => {});
}

// Tell the shell what kind of song now owns the stage ("" = none). The Mixer belongs to MIDI
// songs only: its button shows only for one (with MIDI mode on), and the panel closes when the
// stage changes to anything else.
function setStageKind(kind) {
  const prev = stageKind;
  stageKind = kind || "";
  shell.setKind(stageKind);
  syncMixerButton();
  if (stageKind !== "midi") closeOverlay("mixer");
  announceMedia(stageKind ? current : null);   // every play* calls this once its song owns the stage
  bgStageChanged(prev);
}
function syncMixerButton() {
  const b = $("btn-mixer");
  if (b) b.hidden = !(settings.get("midiMode.enabled") && stageKind === "midi");
}

// ---------------------------------------------------------------------------
// Backgrounds (M11, plan §5.22). backgrounds.js owns #bg-layer — its elements, the shuffle, the
// camera and the dim. What stays here is WHEN: the list after the catalogue, every song change,
// the bg.* settings, the Yellow key / the phone's "bg" / #btn-bg. Every call is guarded: a
// background that fails must never take a song, a key or a setting down with it.
// ---------------------------------------------------------------------------
/** The background's RESOLVED mode — what the layer is showing (or would show on a stage that shows
 *  backgrounds): "video" | "photo" | "camera" | "off". backgrounds.js's own state is the truth (it
 *  resolves against the category-filtered list, and a blocked camera reads "off"); resolveMode over
 *  the whole list is only the fallback. */
function bgMode() {
  if (!bg) return "off";
  try {
    const m = bg.state && bg.state.mode;
    return typeof m === "string" ? m : resolveMode(settings.get("bg.mode"), bg.list || {});
  } catch { return "off"; }
}
/** A clip or a photo is on the stage now: video / photo mode, and a stage that shows backgrounds
 *  (a MIDI or audio song, or the idle home layer — never a video or YouTube song). */
function bgOnStage() {
  const m = bgMode();
  if (m !== "video" && m !== "photo") return false;
  try { return !!shouldShow(stageKind, !stageKind); } catch { return false; }
}

// The list is fetched once the catalogue has loaded; a failure (an older server without
// /api/backgrounds, a parse error) leaves an empty list. Either way the settings are applied:
// a stored Camera mode needs no list.
function startBackgrounds() {
  if (!bg) return;
  let p;
  try { p = Promise.resolve(bg.init()); } catch (e) { p = Promise.reject(e); }
  p.catch((e) => console.warn("Background list unavailable:", e)).then(() => {
    if (!bg) return;
    try {
      bg.applySettings({ gesture: false });       // a stored Camera mode asks the permission first (R27)
      bg.onSongChange(stageKind, !stageKind);     // whatever owns the stage by now (usually: idle)
    } catch (e) {
      console.error("Background failed to start:", e);
    }
    syncBgCategories();
    syncBgButton();
  }).catch((e) => console.error("Background failed to start:", e));
}

// setStageKind is the one funnel for both halves of the idle rule (§5.34): every play* calls it
// once its song owns the stage (after its stale checks), and the three setIdle(true) callers call
// it with "" — never clearStage(), which also runs between queued songs. So the background hears
// each new song once (and advances when bg.changeOnSong), and idle → idle is not a change.
function bgStageChanged(prev) {
  if (bg && (stageKind || prev)) {
    try { bg.onSongChange(stageKind, !stageKind); }
    catch (e) { console.error("Background update failed:", e); }
  }
  syncBgButton();
}

// bg.* changed. Picking Camera in Settings is a user gesture, so that one change may call
// getUserMedia at once; a stored mode, a reset or an import asks the permission first and
// otherwise shows "Tap to start camera" (R27). A new Back / Front pick while on Camera is the
// same kind of gesture. `bgPickGesture` is raised by the capture-phase listener in wireUI, which
// runs before settings-ui's own change listener stores the value and lands here.
let bgPickGesture = false;
function applyBackgroundSettings(path) {
  const gesture = bgPickGesture && settings.get("bg.mode") === "camera" && (path === "bg.mode" || path === "bg.camera.facing");
  bgPickGesture = false;
  if (!bg) return;
  try { bg.applySettings({ gesture }); }
  catch (e) { console.error("Background settings failed:", e); }
  if (path === "*" || path === "bg.mode" || path === "bg.category") syncBgCategories();
  syncBgButton();
}

// Settings → Background → Category: "All" + the folders of the kind on show (camera / off: none).
function syncBgCategories() {
  if (!settingsUI) return;
  const m = bgMode();
  const cats = (bg && bg.list && bg.list.categories) || {};
  const names = m === "video" ? cats.videos : m === "photo" ? cats.photos : [];
  settingsUI.setBgCategories(Array.isArray(names) ? names : []);
  remoteGlue.adminChanged();   // the Category options are part of the phones' settings document
}

// #btn-bg ("Next background") shows only while a clip or a photo is on the stage. Hiding it while
// it holds focus would drop focus to <body> (M4: never), so focus moves to Settings beside it.
function syncBgButton() {
  const b = $("btn-bg");
  if (!b) return;
  const show = bgOnStage();
  if (!show && !b.hidden && document.activeElement === b) {
    const s = $("btn-settings");
    if (s) s.focus({ preventScroll: true });
  }
  b.hidden = !show;
}

/** The `bgNext` action (the Yellow key, the phone's "bg", #btn-bg): the next clip or photo.
 *  Handled only while one is on the stage; otherwise false, so the key goes through. */
function bgNext() {
  if (!bgOnStage()) return false;
  try { bg.next(); }
  catch (e) { console.error("Next background failed:", e); }
  return true;
}

// ---------------------------------------------------------------------------
// Settings → app (what each change actually does; Settings calls this on change)
// ---------------------------------------------------------------------------
function applyVisualSettings() {
  const root = document.documentElement.style;
  root.setProperty("--line-width", settings.get("lyrics.lineWidthPct") + "%");
  root.setProperty("--font-scale", settings.get("lyrics.fontScale"));
  lyrics.setOptions({
    lineCount: settings.get("lyrics.lineCount"),
    smooth: settings.get("lyrics.smooth"),
    mergeLines: settings.get("lyrics.mergeLines"),
  });
  lyrics.setStyle(settings.get("lyrics.style"));
  lyrics.setStageOptions(stageLyricOptions()); // also re-measures: --font-scale may have just changed
  // Keep the offset slider in step when the value is changed from code (e.g. the
  // Bluetooth auto-set) — not just from the slider itself. Idempotent otherwise.
  const off = $("set-offset");
  if (off) {
    const ms = settings.get("lyrics.offsetMs");
    off.value = ms;
    const lbl = $("set-offset-val");
    if (lbl) lbl.textContent = `${ms} ms`;
  }
  // For a VIDEO song the lyrics are baked into the picture, so the offset moves the
  // AUDIO instead (same sign: >0 = picture/lyrics lead the sound). VideoEngine owns it.
  if (video) video.setOffset(settings.get("lyrics.offsetMs") || 0);
}

// The stage lyric view's options, straight from lyrics.stage.* (+ the shared smooth wipe).
function stageLyricOptions() {
  const s = settings.get("lyrics.stage") || {};
  return { ...s, smooth: settings.get("lyrics.smooth") };
}

// The M10 music-bus settings (plan §5.18–§5.20). They change only from the ⚙ panel, while the
// transport's volume / tempo / key fire on every step of a drag — so each half re-applies only
// for its own paths ("*" = a reset or the engine coming up: both).
const MUSIC_FX_PATH = /^audio\.(transposeDrums|reverb|chorus|eq|loudness)(\.|$)/;

function applyAudioSettings(path = "*") {
  const all = path === "*";
  // Drums follow the key only when asked (plan §5.18). The engine STORES the flag and its
  // applyTranspose passes it on, so loadSong's own re-assert keeps it for the next song. Set
  // before the transpose below, which then applies with it.
  if (all || path === "audio.transposeDrums") audio.setTransposeDrums(!!settings.get("audio.transposeDrums"));
  if (all || /^audio\.(reverb|chorus|eq)(\.|$)/.test(path)) applyMusicFx();
  if (all || path.startsWith("audio.loudness.")) applyLoudnessSettings();
  if (!all && MUSIC_FX_PATH.test(path)) return;   // the transport half below is not theirs
  const vol = volumeNow();
  const tempo = settings.get("audio.tempo");
  // Volume + tempo apply to whichever engine plays; transpose/key is MIDI-only.
  if (audio.ready) {
    audio.setVolume(vol);
    audio.setTempo(tempo);
    audio.applyTranspose(settings.get("audio.key"));
  }
  // VIDEO songs: volume + tempo, and the Key control drives a real (stereo) pitch-shift of the audio.
  if (video) { video.setVolume(vol); video.setTempo(tempo); video.setKey(settings.get("audio.key")); }
  if (youtube) { youtube.setVolume(vol); youtube.setTempo(tempo); }
  // AUDIO songs: volume + tempo, and the Key control drives a real (stereo) pitch-shift.
  if (audioFile) { audioFile.setVolume(vol); audioFile.setTempo(tempo); audioFile.setKey(settings.get("audio.key")); }
}

// The music bus (plan §5.19): the synth's reverb / chorus master levels (0–4, 2 = as authored) and
// the ten-band EQ, which the engine bypasses while the gains are flat. The engine keeps each
// value, so a call before the soundfont has loaded still holds once it has — and the EQ needs no
// synth at all: audio and video songs pass through it too (YouTube cannot; the mic never does).
function applyMusicFx() {
  audio.setReverbLevel(settings.get("audio.reverb"));
  audio.setChorusLevel(settings.get("audio.chorus"));
  audio.setEq(eqGainsFor(settings.get("audio.eq.preset"), eqCustomGains()));
}

// The Custom bands as a plain ten-slot array. settings.js replaces a stored array whole (its
// deep-merge never merges arrays index-wise), so a stored list can only be short or holey if it was
// hand-edited or imported; eqGainsFor turns any missing / non-number slot into 0 dB.
function eqCustomGains() {
  const g = settings.get("audio.eq.gains");
  return Array.from({ length: EQ_BANDS.length }, (_, i) => (g == null ? 0 : g[i]));
}

// ---------------------------------------------------------------------------
// Loudness (M10, plan §5.20) — even out the music's level from song to song.
//   · Each play* (MIDI / audio / video) calls loudnessBegin(song) once the song owns the stage:
//     the meter resets; a song with a learned level gets its gain at once (gainForDb); a first
//     play starts at 0 dB and the follower eases it toward the target as the song goes.
//   · loudnessLive() marks the music as really started — the title-card hold is not measured.
//   · tick() feeds the meter at most every LOUD_SAMPLE_MS while the song plays (not paused).
//   · endOfSong stores the song's level once LOUD_LEARN_SEC of music were measured.
// The meter reads the bus BEFORE the EQ and the loudness gain, divided by the volume² (audio.js),
// so neither the EQ, the correction itself nor the Volume control leaks into what is learned.
// YouTube is skipped (its sound never reaches the bus): gain 0, nothing measured. Off → gain 0,
// nothing measured or stored. Only the state below is written here — never the playback state.
// ---------------------------------------------------------------------------
const LOUD_SAMPLE_MS = 100;   // meter cadence (the follower steps with it)
const LOUD_MAX_DT_SEC = 0.25; // one sample never stands for more (a throttled frame, a hidden tab)
const LOUD_LEARN_SEC = 30;    // music measured before a song's level is worth storing
const loud = {
  songId: null,    // the song being measured / corrected (null = none, or a YouTube song)
  storedDb: null,  // its learned level when it began (null = a first play → the follower)
  gainDb: 0,       // the correction applied now
  live: false,     // its music has really started (not loading, not behind the title card)
  lastMs: 0,       // the last meter sample (performance.now; 0 = re-anchor on the next frame)
};
const loudnessOn = () => !!settings.get("audio.loudness.enabled");
const loudnessTarget = () => {
  const t = Number(settings.get("audio.loudness.targetDb"));
  return Number.isFinite(t) ? Math.max(-30, Math.min(-12, t)) : -24;
};

// A new song takes the stage (each play*, after its stale checks): reset and pick the start gain.
function loudnessBegin(song) {
  loudMeter.reset();
  loud.live = false;
  loud.lastMs = 0;
  // Which Volume the meter divides out (audio.js, plan R12): an audio / video song's key-shift
  // chain, else the synth's. (The synth's own volume is only kept current once it is ready.)
  const kind = song && song.kind;
  if (kind === "audio") audio.setActiveSource("chain", audioFile);
  else if (kind === "video") audio.setActiveSource("chain", video);
  else if (kind !== "youtube") audio.setActiveSource("synth");
  loud.songId = song && kind !== "youtube" && song.id ? song.id : null;
  loud.storedDb = loud.songId ? loudStore.get(loud.songId) : null;
  // gainForDb(null, …) is 0: a first play starts flat and follows.
  loud.gainDb = loud.songId && loudnessOn() ? gainForDb(loud.storedDb, loudnessTarget()) : 0;
  audio.setLoudnessGainDb(loud.gainDb);
}

// The song's music has started (`gen` still current). The gain is re-sent: a video's chain only
// joins the shared context as it plays, so the engine may just now have its bus.
function loudnessLive(song) {
  if (!song || loud.songId !== song.id) return;
  loud.live = true;
  loud.lastMs = 0;
  audio.setLoudnessGainDb(loud.gainDb);
}

// Off → 0 dB now (and tick stops measuring). On, or a new target: a learned song re-derives its
// gain; a first play keeps its current gain and the follower heads for the (new) target.
function applyLoudnessSettings() {
  let g = 0;
  if (loud.songId && loudnessOn()) g = loud.storedDb != null ? gainForDb(loud.storedDb, loudnessTarget()) : loud.gainDb;
  loud.gainDb = g;
  audio.setLoudnessGainDb(g);
}

// Called by tick() every frame; it does its work at most every LOUD_SAMPLE_MS.
function loudnessTick() {
  if (!loud.live || !loud.songId || !current || current.id !== loud.songId || media.paused || !loudnessOn()) {
    loud.lastMs = 0;   // a pause or a stretch with nothing to measure is not measured time
    return;
  }
  const now = performance.now();
  if (!loud.lastMs) { loud.lastMs = now; return; }
  const elapsed = now - loud.lastMs;
  if (elapsed < LOUD_SAMPLE_MS) return;
  loud.lastMs = now;
  const dt = Math.min(LOUD_MAX_DT_SEC, elapsed / 1000);
  loudMeter.add(audio.readMusicMeanSquare(), dt);
  if (loud.storedDb == null) {   // a first play: ease toward the target (held while silent)
    const g = followGainDb(loud.gainDb, loudMeter.db, loudnessTarget(), dt);
    if (g !== loud.gainDb) { loud.gainDb = g; audio.setLoudnessGainDb(g, LOUD_SAMPLE_MS); }
  }
}

// The song reached its natural end (endOfSong, before clearStage drops `current`).
function loudnessEnd(song) {
  if (song && loud.songId === song.id && loudnessOn() && loudMeter.seconds >= LOUD_LEARN_SEC && loudMeter.db != null) {
    loudStore.set(song.id, loudMeter.db);
  }
  loud.live = false;
}

// The list is showing a search (the All tab, not Recent / Favorites): a setting that changes what
// a search returns re-runs it then, and only then.
// Not before the catalogue is in: boot draws the search then (R36).
const showingSearch = () => catalogReady && libraryView.view === "songs" && !libraryView.recentMode && !libraryView.favoritesMode;

function onSettingChanged(path) {
  if (path === "*" || path.startsWith("lyrics.")) applyVisualSettings();
  if (path === "*" || path.startsWith("audio.")) applyAudioSettings(path);   // incl. the M10 music bus
  if (path.startsWith("mic.")) {
    // AEC/NS/AGC are getUserMedia constraints → need a fresh stream
    if (/echoCancellation|noiseSuppression|autoGainControl/.test(path)) mic.reacquire();
    else mic.applySettings();
  }
  if (path === "*" || path.startsWith("guide.")) {
    applyGuideSettings();
    if ((path === "*" || path === "guide.channel") && lastParsed) loadMelody(lastParsed);
    if (path === "*" || path.startsWith("guide.vocal")) { applyGuideVocal(); updateMelodyToggle(); }
  }
  // I15: the status line is redrawn on a change to what it shows, not every frame — whoever made it
  // (a − + step, a key, ⚙, a phone, a reset).
  if (showsOnStatusLine(path)) updateStatusLine();
  if (path === "*" || path.startsWith("key.") || path === "audio.key") {
    if (path === "key.autoDetect" && lastParsed) currentKey = settings.get("key.autoDetect") ? detectKey(lastParsed) : null;
    updateKeyDisplay();
    // Transpose relabels the chord lane live (root + semitones) — no re-detection.
    if (chordEngine) chordEngine.setTranspose(settings.get("audio.key"));
  }
  if (path === "*" || path.startsWith("chords.")) applyChordSettings();
  if (path === "*" || path === "bt.enabled") {
    applyBluetoothMode(path === "bt.enabled");
    settingsUI.updateCalibrateBtn();   // M9: "Calibrate…" is unavailable in Bluetooth mode
  }
  if (path === "*" || path === "youtube.enabled") {
    libraryView.updateYoutubeToggle();
    // reflect the new state in the current search (append or drop YouTube rows)
    // (only while the list shows a search: not Recent / Favorites, not the Artists / Rankings tab)
    if (path === "youtube.enabled" && showingSearch()) libraryView.runSearch($("search").value);
  }
  // Close matches on/off: redo the current search so the list says what the setting now says.
  if (path === "search.fuzzy" && showingSearch()) libraryView.runSearch($("search").value);
  if (path === "*" || path.startsWith("midiMode.")) applyMidiMode();
  if (path === "*" || path.startsWith("remote.")) applyRemoteMode();
  if (path === "*" || path === "ui.fontSize") applyFontSize();
  if (path === "*" || path === "ui.theme") applyTheme();
  if (path === "*" || path === "ui.overscanPct") applyOverscan();
  if (path === "*" || path === "ui.keyHints") applyKeyHints();
  if (path === "*" || path.startsWith("bg.")) applyBackgroundSettings(path);   // M11
  if (path === "*" || path.startsWith("ui.footer.")) shell.applyAutoHide();   // the footer's auto-hide
  if (path === "*" || path === "keys.bindings") {
    keyTable = resolveBindings(settings.get("keys.bindings"));
    if (shortcutsUI) shortcutsUI.render();
  }
  if ((path === "*" || path === "keys.gamepad") && gamepad) gamepad.setEnabled(settings.get("keys.gamepad") !== false);
  if (path === "*" || path.startsWith("keypad.")) {
    applyKeypad();
  }
  if (path === "*") settingsUI.syncSettingsUI();
}

// Font size — an explicit Extra small / Small / Medium / Large that scales the whole player
// text + controls (drives --scale, and so the stage's scale unit, via :root[data-fontsize] in
// tokens.css). The Lyrics "Lyrics size" slider (lyrics.fontScale) fine-tunes just the lyrics
// on top of this.
const FONT_SIZES = new Set(["xsmall", "small", "medium", "large"]);
function applyFontSize() {
  const pref = settings.get("ui.fontSize");
  const size = FONT_SIZES.has(pref) ? pref : "medium";
  const el = document.documentElement;
  if (el.dataset.fontsize === size) return; // no change → nothing to re-measure
  el.dataset.fontsize = size;
  requestAnimationFrame(() => {
    if (lib) lib.refresh();          // the row height changed → re-measure the virtualized list
    if (pitchGuide) pitchGuide.resize();
    if (lyrics) lyrics.redraw();     // the scale unit (--u) changed the lyric font → re-measure the stage
  });
}
// Host color theme. "auto" follows the OS (prefers-color-scheme); "dark"/"light" force it.
// tokens.css reads :root[data-theme]; removing the attribute = auto.
function applyTheme() {
  const t = settings.get("ui.theme");
  const el = document.documentElement;
  if (t === "dark" || t === "light") el.dataset.theme = t;
  else el.removeAttribute("data-theme");
}
// TV overscan: ui.overscanPct (0–5) becomes --overscan on :root, always a LENGTH ("2.5vmax",
// "0vmax"), which the stage CSS adds to its edge padding. vmax so a landscape TV that crops a
// percentage of each axis is never under-inset on either.
function applyOverscan() {
  const n = Math.max(0, Math.min(5, Number(settings.get("ui.overscanPct")) || 0));
  document.documentElement.style.setProperty("--overscan", `${n}vmax`);
}
// Key hints (the arrow / OK / Back footers): shown only in keys mode by the CSS; this setting
// can switch them off altogether. Default on = the markup as written.
function applyKeyHints() {
  const on = settings.get("ui.keyHints") !== false;
  for (const el of document.querySelectorAll(".key-hints")) el.hidden = !on;
}
// On resize/rotate (debounced): re-measure the virtual list + guide (the scale unit follows the
// viewport).
let _screenResizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(_screenResizeTimer);
  _screenResizeTimer = setTimeout(() => {
    if (lib) lib.refresh(); if (pitchGuide) pitchGuide.resize();
  }, 150);
});

// Bluetooth mode: BT output lags ~260 ms, so the lyrics/guide (synced to the app
// clock) run ahead of what you HEAR — a negative offset delays them to match. We
// auto-set −260 ms only when you flip BT on (autoSet); after that the offset stays
// yours to nudge, and a reload won't clobber it. Also disables the mic (singing
// through a ~260 ms delayed output isn't practical).
const BT_OFFSET_MS = -260;
function applyBluetoothMode(autoSet = false) {
  const on = settings.get("bt.enabled");
  document.body.classList.toggle("bt-mode", on);
  if (on) {
    if (autoSet) settings.set("lyrics.offsetMs", BT_OFFSET_MS); // still user-adjustable afterward
    if (mic.enabled) mic.disable();
  }
}

function applyGuideSettings() {
  const on = settings.get("guide.enabled");
  document.body.classList.toggle("guide-on", on);
  // guide.height is in 16ths of the stage's scale unit (150 = 9.4 rows ≈ 150 px at 1280×720),
  // so the band scales with the screen like everything else. The stored value is unchanged.
  const h = Math.max(1, Number(settings.get("guide.height")) || 150);
  document.documentElement.style.setProperty("--guide-height", `calc(${h} / 16 * var(--u))`);
  if (on && pitchGuide) pitchGuide.resize();
}

// Chord lane: show/hide + push the simplify toggle. (Detection happens on song load;
// transpose is applied from the audio.key branch below.)
function applyChordSettings() {
  document.body.classList.toggle("chords-on", settings.get("chords.enabled"));
  if (chordEngine) {
    chordEngine.setSimplify(settings.get("chords.simplify"));
    chordEngine._rescroll(); // the lane may have just become visible → re-anchor
  }
}

// MIDI mode: show the Mixer button (MIDI songs only) that opens the per-channel mixer panel.
// Turning it OFF closes the panel and hands the mix back to the song (unlock CC7 + unmute
// every channel).
function applyMidiMode() {
  const on = settings.get("midiMode.enabled");
  document.body.classList.toggle("midi-mode", on);
  syncMixerButton();
  if (!on) closeOverlay("mixer");
  if (!on && audio.ready) audio.releaseChannelMix();
}

// Apply guide-vocal (melody channel volume/mute/solo) to the live synth.
function applyGuideVocal() {
  if (!audio.ready || currentMelodyChannel < 0) return;
  audio.setGuideVocal(currentMelodyChannel, {
    volume: settings.get("guide.vocal.volume"),
    mute: settings.get("guide.vocal.mute"),
    solo: settings.get("guide.vocal.solo"),
  });
}

// Extract the guide melody + detect the key from a parsed MIDI.
function loadMelody(parsed) {
  try {
    const t2s = makeTickToSeconds(parsed);
    const mel = extractMelody(parsed, t2s, settings.get("guide.channel"));
    pitchGuide.load(mel);
    currentMelodyChannel = mel.hasMelody ? mel.channel : -1;
    $("guide-info").textContent = mel.hasMelody
      ? `melody: channel ${mel.channel + 1} · ${mel.notes.length} notes`
      : "no guide melody found in this file";
    // The guide melody IS the scorer's reference track, derived from the KAR file (see scoring.js).
    // score.difficulty is read HERE, once: a change applies from the next song, and the scorer
    // and its verdict feed always judge with the same level (an unknown name is "normal").
    const difficulty = settings.get("score.difficulty");
    // score.floor: Rae's "lowest score is 50" (S3) — the Scorer clamps, so every consumer gets it.
    scorer = mel.hasMelody
      ? new Scorer(mel.notes, { golden: settings.get("score.golden"), difficulty, floor: floorOf(settings.get("score.floor")) })
      : null;
    verdictFeed = scorer ? newVerdictFeed(scorer, difficulty) : null;
  } catch (e) {
    console.warn("melody extract failed:", e);
    pitchGuide.load({ hasMelody: false, notes: [], range: { min: 60, max: 72 } });
    scorer = null;
    verdictFeed = null;
  }
  score.resetLineBonus();
  pitchGuide.setScore(null);

  currentKey = settings.get("key.autoDetect") ? detectKey(parsed) : null;
  updateKeyDisplay();
}

// Per-note verdicts (M9, plan §5.15) for one scorer: the feed judges each note once it has
// ended and keeps the five tallies for the score card. score.showVerdict reads score.feedback
// itself, so the tallies are kept even while the chips are off. `quietVerdicts` silences the
// end-of-song sweep (the card is about to cover the stage). In its own try: verdicts are a
// garnish, and a throw here must not take the scorer and the guide down with it.
let quietVerdicts = false;
function newVerdictFeed(s, difficulty) {
  try {
    return createVerdictFeed({
      scorer: s,
      difficulty,
      onVerdict: (v) => { if (!quietVerdicts) score.showVerdict(v); },
    });
  } catch (e) {
    console.warn("verdict feed setup failed:", e);
    return null;
  }
}

// The microphone latency the scorer compensates (mic.latencyMs, plan §5.17), in seconds, 0–0.5.
function micLatencySec() {
  const ms = Number(settings.get("mic.latencyMs")) || 0;
  return Math.min(500, Math.max(0, ms)) / 1000;
}

// Key beside the title (current → transposed) + the resulting key on the Key control.
function updateKeyDisplay() {
  const el = $("np-key");
  updateStatusLine();
  const show = settings.get("key.showBadge") && currentKey && currentKey.source !== "none";
  if (!show) { if (el) el.textContent = ""; return; }
  const semis = settings.get("audio.key") || 0;
  const orig = keyName(currentKey.keyPc, currentKey.mode, true);
  const trans = keyName(currentKey.keyPc + semis, currentKey.mode, true);
  el.textContent = semis ? `${orig} → ${trans}` : orig;
  el.classList.toggle("uncertain", currentKey.confidence > 0 && currentKey.confidence < 0.7);
  el.title = `Detected key (${currentKey.source}${currentKey.source === "analysis" ? `, ${Math.round(currentKey.confidence * 100)}% conf.` : ""})`;
}


// ---------------------------------------------------------------------------
// Queue
// ---------------------------------------------------------------------------
// The list itself lives in queue.js (song + who reserved it, kept in lockstep). What stays
// here is only what needs the playback state: when to start playing, and what to do when the
// queue runs dry.
function enqueue(song, by = "") {
  queue.add(song, by, !!settings.get("queue.fairPlay"));
  // Start playing if nothing is — but NOT while a song is still loading. `current` isn't set
  // until a play* gets past its awaits, so during a cold start (or any slow load) every extra
  // ＋ click read "nothing is playing" and shifted ANOTHER song off the queue to play. Queue
  // three songs quickly and the middle one vanished: never played, no longer queued.
  // This guard has to stay HERE — only app.js can see the playback state it reads.
  if (!current && !playback.loadingSong) advanceQueue();
}
function removeFromQueue(i) { queue.removeAt(i); }
// Play next: to the head of the queue — an explicit jump, so fair play does not apply — and at once
// when nothing is on the stage (enqueue's auto-start guard, §5.29 rule 4). The song sheet's Play
// next and a guest's (remote-glue gates that one first).
function playNextSong(song, by = "") {
  queue.addFront(song, by);
  if (!current && !playback.loadingSong) advanceQueue();
}
// Move a queued song from one position to another (used by the phone remote's reorder).
function reorderQueue(from, to) { queue.move(from, to); }

// The Songs panel's Queue tab: the list, its "Clear all" button (only with something to clear)
// and the count on the tab. Every queue change comes through here (queue.onChange; loadSession,
// because a restore is silent).
function renderQueueView() {
  lib.renderQueue(queue.list, queue.listBy);
  updateStageBanner();   // the queue bar's count and what plays next
  if (browseUI) browseUI.setCount("queue", queue.length);
  const clr = $("queue-clear");
  if (!clr) return;
  const hide = !queue.length;
  // Hiding a focused button drops focus to <body> inside an open panel (the queue ran dry, or
  // Clear all just emptied it): hand it to the Queue tab first.
  if (hide && !clr.hidden && document.activeElement === clr) {
    const to = selectedTabEl() || ($("ov-search") && $("ov-search").querySelector(".ov-close"));
    if (to) to.focus({ preventScroll: true });
  }
  clr.hidden = hide;
}

// "Clear all" — behind the confirm dialog (its initial focus is Cancel; Back = Cancel).
async function clearQueueAsk() {
  const n = queue.length;
  if (!n) return;
  const ok = await overlays.confirm({
    title: "Clear the queue?",
    text: `${n} ${n === 1 ? "song" : "songs"} will be removed.`,
    okLabel: "Clear",
  });
  if (ok && queue.clear() > 0) setStatus("Queue cleared");
}

// (advanceQueue — the next queued song, or the home layer — is playback.js's. The song sheet's
// actions are library-wiring.js's.)

// ---------------------------------------------------------------------------
// Remote control (phones) — host side. The host stays the authoritative player;
// remote-host.js POSTs the snapshot to serve.py and hands back guest COMMANDS, which
// remote-glue.js applies through the SAME functions the local UI uses.
// See src/remote.html / src/js/remote.js (the phone) and §5.x in CLAUDE.md.
// ---------------------------------------------------------------------------
// The room code, the QR, the snapshot the phones mirror and the guest-command translation all
// live in remote-glue.js. What stays here is only what writes the playback state — handed over
// as `actions`.
const remoteGlue = createRemoteGlue({
  settings, catalog, queue, reactions, libraryView, durations,
  // The one legitimate getter in the split: remote-host's interval calls snapshot() on its own
  // schedule, so there is no caller here to pass the now-playing state in.
  getNowPlaying: () => (current ? {
    id: current.id,
    name: current.name || "",
    artist: current.artistName || "",
    kind: current.kind,
    code: current.code || "",
    by: currentBy || "",
    position: (media && media.currentTime) || 0,
    duration: (media && media.duration) || 0,
    paused: media ? media.paused : true,
    // Live score, so the room can watch the number climb on their own phones. Null unless the
    // song is actually being scored (MIDI + mic + score.enabled, not fun mode) — see scoring.js.
    // Not before anyone has sung: with the floor it would read 50 all song (and in Auto a silent
    // song then ends with a dice card).
    score: scorer && mic.enabled && settings.get("score.enabled") && scoreModeNow !== "fun" && scorer.attempted
      ? scorer.liveScore() : null,
    // The song's detected (root) key, so a phone can show "D maj → E maj" beside its Key ± (Rae,
    // 2026-11-25). Null when none is known: video / YouTube / audio songs, or detection off.
    key: currentKey && currentKey.source !== "none" ? { pc: currentKey.keyPc, mode: currentKey.mode } : null,
    // Which lyric document describes this song (remote-glue lifts it to the snapshot's top
    // level). Inside this getter on purpose: §5.29 rule 2 allows exactly one.
    songRev,
  } : null),
  setStatus: (m) => setStatus(m),
  // The phone's Host tab (§5.59): the ⚙ panel as data, a phone's change applied through it, and
  // the hand-off to the relay. settingsUI / remoteHost are made in boot: read at call time.
  admin: {
    describe: () => (settingsUI ? settingsUI.remoteDescribe() : { v: 1, cats: [] }),
    apply: (id, value) => (settingsUI ? settingsUI.remoteApply(id, value) : null),
  },
  publishAdmin: (doc) => { if (remoteHost && remoteHost.running) remoteHost.publishAdmin(doc); },
  actions: {
    enqueue: (song, by) => enqueue(song, by),
    removeFromQueue: (i) => removeFromQueue(i),
    reorderQueue: (from, to) => reorderQueue(from, to),
    play: () => remotePlay(),
    pause: () => remotePause(),
    next: () => skipCurrent(),
    seek: (position) => {
      // Clamped HERE: only app.js knows which engine is driving and how long the song is.
      // The TV's seeks ask the same canSeek: never in the end-of-song hand-off (A10: the song that
      // ended is still `current` there), nor while a song loads (`media` may be the one it replaces).
      if (!canSeek()) return;
      media.seek(clampSeek(position, media.duration));
    },
    setVolume: (v) => setRemoteVolume(v),
    applySetting: (path, v) => {
      settings.set(path, v);           // → onSettingChanged fans it out (the status line too)
      settingsUI.syncSettingsUI();     // refresh the ⚙ panel controls
    },
    // M7. remote-glue gates these first (remote.guestPlayNow / remote.guestPriority, fair play,
    // the per-guest cap); what is left here is the playback state only app.js may write.
    playNow: (song, by) => playNow(song, by),
    playNext: (song, by) => playNextSong(song, by),   // an explicit jump, as the host sheet's Play next
    restart: () => restartSong(),
    bgNext: () => { bgNext(); },                      // M11: the next clip / photo (a no-op otherwise)
  },
});

function applyRemoteMode() {
  const on = !!settings.get("remote.enabled");
  document.body.classList.toggle("remote-on", on);
  // Where the stage shows the QR ("idle" | "always" | "never"); the CSS reads it with remote-on.
  document.body.dataset.qr = settings.get("remote.qrOnStage");
  if (!remoteHost) return;
  if (!on) remoteHost.stop();
  // Already running: push now, so a remote.* change reaches the phones at once (guest Play now
  // appearing) and a remote.push change opens or closes the event stream after this one POST.
  else if (remoteHost.running) remoteHost.push();
  else { remoteHost.start(); publishCurrentSong(); remoteGlue.adminChanged(true); } // turned on mid-song: the phones need this song's lyrics (and the Host tab its settings)
  remoteGlue.refreshQr(on); // render/refresh (or clear) the QR in ⚙ Remote, the Queue tab's room line + the stage
  updatePushStatus();
}

// The push channel's state under the QR in ⚙ Remote, and on the Queue tab's room line (refreshed
// on every status change, and here when Remote is toggled). The host's own event stream stands in
// for the phones': same relay, same way.
let _pushLine = null;
function updatePushStatus() {
  const el = $("remote-push-status");
  if (!el || !remoteHost) return;
  const line = $("queue-push");
  const on = !!settings.get("remote.enabled");
  const ps = remoteHost.pushStatus;
  // "connecting" is not "polling": the stream is open and a guest command arrives on it at once;
  // it only waits for the first event (the server's heartbeat comes every 15 s).
  const text = !on ? "" : ps === "push" ? "Phones: instant" : ps === "connecting" ? "Phones: connecting…" : "Phones: polling";
  if (text === _pushLine) return;
  _pushLine = text;
  el.textContent = text;
  el.hidden = !on;
  if (line) line.textContent = text;
}

/**
 * Publish the lyric document for the loaded song (M7, plan §5.14), so phones draw the same lyrics
 * without fetching or parsing song files. Fire and forget: a failure here must never reach the
 * player. Called by each play* once its lyrics are in, again (same songRev) when a duration or an
 * unsynced .txt's line times arrive in tick(), when the relay restarts, and when Remote is turned on.
 */
function publishCurrentSong() {
  songDocDur = -1;
  if (!remoteHost || !current || current !== revSong || !settings.get("remote.enabled")) return;
  try {
    const duration = (media && media.duration) || 0;
    const doc = lyricDocFor(current, duration);
    songDocDur = duration;
    Promise.resolve(remoteHost.publishSong(songRev, current.id, doc))
      .catch((e) => console.warn("Lyric document not published:", e));
  } catch (e) {
    console.warn("Lyric document not published:", e);
  }
}

// MIDI and AUDIO sidecars: what the stage engine was loaded with (raw lines, count-in cues, the
// tempo map — empty for a text sidecar, which has no tempo). A song with no lyrics (instrumental,
// no sidecar, a failed parse: the engine was cleared) has no usable line, and buildLyricsDoc turns
// "lines" with none into "none". VIDEO / YouTube carry their lyrics in the picture.
function lyricDocFor(song, duration) {
  const id = song.id;
  if (song.kind === "video" || song.kind === "youtube") return buildLyricsDoc({ id, kind: "baked", duration });
  const { lines, cues, beats } = lyrics.source;
  return buildLyricsDoc({ id, kind: "lines", lines, cues, beats, duration });
}

// A play* calls this once the song's lyrics are loaded (after its last stale check).
function songLoaded(song) {
  songRev++;
  revSong = song;
  publishCurrentSong();
}

// The phone's ▶ (remotePlay) is playback.js's; its ❚❚ stays here.
function remotePause() {
  if (playback.endGuard) return;   // the end-of-song hand-off (R12)
  if (current && !media.paused) { media.pause(); userPaused = true; setPlayIcon(); }
}
function setRemoteVolume(v) {
  v = Math.max(0, Math.min(VOLUME_MAX, v));   // 0–100 % (Rae, 2026-11-24: no boost past 100)
  settings.set("audio.volume", v);         // → applyAudioSettings and the status line
}
// Keep the status line in step when a phone changes key/tempo/volume.

// ---------------------------------------------------------------------------
// App data — factory reset, backup/export, and the thin wrappers over session.js
// (which owns the queue + recently-played persistence).
// ---------------------------------------------------------------------------
// Full factory reset ("Erase all app data"): remove EVERY karaeoke.* localStorage key
// (settings, session/queue+recents, favorites, ⚙ panel state, remote room code, the
// YouTube pointer cache + blocklist) AND every Cache Storage cache (the ~32 MB soundfont
// + cached songs), then reload into a pristine first-run state. Irreversible — the caller
// (settings-ui.js) gates it behind a two-step confirm.
async function eraseAllData() {
  clearAppData();
  await purgeAllCaches();
  location.reload();
}

// Backup / restore. Every karaeoke.* key (settings, queue + recents, favorites, ⚙ panel
// layout, the remote room code, saved-YouTube pointers) lives ONLY in this browser's
// localStorage — a reinstall or a stray "clear site data" takes all of it, and the only
// control the panel offered for that state was the erase button. Export writes one JSON
// file; import writes karaeoke.* keys back and reloads so every module re-reads its store.
function exportAppData() {
  const payload = { ...collectAppData(), exportedAt: new Date().toISOString() };
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `karaeoke-backup-${new Date().toISOString().slice(0, 10)}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return Object.keys(payload.data).length;
}

/** Restore an exported file. Only karaeoke.* string keys are written, so a foreign or
 *  hand-edited file can't reach any other state this origin keeps. Caller reloads. */
async function importAppData(file) {
  return restoreAppData(JSON.parse(await file.text()));
}

function saveSession() {
  session.save(queue.list.map((s) => s.id));
  libraryView.persistYoutubeCache(); // keep the YouTube pointer cache in step with the queue/recent
}
function loadSession() {
  const { queue: songs } = session.restore();
  // Only touch the queue when there IS one: an empty restore must not clobber whatever the
  // boot sequence has already put there, or re-render the panel for nothing.
  if (songs.length) { queue.restore(songs); renderQueueView(); }
}
function pushRecent(song) {
  session.push(song);
  saveSession();
}
// A YouTube video failed to play. Codes: 2 = bad id, 5 = HTML5 error (may be transient),
// 100 = removed/private, 101/150 = embedding disabled by the owner. The permanent ones get
// remembered (library-view's blocklist → hidden from future results); then we skip to the next
// result. Stays here rather than in library-view.js: it writes `current`/`media`.
function onYoutubeError(code) {
  if (media !== youtube || !current) return;
  const permanent = code === 101 || code === 150 || code === 100 || code === 2;
  if (permanent) libraryView.blockYoutube(current.videoId);
  const why = (code === 101 || code === 150) ? "embedding disabled by owner" : `unavailable (${code})`;
  setStatus(`"${current.name}" ${why} — skipping…`, { error: true });
  const next = libraryView.nextYoutubeInList(current);
  if (next) return playNow(next);          // walk to the next result the user was browsing
  if (queue.length) return skipCurrent();  // same single "move on now" path as ⏭ / a failure
  youtube.unload();                        // nothing to fall back to → clear the stage
  document.body.classList.remove("youtube-mode");
  onSongFailed();                          // same end state as any failed song: the home layer (idle)
}

// ---------------------------------------------------------------------------
// Playback
// ---------------------------------------------------------------------------
async function ensureEngine() {
  if (audio.ready) return true;
  const overlay = $("overlay");
  overlay.classList.remove("hidden");
  try {
    await audio.init((msg, frac) => {
      $("overlay-msg").textContent = msg;
      $("overlay-bar").style.width = frac != null ? `${Math.round(frac * 100)}%` : "";
    }, settings.get("data.soundfontUrl"));
    applyAudioSettings();
    overlay.classList.add("hidden");
    return true;
  } catch (e) {
    // The spinner must not stay up: the song is skipped with the reason on the status line (playMidi throws).
    overlay.classList.add("hidden");
    engineError = e && e.message ? e.message : "the MIDI engine did not start";
    console.error(e);
    return false;
  }
}
let engineError = "";

// Every play* function awaits a fetch (and, on the first song, the ~32 MB soundfont) BEFORE it
// writes the shared player state, so each takes a ticket from playNow (playback.js) and bails at
// its next checkpoint once a newer play, a skip or a stop has outlived it (§5.23).
const stalePlay = (gen) => playback.isStale(gen);
// playNow — the pick that dispatches on the song's kind to the play* paths below — is playback.js's.

// Clear the MIDI-only stage surfaces (lyrics / guide / key / title card) without
// touching the now-playing header. Used when a VIDEO song takes over.
function hideMidiSurfaces() {
  clearTimeout(playDelayTimer);
  if (titleCard) titleCard.hide();
  lyrics.clear();
  $("lyric-badge").textContent = "";
  $("np-key").textContent = "";
  if (pitchGuide) pitchGuide.load({ hasMelody: false, notes: [], range: { min: 60, max: 72 } });
  if (midiMixer) midiMixer.clear();
  currentMelodyChannel = -1;
  lastParsed = null;
  currentKey = null;
  scorer = null;          // no MIDI note data → nothing to score against
  verdictFeed = null;
  score.resetLineBonus();
}

// VIDEO song: no synth/soundfont, no lyric parsing. The picture fills the stage; the
// offset feature moves the audio (handled inside VideoEngine).
async function playVideo(song, gen = playback.playGen) {
  audio.pause();            // silence the synth if a MIDI song was playing
  youtube.unload();         // stop any YouTube video that was playing
  audioFile.unload();       // …and any audio song
  document.body.classList.remove("youtube-mode");
  document.body.classList.remove("audio-mode");
  media = video;
  current = song;
  userPaused = false;
  autoAdvancing = false;
  document.body.classList.add("video-mode");
  hideMidiSurfaces();
  lib.setNowPlaying(song);
  pushRecent(song);
  $("np-title").textContent = song.name || "(untitled)";
  $("np-artist").textContent = song.artistName || "";
  $("np-code").textContent = npIcon(song.kind); // source icon instead of the dial number
  $("lyric-badge").textContent = "video";

  const url = Catalog.fileUrl(song);
  video.setOffset(settings.get("lyrics.offsetMs") || 0);
  video.setVolume(volumeNow());
  video.setTempo(settings.get("audio.tempo"));
  video.setKey(settings.get("audio.key")); // apply the current transpose to the video's audio
  video.load(url);
  setStageKind("video");
  songLoaded(song);            // no await above this line: the play cannot be stale yet
  loudnessBegin(song);         // M10: this song's loudness gain (learned, or 0 and follow)
  await video.play();
  if (stalePlay(gen)) return;  // a newer song took over while the picture was loading
  loudnessLive(song);
  setPlayIcon();
}

// Hide the NOTE-derived surfaces (pitch guide / chords / channel mixer) + reset note
// state, WITHOUT touching the lyric surface or the now-playing header. Used by the AUDIO
// path, which keeps the scrolling lyrics (from a sidecar) but has no MIDI note data.
function hideNoteSurfaces() {
  clearTimeout(playDelayTimer);
  if (titleCard) titleCard.hide();
  if (pitchGuide) pitchGuide.load({ hasMelody: false, notes: [], range: { min: 60, max: 72 } });
  if (chordEngine) chordEngine.clear();
  if (midiMixer) midiMixer.clear();
  currentMelodyChannel = -1;
  lastParsed = null;
  currentKey = null;
  scorer = null;          // no MIDI note data → nothing to score against
  verdictFeed = null;
  score.resetLineBonus();
}

// AUDIO song: a recorded audio file + a separate lyric sidecar. Routed through WebAudio
// (AudioFileEngine) so the Key control pitch-shifts the audio in stereo and volume can
// exceed 100%. KEEPS the scrolling lyric surface (loaded from the sidecar); hides the
// note-derived surfaces (guide/chords/mixer) which need MIDI data. Offset moves the
// LYRIC time (handled in the rAF loop), not the audio.
async function playAudio(song, gen = playback.playGen) {
  audio.pause();            // silence the synth if a MIDI song was playing
  video.unload();           // …and any video
  youtube.unload();         // …and any YouTube video
  document.body.classList.remove("video-mode");
  document.body.classList.remove("youtube-mode");
  media = audioFile;
  current = song;
  userPaused = false;
  autoAdvancing = false;
  document.body.classList.add("audio-mode");
  hideNoteSurfaces();       // guide/chords/mixer off; note state reset (lyrics kept)
  updateKeyDisplay();       // no detected key → blanks the badge (the ± stepper still shows the number)
  lib.setNowPlaying(song);
  pushRecent(song);
  $("np-title").textContent = song.name || "(untitled)";
  $("np-artist").textContent = song.artistName || "";
  $("np-code").textContent = npIcon(song.kind); // source icon instead of the dial number

  const url = Catalog.fileUrl(song);
  audioFile.setVolume(volumeNow());
  audioFile.setTempo(settings.get("audio.tempo"));
  audioFile.setKey(settings.get("audio.key"));
  await audioFile.load(url);   // fetch the audio into an in-memory blob (reliable load/seek)
  if (stalePlay(gen)) return;  // a newer song was picked while this one was downloading
  setStageKind("audio");
  await loadAudioLyrics(song, gen); // fetch + parse the sidecar into the lyric surface
  if (stalePlay(gen)) return;
  songLoaded(song);
  loudnessBegin(song);         // M10: this song's loudness gain (learned, or 0 and follow)
  showTitleCard(song);
  await audioFile.play();
  if (stalePlay(gen)) return;
  loudnessLive(song);
  setPlayIcon();
}

// Load an AUDIO song's lyric sidecar into the LyricsEngine. Handles the timed text
// formats (.lrc/.vtt/.srt), plain .txt (unsynced → spread across the duration once known),
// and a lyrics-only .kar/.mid (reuse the SMF parser). A missing/failed sidecar is non-fatal.
// `gen`: §5.23 — a newer song picked while the sidecar downloads owns the lyric surface, so a
// stale load writes nothing (it used to load its lines over the newer song's).
async function loadAudioLyrics(song, gen = playback.playGen) {
  const badge = $("lyric-badge");
  const url = Catalog.lyricsUrl(song);
  if (!url) { lyrics.clear(); badge.textContent = "no lyrics"; return; }
  const ext = (song.lyrics.split(".").pop() || "").toLowerCase();
  try {
    if (ext === "kar" || ext === "mid" || ext === "midi") {
      const raw = await cachedArrayBuffer(url);   // may be raw-deflate compressed (like a pack's MIDI)
      if (stalePlay(gen)) return;
      const parsed = parseMidi(toMidiBytes(raw).slice(0));
      badge.textContent = lyrics.load(parsed) ? "" : "no lyrics";
    } else {
      const res = await fetch(url);
      if (stalePlay(gen)) return;
      if (!res.ok) throw new Error(`sidecar ${res.status}`);
      const text = await res.text();
      if (stalePlay(gen)) return;
      const { lines, synced } = linesFromLyricFile(ext, text);
      if (!synced) {
        distributeLineTimes(lines, audioFile.duration); // duration may be 0 here → refined in tick
        pendingUnsyncedLines = lines;
      }
      badge.textContent = lyrics.loadLines(lines) ? (synced ? "" : "unsynced") : "no lyrics";
    }
  } catch (e) {
    if (stalePlay(gen)) return;
    console.warn("Lyric sidecar failed:", e);
    lyrics.clear();
    badge.textContent = "no lyrics";
  }
}

// (distributeLineTimes — unsynced-line pacing — now lives in lyrics-formats.js, shared
//  with the phone remote's Lyrics tab.)

// YOUTUBE song (BYOC): no synth/soundfont, no lyric parsing — the official YouTube IFrame
// player fills the stage. Mirrors playVideo. Offset/key/guide/auto-tune don't apply (the
// lyrics are baked into the video), so the MIDI-only surfaces stay hidden.
async function playYoutube(song, gen = playback.playGen) {
  audio.pause();            // silence the synth if a MIDI song was playing
  video.unload();           // …and any video
  audioFile.unload();       // …and any audio song
  document.body.classList.remove("video-mode");
  document.body.classList.remove("audio-mode");
  media = youtube;
  current = song;
  userPaused = false;
  autoAdvancing = false;
  document.body.classList.add("youtube-mode");
  hideMidiSurfaces();
  libraryView.registerYoutube(song);   // keep it resolvable for favorites/recent/queue across reloads
  lib.setNowPlaying(song);
  pushRecent(song);
  $("np-title").textContent = song.name || "(untitled)";
  $("np-artist").textContent = song.artistName || "";
  $("np-code").textContent = npIcon(song.kind); // source icon instead of the dial number
  $("lyric-badge").textContent = "youtube";

  youtube.setVolume(volumeNow());
  youtube.setTempo(settings.get("audio.tempo"));
  youtube.load(song.videoId);
  setStageKind("youtube");
  songLoaded(song);            // no await above this line: the play cannot be stale yet
  loudnessBegin(song);         // M10: YouTube never reaches the music bus — gain 0, not measured
  await youtube.play();
  if (stalePlay(gen)) return;
  setPlayIcon();
}

// MIDI song: the original SpessaSynth path.
async function playMidi(song, gen = playback.playGen) {
  // A synth that cannot start (an insecure page has no AudioWorklet — M13) fails the song like any other refusal,
  // so playNow skips it with the reason instead of leaving a spinner and a stalled queue.
  if (!(await ensureEngine())) { const e = new Error(engineError); e.userMessage = engineError; throw e; }
  if (stalePlay(gen)) return;  // engine start is slow (32 MB soundfont) — a newer pick wins
  video.unload();          // stop any video that was playing
  youtube.unload();        // …and any YouTube video
  audioFile.unload();      // …and any audio song
  document.body.classList.remove("video-mode");
  document.body.classList.remove("youtube-mode");
  document.body.classList.remove("audio-mode");
  media = audio;
  current = song;
  userPaused = false;
  autoAdvancing = false;
  lib.setNowPlaying(song);
  $("np-title").textContent = song.name || "(untitled)";
  $("np-artist").textContent = song.artistName || "";
  $("np-code").textContent = npIcon(song.kind); // source icon instead of the dial number

  const url = Catalog.fileUrl(song);
  let buf;
  try {
    const raw = await cachedArrayBuffer(url); // cache-first via Cache Storage
    if (stalePlay(gen)) return;
    buf = toMidiBytes(raw); // song files may be raw-deflate compressed
  } catch (e) {
    if (stalePlay(gen)) return;
    console.error(e);
    // don't leave `current` pointing at a song that never loaded
    onSongFailed({ song, fault: readFailureIsFile(e), reason: `could not read it: ${(e && e.message) || e}`,
      message: `Could not read the file for "${songTitle(song)}": ${(e && e.message) || e}` });
    return;
  }

  let parsed = null;
  try {
    parsed = parseMidi(buf.slice(0));
    lastParsed = parsed;
    const hasLyrics = lyrics.load(parsed);
    $("lyric-badge").textContent = hasLyrics ? "" : "instrumental";
  } catch (e) {
    console.warn("Parse failed:", e);
    lyrics.clear();  // clear() empties the rendered lines; reset() only scrolls them
    $("lyric-badge").textContent = "no lyrics";
    lastParsed = null;
  }

  // Derived surfaces in their OWN try: a melody/chord/mixer failure must not roll back the
  // lyrics that already loaded successfully (they used to share one catch, so a late throw
  // discarded a good parse and left the previous song's lines on screen).
  if (parsed) {
    try {
      loadMelody(parsed);
      chordEngine.load(parsed);                            // detect chords (once, on load)
      chordEngine.setTranspose(settings.get("audio.key")); // reflect the current Key transpose
      midiMixer.load(parsed); // reset the channel mixer for the new song
    } catch (e) {
      console.warn("Chord/melody/mixer setup failed:", e);
      chordEngine.clear();
      midiMixer.clear();
    }
  } else {
    chordEngine.clear();
    midiMixer.clear();
    // No parse → no melody: never score (or call verdicts) against the PREVIOUS song's notes.
    scorer = null;
    verdictFeed = null;
  }

  // A file can pass the MThd check and still be rejected by the sequencer; without this the
  // throw escaped playNow entirely, leaving "Now playing" on screen over silence.
  try {
    midiLoadNo = audio.loadSong(buf);   // the synth may still refuse it a moment later: audio.onLoadError
  } catch (e) {
    console.error("Sequencer rejected the file:", e);
    onSongFailed({ song, fault: true, reason: `the sequencer rejected it: ${(e && e.message) || e}`,
      message: `"${songTitle(song)}" looks corrupt — skipping.` });
    return;
  }
  setStageKind("midi");
  songLoaded(song);    // lyrics are in and the sequencer took the file (its length follows in tick)
  loudnessBegin(song); // M10: this song's loudness gain (learned, or 0 and follow)

  pushRecent(song);    // only once the song has actually loaded — a failed load isn't "played"
  showTitleCard(song); // title/artist/key over the lyrics, fades after titleCard.seconds

  // Start the music a fixed 1s before the title card disappears (if the card is on).
  clearTimeout(playDelayTimer);
  // From here a pause is about THIS song. One made while its file was on its way paused the song it
  // replaces (`current` is written before the fetch), and must not keep this one from starting (A9).
  userPaused = false;
  const tcSecs = settings.get("titleCard.seconds") || 0;
  const delayMs = tcSecs > 1 ? (tcSecs - 1) * 1000 : 0;
  const startPlayback = async () => {
    if (stalePlay(gen)) return;   // title-card hold outlived by a newer song pick
    // A9: Space during the hold starts the song early and a second Space pauses it (userPaused).
    // The hold's end must not overrule that pause; the next ▶ resumes as from any pause.
    if (!userPaused) await audio.play();
    if (!stalePlay(gen)) loudnessLive(song);   // M10: measured from here — never the hold
    setPlayIcon();
    setTimeout(applyGuideVocal, 350); // re-apply once the new song's channels are live
  };
  if (delayMs > 0) {
    audio.pause();  // hold the music at the start while the title card is up
    audio.seek(0);  // discard the brief auto-play residual so it starts from the top
    setPlayIcon();
    playDelayTimer = setTimeout(startPlayback, delayMs);
  } else {
    startPlayback();
  }
}

// ---------------------------------------------------------------------------
// rAF loop — lyric sync, pitch guide + scoring, auto-tune, seek bar, end-of-song
// ---------------------------------------------------------------------------
// The end of a song (endOfSong: the hand-off, then the queue), a skip, a failure and its next copy,
// and the end-of-song predicate both clocks ask (songHasEnded) are playback.js's. What stays here is
// the scoring they close out, and the media errors that report a failure.

// Close out the scoring of the song that just ended (endOfSong, playback.js), BEFORE clearStage()
// drops the singer (currentBy) the card needs: the card's result, or null. `current` is still the
// ended song here.
function finishScoring() {
  // The decision is closeOutScore's (fun-score.js, tested there): the real score only outside fun mode
  // (score.finish saves personal bests, and a dice night must not touch them), then real / dice / none
  // by the mode, then the words under the score.
  const res = closeOutScore(scoreModeNow, { finishReal: finishRealScore, finishFun, comment: commentFor });
  logRanking(res);                                          // one leaderboard row (M6) — needs current too
  loudnessEnd(current);                                     // M10: learn its loudness — needs current too
  score.resetLineBonus();
  return res;
}

// The real (pitch) result of the song that just ended, or null. First the notes still inside their
// grace window are judged (M9), silently: the card is about to cover the stage, so a last chip would
// only flash underneath it. `difficulty` comes from the scorer (its finish()); the tallies are merged
// in for the card.
function finishRealScore() {
  if (scorer && verdictFeed) {
    quietVerdicts = true;
    try { verdictFeed.update(Number.MAX_VALUE); }
    catch (e) { console.error("Could not judge the last notes:", e); }
    finally { quietVerdicts = false; }
  }
  const real = score.finish(scorer, current, currentBy);
  if (real && verdictFeed) real.verdicts = verdictFeed.tally();
  return real;
}

// Scoring modes (S3): read once per pick (playback.js onPick → here), for every song kind.
function startSongScoring() {
  scoreModeNow = scoreModeOf(settings.get("score.mode"));
  funDifficulty = settings.get("score.difficulty");
  funPart = scoreModeNow === "real" ? null : createParticipation();
}

// The fun result for the song that just ended: the dice, with how much was sung when the mic was on
// (null when it never was). randomness / jackpot / floor are read now; bad values fall back inside
// funScore. score.finishFun returns null when scoring is off.
function finishFun() {
  if (!current) return null;
  try {
    const songSec = Number(media && media.duration) || 0;
    const fun = funScore({
      difficulty: funDifficulty,
      randomness: settings.get("score.randomness"),
      participation: funPart ? funPart.share(songSec) : null,
      jackpot: settings.get("score.jackpot"),
      floor: settings.get("score.floor"),
    });
    return score.finishFun(fun, current, currentBy);
  } catch (e) {
    console.error("Could not roll the fun score:", e);
    return null;
  }
}

// The comment under the score, dealt from the app's deck: score.commentLang × score.trashTalk, read at
// each card, so a toggle changes the next card. A failure falls back to the band's own label.
function commentFor(res) {
  try {
    return commentDeck.next(langOf(settings.get("score.commentLang")), toneOf(settings.get("score.trashTalk")),
      tierFor(res.score, { jackpot: res.jackpot === true }));
  } catch (e) {
    console.error("Could not pick the score comment:", e);
    return "";
  }
}

// A missing or unreadable local file used to hang the night: the media element reports an
// error, duration stays 0, and the end-of-song check is gated on duration > 0 — so the stage
// sat blank and silent forever and the queue never advanced.
function onMediaError(kind, why, code = 0) {
  if (!current) return;
  console.warn(`${kind} playback failed:`, why);
  onSongFailed({ song: current, fault: mediaFailureIsFile(code), reason: `${kind} error: ${why}`,
    message: `Could not play "${current.name || "that song"}" — file missing or unreadable. Skipping.` });
}

let _shellPlaying = null;   // what the shell was last told (change-guarded: tick runs every frame)
// The play state the status line and the queue bar last drew (I15): they redraw when it changes, not
// every frame. The explicit calls (setPlayIcon after a play / pause / stop) draw at once; this catches
// a change nobody announced — the engine ending a song, a load starting or settling, a pause from
// the OS media keys.
const _drawn = { current: undefined, by: undefined, loading: undefined, playing: undefined };
function playStateChanged() {
  const playing = !!(current && media && isPlaying());
  const loading = playback.loadingSong;
  if (current === _drawn.current && currentBy === _drawn.by && loading === _drawn.loading && playing === _drawn.playing) return false;
  _drawn.current = current; _drawn.by = currentBy; _drawn.loading = loading; _drawn.playing = playing;
  return true;
}
function tick() {
  countPlayTick();
  if (playStateChanged()) setPlayIcon();   // ▶ / ❚❚, the title, the singer — only on a change
  // Playing vs paused: the OS media surface follows it.
  const playing = !!(current && media && !media.paused);
  if (playing !== _shellPlaying) {
    _shellPlaying = playing;
    shell.setPlaying(playing);   // the footer auto-hides only while a song plays
    // The OS media surface decides play vs pause for a toggle key from this.
    try { if (navigator.mediaSession && current) navigator.mediaSession.playbackState = playing ? "playing" : "paused"; } catch { /* unsupported */ }
  }
  if (current && media) {
    const isMidi = media === audio;
    const isAudioFile = media === audioFile;
    const t = media.currentTime;   // active-engine playback time
    const d = media.duration;

    // Lyric sync runs for MIDI *and* AUDIO songs — both show the scrolling lyric
    // surface (a VIDEO/YouTube song bakes the lyrics into the picture, so it's skipped).
    if (isMidi || isAudioFile) {
      const gt = t + (settings.get("lyrics.offsetMs") || 0) / 1000;
      lyrics.update(gt);
      // The title card leaves at its timer or when the lyrics reach their first count-in beat (line
      // 0's start without one) — only while the music plays, so the paused hold cannot trip it.
      if (titleCard.visible && !media.paused && titleCardYields(lyrics.stage.plan, gt)) titleCard.hide();
    }
    // Unsynced sidecar (.txt): once the real duration is known, spread the lines across it.
    if (isAudioFile && pendingUnsyncedLines && d > 0) {
      distributeLineTimes(pendingUnsyncedLines, d);
      lyrics.loadLines(pendingUnsyncedLines);
      pendingUnsyncedLines = null;
      publishCurrentSong();   // the document sent at load may carry placeholder line times (F43)
    } else if (songDocDur === 0 && d > 0) {
      // The document went out before the engine knew the length (a MIDI sequencer reports it
      // a moment after loadSong; video and YouTube after their metadata). Same songRev.
      publishCurrentSong();
    }

    // Fun scoring (S3) measures how much was sung on EVERY song kind, with the mic on. Mic off costs
    // nothing new: funOn needs mic.enabled.
    const funOn = funPart !== null && mic.enabled && settings.get("score.enabled");

    // MIDI-only stage work: pitch guide, chords, mixer, scoring, auto-tune (needs note data).
    if (isMidi) {
      const offset = (settings.get("lyrics.offsetMs") || 0) / 1000;
      const gt = t + offset;          // visual time — drives the guide AND chords
      if (settings.get("chords.enabled")) chordEngine.update(gt);

      // MIDI mode: paint the per-channel VU meters from the live audio levels.
      if (settings.get("midiMode.enabled")) midiMixer.update();

      // Live pitch detection is computed off-thread (mic worker); getPitchMidi() just
      // reads the cached value, so we can query it every frame.
      const guideOn = settings.get("guide.enabled");
      const autotuneOn = mic.enabled && settings.get("mic.autotune.enabled");
      // In fun mode the real score stays out of sight (no live number, chips or phone ★): the dice are
      // a surprise at the end, and a live 72 under a final 91 would contradict itself.
      const scoringOn = mic.enabled && settings.get("score.enabled") && !!scorer && scoreModeNow !== "fun";
      const wantDetect = mic.enabled && (autotuneOn || scoringOn || funOn ||
        (guideOn && (settings.get("guide.showMic") || settings.get("guide.scoring"))));
      const micMidi = wantDetect ? mic.getPitchMidi() : null;

      // Feed the scorer every frame — including UNVOICED ones, which advance its clock but
      // score nothing (you have to be allowed to breathe). See scoring.js.
      // The voice reaches the detector mic.latencyMs late (M9, plan §5.17): what it hears now
      // was sung against the melody at gt − lat, so that is where the scorer and the verdict
      // judge read it. 0 = the pre-M9 behaviour exactly.
      const lat = micLatencySec();
      if (funOn) funPart.addFrame(gt - lat, micMidi != null, inLineAt(lyrics.lines, gt - lat));
      if (scoringOn) {
        scorer.addFrame(gt - lat, micMidi);
        if (verdictFeed) verdictFeed.update(gt - lat);   // onVerdict → score.showVerdict
        score.lineBonus(scorer, lyrics);                 // gated by score.feedback inside
      }

      if (guideOn) {
        if (settings.get("guide.scoring")) pitchGuide.setScore(scoringOn && scorer.attempted ? scorer.liveScore() : null);
        else pitchGuide.setScore(null);
        // The mic trace is drawn `lat` earlier, so what the singer sees is what is scored.
        pitchGuide.update(gt, settings.get("guide.showMic") ? micMidi : null, { micShiftSec: lat });
      }

      // Auto-tune: bend the voice toward the target note.
      if (autotuneOn) {
        if (micMidi != null) {
          const mode = settings.get("mic.autotune.mode");
          const target = mode === "melody" ? pitchGuide.targetNoteAt(gt) : null;
          let atKey = settings.get("mic.autotune.key");
          let atScale = settings.get("mic.autotune.scale");
          if (atKey === "auto") { atKey = currentKey ? currentKey.keyPc : 0; atScale = currentKey ? currentKey.mode : atScale; }
          else atKey = +atKey;
          const corrected = snapNote(micMidi, { mode, targetMidi: target, key: atKey, scale: atScale });
          // deadzone: if already within ~1/3 semitone of the target, don't correct —
          // leaves in-tune singing untouched (the main source of autotune artifacts).
          let err = corrected - micMidi;
          if (Math.abs(err) < 0.35) err = 0;
          let shift = Math.max(-7, Math.min(7, settings.get("mic.autotune.strength") * err));
          mic.setAutotuneShift(shift);
        } else {
          mic.setAutotuneShift(0);
        }
      } else if (mic.autotuneActive) {
        mic.clearAutotune();
      }
    } else if (funOn) {
      // Audio, video and YouTube songs: fun scoring only needs "was anyone singing?". An audio song
      // has sidecar lyric lines (offset included; a line-timed sidecar's lines are widened by
      // fun-score.js lineEndAt); video and YouTube have none.
      const lat = micLatencySec();
      const ft = (isAudioFile ? t + (settings.get("lyrics.offsetMs") || 0) / 1000 : t) - lat;
      funPart.addFrame(ft, mic.getPitchMidi() != null, isAudioFile ? inLineAt(lyrics.lines, ft) : null);
    }

    if (seekBar) seekBar.show(t, d);   // the width when it changed; the slider's aria about once a second
    if (d > 0) durations.note(current, d);   // learn this song's length for the phones' queue ETA
    loudnessTick();   // M10: the loudness meter + first-play follower (at most every 100 ms)
    // End-of-song detection lives in songHasEnded() so the hidden-tab watchdog below can
    // run the SAME predicate. Deliberately outside the `d > 0` block: a MIDI song reports
    // through `ended`, and gating on duration hid that case when duration never arrived.
    if (songHasEnded()) endOfSong();
  } else {
    if (mic.autotuneActive) mic.clearAutotune(); // release correction when nothing is playing
    // Nothing is playing and it wasn't a deliberate pause → the next queued song, once the user
    // has started playback (a restored queue on a fresh load is NOT auto-played).
    playback.idleAdvance();
  }
  requestAnimationFrame(tick);
}

// ---------------------------------------------------------------------------
// Transport / main UI + keyboard
// ---------------------------------------------------------------------------
// The search field's debounced render (120 ms): what the field's text draws depends on the tab
// (songs on All, artist names on Artists), so the pending render is a closure. Enter / ArrowDown
// flush it; a tab switch cancels it (it belongs to the old tab, and the new tab draws itself).
let searchDeb = null;   // the pending timer (null once it has run)
let searchDebRun = null;
function debounceSearch(fn) {
  clearTimeout(searchDeb);
  searchDebRun = fn;
  searchDeb = setTimeout(() => { searchDeb = null; fn(); }, 120);
}
function flushSearch() {
  if (searchDeb) { clearTimeout(searchDeb); searchDeb = null; searchDebRun(); }
}
function cancelSearchDebounce() { clearTimeout(searchDeb); searchDeb = null; }

/**
 * Empty the search field and show what an empty field shows: the whole library on All (leaving
 * Recent / Favorites), every artist on Artists; on Rankings only the field clears. `focus` puts
 * the caret back in the field (the ✕ button, Enter); a guest's ⏎ or an idle clear must not move
 * the host's focus.
 */
function clearSearch({ focus = true } = {}) {
  const search = $("search");
  search.value = "";
  $("search-clear").classList.remove("show");
  cancelSearchDebounce();              // a keystroke's pending render must not redraw the old text
  libraryView.cancelYoutubeSearch();
  // Before the catalogue is in only the field clears: boot draws the whole library (R36).
  const tab = catalogReady ? browseTab() : null;
  if (tab === "artists") libraryView.showArtists("");
  else if (tab === "all") {
    libraryView.leaveSpecialViews();
    libraryView.renderAll();
  }                                    // Rankings: the list is hidden; only the field clears
  if (focus) search.focus();
}

/**
 * Take the top hit — Enter in the search field (M2, §5.33). A key typed inside the 120 ms debounce has not rendered yet,
 * so it flushes first: the top hit belongs to the text as typed. Rankings has no list (the text
 * is a song search, on All). The artist list: open the top artist (the field keeps its text, so
 * "← Artists" comes back to the same filtered list; the panel stays). Else the list's first song
 * by search.enterAction ("auto" reserves while a song plays or loads, plays when idle), then the
 * field clears and the panel closes. False when there was nothing to take.
 */
function takeTopHit() {
  flushSearch();
  if (browseTab() === "rankings" || browseTab() === "queue") showBrowseTab("all");
  if (browseTab() === "artists" && libraryView.view === "artists") {
    const a = libraryView.topArtist();
    if (!a) return false;
    libWiring.openArtist(a.key);
    return true;
  }
  const song = libraryView.topHit();
  if (!song) return false;
  if (enterDecision(settings.get("search.enterAction"), !!(current || playback.loadingSong)) === "reserve") {
    enqueue(song);
    setStatus(`Reserved: ${songTitle(song)}`);
  } else {
    playNow(song);
  }
  if ($("search").value) clearSearch();   // clear the field and show the whole library again
  closeOverlay("search");                 // a song was taken from the panel: it has done its job
  return true;
}

function wireUI() {
  const search = $("search");
  const clearBtn = $("search-clear");
  const toggleClear = () => clearBtn.classList.toggle("show", !!search.value);
  search.oninput = () => {
    toggleClear();
    if (!catalogReady) return;         // R36: the text waits; boot draws it once the catalogue is in
    const q = search.value;
    const tab = browseTab();
    if (tab === "artists") {
      // The Artists tab: the field filters artist names (no song search, no YouTube).
      debounceSearch(() => libraryView.showArtists(q));
      return;
    }
    libraryView.leaveSpecialViews();   // typing leaves the Recent / Favorites views
    if (tab === "rankings" || tab === "queue") {
      // Typing on Rankings or the Queue is a song search: the All tab, which runs it (onBrowseTab).
      cancelSearchDebounce();
      showBrowseTab("all");
      return;
    }
    debounceSearch(() => libraryView.renderSearchResults(q, null)); // instant local (drops any YouTube rows)
    libraryView.scheduleYoutubeSearch(q); // append YouTube after a longer debounce, if enabled + local is sparse
  };
  clearBtn.onclick = () => clearSearch();
  // Recent and Favorites are views of the All tab: from another tab they switch to it, and
  // onBrowseTab("all") draws them (showAll).
  $("btn-recent").onclick = () => {
    libraryView.setRecentMode(!libraryView.recentMode);
    if (!catalogReady) return;         // the view is drawn once the catalogue is in (boot)
    if (browseTab() !== "all") { showBrowseTab("all"); return; }
    if (libraryView.recentMode) libraryView.showRecent();
    else libraryView.runSearch(search.value); // back to the (search) list
  };
  $("btn-favorites").onclick = () => {
    libraryView.setFavoritesMode(!libraryView.favoritesMode);
    if (!catalogReady) return;
    if (browseTab() !== "all") { showBrowseTab("all"); return; }
    if (libraryView.favoritesMode) libraryView.showFavorites();
    else libraryView.runSearch(search.value); // back to the (search) list
  };
  $("btn-youtube").onclick = () => {
    if (!YouTubeEngine.supported) {
      setStatus("YouTube search needs a Chromium-based browser (credentialless iframes).", { error: true });
      return;
    }
    settings.set("youtube.enabled", !settings.get("youtube.enabled")); // onSettingChanged repaints + re-runs
  };

  // The panel buttons (Songs, Mixer, Next background, Settings, Full screen) are the shell's
  // (shell.wire). The full-screen button's state still follows the document from here.
  const fsBtn = $("btn-fullscreen");
  if (fsBtn) {
    document.addEventListener("fullscreenchange", () => {
      fsBtn.classList.toggle("active", !!document.fullscreenElement);
      fsBtn.title = document.fullscreenElement ? "Exit full screen" : "Full screen";
    });
  }

  // A key typed inside the 120 ms debounce has not rendered yet: flushSearch() renders it now,
  // or the top hit (Enter) or the first row (ArrowDown) would belong to the text one keystroke
  // earlier. The field's own keys. Every key it handles is prevented, so the document key router
  // (and the browser) never act on it a second time.
  search.onkeydown = (e) => {
    if (e.isComposing) return;
    if (e.key === "Enter") {
      // Prevented when it took something: the panel is about to close and hand focus back to
      // its opener, and an unprevented Enter would go on to activate that button too. Nothing
      // to take → the key goes on, as before.
      if (takeTopHit()) e.preventDefault();
    } else if (search.value && keyToAction(e, { typing: true })?.action === "back") {
      // Back step 1 (Escape, BrowserBack, a TV remote's Back): a field with text clears first;
      // the next Back closes the panel.
      e.preventDefault(); e.stopPropagation();
      clearBtn.onclick();
    } else if (e.key === "ArrowDown" && noMods(e)) {
      // Into the list: its roving row (the first row of a fresh result); on the Queue tab the
      // queue's. Empty list, or the Rankings tab (the list is hidden) → the key goes on to the
      // router, which moves to what is below (the tabs) or leaves focus here.
      flushSearch();
      const tab = browseTab();
      if (tab === "queue" ? lib.focusQueueRow() : tab !== "rankings" && lib.focusRow()) e.preventDefault();
    }
  };

  $("queue-clear").onclick = () => { clearQueueAsk(); };   // the Queue tab's "Clear all"
  // M11: "Next background" — the same action as the Yellow key and the phone's "bg".
  const bgBtn = $("btn-bg");
  if (bgBtn) bgBtn.onclick = () => { bgNext(); };
  // M11: a Background pick in Settings (Camera, or Back / Front while on Camera) is a user
  // gesture. Document + capture phase, so it runs before settings-ui's own change listener on the
  // select (which stores the value → onSettingChanged → applyBackgroundSettings reads the flag),
  // whatever order the two were registered in. The flag lives for this one event only.
  document.addEventListener("change", (e) => {
    const id = e.target && e.target.id;
    if (id !== "set-bg-mode" && id !== "set-bg-facing") return;
    bgPickGesture = true;
    setTimeout(() => { bgPickGesture = false; }, 0);
  }, true);

  // Hidden-tab watchdog. requestAnimationFrame is throttled to a crawl (or stopped) in a
  // background tab while the AudioContext keeps playing — so a song that ended while the host
  // was alt-tabbed never advanced the queue, which is the whole point of having one. A plain
  // interval keeps firing (a page playing audio is exempt from Chrome's intensive throttling),
  // and visibilitychange catches up the instant the tab comes back.
  setInterval(() => { countPlayTick(); if (songHasEnded()) endOfSong(); }, 1000);   // + play time in a hidden tab
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && songHasEnded()) endOfSong();
  });

  // Global keys (Space, [ / ], the media and remote keys…) belong to the one key router
  // (routeKey, installed by buildShell → buildKeys).

  // reflect the persisted values on the status line
  updateMelodyToggle();
  libraryView.updateYoutubeToggle(); // reflect the persisted 🌐 toggle + browser support
}

// Single mic enable/disable path for the ⚙ panel's button (passed in as onToggleMic) and the
// phone remote, so the Bluetooth-mode guard can't diverge between them.
async function toggleMic() {
  if (settings.get("bt.enabled")) return; // mic is disabled in Bluetooth mode
  $("mic-status").textContent = mic.enabled ? "Stopping…" : "Requesting microphone…";
  if (mic.enabled) mic.disable();
  else await mic.enable();
  settingsUI.updateMicBtn();
}

// Mic calibration (M9, plan §5.17): Settings → "Calibrate…" (settings-ui.js disables it, with the
// reason, on an insecure page or in Bluetooth mode). The dialog is built on first use — nothing
// at boot depends on it. open() renders its first step BEFORE the overlay opens: overlays-dom
// focuses synchronously, so the initialFocus hook (buildShell) finds that step's first button.
let calibrateUI = null;          // ui/calibrate-ui.js, created by the first openCalibration()
function openCalibration() {
  try {
    if (!calibrateUI) {
      calibrateUI = createCalibrateUI({ el: $("ov-calibrate"), mic, audio, settings, onSave: onCalibrated });
    }
    // The clicks go out through the song's own output and are listened for on the mic: a playing
    // song would mask them, so opening calibration pauses it (play resumes it as usual).
    remotePause();
    calibrateUI.open();
  } catch (e) {
    console.error("Calibration is unavailable:", e);
    setStatus("Calibration is unavailable", { error: true });
    return;
  }
  overlays.open("calibrate");
}
// The dialog saved mic.latencyMs (and the gate threshold, if kept): move the sliders, say so.
function onCalibrated() {
  settingsUI.syncSettingsUI();
  const msg = `Mic latency set to ${Number(settings.get("mic.latencyMs")) || 0} ms`;
  settingsUI.updateCalibrateBtn(msg);   // the line beside the button, in the panel underneath
  setStatus(msg);
}

// The "adjust" toast: the new value after a key-driven change ("Key +2", "Tempo 0.95×",
// "Melody off", "Lyrics offset +50 ms", "Volume 95%"). A non-modal overlay that the stack
// closes after its 2500 ms period (the shell's 250 ms tick drives that). Opened without user
// activation so it never takes focus or a history entry; a repeat while it is up just restarts
// its timer.
// The toast's two periods (review R34, Rae 2026-11-24): a routine message 2.5 s, an error 6 s with
// a red edge (it used to sit on the status line until the next message; a 2.5 s pop-up was easy
// to miss). The next message replaces it either way, with its own period.
const TOAST_MS = OVERLAY_DEFS.adjust.autoHideMs;
const ERROR_TOAST_MS = 6000;
function showAdjust(text, { error = false } = {}) {
  const el = $("ov-adjust");
  if (el) {
    el.textContent = text == null ? "" : String(text);
    el.classList.toggle("error", !!error);
  }
  stack.setAutoHide("adjust", error ? ERROR_TOAST_MS : TOAST_MS);   // restarts an open toast's timer
  if (!overlays.open("adjust", { activated: false, opener: null })) stack.touch("adjust");
}

// Title card (ui/title-card.js — videoke-style, Rae 2026-11-24): title, artist, then who queued it
// and the key, over the lyric area, which is HIDDEN while it shows. It leaves after
// `titleCard.seconds` or at the lyrics' first count-in beat, whichever comes first (the rAF loop);
// 0 s = no card.
function showTitleCard(song) {
  const secs = settings.get("titleCard.seconds") || 0;
  if (secs <= 0) { titleCard.hide(); return; }
  titleCard.show({
    title: song.name || "", artist: song.artistName || "", singer: currentBy || "",
    keyName: currentKey && currentKey.source !== "none" && settings.get("key.showBadge")
      ? keyName(currentKey.keyPc, currentKey.mode) : "",
  }, { ms: secs * 1000 });
}

// The queue bar's singer badge (only when the playing song was queued from a phone), its queue
// count and what plays next. Drawn on a change (I15): of the queue (renderQueueView) or of the play
// state (setPlayIcon); each write is still change-guarded.
let _bannerNow = null, _bannerUp = null, _queueCount = null;
function updateStageBanner() {
  const nowEl = $("now-singer");
  if (!nowEl) return;
  const nowText = current && currentBy ? `🎤 ${currentBy}` : "";
  if (nowText !== _bannerNow) { nowEl.textContent = nowText; _bannerNow = nowText; }
  // Queued-song count chip (far right of the queue bar): "⏭ N", hidden when empty (:empty in
  // CSS). It is a button that opens the Songs panel's Queue tab (the shell wires it); its name carries the count too,
  // so what is read out matches what is shown.
  const qEl = $("queue-count");
  if (qEl) {
    const qText = queue.length ? `⏭ ${queue.length}` : "";
    if (qText !== _queueCount) {
      qEl.textContent = qText; _queueCount = qText;
      qEl.setAttribute("aria-label", queue.length ? `Open the queue, ${queue.length} queued` : "Open the queue");
    }
  }
  // What plays next: the queue's first song · who queued it, in the queue bar whenever the queue
  // has one (Rae, 2026-11-24 — it replaces the floating "up next" pill of the last 20 s).
  const nxEl = $("np-next");
  const nxName = queue.length ? (queue.list[0].name || "(untitled)") : "";
  const nxWho = queue.length ? (queue.listBy[0] || "") : "";
  const nxKey = nxName ? `${nxName}|${nxWho}` : "";
  if (nxEl && nxKey !== _bannerUp) {
    _bannerUp = nxKey;
    nxEl.textContent = "";
    if (nxName) {
      // A mono eyebrow + the song + (if phone-queued) the singer. Spans, never innerHTML.
      const lab = document.createElement("span"); lab.className = "nx-lb"; lab.textContent = "Next";
      const sp = document.createElement("span"); sp.className = "nx-song"; sp.textContent = nxName;
      nxEl.append(lab, sp);
      if (nxWho) {
        const wh = document.createElement("span"); wh.className = "nx-by"; wh.textContent = `🎤 ${nxWho}`;
        nxEl.append(wh);
      }
    }
  }
}

// Blank the stage (between songs / when nothing is playing).
function clearStage() {
  currentBy = "";              // no singer once playback stops → the banner clears via updateStageBanner
  $("np-title").textContent = "Select a song to begin";
  $("np-artist").textContent = "";
  $("np-code").textContent = ""; // nothing playing → no source icon
  $("np-key").textContent = "";
  $("lyric-badge").textContent = "";
  lyrics.clear();
  if (chordEngine) chordEngine.clear();
  if (pitchGuide) pitchGuide.load({ hasMelody: false, notes: [], range: { min: 60, max: 72 } });
  if (midiMixer) midiMixer.clear();
  if (seekBar) seekBar.clear();
  if (titleCard) titleCard.hide();
  // A MIDI song held behind the title card starts from a timer. If the stage is cleared before
  // that timer fires (queue drained, a skip, a failure), the timer still fires and calls
  // audio.play() with `current` already null — the song plays on with no title and no lyrics,
  // and nothing can end it because the rAF loop's `current && media` branch is skipped.
  clearTimeout(playDelayTimer);
  loud.live = false;           // M10: nothing on the stage → nothing to measure
  document.body.classList.remove("video-mode"); // leave the clean video stage
  document.body.classList.remove("youtube-mode");
  document.body.classList.remove("audio-mode");
  pendingUnsyncedLines = null;
  if (video) video.unload();
  if (youtube) youtube.unload();
  if (audioFile) audioFile.unload();
  if (lib) lib.setNowPlaying(null);
}

// The melody guide's level (Rae, 2026-11-24: Off · 25 · 50 · 75 · 100 %) shows on the status line;
// ⚙'s select follows a key press or the phone's mute while the panel is open. (Its steps are the
// footer's.)
function updateMelodyToggle() {
  const sel = $("set-gv-level");
  if (sel) sel.value = String(melodyOf(settings));
  updateStatusLine();
}

// The song list (song packs M5): data/song-catalog.json. The server builds it on its first start,
// so a 404 means "not built yet": say so, wait for GET /api/library/status to say it exists (every
// 2 s, up to 2 minutes), then load it. Any other failure, or a wait that ends without one, throws to
// boot's catch.
async function loadSongList() {
  try {
    return await catalog.load();
  } catch (e) {
    if (!e || e.status !== 404) throw e;
  }
  footer.setSongText("Building the song list…");
  updateStatusLine();
  setStatus("Building the song list…");
  if (!(await waitForSongList())) throw new Error("the song list was not built");
  return await catalog.load();
}

// M7 (A7): the TV booted on the build's first phase (one row per file). Wait for the phase-2 list
// (library-view watchForGroupedList: GET /api/library/status every 3 s, giving up after a minute
// of unreadable answers or when no build will write one), then reload it IN PLACE.
let songsWatch = null;
function watchForSongs() {
  if (songsWatch && songsWatch.running) return;
  songsWatch = watchForGroupedList({ reload: reloadSongList });
}

/**
 * Load the song list again without a page reload (A7): the playing song carries on untouched
 * (`current` keeps its record; its engine never hears of this), every queued song stays where it
 * is — re-resolved by id, one whose id is gone keeps its old record — and favourites, recent and
 * the session are kept by id already. Then the close-match index, the active view and the counts.
 * @returns {Promise<boolean>} true when the list now has its songs (catalog.library)
 */
async function reloadSongList() {
  await catalog.load();
  libraryView.afterReload();          // YouTube records resolve again (load() cleared the ids)
  if (reresolveInPlace(queue.list, (id) => catalog.getById(id))) {
    renderQueueView();                // queue.onChange's work, minus the mutation it reacts to
    saveSession();
    if (remoteHost) remoteHost.push();
  }
  if (current) lib.setNowPlaying(current);
  setSongCount(libraryView.songCount());
  libraryView.rerender($("search").value);
  buildSearchIndex();                 // the index speaks in catalog.songs indexes: build it anew
  return !!catalog.library;
}

// The close-match index over every title + artist (search-client.js). Never awaited: the
// number and exact tiers do not need it, and close matches simply start once it is ready.
function buildSearchIndex() {
  const songs = catalog.songs;
  searchClient.build(songs.map((s) => s.name || ""), songs.map((s) => s.artistName || ""))
    .catch((e) => console.error("Close-match index failed to build:", e));
}

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------
function toMidiBytes(arrayBuffer) {
  const u8 = new Uint8Array(arrayBuffer);
  if (u8[0] === 0x4d && u8[1] === 0x54 && u8[2] === 0x68 && u8[3] === 0x64) return arrayBuffer;
  if (!window.pako) throw new Error("pako not loaded (needed to decompress)");
  const inflated = window.pako.inflateRaw(u8);
  return inflated.buffer.slice(inflated.byteOffset, inflated.byteOffset + inflated.byteLength);
}

// A message for the room. (The #status element is the status LINE now — values, not messages.)
function setStatus(msg, { error = false } = {}) {
  // Messages ("Reserved: …", "Queue cleared", errors) are the adjust toast now: the status line
  // holds the values (Rae, 2026-11-24). `error`: 6 s with a red edge (R34). Before the overlays
  // exist, the console keeps them.
  if (msg == null || msg === "") return;
  if (overlays) showAdjust(msg, { error }); else if (error) console.warn(msg); else console.info(msg);
}
// Reflects the *real* playback state: a finished MIDI song counts as stopped whatever `paused`
// says (`audio.ended`, §5.14). Cheap enough to call every rAF frame.
function isPlaying() { return !media.paused && !(media === audio && audio.ended); }
// Play counts (Rae, 2026-11-24 — recorded on the server, not shown yet): a song counts once after
// 30 s of real playback or at its natural end (play-counts.js). isPlaying(), not `!paused`: a
// finished MIDI song is not playing whatever `paused` says, and while the next song loads `media`
// is still the old one. (playCounter is built with the singletons: the playback machine needs it.)
function countPlayTick() {
  playCounter.tick(!!(current && media && !playback.loadingSong && isPlaying()), performance.now() / 1000);
}
// ---------------------------------------------------------------------------
// The status line (Rae, 2026-11-24) is the footer's (stage-footer.js): the song count (idle) or the
// song now on the stage, then VOL · KEY · TEMPO · MELODY · OFFSET. It is drawn on a change, never
// every frame (I15): a status setting (onSettingChanged → showsOnStatusLine), the play state
// (setPlayIcon, and tick's playStateChanged), the song's key (updateKeyDisplay), the song count.
// The playback state goes in here, at call time (§5.29 rule 2).
// ---------------------------------------------------------------------------
const volumeNow = () => volumeOf(settings);
function updateStatusLine() {
  if (!footer) return;
  footer.status({ song: current, playing: !!(current && media && isPlaying()), loading: playback.loadingSong, key: currentKey });
}
function setSongCount(n) {
  footer.setSongCount(n);
  updateStatusLine();
}

// The play state changed (a song took or left the stage, play ↔ pause): the status line's ▶ / ❚❚ and
// title, and the queue bar's singer. (The play button went with the dock.) tick() calls it too when it
// sees a change no caller announced (playStateChanged).
function setPlayIcon() {
  updateStatusLine();
  updateStageBanner();
}

boot();
