/*
 * library-settings.js — Settings → Library (song packs, step M4): what data/song-catalog.json
 * holds, whether the songs on disk changed since it was built, and a Rebuild button.
 *
 * The server builds the catalog (tools/song_catalog.py, in two phases: the files in seconds, then
 * the songs). This module only reads and asks:
 *   GET  /api/library/status   counts, the build's progress, "changed", canRebuild
 *   GET  /api/library/notices  the problems and notes, problems first (read when they are opened)
 *   POST /api/library/rebuild  202, and the build runs on the server
 * The button shows only when the server says canRebuild: the request came from this computer,
 * the same check as the kiosk Exit button (kiosk.js). A phone or a TV box never sees it, and the
 * server refuses their POST anyway.
 *
 * Polling: once at app start (a small dot on the gear when the songs changed), on opening
 * Settings, every 2 s while a build runs, and every 60 s while Settings stays open.
 * The app never rebuilds on its own.
 *
 * When a rebuild this page started has finished (no build running, phase 2, no error), a line
 * "Song list rebuilt." with a Reload button shows under the button (M5): the song list in use is
 * the one loaded at start, and Reload loads the new one. There is no live re-index.
 *
 * Add songs (M8), on this computer only (status.canRebuild; elsewhere one sentence says where it
 * works): the steps (copy into data/songs/, then Rebuild; ADDING-SONGS.md has the rules), and
 *   POST /api/library/check         {path} → the add-songs check's REPORT (tools/pack.py add): how
 *                                   each name reads, the repairs, the song and artist each file
 *                                   joins, exact copies, problems. It writes nothing. 400 / 403 /
 *                                   409 are shown as sentences. The first REPORT_ROWS files are
 *                                   listed, then "… and N more".
 *   POST /api/library/pack-my-songs 202; data/songs/ becomes one pack (tools/pack.py my-songs), the
 *                                   originals move to data/.trash/<date>/, then a rebuild. Asked
 *                                   first (an inline confirm, or the `confirm` the caller passes);
 *                                   followed through the status poll (progress "Packing your
 *                                   songs…", then the rebuild's); the result is status.pack.
 * "Pack my songs (N)" shows while status.my_songs > 0. Every path and name the server sends is
 * set as text, never markup. The report is one focus stop: ↑ / ↓ scroll it, and at its top or
 * bottom the D-pad moves on (the key router's "list edge" protocol).
 */

export const POLL_BUILDING_MS = 2000;
export const POLL_OPEN_MS = 60000;
export const NOTICES_SHOWN = 200;
export const CHANGED_HINT = "Your songs changed since the last build.";
export const GEAR_CHANGED_TITLE = "Settings: your songs changed since the last build";
export const REBUILT_TEXT = "Song list rebuilt.";
export const RELOAD_LABEL = "Reload";
/** progress.text while Pack my songs packs (the server's own words, C4), before the rebuild's. */
export const PACKING_TEXT = "Packing your songs…";
/** How many files of a check's report are listed (then "… and N more"); also its problems. */
export const REPORT_ROWS = 200;
export const NOT_HERE_TEXT = "Adding songs and packing them work only on the computer running Ka-Rae-oke.";
export const CHECK_EMPTY_TEXT = "Type the full path of a folder or a .zip on this computer.";
export const PACK_CONFIRM_TITLE = "Pack my songs?";
export const PACK_OK_LABEL = "Pack them";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const defaultFetch = (...a) => globalThis.fetch(...a);

/** 51469 → "51,469" (the same in every locale, unlike toLocaleString). */
export function formatCount(n) {
  const v = Math.round(Number(n) || 0);
  return String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** (1, "song") → "1 song"; (2, "song") → "2 songs". */
export function plural(n, one, many = `${one}s`) {
  return `${formatCount(n)} ${Number(n) === 1 ? one : many}`;
}

/**
 * The server's "built" time as it reads on the server's own clock:
 * "2026-11-29T14:02:31+08:00" → "29 Nov, 14:02". "" when it is not such a time.
 */
export function formatBuilt(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso || ""));
  if (!m) return "";
  const month = MONTHS[Number(m[2]) - 1];
  if (!month) return "";
  return `${Number(m[3])} ${month}, ${m[4]}:${m[5]}`;
}

const isCount = (v) => Number.isFinite(v) && v >= 0;

/** The summary line: "51,469 songs · 99,309 files · 4 sources · built 29 Nov, 14:02". */
export function summaryText(status) {
  if (!status || status.ok !== true) return "The song list's status could not be read.";
  if (!status.exists) return "No song list yet.";
  const parts = [];
  if (isCount(status.songs)) parts.push(plural(status.songs, "song"));
  if (isCount(status.files)) parts.push(plural(status.files, "file"));
  if (isCount(status.sources)) parts.push(plural(status.sources, "source"));
  const built = formatBuilt(status.built);
  if (built) parts.push(`built ${built}`);
  return parts.join(" · ");
}

/** A build's progress: "Reading files…" (phase 1), "Grouping songs… 40%" (phase 2), and
 *  "Packing your songs…" while Pack my songs packs (M8). */
export function progressText(progress) {
  if (!progress) return "";
  if (progress.text === PACKING_TEXT) return PACKING_TEXT;
  if (progress.phase === 2) {
    const { done, total } = progress;
    if (Number.isFinite(done) && Number.isFinite(total) && total > 0) {
      const pct = Math.max(0, Math.min(100, Math.floor((done * 100) / total)));
      return `Grouping songs… ${pct}%`;
    }
    return "Grouping songs…";
  }
  return "Reading files…";
}

/** "3 problems · 12 notes"; "" when there are none at all. */
export function noticeCountText(problems, notes) {
  const p = isCount(problems) ? problems : 0;
  const n = isCount(notes) ? notes : 0;
  if (!p && !n) return "";
  return `${plural(p, "problem")} · ${plural(n, "note")}`;
}

/** Problems first, then notes, each kept in the order given; at most `limit`. */
export function orderNotices(list, limit = NOTICES_SHOWN) {
  const rows = Array.isArray(list) ? list.filter((n) => n && typeof n === "object") : [];
  const problems = rows.filter((n) => n.level === "problem");
  const notes = rows.filter((n) => n.level !== "problem");
  return problems.concat(notes).slice(0, Math.max(0, limit));
}

/** One notice as a line of text: "Problem · songs/Old Song - Tape.wma: format not supported". */
export function noticeText(n) {
  const level = n && n.level === "problem" ? "Problem" : "Note";
  const path = String((n && n.path) || "");
  const text = String((n && n.text) || "");
  return path ? `${level} · ${path}: ${text}` : `${level}: ${text}`;
}

/** The gear's dot: the songs changed since the last build, and no build is running. */
export function showsDot(status) {
  return !!(status && status.ok === true && status.changed === true && !status.building);
}

/** When to ask again: 2 s while a build runs, 60 s while Settings is open, else not at all. */
export function nextPollMs(status, open) {
  if (status && status.ok === true && status.building) return POLL_BUILDING_MS;
  return open ? POLL_OPEN_MS : null;
}

/** GET /api/library/status → the status, or null when it cannot be read. Never throws. */
export async function fetchStatus({ fetchFn = defaultFetch } = {}) {
  try {
    const r = await fetchFn("/api/library/status", { cache: "no-store" });
    if (!r || !r.ok) return null;
    const j = await r.json();
    return j && j.ok === true ? j : null;
  } catch {
    return null;
  }
}

/** GET /api/library/notices → {total, notices}, or null. Never throws. */
export async function fetchNotices({ fetchFn = defaultFetch } = {}) {
  try {
    const r = await fetchFn("/api/library/notices", { cache: "no-store" });
    if (!r || !r.ok) return null;
    const j = await r.json();
    return j && j.ok === true && Array.isArray(j.notices) ? j : null;
  } catch {
    return null;
  }
}

/** POST /api/library/rebuild. Resolves "started" (202) or "running" (409); rejects otherwise. */
export async function requestRebuild({ fetchFn = defaultFetch } = {}) {
  const r = await fetchFn("/api/library/rebuild", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  if (r.status === 202) return "started";
  if (r.status === 409) return "running";
  let j = null;
  try { j = await r.json(); } catch { /* not JSON: the status says enough */ }
  throw new Error((j && j.error) || `HTTP ${r.status}`);
}

// ---------------------------------------------------------------- Add songs (M8): the pure parts

const KIND_NAME = Object.freeze({ midi: "MIDI", audio: "Audio", video: "Video" });
// A songbook as the check names it, as the copies name it (ui/song-sheet.js and
// remote-browse.js SONGBOOK_NAME — keep the three tables equal).
const SONGBOOK_NAME = Object.freeze({ MY: "My songs", SBA: "Songbook A", SBB: "Songbook B", SBC: "Songbook C" });
const own = (o, k) => !!o && typeof o === "object" && Object.prototype.hasOwnProperty.call(o, k);
const str = (v) => (typeof v === "string" ? v : v == null ? "" : String(v));
const strings = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === "string" && x) : []);
const count = (v) => (isCount(v) ? v : 0);

/** A server's reason as part of a sentence: trimmed, at most 300 characters, no final full stop. */
function reason(error) {
  const t = typeof error === "string" ? error.trim().slice(0, 300) : "";
  return t.replace(/[.\s]+$/, "");
}

/** "a, b, c and 2 more" — at most `max` names. */
export function listText(names, max = 3) {
  const list = strings(names);
  if (list.length <= max) return list.length > 1 ? `${list.slice(0, -1).join(", ")} and ${list.at(-1)}` : (list[0] || "");
  return `${list.slice(0, max).join(", ")} and ${formatCount(list.length - max)} more`;
}

/** {artist, title, version} → "Ben&Ben – Leaves (Acoustic)"; "Leaves" without an artist. */
export function nameText(n) {
  const o = n && typeof n === "object" ? n : {};
  const title = str(o.title).trim(), artist = str(o.artist).trim(), version = str(o.version).trim();
  const t = version ? `${title} (${version})` : title;
  return artist ? `${artist} – ${t}` : t;
}

/** The name a file's "read" spells: its version added only when its title does not write it. */
function readName(o) {
  const version = str(o && o.version).trim();
  const written = !!version && str(o.title).toLowerCase().includes(version.toLowerCase());
  return nameText(written ? { ...o, version: "" } : o);
}

/** A file's "read" → "Police – Roxanne · No. 5973 · SBA" (songbook MY reads "My songs"). The read
 *  title is the file's own, brackets and all ("Leaves (Acoustic)"): its version is not added twice. */
export function readText(read) {
  const o = read && typeof read === "object" ? read : {};
  const bits = [readName(o)];
  if (o.code !== null && o.code !== undefined && o.code !== "") bits.push(`No. ${str(o.code)}`);
  const book = str(o.songbook);
  if (book) bits.push(own(SONGBOOK_NAME, book) ? SONGBOOK_NAME[book] : book);
  return bits.filter(Boolean).join(" · ");
}

/**
 * The check's summary line, e.g. "12 files · 10 songs, 4 new · 6 join songs you have ·
 * 1 exact copy · 1 replaces a file of the same name · 2 problems" (the zero counts left out,
 * "no problems" said).
 */
export function checkSummaryText(report) {
  const s = (report && typeof report.summary === "object" && report.summary) || {};
  const parts = [plural(count(s.files), "file")];
  if (isCount(s.songs)) parts.push(plural(s.songs, "song") + (count(s.new_songs) ? `, ${formatCount(s.new_songs)} new` : ""));
  const joins = count(s.joins);
  if (joins) parts.push(`${formatCount(joins)} ${joins === 1 ? "joins a song" : "join songs"} you have`);
  if (count(s.exact_copies)) parts.push(plural(s.exact_copies, "exact copy", "exact copies"));
  const replaces = count(s.replaces);
  if (replaces) parts.push(`${formatCount(replaces)} ${replaces === 1 ? "replaces a file" : "replace files"} of the same name`);
  parts.push(count(s.problems) ? plural(s.problems, "problem") : "no problems");
  return parts.join(" · ");
}

/** Why the report says nothing about songs: the song list is not grouped (phase 1) or absent. */
export function checkPhaseText(phase) {
  if (phase === 2) return "";
  if (phase === 1) {
    return "The song list is not grouped yet, so the check cannot say which songs the files join. "
      + "Let the build finish (or Rebuild), then check again.";
  }
  return "There is no song list yet, so the check cannot say which songs the files join.";
}

/**
 * One file of the report → { name, lines }: name "Audio · folder/name.mp3 + name.lrc"; lines
 * [{ text, kind }] in this order — "read" (how the name reads → how it shows, when the repairs
 * change it), "song" (joins …, or New song; new artist), "flag" (replaces …, exact copy of …),
 * "repair", "note". All text, from the report's own strings.
 */
export function checkFileLines(file) {
  const f = file && typeof file === "object" ? file : {};
  const folder = str(f.folder);
  const kind = own(KIND_NAME, f.kind) ? KIND_NAME[f.kind] : "";
  const path = `${folder ? `${folder}/` : ""}${str(f.name)}`;
  const lyrics = str(f.lyrics);
  const name = [kind, path + (lyrics ? ` + ${lyrics}` : "")].filter(Boolean).join(" · ");
  const lines = [];
  const read = readText(f.read);
  const shown = nameText(f.shown);
  const changed = shown && shown !== readName(f.read);
  if (read || changed) lines.push({ kind: "read", text: `Reads as ${read}${changed ? ` → shown as ${shown}` : ""}` });
  const song = [];
  if (f.song && typeof f.song === "object") {
    if (f.song.new === true) song.push("New song");
    else {
      const copies = isCount(f.song.copies) && f.song.copies > 0 ? ` (${plural(f.song.copies, "copy", "copies")})` : "";
      song.push(`Joins ${nameText(f.song)}${copies}`);
    }
  }
  if (f.artist_new === true) song.push(song.length ? "new artist" : "New artist");
  if (song.length) lines.push({ kind: "song", text: song.join(" · ") });
  const replaces = str(f.replaces);
  if (replaces) lines.push({ kind: "flag", text: `Replaces ${replaces} (the same file name)` });
  const copies = strings(f.exact_copy_of);
  if (copies.length) lines.push({ kind: "flag", text: `Exact copy of ${listText(copies)}` });
  for (const r of strings(f.repairs)) lines.push({ kind: "repair", text: `Repair: ${r}` });
  for (const n of strings(f.notes)) lines.push({ kind: "note", text: `Note: ${n}` });
  return { name, lines };
}

/** One problem of the report: "songs/x.wma: format not supported". */
export function checkProblemText(p) {
  const path = str(p && p.path), text = str(p && p.text);
  return path ? `${path}: ${text}` : text;
}

/** A refused check as a sentence (400 not a folder / .zip, 403 not this computer, 409 busy). */
export function checkErrorText(status, error) {
  const why = reason(error);
  if (status === 400) {
    return why ? `Couldn't check that path: ${why}.`
      : "Couldn't check that path: give the full path of a folder or a .zip on this computer.";
  }
  if (status === 403) return "Only the computer running Ka-Rae-oke can check files.";
  if (status === 409) return "Another check, a rebuild or a pack is running. Check again when it has finished.";
  if (status === 404) return "This server has no add-songs check yet.";
  return `Couldn't check: ${why || `HTTP ${status}`}.`;
}

/** A refused Pack my songs as a sentence (400 nothing to pack, 403, 409 busy). */
export function packErrorText(status, error) {
  const why = reason(error);
  if (status === 400) return why ? `Couldn't pack your songs: ${why}.` : "There are no songs in data/songs/ to pack.";
  if (status === 403) return "Only the computer running Ka-Rae-oke can pack your songs.";
  if (status === 409) return "A rebuild or a pack is running. Pack your songs when it has finished.";
  if (status === 404) return "This server cannot pack your songs yet.";
  return `Couldn't pack your songs: ${why || `HTTP ${status}`}.`;
}

/** A Date → "2026-11-29", by this computer's clock (the server's: Pack my songs runs here). */
export function localDate(d) {
  const t = d instanceof Date && Number.isFinite(d.getTime()) ? d : new Date();
  const two = (n) => String(n).padStart(2, "0");
  return `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())}`;
}

/** What Pack my songs will do, asked before it does it. */
export function packConfirmText(n, date) {
  return `Pack the ${plural(count(n), "song file")} in data/songs/ into one song pack, `
    + `data/song_packs/${date}-my-songs.zip, checked byte for byte. The originals then move to `
    + `data/.trash/${date}/ (empty it yourself later) and the song list is rebuilt. Favorites, `
    + "the queue and scores keep working: the songs keep their names. If any file cannot be "
    + "packed, nothing is written or moved.";
}

// status.pack names its files relative to the data folder (tools/pack.py my_songs): the pack(s) by
// file name ("2026-11-29-my-songs.zip", or "a.zip, b.zip"), the trash as ".trash/<date>/songs".
const inData = (p, folder) => (/^([/\\]|[A-Za-z]:)/.test(p) || p.startsWith("data/") ? p
  : `data/${folder && !p.includes("/") ? `${folder}/` : ""}${p}`);

/**
 * status.pack → { ok, text, reasons } for the result line, or null when there is none:
 * "Packed 42 songs into data/song_packs/2026-11-29-my-songs.zip. The original files are in
 * data/.trash/2026-11-29/songs — empty it once the pack plays." / "Couldn't pack your songs: …
 * Nothing was written or moved." with the reasons (at most REPORT_ROWS).
 */
export function packResultText(pack) {
  if (!pack || typeof pack !== "object") return null;
  if (pack.ok === true) {
    const name = str(pack.pack).split(",").map((n) => n.trim()).filter(Boolean).map((n) => inData(n, "song_packs")).join(", ");
    const songs = isCount(pack.songs) ? plural(pack.songs, "song") : "your songs";
    const trash = str(pack.trash) ? inData(str(pack.trash), "") : "";
    return {
      ok: true,
      text: `Packed ${songs}${name ? ` into ${name}` : ""}.`
        + (trash ? ` The original files are in ${trash} — empty it once the pack plays.` : ""),
      reasons: [],
    };
  }
  const why = reason(pack.error);
  const reasons = strings(pack.reasons);
  return {
    ok: false,
    // A refusal (it has reasons) wrote and moved nothing (C3) — said once, unless the error says it.
    text: `Couldn't pack your songs${why ? `: ${why}` : ""}.`
      + (reasons.length && !/\bnothing\b/i.test(why) ? " Nothing was written or moved." : ""),
    reasons: reasons.slice(0, REPORT_ROWS),
    more: Math.max(0, reasons.length - REPORT_ROWS),
  };
}

/**
 * POST /api/library/check {path}. Resolves the REPORT (200); rejects with an Error whose message is
 * a sentence for the screen (checkErrorText; an unreachable server or an unreadable answer too).
 */
export async function requestCheck(path, { fetchFn = defaultFetch } = {}) {
  let r;
  try {
    r = await fetchFn("/api/library/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: String(path) }),
    });
  } catch {
    throw new Error("Couldn't reach the server to check.");
  }
  let j = null;
  try { j = await r.json(); } catch { /* not JSON: the status says enough */ }
  if (r.status === 200) {
    if (j && j.ok === true && Array.isArray(j.files)) return j;
    throw new Error("The check's answer could not be read.");
  }
  throw new Error(checkErrorText(r.status, j && j.error));
}

/** POST /api/library/pack-my-songs. Resolves "started" (202); rejects with a sentence (packErrorText). */
export async function requestPackMySongs({ fetchFn = defaultFetch } = {}) {
  let r;
  try {
    r = await fetchFn("/api/library/pack-my-songs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
  } catch {
    throw new Error("Couldn't reach the server to pack your songs.");
  }
  if (r.status === 202) return "started";
  let j = null;
  try { j = await r.json(); } catch { /* not JSON: the status says enough */ }
  throw new Error(packErrorText(r.status, j && j.error));
}

/**
 * Wire Settings → Library and the gear's dot. Resolves the controller, or null when the page has
 * no Library section. Elements (by id): #settings-panel (its "open" class says Settings is open),
 * #btn-settings, and inside the section #lib-summary, #lib-changed, #lib-progress, #lib-error,
 * #lib-rebuild, #lib-notices (a <details>), #lib-notices-count, #lib-notices-list. The rebuilt
 * line (#lib-rebuilt) is made here, beside #lib-rebuild, the first time it shows.
 * Add songs (M8; each part is skipped when its elements are missing): #lib-add-local (shown on this
 * computer) and #lib-add-remote (the sentence shown elsewhere); the check — #lib-check-form,
 * #lib-check-path, #lib-check-run, #lib-check-status, #lib-check-report (filled here); Pack my
 * songs — #lib-pack-block, #lib-pack, the inline confirm #lib-pack-confirm with
 * #lib-pack-confirm-text, #lib-pack-go, #lib-pack-cancel, and #lib-pack-result.
 * @param {object} [o]
 * @param {Document} [o.doc]
 * @param {Function} [o.fetchFn]
 * @param {(fn: Function, ms: number) => any} [o.setTimer]
 * @param {(t: any) => void} [o.clearTimer]
 * @param {Function} [o.Observer]  MutationObserver (absent: Settings is checked on each poll only)
 * @param {() => void} [o.reload]  the Reload button's action (default location.reload())
 * @param {(opts: {title: string, text: string, okLabel: string}, openOpts: object) => Promise<boolean>} [o.confirm]
 *        asks before Pack my songs (overlays.confirm); without it the inline confirm asks
 * @param {() => Date} [o.now]     the clock the confirm's date comes from
 */
export function initLibrarySettings({
  doc = globalThis.document,
  fetchFn = defaultFetch,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (t) => clearTimeout(t),
  Observer = globalThis.MutationObserver,
  reload = () => globalThis.location.reload(),
  confirm = null,
  now = () => new Date(),
} = {}) {
  const $ = (id) => (doc && typeof doc.getElementById === "function" ? doc.getElementById(id) : null);
  const el = {
    panel: $("settings-panel"), gear: $("btn-settings"),
    summary: $("lib-summary"), changed: $("lib-changed"), progress: $("lib-progress"),
    error: $("lib-error"), rebuild: $("lib-rebuild"), notices: $("lib-notices"),
    noticesCount: $("lib-notices-count"), noticesList: $("lib-notices-list"),
    addLocal: $("lib-add-local"), addRemote: $("lib-add-remote"),
    checkForm: $("lib-check-form"), checkPath: $("lib-check-path"), checkRun: $("lib-check-run"),
    checkStatus: $("lib-check-status"), checkReport: $("lib-check-report"),
    packBlock: $("lib-pack-block"), pack: $("lib-pack"), packConfirm: $("lib-pack-confirm"),
    packConfirmText: $("lib-pack-confirm-text"), packGo: $("lib-pack-go"), packCancel: $("lib-pack-cancel"),
    packResult: $("lib-pack-result"),
  };
  if (!el.summary) return null;
  const gearTitle = el.gear ? el.gear.title : "";
  let status = null;
  let timer = null;
  let pending = null;
  let noticesFor = null;          // the "built" whose notices the list shows
  let wasOpen = false;
  let message = "";               // a refused rebuild: shown until the next press or build
  let startedHere = false;        // this page's Rebuild started the build that is running
  let rebuilt = false;            // …and it finished: "Song list rebuilt." + Reload
  let rebuiltLine = null;
  let checking = false;           // a check is out (one at a time)
  let packBusy = false;           // Pack my songs is asking or POSTing
  let packStartedHere = false;    // this page's Pack my songs started the pack that is running
  let packMessage = "";           // a refused Pack my songs: shown until the next press or build
  let packShown = null;           // what #lib-pack-result shows (re-drawn only when it changes)

  const isOpen = () => !!(el.panel && el.panel.classList && el.panel.classList.contains("open"));
  const show = (node, on) => { if (node) node.hidden = !on; };
  const focus = (node) => { if (node && typeof node.focus === "function") { try { node.focus(); } catch { /* not focusable */ } } };
  // A class on or off without touching the others (Settings search adds "filtered-out" to hints).
  const flag = (node, cls, on) => {
    if (node && node.classList && typeof node.classList.toggle === "function") node.classList.toggle(cls, !!on);
  };
  const isLocal = (s) => !!(s && s.ok === true && s.canRebuild === true);
  const mySongs = (s) => (isLocal(s) && isCount(s.my_songs) ? s.my_songs : 0);
  const make = (tag, className, text) => {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;       // names and paths are data: text, never markup
    return node;
  };

  function render() {
    const s = status;
    el.summary.textContent = summaryText(s);
    show(el.changed, !!(s && s.ok && s.exists && s.changed && !s.building));
    if (el.progress) el.progress.textContent = s && s.building ? progressText(s.progress) : "";
    show(el.progress, !!(s && s.building));
    const err = message || (s && s.error ? `The last rebuild failed: ${s.error}` : "");
    if (el.error) el.error.textContent = err;
    show(el.error, !!err);
    if (el.rebuild) {
      show(el.rebuild, !!(s && s.canRebuild === true));
      el.rebuild.disabled = !!(s && s.building);
    }
    if (rebuilt) show(rebuiltEl(), true);
    else show(rebuiltLine, false);
    const counts = s ? noticeCountText(s.problems, s.notes) : "";
    if (el.noticesCount) el.noticesCount.textContent = counts;
    show(el.notices, !!counts && !!(s && s.exists));
    if (el.gear) {
      const dot = showsDot(s);
      if (dot) el.gear.setAttribute("data-lib-changed", "");
      else el.gear.removeAttribute("data-lib-changed");
      el.gear.title = dot ? GEAR_CHANGED_TITLE : gearTitle;
    }
    renderAddSongs();
  }

  /** Add songs (M8): on this computer the steps, the check and Pack my songs; elsewhere a sentence. */
  function renderAddSongs() {
    const s = status;
    const local = isLocal(s);
    const building = !!(s && s.building);
    show(el.addLocal, local);
    show(el.addRemote, !!(s && s.ok === true) && !local);
    if (el.addRemote && !local) el.addRemote.textContent = NOT_HERE_TEXT;
    // Not disabled while a check is out: a focused button that turns disabled drops the focus
    // (the D-pad would start over at the top of Settings). `checking` guards a second press.
    if (el.checkRun) el.checkRun.disabled = building;
    const n = mySongs(s);
    show(el.packBlock, n > 0);
    if (el.pack) {
      el.pack.textContent = `📦 Pack my songs (${formatCount(n)})`;
      el.pack.disabled = building || packBusy;
    }
    if (n <= 0 || building) closeConfirm(false);
    renderPackResult();
  }

  /** #lib-pack-result: a refusal, the pack's progress (a pack started here), or status.pack. */
  function renderPackResult() {
    if (!el.packResult) return;
    const s = status;
    let line = null;
    if (packMessage) line = { ok: false, text: packMessage, reasons: [], more: 0 };
    else if (s && s.building && packStartedHere) line = { ok: true, text: progressText(s.progress) || PACKING_TEXT, reasons: [], more: 0 };
    else if (isLocal(s) && !(s && s.building)) line = packResultText(s.pack);
    const key = line ? JSON.stringify(line) : "";
    if (key === packShown) return;                         // unchanged: no re-announcement
    packShown = key;
    el.packResult.textContent = "";
    show(el.packResult, !!line);
    if (!line) return;
    flag(el.packResult, "warn", !line.ok);
    el.packResult.appendChild(make("div", "", line.text));
    if (line.reasons.length) {
      const ul = make("ul", "lib-pack-reasons");
      for (const r of line.reasons) ul.appendChild(make("li", "", r));
      if (line.more) ul.appendChild(make("li", "", `… and ${formatCount(line.more)} more`));
      el.packResult.appendChild(ul);
    }
  }

  /** The rebuilt line, made on first use and put after the Rebuild button (or the summary). */
  function rebuiltEl() {
    if (rebuiltLine) return rebuiltLine;
    const line = doc.createElement("div");
    line.id = "lib-rebuilt";
    line.className = "hint sub";
    line.setAttribute("role", "status");
    const text = doc.createElement("span");
    text.textContent = `${REBUILT_TEXT} `;
    const button = doc.createElement("button");
    button.type = "button";
    button.className = "reset-btn";
    button.textContent = RELOAD_LABEL;
    button.addEventListener("click", () => reload());
    line.appendChild(text);
    line.appendChild(button);
    const anchor = el.rebuild || el.summary;
    const parent = anchor.parentNode;
    if (parent && typeof parent.insertBefore === "function") parent.insertBefore(line, anchor.nextSibling);
    else if (parent && typeof parent.appendChild === "function") parent.appendChild(line);
    rebuiltLine = line;
    return line;
  }

  async function loadNotices() {
    if (!el.noticesList || !status || noticesFor === status.built) return;
    const built = status.built;
    const got = await fetchNotices({ fetchFn });
    if (!got) return;
    const rows = orderNotices(got.notices);
    el.noticesList.textContent = "";
    for (const n of rows) {
      const li = doc.createElement("li");
      li.textContent = noticeText(n);          // filenames are data: text, never markup
      if (n.level === "problem") li.className = "lib-problem";
      el.noticesList.appendChild(li);
    }
    if (got.total > rows.length) {
      const li = doc.createElement("li");
      li.textContent = `… and ${formatCount(got.total - rows.length)} more`;
      el.noticesList.appendChild(li);
    }
    noticesFor = built;
  }

  // ---------------------------------------------------------------- the add-songs check

  function setCheckStatus(text, warn) {
    if (!el.checkStatus) return;
    el.checkStatus.textContent = text;
    flag(el.checkStatus, "warn", warn);
    show(el.checkStatus, !!text);
  }

  function clearReport() {
    if (!el.checkReport) return;
    el.checkReport.textContent = "";
    show(el.checkReport, false);
  }

  /** The REPORT, as text: where, the summary, the phase note, one row per file, the problems. */
  function renderReport(report) {
    const box = el.checkReport;
    if (!box) return;
    box.textContent = "";
    if (typeof box.scrollTop === "number") box.scrollTop = 0;
    box.appendChild(make("div", "lib-check-source", `Checked ${str(report.source)}`));
    box.appendChild(make("div", "lib-check-summary", checkSummaryText(report)));
    const note = checkPhaseText(report.phase);
    if (note) box.appendChild(make("div", "lib-check-note", note));
    const files = report.files.filter((f) => f && typeof f === "object");
    if (files.length) {
      const ul = make("ul", "lib-check-files");
      for (const f of files.slice(0, REPORT_ROWS)) {
        const { name, lines } = checkFileLines(f);
        const li = make("li", "lib-check-file");
        li.appendChild(make("div", "lib-check-name", name));
        for (const l of lines) li.appendChild(make("div", `lib-check-${l.kind}`, l.text));
        ul.appendChild(li);
      }
      if (files.length > REPORT_ROWS) ul.appendChild(make("li", "lib-check-more", `… and ${formatCount(files.length - REPORT_ROWS)} more`));
      box.appendChild(ul);
    }
    const problems = Array.isArray(report.problems) ? report.problems.filter((p) => p && typeof p === "object") : [];
    if (problems.length) {
      box.appendChild(make("div", "lib-check-head", plural(problems.length, "problem")));
      const ul = make("ul", "lib-check-problems");
      for (const p of problems.slice(0, REPORT_ROWS)) ul.appendChild(make("li", "lib-problem", checkProblemText(p)));
      if (problems.length > REPORT_ROWS) ul.appendChild(make("li", "", `… and ${formatCount(problems.length - REPORT_ROWS)} more`));
      box.appendChild(ul);
    }
    show(box, true);
  }

  async function runCheck(ev) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    if (checking || !el.checkPath || (el.checkRun && el.checkRun.disabled)) return;   // one at a time; none while building
    const path = String(el.checkPath.value || "").trim();
    clearReport();
    if (!path) { setCheckStatus(CHECK_EMPTY_TEXT, true); return; }
    checking = true;
    renderAddSongs();
    setCheckStatus(`Checking ${path}… A big folder takes a few seconds.`, false);
    try {
      const report = await requestCheck(path, { fetchFn });
      setCheckStatus("", false);
      renderReport(report);
    } catch (e) {
      setCheckStatus(String((e && e.message) || e), true);
    } finally {
      checking = false;
      renderAddSongs();
    }
  }

  /** ↑ / ↓ / Page Up / Page Down scroll the focused report; at its top or bottom the key goes on
   *  to the key router (spatial navigation), which only acts on keys nobody prevented. */
  function scrollReport(e) {
    const box = el.checkReport;
    if (!box || !e || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.target && e.target !== box) return;                    // the region itself has the focus
    const down = e.key === "ArrowDown" || e.key === "PageDown";
    const up = e.key === "ArrowUp" || e.key === "PageUp";
    if (!down && !up) return;
    const view = Number(box.clientHeight) || 0;
    const max = Math.max(0, (Number(box.scrollHeight) || 0) - view);
    const at = Number(box.scrollTop) || 0;
    if ((down && at >= max - 1) || (up && at <= 0)) return;     // the edge: the D-pad moves on
    const step = e.key.startsWith("Page") ? Math.max(24, Math.round(view * 0.9)) : Math.max(24, Math.round(view / 4));
    box.scrollTop = Math.max(0, Math.min(max, at + (down ? step : -step)));
    e.preventDefault();
  }

  // ---------------------------------------------------------------- Pack my songs

  function closeConfirm(focusBack) {
    if (!el.packConfirm || el.packConfirm.hidden) return;
    show(el.packConfirm, false);
    if (focusBack) focus(el.pack);
  }

  async function pressPack() {
    if (!el.pack || el.pack.disabled || packBusy) return;
    const n = mySongs(status);
    if (n <= 0) return;
    packMessage = "";                                      // a new question: the old refusal goes
    renderPackResult();
    const text = packConfirmText(n, localDate(now()));
    if (typeof confirm === "function") {
      packBusy = true;
      let ok = false;
      try { ok = await confirm({ title: PACK_CONFIRM_TITLE, text, okLabel: PACK_OK_LABEL }, { opener: el.pack }); }
      catch { ok = false; }
      finally { packBusy = false; }
      if (ok) await startPack();
      else renderAddSongs();
      return;
    }
    if (!el.packConfirm || !el.packGo) return;            // never pack without asking
    if (el.packConfirmText) el.packConfirmText.textContent = text;
    show(el.packConfirm, true);
    focus(el.packCancel || el.packGo);                     // Cancel first, as every confirm here
  }

  async function startPack() {
    if (packBusy) return;
    packBusy = true;
    packMessage = "";
    rebuilt = false;
    closeConfirm(false);
    if (el.pack) el.pack.disabled = true;
    try {
      if ((await requestPackMySongs({ fetchFn })) === "started") packStartedHere = true;
    } catch (e) {
      packMessage = String((e && e.message) || e);
    } finally {
      packBusy = false;
    }
    await refresh();
    // Focus goes to the line that now says what happens (the button is disabled while it runs, and
    // a disabled button drops the focus); from there the D-pad moves on as from any control.
    focus(el.packResult && !el.packResult.hidden ? el.packResult : el.pack);
  }

  function schedule() {
    if (timer !== null) clearTimer(timer);
    timer = null;
    const ms = nextPollMs(status, isOpen());
    if (ms !== null) timer = setTimer(() => { timer = null; refresh(); }, ms);
  }

  function refresh() {
    if (pending) return pending;
    pending = (async () => {
      try {
        const was = status;
        status = await fetchStatus({ fetchFn });
        if (was && status && was.building && !status.building) { message = ""; packMessage = ""; }
        if ((startedHere || packStartedHere) && status && status.ok === true && !status.building) {
          // A pack started here is a pack then a rebuild: "rebuilt" only when the pack worked too.
          rebuilt = status.phase === 2 && !status.error
            && (!packStartedHere || !!(status.pack && status.pack.ok === true));
          startedHere = false;
          packStartedHere = false;
        }
        render();
        if (el.notices && el.notices.open && isOpen()) await loadNotices();
      } catch (e) {
        console.error("Settings → Library:", e);   // a display problem must not stop the polling
      }
    })().finally(() => { pending = null; schedule(); });
    return pending;
  }

  if (el.rebuild) {
    el.rebuild.addEventListener("click", async () => {
      if (el.rebuild.disabled) return;
      el.rebuild.disabled = true;
      message = "";
      rebuilt = false;
      try {
        if ((await requestRebuild({ fetchFn })) === "started") startedHere = true;
      } catch (e) {
        message = `Couldn't rebuild: ${(e && e.message) || e}`;
      }
      await refresh();
    });
  }
  if (el.notices) {
    el.notices.addEventListener("toggle", () => { if (el.notices.open) loadNotices(); });
  }
  if (el.checkForm) el.checkForm.addEventListener("submit", runCheck);
  if (el.checkReport) el.checkReport.addEventListener("keydown", scrollReport);
  if (el.pack) el.pack.addEventListener("click", pressPack);
  if (el.packGo) el.packGo.addEventListener("click", startPack);
  if (el.packCancel) el.packCancel.addEventListener("click", () => closeConfirm(true));
  if (el.panel && typeof Observer === "function") {
    new Observer(() => {
      const open = isOpen();
      if (open === wasOpen) return;
      wasOpen = open;
      if (open) refresh();
      else { closeConfirm(false); schedule(); }   // a closed panel keeps no question open
    }).observe(el.panel, { attributes: true, attributeFilter: ["class"] });
  }

  const ready = refresh();          // once at app start: the gear's dot
  return {
    ready,
    refresh,
    status: () => status,
    stop() { if (timer !== null) clearTimer(timer); timer = null; },
  };
}
