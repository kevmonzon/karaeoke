/*
 * catalog.js — loads the song library and provides search/lookup.
 *
 * The library is data/song-catalog.json (tools/song_catalog.py, served at /song-catalog.json;
 * song packs M5): one record per entry of its "files", in that order —
 *   { code, name, artistName, langName, source, kind, type, filename, file, lyrics?, rev,
 *     lyricsRev?, song, id, _search, length_s?, lyric_lines?, health?, flags? }
 * where `file` / `lyrics` are "song/<filename>" (served by GET /song/<filename>), `song` indexes
 * catalog.groups (null until the server's second phase has grouped the songs), and
 * `id = `${kind}:${normName(filename)}`` — a stable identity that survives renumbering and moves
 * between packs, and never clobbers a song of another kind.
 * `source` is the songbook the file came from (one of SOURCES), "MY" for an untagged file of
 * data/songs/ (it stays "MY" in the pack Pack my songs makes of them), or "".
 */

import { buildGroups } from "./song-groups.js";

// Above this many matches, skip the relevance sort and return in catalog order — keeps a
// broad single-word query (thousands of hits) snappy per keystroke. Narrow (multi-token)
// queries — the ones ranking actually helps — are well under this.
const SEARCH_RANK_CAP = 2000;

/** The songbooks a record's `source` can name: tools/song_files.py SONGBOOK_TAGS, in the order a
 *  number search lists them (library-view.js searchTiers, the phone's tiers): "MY" — your own songs,
 *  the untagged files of data/songs/ and the packs Pack my songs makes (M8) — first, then SBA,
 *  SBB, SBC, MIDI. (A song's copies are ranked by song_catalog's PLAYS FIRST order, not
 *  this one.) */
export const SOURCES = ["MY", "SBA", "SBB", "SBC", "MIDI"];

/** A typed dial number → the form `String(song.code)` takes: digits only, leading zeros
 *  dropped ("00123" → "123", "000" → "0", "12a" → "12", "" → ""). */
export function normalizeCode(text) {
  const digits = String(text ?? "").replace(/\D/g, "");
  return digits.replace(/^0+(?=\d)/, "");
}

/** Pure: true when `text`, trimmed, is one or more ASCII digits (/^\d+$/). "" and mixed text → false.
 *  (Moved here from ui/numpad.js when the number pad was removed: number keys and search still use it.) */
export function digitsOnly(text) {
  return /^\d+$/.test(String(text ?? "").trim());   // \d without the u flag is ASCII 0–9 only
}

/** Relevance score for a matched song (higher = better). Title hits weigh more than artist;
 *  exact / prefix / whole-query-in-title get bonuses; shorter titles win ties. */
export function scoreMatch(song, q, tokens) {
  const name = (song.name || "").toLowerCase();
  const artist = (song.artistName || "").toLowerCase();
  let sc = 0;
  if (name === q) sc += 100;                 // exact title
  else if (name.startsWith(q)) sc += 40;     // title starts with the whole query
  else if (name.includes(q)) sc += 20;       // whole query somewhere in the title
  if (name.startsWith(tokens[0])) sc += 10;  // title starts with the first word
  for (const t of tokens) {
    if (name.includes(t)) sc += 4;           // each word in the title
    else if (artist.includes(t)) sc += 2;    // …or the artist
  }
  return sc - name.length * 0.002;           // tie-break: prefer tighter titles
}

export class Catalog {
  constructor() {
    this.songs = [];
    this.byCode = new Map(); // code → first matching record (numeric search / Enter)
    this.byId = new Map();   // id (`${kind}:${normName(filename)}`, youtube:…) → record
    this.bySourceCode = new Map(); // `${source}:${code}` → every record, catalogue order
    this._byCodeAll = new Map();   // code → every record of every source, catalogue order
    this._codeIndexPending = false; // adopt(…, {deferCodeIndex}) left the three code maps unbuilt
    this.groups = null;      // song-catalog.json "songs" as loaded (null before its phase 2)
    this.artists = null;     // song-catalog.json "artists" (null before its phase 2)
    this.sources = null;     // song-catalog.json "sources" (the packs and data/songs/)
    this.phase = null;       // song-catalog.json "phase": 1 (files only) or 2 (grouped)
    /** M7: buildGroups() over this.songs (song-groups.js) — the songs with their copies, ranked —
     *  or null before phase 2. Each record of a song carries `record.group`. */
    this.library = null;
  }

  /**
   * Load the song catalog document (song packs M5) and index it. Required: a failed fetch throws
   * (a 404 — the server has not built it yet — as an Error with `status` 404). One record per
   * usable entry of doc.files, in order (see fileRecord); the first record keeps an id that two
   * records share (a valid document never has two). Keeps the document's groups, artists, sources
   * and phase, and (phase 2) builds `library` — the songs with their copies (song-groups.js, M7).
   * @returns total number of songs loaded.
   */
  async load(url = "/song-catalog.json") {
    const res = await fetch(url);
    if (!res.ok) {
      const err = new Error(`Could not load ${url}: ${res.status}`);
      err.status = res.status;
      throw err;
    }
    const doc = await res.json();
    if (!doc || typeof doc !== "object" || !Array.isArray(doc.files)) {
      throw new Error(`${url} is not a song catalog`);
    }

    this.songs = [];
    this.byCode.clear();
    this.byId.clear();
    this._clearCodeIndex();
    this._codeIndexPending = false;
    const recordAt = new Map();   // index in doc.files → its record (an unusable entry has none)
    for (let fi = 0; fi < doc.files.length; fi++) {
      const s = fileRecord(doc.files[fi]);
      if (!s) continue;
      recordAt.set(fi, s);
      if (this.byId.has(s.id)) {
        let n = 2;
        while (this.byId.has(`${s.id}#${n}`)) n++;
        s.id = `${s.id}#${n}`;
      }
      this.byId.set(s.id, s);
      this._indexCode(s);
      this.songs.push(s);
    }
    this.groups = doc.songs ?? null;
    this.artists = doc.artists ?? null;
    this.sources = doc.sources;
    this.phase = doc.phase ?? null;
    this.library = Array.isArray(doc.songs)
      ? buildGroups({ songs: doc.songs, artists: Array.isArray(doc.artists) ? doc.artists : [],
        recordOf: (fi) => recordAt.get(fi) })
      : null;
    return this.songs.length;
  }

  /**
   * Replace the song list with records prepared elsewhere and rebuild every index.
   * A record that already has an `id` and a `_search` haystack is taken as it is — its id
   * may be a file-path disambiguation that re-tagging would undo. Any other record is
   * tagged by tag() (its own `kind`, else "midi"; id `${kind}:${code}`, by file path for a blank
   * or repeated code — the phone's records arrive tagged). The first record keeps an id
   * that two pre-tagged records share. @returns the number of songs.
   *
   * `deferCodeIndex: true` (the phone, M7) leaves byCode / bySourceCode / the every-code map
   * unbuilt — about 3/4 of adopt()'s time on a 124k-song catalogue — until the first get() or
   * lookupCode(), or an explicit ensureCodeIndex() (the phone schedules one right after its first
   * paint). Default: built at once, as before.
   */
  adopt(songs, { deferCodeIndex = false } = {}) {
    this.songs = Array.isArray(songs) ? songs.filter((s) => s && typeof s === "object") : [];
    this.library = null;     // M7: the caller (the phone) builds the songs for these records itself
    this.byCode.clear();
    this.byId.clear();
    this._clearCodeIndex();
    for (const s of this.songs) {
      if (s.id && typeof s._search === "string") {
        if (!this.byId.has(s.id)) this.byId.set(s.id, s);
      } else {
        tag(s, s.kind || "midi");
        if (this.byId.has(s.id)) s.id = `${s.kind}:${s.file || s.name}`;
        this.byId.set(s.id, s);
      }
      if (!deferCodeIndex) this._indexCode(s);
    }
    this._codeIndexPending = !!deferCodeIndex;
    return this.songs.length;
  }

  /** Build the code maps now if adopt() deferred them (a no-op otherwise). */
  ensureCodeIndex() {
    if (!this._codeIndexPending) return;
    this._codeIndexPending = false;
    for (const s of this.songs) this._indexCode(s);
  }

  /**
   * Every song dialled by `code`, in catalogue order. `source` "all" (the default, also
   * null) spans every songbook and kind; any other value keeps only that `source` ("" =
   * records with none). `code` is compared as a string, unnormalised — pass a typed
   * number through normalizeCode() first. Returns a fresh array ([] when nothing matches).
   */
  lookupCode(code, source = "all") {
    this.ensureCodeIndex();
    const key = String(code ?? "");
    if (!key) return [];
    const hits = (source == null || source === "all")
      ? this._byCodeAll.get(key)
      : this.bySourceCode.get(`${source}:${key}`);
    return hits ? hits.slice() : [];
  }

  _clearCodeIndex() {
    this.bySourceCode.clear();
    this._byCodeAll.clear();
  }

  /** Add one record to byCode (first wins, as before) and the two every-record code maps. */
  _indexCode(s) {
    // Blank codes (untitled drop-in videos) aren't dialable — keep them out of byCode.
    const codeKey = String(s.code);
    if (codeKey && !this.byCode.has(codeKey)) this.byCode.set(codeKey, s);
    if (s.code === "" || s.code == null) return;
    pushTo(this._byCodeAll, codeKey, s);
    pushTo(this.bySourceCode, `${s.source || ""}:${codeKey}`, s);
  }

  /** Look up by dial code (first match; MIDI wins on a collision). */
  get(code) { this.ensureCodeIndex(); return this.byCode.get(String(code)); }

  /** Look up by stable id (`${kind}:${normName(filename)}`, youtube:<videoId>) — unambiguous
   *  across kinds. An id the catalogue does not have (an old saved one) → undefined. */
  getById(id) { return this.byId.get(String(id)); }

  /**
   * Register a record (a live YouTube search result or a persisted YouTube favorite/recent)
   * so getById() resolves it, WITHOUT adding it to the browse list (this.songs) — YouTube
   * songs aren't part of the local library, they only appear while searching / in
   * favorites / recent / queue. Idempotent. Returns the record.
   */
  addExternal(record) {
    if (record && record.id) this.byId.set(record.id, record);
    return record;
  }

  /**
   * Search the library. A **pure number** is a dial-code prefix (unchanged). Anything else
   * is **token-AND**: the query is split into words and a song matches when EVERY word appears
   * somewhere in its title / artist / language / code — so a query can span fields and word
   * order doesn't matter ("beer itchyworms" → "Beer" by "The Itchyworms"; "itchy beer" too).
   * Matches are then relevance-ranked (title hits > artist, exact/prefix > contains). The list
   * UI is virtualized, so the default cap is high; callers wanting the top hit pass `limit = 1`.
   */
  search(query, limit = 100000) {
    const q = query.trim().toLowerCase();
    if (!q) return this.songs.slice(0, limit);

    // Pure numeric → dial-code prefix (fast path, first matches win).
    if (/^\d+$/.test(q)) {
      const out = [];
      for (const s of this.songs) {
        if (String(s.code).startsWith(q)) { out.push(s); if (out.length >= limit) break; }
      }
      return out;
    }

    // Token-AND substring across the precomputed haystack.
    const tokens = q.split(/\s+/).filter(Boolean);
    const matches = [];
    for (const s of this.songs) {
      const hay = s._search || "";
      let ok = true;
      for (let i = 0; i < tokens.length; i++) {
        if (!hay.includes(tokens[i])) { ok = false; break; }
      }
      if (ok) matches.push(s);
    }

    // Relevance-rank the matched subset (cheap; skipped for very broad result sets to stay snappy).
    if (matches.length > 1 && matches.length <= SEARCH_RANK_CAP) {
      matches.sort((a, b) => scoreMatch(b, q, tokens) - scoreMatch(a, q, tokens));
    }
    return matches.length > limit ? matches.slice(0, limit) : matches;
  }

  /** Build a fetchable URL for a song's local file (paths may contain spaces). With the file's
   *  `rev`, "?rev=…" too: the Cache Storage key then changes when the file does. */
  static fileUrl(song) {
    if (!song || !song.file) return null;
    return pathUrl(song.file) + revQuery(song.rev);
  }

  /** Build a fetchable URL for an AUDIO song's lyric sidecar (null if none), "?rev=…" with its
   *  `lyricsRev`. */
  static lyricsUrl(song) {
    if (!song || !song.lyrics) return null;
    return pathUrl(song.lyrics) + revQuery(song.lyricsRev);
  }

  /**
   * Build a transient catalog record from a YouTube search item
   * `{videoId, title, channelTitle}`. YouTube songs carry no dial `code` and no local
   * `file` — identity is the `videoId` (`id = "youtube:<videoId>"`). Pure + testable.
   * Returns null for an item without a videoId.
   */
  static makeYoutubeRecord(item) {
    const videoId = item && item.videoId;
    if (!videoId) return null;
    return {
      kind: "youtube",
      id: `youtube:${videoId}`,
      code: "",
      videoId,
      name: item.title || "(untitled)",
      artistName: item.channelTitle || "",
      langName: "YouTube",
      type: "YOUTUBE",
    };
  }
}

/** Tag a raw catalog record with its kind + stable id (returns the same object).
 *  A blank code (an untitled drop-in video) can't identify the record, so we key the
 *  id on the file path instead — otherwise every code-less video collapses to the
 *  same id and they clobber each other in the list / queue / session. */
function tag(song, kind) {
  song.kind = kind;
  song.source = song.source || "";
  const key = (song.code === "" || song.code == null) ? (song.file || song.name) : song.code;
  song.id = `${kind}:${key}`;
  song._search = searchText(song);
  return song;
}

/** Precomputed lowercased haystack (title + artist + lang + code + source) for token search —
 *  built once at load so a keystroke over 60k+ songs doesn't re-lowercase every field.
 *  A record with no source gets exactly the haystack it had before the field existed. */
function searchText(song) {
  return (`${song.name || ""} ${song.artistName || ""} ${song.langName || ""} ${song.code ?? ""}`
    + (song.source ? ` ${song.source}` : "")).toLowerCase();
}

/** The record types, by kind. */
const KIND_TYPE = { midi: "MIDI", video: "VIDEO", audio: "AUDIO" };

/** Facts a song pack's manifest can add to a file (tools/song_catalog.py), kept when present. */
const FACTS = ["length_s", "lyric_lines", "health", "flags"];

/** Control characters: Unicode category Cc (C0, DEL, C1). */
const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/g;

/**
 * A filename as ids use it — tools/song_files.py norm_name(): control characters (category Cc,
 * U+0000–001F and U+007F–009F) removed FIRST, then Unicode NFC. In that order because a control
 * character between a letter and its combining accent would otherwise block the composition.
 * Never used to fetch a file — only to compare and to build ids.
 */
export function normName(s) {
  return String(s ?? "").replace(CONTROL_CHARS, "").normalize("NFC");
}

/**
 * One entry of song-catalog.json "files" → a catalog record, or null when it is not usable: not
 * an object, a kind other than midi / video / audio, or no filename. tools/serve.py
 * _compact_song_rows() skips exactly the same entries, so the phone's row i stays song i.
 * Text fields are read as the compact list reads them (a non-string source / langName → "").
 */
function fileRecord(f) {
  if (!f || typeof f !== "object" || Array.isArray(f)) return null;
  const kind = f.kind;
  if (!Object.prototype.hasOwnProperty.call(KIND_TYPE, kind) || typeof f.filename !== "string" || !f.filename) {
    return null;
  }
  const rec = {
    code: f.code ?? "",
    name: f.name == null ? "" : String(f.name),
    artistName: f.artistName == null ? "" : String(f.artistName),
    langName: typeof f.langName === "string" ? f.langName : "",
    source: typeof f.source === "string" ? f.source : "",
    kind,
    type: KIND_TYPE[kind],
    filename: f.filename,
    file: "song/" + f.filename,
  };
  if (f.lyrics) rec.lyrics = "song/" + f.lyrics;
  rec.rev = f.rev;
  if (f.lyrics_rev != null) rec.lyricsRev = f.lyrics_rev;
  rec.song = f.song ?? null;
  for (const k of FACTS) if (f[k] !== undefined) rec[k] = f[k];
  rec.id = `${kind}:${normName(f.filename)}`;
  rec._search = searchText(rec);
  return rec;
}

/** "/" + each path segment percent-encoded. */
function pathUrl(path) {
  return "/" + path.split("/").map(encodeURIComponent).join("/");
}

/** "?rev=<rev>" when there is a rev, else "". */
function revQuery(rev) {
  return rev == null || rev === "" ? "" : "?rev=" + encodeURIComponent(rev);
}

/** Append `value` to the array stored under `key`, creating it on first use. */
function pushTo(map, key, value) {
  const list = map.get(key);
  if (list) list.push(value);
  else map.set(key, [value]);
}

/**
 * Resolve a STORED reference back to a song.
 *
 * The current format is a stable id ("midi:<filename>" / "audio:<filename>" /
 * "youtube:<videoId>"); sessions written before ids existed stored a bare numeric code, which
 * means a MIDI code. Shared by the session, favorites and the YouTube pointer cache so the
 * back-compat rule has exactly one implementation. An id the catalogue does not have — one saved
 * before song packs ("midi:5", "video:videos/<file>"), or a song since removed — gives undefined,
 * and every caller drops it.
 */
export function resolveSongRef(catalog, ref) {
  if (!catalog) return undefined;
  return (typeof ref === "string" && ref.includes(":")) ? catalog.getById(ref) : catalog.get(ref);
}

/**
 * The saved refs a save must keep: each string or number in `stored` that does not resolve in
 * `catalog` now and is not already in `writing`. Without this, the first save after the song
 * packs change would erase every favourite, queued and recent song saved under an old id, and a
 * later carry-over would find nothing. The same goes for a song whose file is gone and for a list
 * that has not loaded yet. Kept refs stay hidden: only resolving songs are shown. A stored ref
 * that does resolve but is not being written was removed by the user, so it goes.
 * @param {object|null} catalog
 * @param {unknown} stored  what storage holds now (anything; only an array counts)
 * @param {Array<string|number>} [writing]  the refs the save is about to write
 * @returns {Array<string|number>}
 */
export function keptRefs(catalog, stored, writing = []) {
  if (!Array.isArray(stored)) return [];
  const seen = new Set(writing.map(String));
  const out = [];
  for (const ref of stored) {
    if (typeof ref !== "string" && typeof ref !== "number") continue;
    const key = String(ref);
    if (key === "" || seen.has(key)) continue;
    seen.add(key);
    if (!resolveSongRef(catalog, ref)) out.push(ref);
  }
  return out;
}


/** waitForSongList's defaults: ask every 2 s, give up after 2 minutes. */
export const SONG_LIST_POLL_MS = 2000;
export const SONG_LIST_WAIT_MS = 120000;

/**
 * Wait for the server's first build of the song list (it builds data/song-catalog.json on its
 * first start; until then GET /song-catalog.json is a 404). Asks GET /api/library/status every
 * `everyMs` and resolves true once it says the list exists, false when no build is running (so
 * none will write it) or after `limitMs`. An unreadable status is asked again. Never throws.
 * @param {object} [o]
 * @param {Function} [o.fetchFn]
 * @param {(ms: number) => Promise<void>} [o.sleep]
 * @param {() => number} [o.now]  milliseconds
 */
export async function waitForSongList({
  fetchFn = (...a) => globalThis.fetch(...a),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  now = () => Date.now(),
  everyMs = SONG_LIST_POLL_MS,
  limitMs = SONG_LIST_WAIT_MS,
} = {}) {
  const deadline = now() + limitMs;
  for (;;) {
    await sleep(everyMs);
    try {
      const r = await fetchFn("/api/library/status", { cache: "no-store" });
      const j = r && r.ok ? await r.json() : null;
      if (j && j.ok === true) {
        if (j.exists === true) return true;
        if (!j.building) return false;
      }
    } catch { /* not answered this time: ask again */ }
    if (now() >= deadline) return false;
  }
}
