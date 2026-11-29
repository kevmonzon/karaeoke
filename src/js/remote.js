/*
 * remote.js — the phone remote-control page (served at /remote; shell = src/remote.html).
 *
 * A guest's browser on the same network. It has NO synth and NO local player. It reads a host
 * ROOM's live state from serve.py's multi-room relay and sends intents back (POST
 * /api/remote/command, scoped to the room). The HOST stays the authoritative player — see
 * src/js/remote-host.js and §5.17 in CLAUDE.md.
 *
 * A ROOM CODE gates entry: scanning the host's QR fills ?room= and auto-connects; otherwise
 * the guest types the code shown on the karaoke screen. Five tabs: Now / Lyrics / Search /
 * Queue / You — and a sixth, Host, on a phone unlocked with the host's name + password
 * (remote-admin.js, §5.59).
 *
 * LIVE STATE (relay v2, M7): an event stream (GET /api/remote/events, remote-push.js) delivers
 * the room view as `state` when the queue / song / settings change and a small `tick` per host
 * push otherwise. The old 1 s poll of /api/remote/state is the FALLBACK: it runs whenever the
 * stream is not healthy ("connecting" or "fallback") and stops the moment push is back. Whether
 * the host is alive is judged with this device's clock only (hostIsLive) — never the server's
 * wall clock, so a phone whose clock is a minute off still works.
 *
 * SONGBOOK: /api/catalog/compact (compact-catalog.js, ~1.7 MB gzip; ~3.4 MB with the songs, M7)
 * adopted into a Catalog, searched with the host's three tiers: the number tier, Catalog.search, and
 * close matches (typos) from the search worker. A song is named to the host as ref { i, code } — row i
 * of the compact list is the host's catalog.songs[i]; the host checks the code and falls back to a
 * code lookup. The Search tab has the TV's All · Artists sub-tabs (2026-11-28): Artists groups the
 * same songbook with the TV's own library-browse.js (via remote-browse.js) and the field filters
 * artist names.
 *
 * SONGS (song packs M7, "The phone remote groups songs the same way"): when the compact list carries
 * a grouped catalogue's songs, the phone builds the TV's library from them — song-groups.js
 * buildGroups() over the adopted records, kept as catalog.library (adopt() clears it; loadSongbook
 * sets it again) — and lists one row per SONG: the empty field every song in the catalogue's order
 * (its row shows the copy that plays first here), a typed query searchGroups() (keyword matches
 * with their hint, "from Frozen"), the close tier mapped to songs. A digits-only query keeps the
 * per-copy number tier: every number dials that exact copy. Artists counts songs. The song sheet
 * lists a song's copies (ranked; the copy this phone chose last first — its own createChosenCopies
 * store, REMOTE_CHOSEN_KEY), and Reserve / Play next / Play now name the SELECTED copy, as ref
 * { i, code }; "Other versions" and "Also sung by" open those songs' sheets. Without the songs
 * (phase 1, an older server) the phone lists records exactly as before.
 *
 * NUMBERS: the phone has no number pad and never types onto the karaoke screen (M8's `123` pad and
 * guests' live digits are gone), and its rows print no song number — no dial code, no songbook chip.
 * Digits typed into the search field still find songs by number (the number tier above). The code
 * still travels inside ref { i, code }: it is how the host checks which song a row means. The one
 * place numbers show is the song sheet's copies list (M7, the plan's mockup: "MIDI · Songbook A 05973"),
 * where they are how a guest tells one copy from another.
 *
 * LYRICS: the host publishes a lyric DOCUMENT for the song it is playing (lyrics-doc.js); the
 * phone fetches it when `songRev` changes and renders it with the host's own engines (stage or
 * scroll). Only the CLOCK rides the live channel, disciplined by the server-measured snapshot
 * `age` — see src/js/sync-clock.js. The phone never downloads a song file.
 */
import { Catalog, normalizeCode } from "./catalog.js";
import { setSongbooks, numberOrder } from "./songbooks.js";
import { orderNumberMatches, mergeTiers, tokenize, MAX_CLOSE } from "./search-core.js";
import { createSearchClient } from "./search-client.js";
import { loadCompact } from "./compact-catalog.js";
import { createPushClient, hostIsLive, makeCid, wantPush } from "./remote-push.js";
import { LyricsEngine } from "./lyrics.js";
import { StageLyricsEngine, LyricsSwitch } from "./lyrics-stage.js";
import { parseLyricsDoc } from "./lyrics-doc.js";
import { syncClock, clockTime } from "./sync-clock.js";
import { queueEta, formatEta } from "./queue-order.js";
import { REACTIONS } from "./reactions.js";
import { stepVolume, stepMelody, adjustLabel, keyText, fmtSemis, stepNudge, fmtMs, nudgeLabel, NUDGE_MAX_MS,
  stepLyricLines, stepLyricScale, fmtLyricScale, LYRIC_LINES_MIN, LYRIC_LINES_MAX, LYRIC_SCALE_MIN, LYRIC_SCALE_MAX } from "./remote-adjust.js";
import { defaultPrefs, readPrefs } from "./remote-prefs.js";
import { SUNG_COLOUR_PRESETS, cleanColour, isPresetColor } from "./sung-colours.js";
import { melodyLevel, melodyLevelLabel } from "./music-fx.js";
import { createArtistBrowse, searchTabOf, songCountLabel, artistRowIndex, REMOTE_CHOSEN_KEY, songRowOf, songRowText,
  searchSongRows, rowRecordIndexes, closeSongRows, copyLineText, copyCountLabel, relatedSongs, createSongSheet,
  songCommand } from "./remote-browse.js";
import { buildGroups, createChosenCopies } from "./song-groups.js";
import { UNKNOWN_ARTIST_LABEL } from "./library-browse.js";
import { ADMIN_HEADER, createTokenStore, helloVerdict, loginMessage, docStructureKey, holdWins, adminRows,
  buildAdminPanel, showAdminValue, filterAdminPanel, ADMIN_HOLD_MS } from "./remote-admin.js";

const $ = (id) => document.getElementById(id);
const KIND_ICON = { midi: "🎤", audio: "🎵", video: "🎞️", youtube: "🌐" };
const PREFS_KEY = "karaeoke.remote.v1";
const SEARCH_LIMIT = 150;   // exact-tier rows of a typed search (the empty field lists every song)
const NAMED_ROOMS_MAX = 20; // rooms this phone has already been asked its name for (most recent kept)
const FUZZY_BELOW = 20;     // close matches only while the exact tier is shorter (host: search.fuzzyBelow)

// --- device-local state (persisted on the phone; defaults + reading back in remote-prefs.js) ------
let prefs = defaultPrefs();
// --- songbook ----------------------------------------------------------------
const catalog = new Catalog();
let songbook = "loading";  // "loading" | "ready" | "off" (no compact catalogue: control-only)
let searchClient = null;   // close-match index over catalog.songs (search-client.js)
// M7: with the songs, catalog.library is the TV's library (buildGroups) and these two are its extras.
let loose = [];            // records in no song (a malformed catalogue): listed and searched on their own
let songList = null;       // the empty field's rows: every song, then the loose records (null: no songs)
// The copy this phone chose last per song plays first here (its own store; song-groups.js).
const chosen = createChosenCopies({ key: REMOTE_CHOSEN_KEY });
// --- live host state -------------------------------------------------------
let room = "";           // the room code we're connected to ("" until the gate is passed)
let state = null;        // last host view {rev, ts, now, age, queue, settings, songRev, notice}
let lastRev = -1;
let stamp = 0;           // performance.now() when `state` (or a tick) arrived — progress interpolation
let lastOk = 0;          // last time the relay answered (a poll, or any push event)
let lastEventAt = -Infinity; // performance.now()/1000 of the last FRESH host view (hostIsLive)
let lastPushAt = 0;      // performance.now() of the last push event: a poll sent before it is stale
let lastNotice = "";     // the host notice already toasted
let ytOn = false;        // include YouTube results in search (All only)
// Search sub-tabs (Rae, 2026-11-28): view state, never persisted — as on the TV (§5.37).
let searchTab = "all";   // "all" | "artists"
let artistShown = null;  // Artists: the artist key whose songs are showing, else null (the artist list)
const artistBrowse = createArtistBrowse();
let pollTimer = null;    // the fallback poll — runs only while push is not healthy
let uiTimer = null;      // smooth-progress ticker (cleared on leave)
let activeTab = "now";
const cid = makeCid();   // this tab's stream id: a reconnect replaces its own slot on the server
let push = null;         // the push client (remote-push.js)
let pushStatus = "off";  // "off" | "connecting" | "push" | "fallback"
let hostPushOff = false; // the host turned push off (its mirrored remote.push === false): poll only
// --- Lyrics tab ------------------------------------------------------------
let lyrics = null;       // LyricsSwitch(scroll, stage), built on first visit to the tab
// A document is keyed on the PAIR "songRev|now.id": the host's songRev restarts at 0 when its page
// reloads, so a rev alone could name a different song than the one loaded here.
let lyricKey = "";       // the key whose document is loaded (or settled); "" = none
let lyricWant = "";      // the key being fetched (a fetch or a retry is pending); "" = none
let lyricDocId = "";     // the host song id that document belongs to
let lyricMissAt = 0;     // settled WITHOUT a document (never published): when, for a slow re-ask
let lyricKind = "";      // "lines" | "baked" | "none" ("" = nothing loaded)
let lyricNote = "";      // what the head says about the loaded document
let lyricDocKey = "";    // the loaded document as JSON (a re-publish check)
let lyricDurKnown = false; // fetched after the song's duration was known (else re-check once)
let lyricToken = 0;      // guards against a slow fetch landing after the song moved on
let lyricRetry = null;
let lyricTries = 0;
let lyricRaf = 0;        // rAF handle — runs ONLY while the tab is visible (phone battery)
let lyricStale = false;
let clock = null;        // sync-clock state (see sync-clock.js)
// --- Host tab (§5.59) ------------------------------------------------------
const adminTokens = createTokenStore((() => { try { return window.localStorage; } catch (_) { return null; } })());
let adminDoc = null;          // the host's settings document, as last fetched
let adminShape = "";          // docStructureKey(adminDoc): a change rebuilds the panel
let adminControls = new Map();
let adminRevSeen = -1;        // the adminRev whose document is loaded (or being fetched)
let adminFetching = false;
const adminHolds = new Map(); // control id -> { v, t }: a change this phone made, held against the document
const adminOpenCats = new Set();
let adminPending = null;      // the secret name — ONLY while the password prompt is open; never saved
let adminFrom = "";           // "name" (the first-join prompt) | "you" (You → Nickname)
const LYRIC_RETRY_MS = [300, 700, 1500, 3000, 5000];   // the host publishes right after a song loads

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
async function boot() {
  loadPrefs();
  applyPrefs();
  wireTabs();
  wireNow();
  wireLyrics();
  wireSearch();
  wireSheet();
  wireNamePrompt();
  wireAdmin();
  wireSettings();
  wireReactions();
  wireGate();

  $("s-origin").textContent = location.origin;
  loadSongbook();   // not awaited: the transport works while the songbook downloads

  document.addEventListener("visibilitychange", () => {
    // A backgrounded phone holds no stream and polls nothing (battery, and the server's slots).
    if (room) {
      if (document.hidden) stopPush();
      else { startPush(); acquireWakeLock(); }   // the lock is dropped while hidden
      syncPolling();
    }
    syncLyricLoop();   // a backgrounded phone must not burn a rAF loop on lyrics
    if (!document.hidden) refreshLyrics();
  });

  // Kiosk: a tablet on a stand as the singer's own lyric monitor. Same page, no chrome —
  // the Lyrics tab already renders a frame-accurate wipe off the room clock (sync-clock.js),
  // which is exactly what a second screen needs and costs nothing extra to expose.
  if (new URLSearchParams(location.search).get("kiosk") === "1") document.body.classList.add("kiosk");

  // A room code from the scanned QR (?room=) wins; else the last room we used. Validate it
  // against a live host room before entering; otherwise show the gate.
  const urlRoom = normRoom(new URLSearchParams(location.search).get("room"));
  const candidate = urlRoom || normRoom(prefs.room);
  if (candidate && await roomIsLive(candidate)) {
    enterRoom(candidate);
    if (document.body.classList.contains("kiosk")) showTab("lyrics");
  } else { $("gate-code").value = candidate; showGate(candidate ? "That code isn't active right now." : ""); }
}

// The compact songbook, then the close-match index over it. On any failure the phone stays
// control-only (transport, queue, lyrics) and the Search tab says so.
async function loadSongbook() {
  // performance marks: how long the songbook takes to be searchable (read them in DevTools or a
  // test rig; the plan's budget is ≤ 1.5 s at 4× CPU for loadCompact + adopt).
  try { performance.mark("songbook:start"); } catch (_) {}
  const r = await loadCompact();
  if (!r) { songbook = "off"; refreshSearch(); return; }
  try { performance.mark("songbook:decoded"); } catch (_) {}
  // The library's songbook names and number order, before the songs are adopted or drawn.
  setSongbooks(r.songbooks);
  // The code maps (number search) are built just after the first paint, not inside adopt — they
  // are most of its time, and a phone on a slow CPU should be searchable sooner (plan R31).
  catalog.adopt(r.songs, { deferCodeIndex: true });
  try { performance.mark("songbook:adopted"); } catch (_) {}
  // M7: a grouped catalogue's songs → the TV's library over these records (row i = record i), kept
  // where the TV keeps its own (adopt() just cleared it). Phase 1 / an older server: none, as before.
  catalog.library = r.grouping
    ? buildGroups({ songs: r.grouping.songs, artists: r.grouping.artists, recordOf: (i) => r.songs[i] })
    : null;
  loose = catalog.library ? catalog.songs.filter((s) => !s.group) : [];
  songList = catalog.library ? (loose.length ? [...catalog.library.groups, ...loose] : catalog.library.groups) : null;
  try { performance.mark("songbook:grouped"); } catch (_) {}
  setTimeout(() => { try { catalog.ensureCodeIndex(); } catch (_) {} }, 0);
  songbook = "ready";
  try {
    searchClient = createSearchClient();
    const songs = catalog.songs;
    // A query typed before the index was ready gets its close tier once it is.
    // The close-match index only changes All's results: on Artists a redraw would just throw the
    // guest back to the top (switching to All runs the search again anyway).
    searchClient.build(songs.map((s) => s.name), songs.map((s) => s.artistName))
      .then(() => { if (catalog.songs === songs && searchTab === "all") refreshSearch(); });
  } catch (e) {
    console.warn("Close-match search unavailable:", e);
    searchClient = null;
  }
  refreshSearch();
}

// ---------------------------------------------------------------------------
// Room gate
// ---------------------------------------------------------------------------
function normRoom(s) { return String(s || "").trim().toUpperCase().replace(/[^A-Z0-9]/g, ""); }

async function roomIsLive(code) {
  try {
    const d = await (await fetch(`/api/remote/state?room=${code}`)).json();
    return !!(d && d.ok);
  } catch (_) { return false; }
}

function wireGate() {
  const go = async () => {
    const code = normRoom($("gate-code").value);
    if (code.length < 4) { $("gate-err").textContent = "Enter the code from the karaoke screen."; return; }
    $("gate-err").textContent = "Checking…";
    if (await roomIsLive(code)) enterRoom(code);
    else $("gate-err").textContent = "No room with that code. Check the screen and try again.";
  };
  $("gate-go").onclick = go;
  $("gate-code").onkeydown = (e) => { if (e.key === "Enter") go(); };
  $("gate-code").oninput = (e) => { e.target.value = e.target.value.toUpperCase(); };
}

function showGate(msg) {
  room = "";
  // Tear down the stream, the poll and the tick loop and drop the stale view, so a left room's
  // progress bar stops extrapolating behind the gate and re-entry starts clean.
  stopPush();
  syncPolling();
  clearInterval(uiTimer); uiTimer = null;
  state = null; lastRev = -1; lastEventAt = -Infinity;
  clock = null;           // stop the lyric clock free-running behind the gate
  resetLyrics();
  closeSheet();
  $("admin-gate").hidden = true; adminPending = null;
  refreshAdminTab();
  document.body.classList.remove("connected");
  $("gate-err").textContent = msg || "";
  $("gate-code").focus();
}

function enterRoom(code) {
  room = code;
  prefs.room = code; savePrefs();
  $("s-room").textContent = code;
  document.body.classList.add("connected");
  lastRev = -1; state = null; lastEventAt = -Infinity;
  hostPushOff = false;   // until the room's first view says otherwise
  startPush();     // its "connecting" status starts the poll at once, until the stream answers
  syncPolling();
  acquireWakeLock();
  if (!uiTimer) uiTimer = setInterval(uiTick, 250);   // smooth now-playing progress between events
  refreshAdminTab();
  if (needsName(code)) askName();
}

// ---------------------------------------------------------------------------
// Name prompt (Rae, 2026-11-25: "on first connect to the room - ask what name to use"; picked "each
// new room"): the first time this phone enters a room code it asks, prefilled with the last name
// used; a reconnect or reload in the same room does not ask again. A name is required — an empty
// one would read as the HOST's own reservation ("" is the host in fair play, §5.25).
// ---------------------------------------------------------------------------
function needsName(code) {
  return !(Array.isArray(prefs.namedRooms) && prefs.namedRooms.includes(code));
}
function askName() {
  const input = $("name-input");
  input.value = prefs.nickname || "";
  $("name-err").textContent = "";
  $("name-go").disabled = !input.value.trim();
  $("name-gate").hidden = false;
  input.focus();
  input.select();
}
function wireNamePrompt() {
  const input = $("name-input");
  input.oninput = () => { $("name-go").disabled = !input.value.trim(); };
  let checking = false;
  $("name-form").onsubmit = async (e) => {
    e.preventDefault();
    const name = input.value.replace(/\s+/g, " ").trim().slice(0, 24);
    if (!name || checking) return;
    // Is it the host's secret name (§5.59)? Asked BEFORE anything is saved: that name must never
    // become this phone's display name. Unsure (busy / offline) → nothing is saved; try again.
    checking = true;
    $("name-go").disabled = true; $("name-go").textContent = "Checking…"; $("name-err").textContent = "";
    const verdict = await adminHello(name);
    checking = false;
    $("name-go").textContent = "Join"; $("name-go").disabled = !input.value.trim();
    if (verdict === "admin") {
      input.value = ""; $("name-go").disabled = true;
      $("name-gate").hidden = true; input.blur();
      askAdminPassword(name, "name");
      return;
    }
    if (verdict !== "no") {
      $("name-err").textContent = verdict === "busy" ? "Too many tries — wait a minute." : "Couldn't reach the karaoke server — try again.";
      return;
    }
    prefs.nickname = name;
    const rooms = (Array.isArray(prefs.namedRooms) ? prefs.namedRooms : []).filter((r) => r !== room);
    prefs.namedRooms = [...rooms, room].slice(-NAMED_ROOMS_MAX);
    savePrefs();
    $("s-nick").value = name;
    $("name-gate").hidden = true;
    input.blur();
    showToast(`Hi, ${name}!`, 1500);
  };
}

// ---------------------------------------------------------------------------
// Screen wake lock. A phone that auto-locks mid-song stops updating and freezes its lyric
// clock, and the guest has no idea why — they just see a stale screen. The Wake Lock API is
// released by the browser whenever the page is hidden, so it must be re-acquired on every
// return to visibility, not just once. Feature-detected: iOS Safari has no Wake Lock, and
// the honest answer there is a hint in the You tab rather than a video-playback hack.
// ---------------------------------------------------------------------------
let wakeLock = null;
async function acquireWakeLock() {
  if (!("wakeLock" in navigator) || wakeLock || !room || document.hidden) return;
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => { wakeLock = null; });
  } catch (_) { wakeLock = null; }   // denied (low battery, no permission) → just let it sleep
}
function releaseWakeLock() {
  try { if (wakeLock) wakeLock.release(); } catch (_) {}
  wakeLock = null;
}

// ---------------------------------------------------------------------------
// Prefs (nickname + device-local look + last room)
// ---------------------------------------------------------------------------
function loadPrefs() {
  let saved = null;
  try { saved = localStorage.getItem(PREFS_KEY); } catch (_) {}
  const r = readPrefs(saved);
  prefs = r.prefs;
  // A phone saved before 2026-11-28 is moved to Scroll + 6 lines once; save it so it stays moved.
  if (r.migrated) savePrefs();
}
function savePrefs() {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (_) {}
}
function applyPrefs() {
  document.documentElement.dataset.theme = prefs.theme;
  document.documentElement.dataset.text = prefs.text;
  $("s-nick").value = prefs.nickname;
  $("s-theme").value = prefs.theme;
  $("s-text").value = prefs.text;
  $("s-lyricstyle").value = prefs.lyricStyle;
  applyLyricDisplay();
  applyLyricColor();
}

// This phone's sung colour (2026-11-30): "" = the default blue. Both lyric styles take it
// (LyricsSwitch.setStageOptions → the stage engine, then the scroll column's --lyr-hi); the swatch
// that matches is pressed, and the picker shows the colour in use.
function applyLyricColor() {
  const c = cleanColour(prefs.lyricColor);
  prefs.lyricColor = c;
  const shown = c || SUNG_COLOUR_PRESETS[0].color;
  $("s-color").value = shown;
  for (const b of document.querySelectorAll("#s-swatches .swatch")) {
    b.setAttribute("aria-pressed", String(isPresetColor(shown, b.dataset.color)));
  }
  if (lyrics) lyrics.setStageOptions({ color: c });
}
function setLyricColor(color) {
  prefs.lyricColor = cleanColour(color);
  applyLyricColor();
  savePrefs();
}

// Push this phone's lyric-display prefs at the surfaces that render them. Device-local by
// design: a 400 px phone shouldn't inherit the TV's line count, and a guest must not be able
// to reshape everyone else's lyrics (contrast the ROOM's lyric offset, which is shared).
function applyLyricDisplay() {
  prefs.lyricLines = clamp(prefs.lyricLines, LYRIC_LINES_MIN, LYRIC_LINES_MAX) | 0;
  prefs.lyricScale = clamp(prefs.lyricScale, LYRIC_SCALE_MIN, LYRIC_SCALE_MAX);
  // − value + (Rae, 2026-11-30): the ends disable their button, as on the Now tab.
  $("s-lines-val").textContent = prefs.lyricLines;
  $("s-lines-down").disabled = prefs.lyricLines <= LYRIC_LINES_MIN;
  $("s-lines-up").disabled = prefs.lyricLines >= LYRIC_LINES_MAX;
  $("s-lyricsize-val").textContent = fmtLyricScale(prefs.lyricScale);
  $("s-lyricsize-down").disabled = prefs.lyricScale <= LYRIC_SCALE_MIN + 1e-9;
  $("s-lyricsize-up").disabled = prefs.lyricScale >= LYRIC_SCALE_MAX - 1e-9;
  // The size is CSS (it composes with the Text-size choice); the line count is the scroll engine's.
  document.documentElement.style.setProperty("--lyric-scale", prefs.lyricScale);
  if (lyrics) {
    lyrics.setOptions({ lineCount: prefs.lyricLines });
    lyrics.redraw();   // the stage measures its font from the container: re-measure after a size change
  }
}

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, +v || lo)); }

// ---------------------------------------------------------------------------
// Live channel: the event stream, the fallback poll, and commands (all scoped to the room)
// ---------------------------------------------------------------------------
function startPush() {
  stopPush();
  if (!room || hostPushOff) return;
  const client = createPushClient({
    url: `/api/remote/events?room=${encodeURIComponent(room)}&role=guest&cid=${cid}`,
    // A healthy stream opens with `state` at once. 3.5 s (not the default 4) puts a stream a
    // proxy holds silent at "polling" in 3 × 3.5 + 2 × 2 = 14.5 s — inside the 15 s budget (R11).
    // The poll runs throughout anyway: "connecting" polls too.
    firstEventMs: 3500,
    onEvent: (type, data) => { if (push === client) onPushEvent(type, data); },
    onStatus: (s) => {
      if (push !== client) return;   // a stopped client's last word
      pushStatus = s;
      syncPolling();
      renderConn();
    },
  });
  push = client;
  client.start();
}

function stopPush() {
  const p = push;
  push = null;
  if (p) p.stop();
  pushStatus = "off";
}

// Poll only while push is not carrying the room ("connecting" or "fallback"), and never on a
// backgrounded phone (battery/network). Starts with an immediate poll.
function syncPolling() {
  const want = !!room && !document.hidden && pushStatus !== "push";
  if (want && !pollTimer) { pollTimer = setInterval(poll, 1000); poll(); }
  else if (!want && pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  renderConn();
}

function onPushEvent(type, data) {
  if (!room) return;
  lastPushAt = performance.now();
  lastOk = lastPushAt;
  if (type === "state") { if (data.ok !== false) applyView(data); }
  else if (type === "tick") applyTick(data);
  else if (type === "gone") noRoom();
}

async function poll() {
  if (!room || document.hidden) return;
  const sentAt = performance.now();
  try {
    const res = await fetch(`/api/remote/state?room=${room}&since=${Math.max(0, lastRev)}`);
    const d = await res.json();
    if (!room) return;
    lastOk = performance.now();
    // The stream answered while this poll was in flight: its view is newer, keep it.
    if (lastPushAt > sentAt) { renderConn(); return; }
    if (d && d.error === "no-room") noRoom();
    else if (d && d.ok && !d.unchanged) applyView(d);
    // `unchanged` proves the SERVER answers, not that the host pushed: lastEventAt stays.
  } catch (_) { /* server unreachable — the status dot reflects it */ }
  renderConn();
}

// A full room view, from the stream (`state`) or a poll.
function applyView(d) {
  state = d;
  if (typeof d.rev === "number") lastRev = d.rev;
  stamp = performance.now();
  lastEventAt = stamp / 1000;
  reconcile();     // drop optimistic overrides the host has now caught up to
  refreshClock();
  renderNow(); renderQueue(); renderSheet(); refreshLyrics();
  if (Number.isInteger(d.adminRev) && d.adminRev !== adminRevSeen) fetchAdminDoc();
  showNotice(d.notice);
  followHostPush(d.settings);   // after the view is applied: it may have come over the stream it stops
  renderConn();
}

// The host's "Instant updates (push)" toggle, mirrored read-only: off → drop the stream and poll;
// back on (or absent: an older host) → stream again.
function followHostPush(settings) {
  const off = !wantPush(settings);
  if (off === hostPushOff) return;
  hostPushOff = off;
  if (!room) return;
  if (off) stopPush();
  else if (!document.hidden) startPush();
  syncPolling();
}

// `tick`: only the clock moved — patch it into the last view.
function applyTick(t) {
  if (!state) return;   // a stream always opens with `state`; nothing to patch yet
  const at = performance.now();
  if (typeof t.rev === "number") { state.rev = t.rev; lastRev = t.rev; }
  if (typeof t.age === "number") state.age = t.age;
  const now = state.now;
  if (now && typeof now === "object") {
    if (typeof t.position === "number") now.position = t.position;
    if (typeof t.duration === "number") now.duration = t.duration;
    if (typeof t.paused === "boolean") now.paused = t.paused;
    if (t.score === null || typeof t.score === "number") now.score = t.score;
  }
  stamp = at;
  lastEventAt = at / 1000;
  reconcile();
  refreshClock();
  renderNow();
  if (activeTab === "queue") renderQueue();   // the "in ~N min" estimates move with the clock
  refreshLyrics();   // cheap unless the song's duration just became known (an unsynced re-publish)
  renderConn();
}

// The host stopped pushing (tab closed / server restart) — stay on the code; the room resumes
// when the host comes back. renderConn shows "waiting".
function noRoom() {
  state = null; clock = null;
  renderNow(); renderQueue(); renderSheet(); refreshLyrics();
  renderConn();
}

// Send an intent to the host — always carries the guest nickname AND the room code (gated).
function cmd(obj) {
  if (!room) return;
  try {
    fetch("/api/remote/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...obj, by: prefs.nickname || "", room }),
    }).then(() => { if (pushStatus !== "push") poll(); }).catch(() => {});   // push delivers the result itself
  } catch (_) {}
}

// An `admin` command (§5.59): the relay takes it only with this room's token, in a header.
function adminCmd(id, value) {
  const token = room ? adminTokens.get(room) : "";
  if (!token) return;
  fetch("/api/remote/command", {
    method: "POST",
    headers: { "Content-Type": "application/json", [ADMIN_HEADER]: token },
    body: JSON.stringify({ type: "admin", id, value, by: prefs.nickname || "", room }),
  }).then((r) => {
    if (r.status === 401) adminLocked("Host settings locked — the session ended.");
    else if (pushStatus !== "push") poll();
  }).catch(() => {});
}

// The host's read-only gates, mirrored in its settings (absent on an older host: allowed).
const hostSetting = (k) => (state && state.settings ? state.settings[k] : undefined);
const canPriority = () => !(hostSetting("remote.guestPriority") === false || hostSetting("queue.fairPlay") === true);
const canPlayNow = () => hostSetting("remote.guestPlayNow") === true;

// ---------------------------------------------------------------------------
// Optimistic overlay — "opportunistic update" for responsiveness
// ---------------------------------------------------------------------------
// A guest's action reaches the host through the relay, and its result comes back on the next
// state. To keep the UI responsive we apply the user's intent LOCALLY at once and HOLD it
// against the mirror: the render functions read the EFFECTIVE value (optimistic if held, else
// the host mirror), so a view returning the not-yet-applied host state can't clobber the user
// mid-action. `reconcile()` clears an override the instant the mirror actually reflects it
// (seamless handoff, no masking of the real value); anything not yet applied simply ages out
// (and a dropped command quietly reverts then). The hold is short while push is live (the
// answer is ~instant) and the old 2.5 s on the polling path.
const HOLD_MS = 2500;
const HOLD_PUSH_MS = 800;
const holdMs = () => (pushStatus === "push" ? HOLD_PUSH_MS : HOLD_MS);
const opt = {};                                        // key -> { v, t }
const optActive = (k) => !!opt[k] && performance.now() - opt[k].t < holdMs();
const optGet = (k, fallback) => (optActive(k) ? opt[k].v : fallback);
function optSet(k, v) { opt[k] = { v, t: performance.now() }; }

// Effective (host-mirror with optimistic override) reads used by the renders.
const setVal = (path, fallback) => optGet("set:" + path, (state && state.settings && state.settings[path]) ?? fallback);
const effQueue = () => optGet("queue", (state && state.queue) || []);
function effNow() {                                    // now-playing, with optimistic next / pause applied
  const base = optActive("now") ? opt["now"].v : (state && state.now);
  if (!base) return null;
  return { ...base, paused: optGet("paused", base.paused) };
}
// Interpolated position (from the optimistic seek base when one is held). Two corrections
// the naive "position + time since we got it" misses, both of which the lyric clock rides on:
//   - hostAge(): the view was already a little old when it reached us (its age on the server);
//   - rate: at tempo ≠ 1 the song advances `rate` seconds per wall second.
function effPos(now) {
  const rate = playRate();
  const seek = optActive("position");
  const base = seek ? opt["position"].v : now.position + (now.paused ? 0 : hostAge() * rate);
  const from = seek ? opt["position"].t : stamp;
  return now.paused ? base : base + ((performance.now() - from) / 1000) * rate;
}
// Seconds the last view had already been sitting on the server. Clamped: a wild value (a stale
// field from an older server) must not fling the position.
function hostAge() {
  const a = state && typeof state.age === "number" ? state.age : 0;
  return a > 0 && a < 5 ? a : 0;
}
const playRate = () => +setVal("audio.tempo", 1) || 1;
// Is the host alive? A fresh view within 6 s on THIS device's clock, and the server says the
// host's last push is under 6 s old. Drives the header chip AND freezes the lyric clock (a clock
// with no host behind it is a clock that lies). Never compares the server's `ts` with Date.now():
// that froze every phone whose clock was off.
const hostLive = () => !!state && hostIsLive({ lastEventAt, age: state.age, now: performance.now() / 1000 });

// Two queue rows are the same song: by catalogue row when both carry one (a phone's optimistic
// row has no host id), else by id (YouTube rows, an older host).
const sameRow = (a, b) => !!a && !!b && ((a.ref && b.ref) ? a.ref.i === b.ref.i : a.id === b.id);
function sameQueue(a, b) {
  if (a.length !== b.length) return false;
  for (let k = 0; k < a.length; k++) if (!sameRow(a[k], b[k])) return false;
  return true;
}
// The host's now-playing is the song an optimistic play-now/next named.
function sameNow(host, mine) {
  if (!host || !mine) return false;
  if (host.id === mine.id) return true;
  return !!mine.ref && String(host.code ?? "") === String(mine.ref.code ?? "")
    && host.name === mine.name && host.kind === mine.kind;
}

// After a fresh view, drop any optimistic override the host has now caught up to (instant handoff).
function reconcile() {
  const s = (state && state.settings) || {}, now = state && state.now, q = (state && state.queue) || [];
  for (const k of Object.keys(opt)) {
    if (!optActive(k)) { delete opt[k]; continue; }
    if (k === "position") continue;                    // rides the hold; interpolation stays continuous
    if (k.startsWith("set:")) { if (s[k.slice(4)] === opt[k].v) delete opt[k]; }
    else if (k === "paused") { if (now && now.paused === opt[k].v) delete opt[k]; }
    else if (k === "now") { if (sameNow(now, opt[k].v)) delete opt[k]; }
    else if (k === "queue") { if (sameQueue(q, opt[k].v)) delete opt[k]; }
  }
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
// Reactions — the crowd noise. The allowlist is imported from reactions.js so this phone and
// the host that actually renders them can never drift apart: a stranger's phone must not be
// able to put arbitrary text on someone's television.
function wireReactions() {
  const row = $("react-row");
  if (!row) return;
  for (const emoji of REACTIONS) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "react-btn";
    b.textContent = emoji;
    b.setAttribute("aria-label", `Send ${emoji}`);
    b.onclick = () => {
      cmd({ type: "react", emoji });
      b.classList.add("sent");                                  // local confirmation
      setTimeout(() => b.classList.remove("sent"), 420);
    };
    row.appendChild(b);
  }
}

function wireTabs() {
  for (const btn of document.querySelectorAll(".tabbar .tab")) {
    btn.onclick = () => showTab(btn.dataset.tab);
  }
}
function showTab(name) {
  activeTab = name;
  for (const p of document.querySelectorAll(".panel")) p.classList.toggle("active", p.id === `tab-${name}`);
  for (const b of document.querySelectorAll(".tabbar .tab")) b.classList.toggle("active", b.dataset.tab === name);
  // The search tab opens on the full song list (Rae, 2026-11-25) — no keyboard popping up over it;
  // tap the field to type. The list was display:none, so measure and draw it now.
  if (name === "search") renderVirtual(true);
  if (name === "queue") renderQueue();
  if (name === "admin") { if (!adminDoc) fetchAdminDoc(); renderAdmin(); }
  // Lyrics are fetched + animated ONLY while their tab is on screen (no wasted fetch/rAF).
  syncLyricLoop();
  if (name === "lyrics") refreshLyrics();
}

// ---------------------------------------------------------------------------
// Tab 1 — Now Playing (transport + key / tempo / volume)
// ---------------------------------------------------------------------------
function wireNow() {
  $("now-playpause").onclick = () => {
    const now = effNow();
    if (now) { optSet("paused", !now.paused); cmd({ type: now.paused ? "play" : "pause" }); renderNow(); refreshClock(); }
    else cmd({ type: "play" });   // nothing loaded → host starts the queue; the next view shows it
  };
  $("now-next").onclick = () => {
    const q = effQueue();
    if (q.length) {                                   // optimistically advance to the next queued song
      const nx = q[0];
      optSet("now", { id: nx.id, name: nx.name, artist: nx.artist, kind: nx.kind, code: nx.code, ref: nx.ref, by: nx.by || "", position: 0, duration: 0, paused: false });
      optSet("position", 0);
      optSet("queue", q.slice(1));
      renderNow(); renderQueue(); refreshClock(); refreshLyrics();
    }
    cmd({ type: "next" });
  };
  // No ⏮ and no seeking from a phone (Rae, 2026-11-25): the bar above is progress only.
  $("now-vol-down").onclick = () => stepVol(-1);
  $("now-vol-up").onclick = () => stepVol(1);
  $("now-key-down").onclick = () => stepKey(-1);
  $("now-key-up").onclick = () => stepKey(1);
  $("now-tempo-down").onclick = () => stepTempo(-0.05);
  $("now-tempo-up").onclick = () => stepTempo(0.05);
  // Melody (guide vocal): Off · 25 · 50 · 75 · 100 %, the TV status line's − + (MIDI songs only on
  // the host; shown always, like Key). One level is two settings; Off leaves the volume alone.
  $("now-melody-down").onclick = () => stepMelodyLevel(-1);
  $("now-melody-up").onclick = () => stepMelodyLevel(1);
}

// Each step toasts here; the TV toasts the same words with this guest's name (remote-adjust.js).
function adjusted(path, value) {
  const now = effNow();
  const text = adjustLabel(path, value, { get: (p) => setVal(p, undefined), key: now ? now.key : null });
  if (text) showToast(text, 1500);
}

function stepVol(dir) {
  const next = stepVolume(+setVal("audio.volume", 0.9), dir);
  optSet("set:audio.volume", next); renderNow();
  cmd({ type: "volume", value: next });
  adjusted("audio.volume", next);
}

function stepKey(delta) {
  const next = Math.max(-12, Math.min(12, setVal("audio.key", 0) + delta));
  optSet("set:audio.key", next); renderNow();
  cmd({ type: "setting", path: "audio.key", value: next });
  adjusted("audio.key", next);
}

function stepTempo(delta) {
  const next = Math.round(Math.max(0.5, Math.min(1.5, setVal("audio.tempo", 1) + delta)) * 100) / 100; // clamp + avoid fp drift
  optSet("set:audio.tempo", next); renderNow();
  cmd({ type: "setting", path: "audio.tempo", value: next });
  adjusted("audio.tempo", next);
}

function stepMelodyLevel(dir) {
  const { settings } = stepMelody(setVal("guide.vocal.volume", 1), setVal("guide.vocal.mute", false), dir);
  // Volume first, then mute: the host applies a drain in order, so an un-mute lands on the new level.
  for (const key of ["volume", "mute"]) {
    if (!(key in settings)) continue;
    optSet(`set:guide.vocal.${key}`, settings[key]);
    cmd({ type: "setting", path: `guide.vocal.${key}`, value: settings[key] });
  }
  renderNow();
  adjusted("guide.vocal.mute", settings.mute);
}

function renderNow() {
  const now = effNow();
  $("now-kind").textContent = now ? (KIND_ICON[now.kind] || "🎵") : "🎤";
  $("now-title").textContent = now ? (now.name || "(untitled)") : "Nothing playing";
  $("now-artist").textContent = now ? (now.artist || "") : "";
  // Live score (host mirrors it only while a song is actually being scored).
  const sc = $("now-score");
  if (sc) sc.textContent = now && now.score != null ? `★ ${now.score}` : "";
  $("now-playpause").textContent = now && !now.paused ? "❚❚" : "▶";
  // reflect the effective key/tempo/volume/melody (optimistic if the guest just changed it, else the host mirror)
  const vol = Math.round(setVal("audio.volume", 0.9) * 100);
  $("now-vol-val").textContent = `${vol}%`;
  $("now-vol-down").disabled = vol <= 0;
  $("now-vol-up").disabled = vol >= 100;
  $("now-tempo-val").textContent = `${(+setVal("audio.tempo", 1)).toFixed(2)}×`;
  const semis = setVal("audio.key", 0);
  $("now-key-val").textContent = fmtSemis(semis);
  // The song's root key, and where Key ± takes it: "D maj → E maj" (blank when the TV knows none).
  $("now-key-name").textContent = keyText(semis, now ? now.key : null);
  const level = melodyLevel(setVal("guide.vocal.volume", 1), setVal("guide.vocal.mute", false));
  $("now-melody-val").textContent = melodyLevelLabel(level);
  $("now-melody-down").disabled = level <= 0;
  $("now-melody-up").disabled = level >= 4;
  uiTick();
}

// Smooth the seek bar/time between views by extrapolating the position locally.
function uiTick() {
  renderConn();
  const now = effNow();
  const bar = $("now-seek");
  const fill = $("now-seek-fill");
  if (!now || !(now.duration > 0)) {
    fill.style.width = "0%"; bar.setAttribute("aria-valuenow", "0");
    $("now-cur").textContent = "0:00"; $("now-dur").textContent = "0:00";
    return;
  }
  const pos = Math.max(0, Math.min(now.duration, effPos(now)));
  const pct = (pos / now.duration) * 100;
  fill.style.width = `${pct.toFixed(2)}%`;
  bar.setAttribute("aria-valuenow", String(Math.round(pct)));
  $("now-cur").textContent = fmt(pos);
  $("now-dur").textContent = fmt(now.duration);
}

// ---------------------------------------------------------------------------
// Tab 2 — Lyrics (the host's published document; only the clock comes off the live channel)
// ---------------------------------------------------------------------------
// The host publishes one lyric document per song (`songRev` counts them). The phone fetches it
// when songRev changes, feeds the SAME engines the host uses (stage rows or the scroll column,
// both loaded so switching style is instant), and drives them from a locally free-running clock
// that each view disciplines (sync-clock.js). Result: lyric motion is frame-accurate on the
// phone, and the only error left is one-way network latency, which the per-device nudge absorbs.

function wireLyrics() {
  // − value + like the Now tab (Rae, 2026-11-28). Each step applies at once (the lyric clock reads
  // prefs.lyricNudgeMs every frame), is saved, and toasts on THIS phone only — the nudge is private.
  $("l-nudge-down").onclick = () => stepLyricNudge(-1);
  $("l-nudge-up").onclick = () => stepLyricNudge(1);
  renderNudge();
}

function stepLyricNudge(dir) {
  const next = stepNudge(prefs.lyricNudgeMs, dir);
  if (next === prefs.lyricNudgeMs) return;   // at an end (the button is disabled there anyway)
  prefs.lyricNudgeMs = next;
  savePrefs();
  renderNudge();
  showToast(nudgeLabel(next), 1500);
}

function renderNudge() {
  const ms = Number(prefs.lyricNudgeMs) || 0;
  $("l-nudge-val").textContent = fmtMs(ms);
  $("l-nudge-down").disabled = ms <= -NUDGE_MAX_MS;
  $("l-nudge-up").disabled = ms >= NUDGE_MAX_MS;
}

// Fold the newest host view into the local clock (called on every fresh view AND right after an
// optimistic transport action, so the lyrics react on the same tick as the button).
function refreshClock() {
  const now = effNow();
  if (!now) { clock = null; return; }
  clock = syncClock(clock, {
    position: effPos(now),   // already age-corrected and extrapolated to this instant
    age: 0,
    paused: now.paused,
    rate: playRate(),
    songId: now.id,
    at: performance.now(),
  });
}

// Total lyric shift: the ROOM's offset (mirrored from the host, moves everyone's lyrics)
// plus this phone's private nudge. Same sign convention as the host (§5.5).
function lyricOffsetSec() {
  return ((+setVal("lyrics.offsetMs", 0) || 0) + (prefs.lyricNudgeMs || 0)) / 1000;
}

const lyricsTabLive = () => activeTab === "lyrics" && !document.hidden;
const currentSongRev = () => (state && state.now ? (Number(state.songRev) || 0) : 0);
const currentHostId = () => (state && state.now ? String(state.now.id ?? "") : "");
// "" while nothing is published (songRev 0) or nothing plays.
const currentLyricKey = () => { const rev = currentSongRev(); return rev ? `${rev}|${currentHostId()}` : ""; };
const LYRIC_MISS_REASK_MS = 5000;

// Start/stop the render loop to match the tab's visibility.
function syncLyricLoop() {
  if (lyricsTabLive()) {
    if (!lyricRaf) lyricRaf = requestAnimationFrame(lyricFrame);
  } else if (lyricRaf) {
    cancelAnimationFrame(lyricRaf);
    lyricRaf = 0;
  }
}

// The loaded document belongs to what is on screen now. False while an optimistic next / play
// now is pending, or the host started a song whose document has not arrived yet.
function lyricShowing(now) {
  return lyricKind === "lines" && !!now && lyricKey === currentLyricKey() && now.id === lyricDocId;
}

function setLyricStale(v) {
  if (v === lyricStale) return;
  lyricStale = v;
  $("l-lyrics").classList.toggle("stale", v);
}

function lyricFrame() {
  lyricRaf = lyricsTabLive() ? requestAnimationFrame(lyricFrame) : 0;
  if (!lyrics) return;
  const now = effNow();
  const showing = lyricShowing(now);
  setLyricStale(lyricKind === "lines" && !showing);
  if (!showing || !clock) return;
  // FREEZE rather than free-run once the host has gone quiet (tab closed, server restarted,
  // or a backgrounded host whose push loop got throttled). Extrapolating against a host that
  // may not even be playing is worse than holding — and the header already says "waiting for
  // host". `syncClock` snaps back the moment real views resume.
  if (!hostLive()) return;
  lyrics.update(clockTime(clock, performance.now()) + lyricOffsetSec());
}

function ensureLyrics() {
  if (lyrics) return lyrics;
  const el = $("l-lyrics");
  // The scroll engine first: it empties the container, the stage engine then adds its canvas.
  const scroll = new LyricsEngine(el, { lineCount: prefs.lyricLines, smooth: true, mergeLines: 1 });
  const stage = new StageLyricsEngine(el, { color: prefs.lyricColor || undefined });   // this phone's sung colour
  lyrics = new LyricsSwitch(scroll, stage, prefs.lyricStyle);
  return lyrics;
}

function resetLyrics() {
  lyricKey = ""; lyricWant = ""; lyricDocId = ""; lyricKind = ""; lyricNote = ""; lyricDocKey = "";
  lyricMissAt = 0;
  lyricDurKnown = false;
  lyricToken++;
  clearTimeout(lyricRetry); lyricRetry = null;
  if (lyrics) lyrics.clear();
  setLyricStale(false);
}

// Bring the Lyrics tab up to date with the room. No-ops unless the tab is on screen, so a guest
// who never opens it never fetches a document.
function refreshLyrics() {
  if (!lyricsTabLive()) return;
  ensureLyrics();
  const now = effNow();
  const key = currentLyricKey();
  if (!now) {
    if (lyricKey || lyricWant || lyricKind) resetLyrics();
    setLyricHead(null, "");
    return;
  }
  if (!key) {                                       // nothing published yet: a quiet head
    if (lyricKind) resetLyrics();
    setLyricHead(now, "");
    return;
  }
  if (key !== lyricKey) {
    if (key !== lyricWant) { lyricWant = key; lyricTries = 0; fetchDoc(key); }
    setLyricStale(lyricKind === "lines");
    setLyricHead(now, "loading lyrics…");
    return;
  }
  const showing = lyricKind !== "lines" || lyricShowing(now);
  setLyricHead(now, showing ? lyricNote : "loading lyrics…");
  // Never published (or published after the retries gave up — a relay restart re-publishes
  // late): ask again now and then while the tab is open.
  if (lyricMissAt && !lyricWant && performance.now() - lyricMissAt > LYRIC_MISS_REASK_MS) {
    lyricMissAt = performance.now();
    lyricWant = key; lyricTries = LYRIC_RETRY_MS.length;   // one try, no retry ladder
    fetchDoc(key);
    return;
  }
  // An unsynced .txt is timed only once the host knows the song's length; the host then
  // re-publishes the SAME songRev. Fetch once more after the duration first shows up.
  if (lyricKind === "lines" && !lyricDurKnown && state.now.duration > 0) {
    lyricDurKnown = true;
    recheckDoc(key);
  }
}

async function getSongDoc() {
  try { return await (await fetch(`/api/remote/song?room=${encodeURIComponent(room)}`)).json(); }
  catch (_) { return null; }
}

// The published document answers `key` only when BOTH halves match: its songRev, and its id
// against the host's current now.id (during a song load now.id moves before songRev does).
function docMatches(d, key) {
  return !!d && d.ok === true && `${d.songRev}|${String(d.id ?? "")}` === key;
}

async function fetchDoc(key) {
  const token = ++lyricToken;
  clearTimeout(lyricRetry); lyricRetry = null;
  const d = await getSongDoc();
  if (token !== lyricToken || lyricWant !== key || !room) return;   // the song moved on meanwhile
  if (key !== currentLyricKey()) { lyricWant = ""; refreshLyrics(); return; }   // …while the tab was hidden
  if (docMatches(d, key)) { applyDoc(key, d, ""); refreshLyrics(); return; }
  // Not published yet, or still the previous song's (the host publishes right after a song
  // loads, and again after a relay restart): try again a few times, then say where they are.
  if (lyricTries < LYRIC_RETRY_MS.length) {
    lyricRetry = setTimeout(() => {
      lyricRetry = null;
      if (token !== lyricToken || lyricWant !== key) return;
      if (!lyricsTabLive()) { lyricWant = ""; return; }     // resumes when the tab is back
      fetchDoc(key);
    }, LYRIC_RETRY_MS[lyricTries++]);
    return;
  }
  applyDoc(key, { id: currentHostId(), doc: null }, "lyrics are on the big screen");
  lyricMissAt = performance.now();
  refreshLyrics();
}

function recheckDoc(key) {
  setTimeout(async () => {
    if (lyricKey !== key || lyricWant || !room || !lyricsTabLive()) return;
    const d = await getSongDoc();
    if (lyricKey !== key || lyricWant || key !== currentLyricKey() || !docMatches(d, key)) return;
    if (JSON.stringify(d.doc ?? null) === lyricDocKey) return;   // the same document: nothing to do
    applyDoc(key, d, "");
    refreshLyrics();
  }, 1000);
}

// Load one published document into both engines (or settle on the note that replaces them).
function applyDoc(key, d, note) {
  lyricWant = "";
  lyricKey = key;
  lyricMissAt = 0;
  lyricDocId = String(d.id ?? "");
  lyricDocKey = JSON.stringify(d.doc ?? null);
  lyricDurKnown = !!(state && state.now && state.now.duration > 0);
  let parsed = null;
  try { parsed = d.doc ? parseLyricsDoc(d.doc) : null; } catch (_) { parsed = null; }
  const now = effNow();
  if (!parsed || parsed.kind !== "lines") {
    lyrics.clear();
    if (parsed && parsed.kind === "baked") {
      lyricKind = "baked";
      lyricNote = `lyrics are part of the ${now && now.kind === "youtube" ? "video" : "picture"}`;
    } else {
      lyricKind = "none";
      lyricNote = note || (d.doc && !parsed ? "lyrics are on the big screen" : "no lyrics for this song");
    }
    return;
  }
  lyricKind = "lines";
  // LyricsSwitch.loadDoc: the stage engine takes the document (cues, tempo), the scroll engine the
  // same raw lines.
  lyricNote = lyrics.loadDoc(parsed) ? "" : "instrumental — no lyrics in this file";
}

function setLyricHead(now, note) {
  $("l-title").textContent = now ? (now.name || "(untitled)") : "Nothing playing";
  $("l-state").textContent = note || (now && now.artist) || "";
}

// ---------------------------------------------------------------------------
// Tab 3 — Search  (the compact songbook in the host's three tiers + optional YouTube)
// ---------------------------------------------------------------------------
let searchGen = 0;
// kind: "songs" (All: exact, then close "≈", then YouTube) | "artists" (the artist list) |
// "artist" (one artist's songs, the "← Artists" row first). q = the field's text it was drawn for.
let results = { q: "", kind: "songs", rows: [], close: [], yt: [], looking: false };

function wireSearch() {
  const input = $("r-search");
  let deb;
  input.oninput = () => { clearTimeout(deb); deb = setTimeout(() => runSearch(input.value), 150); };
  // Enter: search now and drop the keyboard so the results are visible. On Artists it never opens
  // the top artist (the TV's Enter does): on a phone a tap is cheap and a wrong open is not, and an
  // unchanged field keeps the artist being browsed.
  input.onkeydown = (e) => {
    if (e.key !== "Enter") return;
    clearTimeout(deb);
    if (searchTab === "all" || input.value.trim() !== results.q) runSearch(input.value);
    input.blur();
  };
  $("r-yt").onclick = () => { ytOn = !ytOn; $("r-yt").classList.toggle("on", ytOn); runSearch(input.value); };
  // All · Artists. A pending keystroke's search is dropped: the tab runs the field's text itself.
  for (const b of document.querySelectorAll("#r-stabs .stab")) {
    b.onclick = () => { clearTimeout(deb); setSearchTab(b.dataset.stab); };
  }
  // ARIA tabs: ←/→ select the other tab (two tabs, so either arrow means the other one).
  $("r-stabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const next = searchTab === "all" ? "artists" : "all";
    clearTimeout(deb);
    setSearchTab(next);
    $(`r-stab-${next}`).focus();
  });
  // The list is virtual: draw the rows that scroll into view (one frame at a time).
  let raf = 0;
  const redraw = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; renderVirtual(false); }); };
  document.querySelector(".rmain").addEventListener("scroll", redraw, { passive: true });
  window.addEventListener("resize", () => renderVirtual(true));
}

function refreshSearch() { runSearch($("r-search").value); }

/**
 * Show the All or the Artists sub-tab. The field keeps its text and the new tab applies it — a
 * song search on All, an artist filter on Artists (the TV's rule, §5.37). Tapping Artists again
 * while one artist's songs show goes back to the artist list, as "← Artists" does.
 */
function setSearchTab(tab) {
  const t = searchTabOf(tab);
  if (t === searchTab) {
    if (t === "artists" && artistShown != null) backToArtists();
    return;
  }
  searchTab = t;
  artistShown = null;
  for (const b of document.querySelectorAll("#r-stabs .stab")) {
    const on = b.dataset.stab === t;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;   // one tab stop for the tablist
  }
  const input = $("r-search");
  input.placeholder = t === "artists" ? "Filter artists" : "Search songs · artist";
  input.setAttribute("aria-label", t === "artists" ? "Filter artists" : "Search");
  $("r-yt").hidden = t === "artists";   // no YouTube on Artists, as on the TV
  runSearch(input.value);
}

// What Artists groups: the songs (M7: counted in songs, as the TV's Artists tab) when the compact
// list carried them, else the records as before.
const browseSource = () => catalog.library || catalog.songs;

/** Artists: every artist A→Z with "(Unknown artist)" last, narrowed by the field's words. The
 *  index is built here on the first visit (remote-browse.js), never before. */
function showArtists(q, fromKey = null) {
  artistShown = null;
  if (songbook === "ready" && !artistBrowse.ready(browseSource())) {
    // First visit: grouping ~123k songs into ~20k artists blocks for a moment (measured 1.5 s at
    // 4× CPU). Say so and let the selected tab paint first, then build; a tab switch or a keystroke
    // meanwhile (a newer searchGen) cancels, and the next visit builds instead.
    results = { q, kind: "artists", rows: [], close: [], yt: [], looking: true };
    renderResults();
    const gen = searchGen;
    requestAnimationFrame(() => setTimeout(() => {
      if (gen !== searchGen || searchTab !== "artists") return;
      artistBrowse.index(browseSource());
      showArtists(q, fromKey);
    }, 0));
    return;
  }
  const rows = songbook === "ready" ? artistBrowse.artists(browseSource(), q) : [];
  results = { q, kind: "artists", rows, close: [], yt: [], looking: false };
  renderResults();
  if (fromKey != null) scrollToRow(artistRowIndex(rows, fromKey));
}

/** One artist's songs by title, under "← Artists". `opener` = the tapped row's button. */
function openArtist(key, opener) {
  const hadFocus = !!opener && document.activeElement === opener;
  ++searchGen;   // a late close-match or YouTube reply must not draw over this list
  const { rows } = artistBrowse.artistSongs(browseSource(), key);
  artistShown = key;
  results = { q: results.q, kind: "artist", rows, close: [], yt: [], looking: false };
  renderResults();
  if (hadFocus) focusRow(0);   // the render removed the tapped row: focus "← Artists", not <body>
}

/** "← Artists": the artist list for the field's text, scrolled back to the artist we came from. */
function backToArtists() {
  const from = artistShown;
  const hadFocus = $("r-results").contains(document.activeElement);
  ++searchGen;
  showArtists($("r-search").value.trim(), from);
  if (hadFocus) focusRow(Math.max(0, artistRowIndex(results.rows, from)));
}

/** Put row i just under the sticky search head (and draw it, so it can take focus). The head sticks
 *  BELOW the scroller's top padding (a sticky box keeps inside its container's padding), so both count. */
function scrollToRow(i) {
  if (!(i > 0) || !vRowH || activeTab !== "search") return;
  const scroller = document.querySelector(".rmain");
  const ul = $("r-results");
  const head = document.querySelector("#tab-search .search-head");
  const listTop = ul.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  const covered = (parseFloat(getComputedStyle(scroller).paddingTop) || 0) + (head ? head.offsetHeight : 0);
  scroller.scrollTop = Math.max(0, listTop + i * vRowH - covered);
  renderVirtual(false);
}

function focusRow(i) {
  const li = vDrawn.get(i);
  const b = li && li.querySelector("button");
  if (b) b.focus({ preventScroll: true });
}

// Tiers 1 and 2, as library-view.js searchTiers computes them on the host (mirrored here so the
// phone does not import the host's list UI): a digits-only query lists every song numbered
// exactly that (leading zeros ignored, every songbook, in songbook order), then the code-prefix
// matches — copies, not songs (M7: every number dials that exact copy); anything else is exactly
// Catalog.search, in its order — or, with the songs (M7), searchGroups() over the songs, then the
// records in no song. `total` = the exact tier's length before the SEARCH_LIMIT cut.
function phoneTiers(q) {
  if (/^\d+$/.test(q.trim())) {
    const exact = orderNumberMatches(catalog.lookupCode(normalizeCode(q), "all"), numberOrder());
    const rows = mergeTiers(exact, catalog.search(q, SEARCH_LIMIT));
    return { rows, numeric: true, total: rows.length };
  }
  if (catalog.library) return { ...searchSongRows(catalog.library, loose, q, SEARCH_LIMIT), numeric: false };
  const rows = catalog.search(q, SEARCH_LIMIT);
  return { rows, numeric: false, total: rows.length };
}

function runSearch(raw) {
  const q = String(raw || "").trim();
  const gen = ++searchGen;
  // Artists: the field filters artist names — no song search, no YouTube (the TV's rule).
  if (searchTab === "artists") { showArtists(q); return; }
  // An empty field lists every song, in the TV's order (Rae, 2026-11-25: "list all songs like in
  // main screen" — the host's All tab with no query is catalog.songs itself, §5.37).
  // With the songs (M7): one row per song, in the catalogue's order (the TV's All tab since M7).
  if (!q) {
    results = { q, kind: "songs", rows: songbook === "ready" ? (songList || catalog.songs) : [], close: [], yt: [], looking: false };
    renderResults();
    return;
  }
  const tiers = phoneTiers(q);
  const rows = tiers.rows.slice(0, SEARCH_LIMIT);
  // Tier 3 — close matches (typos), only for a short exact tier and a word of 4+ letters.
  const wantClose = !tiers.numeric && tiers.total < FUZZY_BELOW && !!searchClient && searchClient.ready
    && tokenize(q).some((t) => t.length >= 4);
  results = { q, kind: "songs", rows, close: [], yt: [], looking: wantClose && !rows.length };
  renderResults();
  if (wantClose) {
    const songs = catalog.songs;
    const library = catalog.library;
    // The close index is per record (copy); with the songs each hit stands for its song, once, and
    // a song the exact tier already lists is skipped (its copies are excluded up front).
    searchClient.query(q, { exclude: rowRecordIndexes(tiers.rows) }).then((hits) => {
      if (gen !== searchGen || catalog.songs !== songs || catalog.library !== library) return;   // the query (or the songbook) moved on
      const recs = (hits || []).map((h) => songs[h.i]).filter(Boolean);
      results.close = library ? closeSongRows(recs, tiers.rows, MAX_CLOSE) : recs.slice(0, MAX_CLOSE);
      results.looking = false;
      renderResults();
    }).catch(() => { if (gen === searchGen) { results.looking = false; renderResults(); } });
  }
  if (ytOn) youtubeSearch(q, gen);
}

async function youtubeSearch(q, gen) {
  try {
    const res = await fetch("/api/youtube-search", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: `${q} karaoke` }),
    });
    const d = await res.json();
    if (gen !== searchGen) return;   // query moved on
    results.yt = ((d && d.items) || []).map((it) => Catalog.makeYoutubeRecord(it)).filter(Boolean);
    renderResults();
  } catch (_) {}
}

function setSearchHint(text) {
  const hint = $("r-search-hint");
  hint.style.display = text ? "" : "none";
  hint.textContent = text || "";
}

// Exact rows, then the close rows ("≈"), then YouTube — appended rows never move the ones above.
function renderResults() {
  const { q, kind, rows, close, yt, looking } = results;
  const n = rows.length + close.length + yt.length;
  if (n) setSearchHint("");
  else if (songbook === "off") setSearchHint(kind === "songs" && ytOn && q ? "No matches." : "The songbook isn't available — the controls still work.");
  else if (songbook === "loading") setSearchHint("Loading the songbook…");
  else if (kind === "artists" && looking) setSearchHint("Gathering artists…");
  else if (kind === "artists" && q) setSearchHint(`No artists match "${q}".`);
  else if (!q) setSearchHint("The songbook is empty.");
  else setSearchHint(looking ? "Looking for close spellings…" : "No matches.");
  const scroller = document.querySelector(".rmain");
  if (activeTab === "search" && scroller) scroller.scrollTop = 0;   // a new list starts at its top
  renderVirtual(true);
}

// --- the virtual list (Rae, 2026-11-25: every song, 120k+, on a phone) ---------------------
// The <ul> is as tall as all its rows; only the rows inside the scroller's view (plus a few either
// side) exist, absolutely placed by index × the measured row height. The scroller is .rmain, the
// page's own scroll box, so the search bar and the rows above the list scroll away as before.
const OVERSCAN = 8;
let vRowH = 0;
let vDrawn = new Map();    // index → <li> currently in the DOM

function vCount() { return results.rows.length + results.close.length + results.yt.length; }
/** Row i of the list: [item, how it is drawn] — "song" | "close" | "artist" | "back". */
function vItem(i) {
  const { kind, rows, close, yt } = results;
  if (kind === "artists") return [rows[i], "artist"];
  if (kind === "artist") return [rows[i], i === 0 ? "back" : "song"];
  if (i < rows.length) return [rows[i], "song"];
  i -= rows.length;
  if (i < close.length) return [close[i], "close"];
  return [yt[i - close.length], "song"];
}
function makeRow(item, how) {
  if (how === "artist" || how === "back") return artistRow(item, how === "back");
  // A song (M7: a group, or a search match with its hint) or a record (a copy, a YouTube result).
  const song = songRowOf(item);
  return song ? groupRow(song, how === "close") : songRow(item, how === "close");
}

/** The window of rows [first, last] that is on screen, for n rows of height h. Pure. */
function visibleRange(listTop, viewH, h, n, overscan = OVERSCAN) {
  if (!(n > 0) || !(h > 0)) return [0, -1];
  const first = Math.max(0, Math.floor(-listTop / h) - overscan);
  const last = Math.min(n - 1, Math.ceil((viewH - listTop) / h) + overscan);
  return first > last ? [0, -1] : [first, last];
}

function renderVirtual(reset) {
  const ul = $("r-results");
  if (reset) { ul.replaceChildren(); vDrawn = new Map(); }
  const n = vCount();
  if (activeTab !== "search" || !n) { if (!n) ul.style.height = "0px"; return; }   // hidden: showTab redraws
  if (reset || !vRowH) {
    // Measure one real row (the Text-size choice changes it) before placing any.
    const probe = makeRow(...vItem(0));
    ul.appendChild(probe);
    vRowH = probe.getBoundingClientRect().height || 57;
    probe.remove();
  }
  ul.style.height = `${n * vRowH}px`;
  const scroller = document.querySelector(".rmain");
  const listTop = ul.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
  const [first, last] = visibleRange(listTop, scroller.clientHeight, vRowH, n);
  for (const [i, li] of vDrawn) if (i < first || i > last) { li.remove(); vDrawn.delete(i); }
  for (let i = first; i <= last; i++) {
    if (vDrawn.has(i)) continue;
    const li = makeRow(...vItem(i));
    li.style.top = `${i * vRowH}px`;
    li.style.height = `${vRowH}px`;
    ul.appendChild(li);
    vDrawn.set(i, li);
  }
}

// An artist row (Rae, 2026-11-28): the song row's box, so one measured height places every row —
// 👤 · the name over its song count, as on the TV. The "← Artists" row heading one artist's songs
// says whose songs they are. A tap opens the artist (or goes back) — never the song sheet.
function artistRow(a, back) {
  const li = document.createElement("li");
  li.className = "song artist-row" + (back ? " back-row" : "");
  const b = document.createElement("button");
  b.type = "button";
  b.className = "song-btn";
  const icon = el("span", "kind", back ? "←" : "👤");
  icon.setAttribute("aria-hidden", "true");
  const count = songCountLabel(a.count);
  const meta = el("span", "meta");
  meta.append(
    el("span", "t", back ? "← Artists" : (a.name || "")),
    el("span", "a", back ? [a.name, count].filter(Boolean).join(" · ") : count),
  );
  b.append(icon, meta);
  b.onclick = () => (back ? backToArtists() : openArtist(a.key, b));
  li.appendChild(b);
  return li;
}

// A row: kind icon · title / artist · [≈]. No number column: the phone shows no song numbers
// (a typed number still finds its songs). One button: a tap opens the song sheet.
function songRow(s, close) {
  const li = document.createElement("li");
  li.className = "song" + (close ? " close-match" : "");
  const b = document.createElement("button");
  b.type = "button";
  b.className = "song-btn";
  b.setAttribute("aria-haspopup", "dialog");
  const icon = el("span", "kind", KIND_ICON[s.kind] || "🎵");
  const meta = el("span", "meta");
  meta.append(el("span", "t", s.name || "(untitled)"), el("span", "a", s.artistName || ""));
  b.append(icon, meta);
  if (close) b.appendChild(closeMark());
  b.onclick = () => openSheet(s, b);
  li.appendChild(b);
  return li;
}

// A glyph, not a colour: role="img" is what lets the aria-label name it.
function closeMark() {
  const mark = el("span", "close-mark", "≈");
  mark.setAttribute("role", "img");
  mark.setAttribute("aria-label", "close match");
  mark.title = "Close match";
  return mark;
}

// A song row (M7): the song row's box — kind icon (of the copy that plays first here) · the title
// with its version tag over the artist line and the keyword hint ("from Frozen") · "N copies" when
// it has 2+, [≈]. Same two lines as a record row, so the one measured height places every row.
function groupRow({ group, hint }, close) {
  const text = songRowText(group, hint);
  const first = chosen.pick(group);
  const li = document.createElement("li");
  li.className = "song song-group" + (close ? " close-match" : "");
  const b = document.createElement("button");
  b.type = "button";
  b.className = "song-btn";
  b.setAttribute("aria-haspopup", "dialog");
  const icon = el("span", "kind", KIND_ICON[first && first.kind] || "🎵");
  const meta = el("span", "meta");
  const t = el("span", "t", text.title || "(untitled)");
  if (text.version) t.append(" ", el("span", "vtag", text.version));
  const a = el("span", "a", text.artist);
  if (text.hint) a.append(text.artist ? " · " : "", el("span", "hint", text.hint));
  meta.append(t, a);
  b.append(icon, meta);
  if (text.copies || close) {
    const side = el("span", "side");
    if (text.copies) side.appendChild(el("span", "copies", text.copies));
    if (close) side.appendChild(closeMark());
    b.appendChild(side);
  }
  b.onclick = () => openSheet(group, b);
  li.appendChild(b);
  return li;
}

// --- the song sheet: Reserve / Play next / Play now ---------------------------------------
// M7: a song with 2+ copies lists them (ranked: the copy that plays first here on top); a tap moves
// the selection and the three actions name THAT copy (remote-browse.js createSongSheet decides which
// copy, and remembers a moved choice). "Other versions" / "Also sung by" re-show the sheet for that
// song. A record in no song (phase 1, YouTube) shows as before: no copies, no links.
let sheetSong = null;      // the selected copy (a record) while the sheet is open, else null
let sheetOpener = null;
const songSheet = createSongSheet({ chosen });
let copyButtons = [];      // [button, its copy] of the copies list on screen

function wireSheet() {
  $("sheet-reserve").onclick = () => sheetAct("enqueue");
  $("sheet-next").onclick = () => sheetAct("priority");
  $("sheet-now").onclick = () => sheetAct("playnow");
  $("sheet-cancel").onclick = () => closeSheet();
  $("sheet-scrim").onclick = () => closeSheet();
  $("sheet").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); closeSheet(); } });
}

/** Open the sheet for a list item — a song (group or search match) or a record. `opener` = the
 *  tapped row's button, focused again when the sheet closes. */
function openSheet(item, opener) {
  sheetOpener = opener || null;
  showSheetFor(item);
  $("sheet").hidden = false;
  document.body.classList.add("sheet-open");
  $("sheet-reserve").focus();
}

// Draw the sheet for `item` (also a related song tapped inside an open sheet: its opener stays).
function showSheetFor(item) {
  const st = songSheet.open(item);
  sheetSong = st.selected;
  const group = st.group;
  const s = st.selected || {};
  const title = $("sheet-title");
  title.textContent = (group ? group.title : s.name) || "(untitled)";
  if (group && group.version) title.append(" ", el("span", "vtag", group.version));
  // The song's artist line, and how many copies it has (the plan's sheet: "Whitney Houston · 7
  // copies"). The rows of a song print no numbers, nor does the copies list below.
  $("sheet-artist").textContent = group
    ? [group.artist, st.copies.length >= 2 ? copyCountLabel(st.copies.length) : ""].filter(Boolean).join(" · ")
    : (s.artistName || "");
  drawCopies(st);
  const { versions, also } = relatedSongs(catalog.library, group);
  // A version by its tag ("English Version"), the plain song by its title; a singer by name.
  drawRelated("sheet-versions", versions, (g) => [g.version || g.title, ""]);
  drawRelated("sheet-also", also, (g) => [g.artist || UNKNOWN_ARTIST_LABEL, g.version]);
  $("sheet-body").hidden = $("sheet-copies").hidden && $("sheet-versions").hidden && $("sheet-also").hidden;
  $("sheet-body").scrollTop = 0;
  renderSheet();
}

// The copies list, 2+ copies only: format · songbook, never a number (· the artist as written, when it is
// not the song's) · "plays first" on the first. aria-pressed marks the selected copy.
function drawCopies(st) {
  const ul = $("sheet-copy-list");
  ul.replaceChildren();
  copyButtons = [];
  const many = !!st.group && st.copies.length >= 2;
  $("sheet-copies").hidden = !many;
  if (!many) { syncSheetKind(); return; }
  st.copies.forEach((rec, n) => {
    const text = copyLineText(rec, st.group);
    const li = document.createElement("li");
    const b = document.createElement("button");
    b.type = "button";
    b.className = "copy-btn";
    const fmt = el("span", "copy-fmt", text.format || "—");
    const what = el("span", "copy-what");
    what.append(el("span", "copy-book", text.book || text.format || "—"));
    if (text.artist) what.append(el("span", "copy-artist", text.artist));
    b.append(fmt, what);
    if (n === 0) b.appendChild(el("span", "copy-first", "plays first"));
    b.onclick = () => { songSheet.select(rec); sheetSong = songSheet.state.selected; markCopies(); };
    copyButtons.push([b, rec]);
    li.appendChild(b);
    ul.appendChild(li);
  });
  markCopies();
}

// Move the highlight (no redraw: the tapped copy keeps focus) and the header's kind icon.
function markCopies() {
  for (const [b, rec] of copyButtons) {
    const on = rec === sheetSong;
    b.classList.toggle("selected", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  }
  syncSheetKind();
}

function syncSheetKind() {
  $("sheet-kind").textContent = KIND_ICON[sheetSong && sheetSong.kind] || "🎵";
}

// "Other versions" / "Also sung by": one button per song — `label(g)` gives [main text, version tag]
// — that re-shows the sheet for it (focus goes to Reserve: the tapped entry is redrawn away).
function drawRelated(id, groups, label) {
  const sec = $(id);
  const ul = sec.querySelector("ul");
  ul.replaceChildren();
  sec.hidden = !groups.length;
  for (const g of groups) {
    const [main, tag] = label(g);
    const li = document.createElement("li");
    const b = document.createElement("button");
    b.type = "button";
    b.className = "rel-btn";
    const t = el("span", "rel-t", main || "");
    if (tag) t.append(main ? " " : "", el("span", "vtag", tag));
    b.append(t);
    if (g.copies.length >= 2) b.append(el("span", "copies", copyCountLabel(g.copies.length)));
    b.onclick = () => { showSheetFor(g); $("sheet-reserve").focus(); };
    li.appendChild(b);
    ul.appendChild(li);
  }
}

function closeSheet() {
  if (!sheetSong && $("sheet").hidden) return;
  sheetSong = null;
  $("sheet").hidden = true;
  document.body.classList.remove("sheet-open");
  const back = sheetOpener;
  sheetOpener = null;
  if (back && back.isConnected) back.focus();
}

// Play next / Play now follow the host's gates, live: the host may flip them while the sheet is open.
function renderSheet() {
  if (!sheetSong) return;
  $("sheet-next").hidden = !canPriority();
  $("sheet-now").hidden = !canPlayNow();
}

// The selected copy (and, when the guest moved the selection, it is remembered as this phone's
// choice for the song) — named to the host by its own row: ref { i, code } (songCommand).
function sheetAct(type) {
  const s = sheetSong ? songSheet.act() : null;
  closeSheet();
  if (s) requestSong(type, s);
}

// The mirror shape of a queued song, for the optimistic overlay (reconciled by ref.i, else id).
function mirrorRow(s) {
  const row = { id: s.id, name: s.name || "", artist: s.artistName || "", kind: s.kind, code: s.code || "", by: prefs.nickname || "" };
  if (s.kind !== "youtube" && Number.isInteger(s.i)) row.ref = { i: s.i, code: s.code };
  return row;
}

const REQUEST_SAID = { enqueue: "Reserved", priority: "Playing next", playnow: "Starting" };

function requestSong(type, s) {
  const row = mirrorRow(s);
  if (type === "enqueue") optSet("queue", [...effQueue(), row]);
  else if (type === "priority") optSet("queue", [row, ...effQueue()]);
  else if (type === "playnow") {
    optSet("now", { ...row, position: 0, duration: 0, paused: false });
    optSet("position", 0);
  }
  renderNow(); renderQueue(); refreshClock(); refreshLyrics();
  cmd(songCommand(type, s));
  showToast(`${REQUEST_SAID[type] || "Sent"}: ${s.name || "(untitled)"}`, 1800);
}

// ---------------------------------------------------------------------------
// Tab 4 — Queue
// ---------------------------------------------------------------------------
function renderQueue() {
  const now = effNow();
  $("q-now").innerHTML = "";
  if (now) {
    const d = document.createElement("div"); d.className = "q-now-card";
    d.innerHTML = `<span class="np">NOW</span> <span class="kind">${KIND_ICON[now.kind] || "🎵"}</span>
      <span class="t">${esc(now.name || "(untitled)")}</span> <span class="a">${esc(now.artist || "")}</span>
      ${now.by ? `<span class="by">· ${esc(now.by)}</span>` : ""}`;
    $("q-now").appendChild(d);
  }
  const ul = $("r-queue");
  ul.innerHTML = "";
  const q = effQueue();
  $("q-empty").style.display = q.length ? "none" : "";
  // "How long until mine?" — the question a guest actually has. The host mirrors each queued
  // song's LEARNED length (`dur`, null until it's been played once); queue-order.js falls back
  // to an average for the rest, so the answer is approximate on purpose and immediate.
  const remaining = now && now.duration > 0 ? Math.max(0, now.duration - effPos(now)) : 0;
  const durations = q.map((s) => s.dur);
  const jump = canPriority();
  q.forEach((s, i) => ul.appendChild(queueRow(s, i, q.length, formatEta(queueEta(remaining, durations, i)), jump)));
}

function queueRow(s, i, n, eta, jump) {
  const li = document.createElement("li");
  li.className = "qrow";
  const meta = document.createElement("div"); meta.className = "meta";
  const t = document.createElement("div"); t.className = "t";
  t.innerHTML = `<span class="kind">${KIND_ICON[s.kind] || "🎵"}</span> ${esc(s.name || "(untitled)")}`;
  const a = document.createElement("div"); a.className = "a";
  a.textContent = s.artist || "";
  if (s.by) { const b = document.createElement("span"); b.className = "by"; b.textContent = ` · ${s.by}`; a.appendChild(b); }
  if (eta) { const e = document.createElement("span"); e.className = "eta"; e.textContent = ` · ${eta}`; a.appendChild(e); }
  meta.append(t, a);
  const ctr = document.createElement("div"); ctr.className = "qctl";
  // Every queue mutation carries the song's stable id alongside the index: this phone's view
  // can be behind the host, so by the time the command lands the index may point at a different
  // song (auto-advance, or another guest acting first). The host verifies the id and ignores
  // the command rather than mutating the wrong row.
  // "Play next" moves the queued song to the front (a reorder, so it is not queued twice); it is
  // offered under the same host gates as the sheet's Play next.
  if (jump && i > 0) {
    const nx = mkBtn("⤒", "Play next", () => { reorderOpt(i, 0); cmd({ type: "reorder", from: i, to: 0, id: s.id }); });
    nx.classList.add("jump");
    ctr.appendChild(nx);
  }
  const up = mkBtn("↑", "Move up", () => { reorderOpt(i, i - 1); cmd({ type: "reorder", from: i, to: i - 1, id: s.id }); }, i === 0);
  const dn = mkBtn("↓", "Move down", () => { reorderOpt(i, i + 1); cmd({ type: "reorder", from: i, to: i + 1, id: s.id }); }, i === n - 1);
  const rm = mkBtn("✕", "Remove", () => {
    optSet("queue", effQueue().filter((_, idx) => idx !== i)); renderQueue();
    cmd({ type: "remove", index: i, id: s.id });
  });
  rm.classList.add("rm");
  ctr.append(up, dn, rm);
  li.append(meta, ctr);
  return li;
}
// Optimistically move a queue item (mirrors the host's reorder) so the list reflows at once.
function reorderOpt(from, to) {
  const q = effQueue().slice();
  if (to < 0 || to >= q.length) return;
  const [item] = q.splice(from, 1); q.splice(to, 0, item);
  optSet("queue", q); renderQueue();
}
function mkBtn(label, title, onClick, disabled) {
  const b = document.createElement("button");
  b.textContent = label; b.title = title; b.onclick = onClick;
  b.setAttribute("aria-label", title);
  if (disabled) b.disabled = true;
  return b;
}

// ---------------------------------------------------------------------------
// Tab 6 — Host (§5.59): the TV's ⚙ panel on a phone unlocked with the host's name + password.
// ---------------------------------------------------------------------------
/** Is `name` the host's secret name? → "admin" | "no" | "busy" | "offline" (remote-admin.js). */
async function adminHello(name) {
  if (!room) return "no";
  try {
    const r = await fetch("/api/remote/admin/hello", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ room, name }),
    });
    let body = null;
    try { body = await r.json(); } catch (_) {}
    return helloVerdict(r.status, body);
  } catch (_) { return helloVerdict(0, null, true); }
}

function askAdminPassword(name, from) {
  adminPending = name;
  adminFrom = from;
  $("admin-pass").value = "";
  $("admin-err").textContent = "";
  $("admin-go").disabled = false;
  $("admin-gate").hidden = false;
  $("admin-pass").focus();
}

function closeAdminPassword() {
  adminPending = null;
  $("admin-pass").value = "";
  $("admin-gate").hidden = true;
  $("admin-pass").blur();
  // From the first-join prompt: this phone still needs the name everyone will see.
  if (adminFrom === "name" && room && needsName(room)) askName();
  adminFrom = "";
}

function wireAdmin() {
  $("admin-form").onsubmit = async (e) => {
    e.preventDefault();
    const pw = $("admin-pass").value;
    if (!pw || adminPending == null || !room) return;
    $("admin-go").disabled = true;
    $("admin-err").textContent = "Checking…";
    let status = 0, body = null, failed = false;
    try {
      const r = await fetch("/api/remote/admin/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ room, name: adminPending, password: pw }),
      });
      status = r.status;
      try { body = await r.json(); } catch (_) {}
    } catch (_) { failed = true; }
    $("admin-go").disabled = false;
    const msg = loginMessage(status, body, failed);
    if (msg) { $("admin-err").textContent = msg; $("admin-pass").select(); return; }
    adminTokens.set(room, body.token);
    closeAdminPassword();
    adminRevSeen = -1; adminDoc = null; adminShape = "";
    refreshAdminTab();
    fetchAdminDoc();
    showTab("admin");
    showToast("🔧 Host settings unlocked", 2000);
  };
  $("admin-cancel").onclick = () => closeAdminPassword();
  $("adm-lock").onclick = () => {
    const token = room ? adminTokens.get(room) : "";
    if (token) {
      fetch("/api/remote/admin/logout", {
        method: "POST", headers: { "Content-Type": "application/json", [ADMIN_HEADER]: token }, body: "{}",
      }).catch(() => {});
    }
    adminLocked("Host settings locked on this phone.");
  };
  $("adm-search").oninput = () => { filterAdminPanel($("adm-body"), $("adm-search").value, adminOpenCats); };
}

/** Forget this room's token and take the Host tab away (Lock, or the server refused the token). */
function adminLocked(message) {
  if (room) adminTokens.forget(room);
  adminDoc = null; adminShape = ""; adminControls = new Map(); adminRevSeen = -1;
  adminHolds.clear();
  $("adm-body").replaceChildren();
  refreshAdminTab();
  if (message) showToast(message, 3000);
}

/** The Host tab button follows whether this phone holds a token for this room. */
function refreshAdminTab() {
  const on = !!room && !!adminTokens.get(room);
  $("tab-admin-btn").hidden = !on;
  if (!on && activeTab === "admin") showTab("settings");
}

async function fetchAdminDoc() {
  const token = room ? adminTokens.get(room) : "";
  if (!token || adminFetching) return;
  adminFetching = true;
  const forRoom = room;
  try {
    const r = await fetch(`/api/remote/admin/doc?room=${encodeURIComponent(forRoom)}`, { headers: { [ADMIN_HEADER]: token } });
    if (room !== forRoom) return;
    if (r.status === 401) { adminLocked("Host settings locked — the session ended."); return; }
    const d = await r.json();
    if (d && d.ok) {
      adminRevSeen = Number.isInteger(d.adminRev) ? d.adminRev : adminRevSeen;
      adminDoc = d.doc && typeof d.doc === "object" ? d.doc : null;
      renderAdmin();
    }
  } catch (_) { /* the next adminRev, or opening the tab, asks again */ }
  finally {
    adminFetching = false;
    // A newer revision arrived while this fetch was out: get that one too.
    if (room === forRoom && state && Number.isInteger(state.adminRev) && state.adminRev !== adminRevSeen && adminTokens.get(room)) fetchAdminDoc();
  }
}

/** A change on the Host tab: held here at once, sent to the TV. */
function adminSet(id, value) {
  adminHolds.set(id, { v: value, t: performance.now() });
  adminCmd(id, value);
  setTimeout(renderAdmin, ADMIN_HOLD_MS + 50);   // a change the TV refused shows its real value again
}

function renderAdmin() {
  const body = $("adm-body");
  $("adm-empty").hidden = !!adminDoc;
  if (!adminDoc) { body.replaceChildren(); adminControls = new Map(); adminShape = ""; return; }
  const shape = docStructureKey(adminDoc);
  if (shape !== adminShape) {
    adminControls = buildAdminPanel(body, adminDoc, { onSet: adminSet, openCats: adminOpenCats });
    adminShape = shape;
    filterAdminPanel(body, $("adm-search").value, adminOpenCats);
  }
  const rows = new Map(adminRows(adminDoc).map(({ row }) => [row.id, row]));
  const now = performance.now();
  for (const [id, entry] of adminControls) {
    const fresh = rows.get(id) || entry.row;
    entry.row = fresh;
    if (holdWins(adminHolds.get(id), fresh.value, now)) continue;   // this phone's change is on its way
    adminHolds.delete(id);
    // Never under a finger: a slider being dragged or a field being typed in keeps what it has.
    if (document.activeElement === entry.input && (fresh.type === "range" || fresh.type === "text")) continue;
    showAdminValue(entry, fresh.value, fresh.text);
  }
}

// ---------------------------------------------------------------------------
// Tab 5 — You (nickname, device prefs, connection + room). The room's lyric offset left this tab on
// 2026-11-30 (Rae): the host sets it on the TV or the Host tab; the Lyrics tab's Sync nudge is this phone's.
// ---------------------------------------------------------------------------
function wireSettings() {
  // Saved when the field is left (not per keystroke), after the secret-name check (§5.59): the host's
  // secret name must never become this phone's display name, not even for the moment it is typed.
  $("s-nick").onchange = async (e) => {
    const field = e.target;
    const name = field.value.replace(/\s+/g, " ").trim().slice(0, 24);
    const before = prefs.nickname;
    if (name && room) {
      const verdict = await adminHello(name);
      if (verdict === "admin") { field.value = before; askAdminPassword(name, "you"); return; }
      if (verdict !== "no") { field.value = before; showToast("Couldn't check that name — try again.", 2500); return; }
    }
    prefs.nickname = name; savePrefs();
    field.value = name;
  };
  $("s-theme").onchange = (e) => { prefs.theme = e.target.value; document.documentElement.dataset.theme = prefs.theme; savePrefs(); };
  $("s-text").onchange = (e) => {
    prefs.text = e.target.value; document.documentElement.dataset.text = prefs.text; savePrefs();
    if (lyrics) lyrics.redraw();
  };
  // Lyric display (this phone only) — apply live while dragging, persist on release.
  $("s-lyricstyle").onchange = (e) => {
    prefs.lyricStyle = e.target.value === "scroll" ? "scroll" : "stage";
    savePrefs();
    if (lyrics) lyrics.setStyle(prefs.lyricStyle);
  };
  // Lyric lines / Lyrics size: − value + (Rae, 2026-11-30), applied at once, saved on this phone, toasted here only.
  const stepDisplay = (key, next, label) => {
    if (next === prefs[key]) return;   // at an end (its button is disabled there anyway)
    prefs[key] = next;
    applyLyricDisplay();
    savePrefs();
    showToast(label, 1500);
  };
  $("s-lines-down").onclick = () => { const n = stepLyricLines(prefs.lyricLines, -1); stepDisplay("lyricLines", n, `Lyric lines ${n}`); };
  $("s-lines-up").onclick = () => { const n = stepLyricLines(prefs.lyricLines, 1); stepDisplay("lyricLines", n, `Lyric lines ${n}`); };
  $("s-lyricsize-down").onclick = () => { const v = stepLyricScale(prefs.lyricScale, -1); stepDisplay("lyricScale", v, `Lyrics size ${fmtLyricScale(v)}`); };
  $("s-lyricsize-up").onclick = () => { const v = stepLyricScale(prefs.lyricScale, 1); stepDisplay("lyricScale", v, `Lyrics size ${fmtLyricScale(v)}`); };
  $("s-swatches").onclick = (e) => {
    const b = e.target && e.target.closest ? e.target.closest(".swatch") : null;
    if (b && b.dataset.color) setLyricColor(b.dataset.color);
  };
  $("s-color").onchange = (e) => setLyricColor(e.target.value);
  $("s-reconnect").onclick = () => { lastRev = -1; if (room) { startPush(); syncPolling(); poll(); } };
  $("s-leave").onclick = () => {
    releaseWakeLock();   // no room, no reason to hold the screen awake
    prefs.room = ""; savePrefs(); $("gate-code").value = ""; showGate("");
  };
}

// ---------------------------------------------------------------------------
// Connection status + the toast
// ---------------------------------------------------------------------------
const MODE_LABEL = { push: "instant", fallback: "polling", connecting: "connecting…", off: "—" };
let connShown = "";
function renderConn() {
  const reachable = pushStatus === "push" || performance.now() - lastOk < 4000;
  let label, cls;
  if (!reachable) { label = "offline"; cls = "bad"; }
  else if (!hostLive()) { label = "waiting for host"; cls = "warn"; }
  else { label = "connected"; cls = "ok"; }
  const mode = !room ? "—" : hostPushOff ? "polling" : (MODE_LABEL[pushStatus] || "—");
  const key = `${cls}|${label}|${mode}`;
  if (key === connShown) return;
  connShown = key;
  $("conn").className = `conn ${cls}`;
  $("conn-label").textContent = label;
  const st = $("s-status"); if (st) st.textContent = label;
  const md = $("s-mode"); if (md) md.textContent = mode;
}

// The host's one-line notice (e.g. "Kai: not allowed by the host"), shown once when it appears.
function showNotice(n) {
  const text = typeof n === "string" ? n : "";
  if (text && text !== lastNotice) showToast(text, 4000);
  lastNotice = text;
}

let toastTimer = null;
function showToast(text, ms = 3000) {
  const t = $("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), ms);
}

// ---------------------------------------------------------------------------
// Utils
// ---------------------------------------------------------------------------
function fmt(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

boot();
