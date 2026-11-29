/*
 * compact-catalog.js — the phone's catalogue: GET /api/catalog/compact decoded into song records
 * that catalog.js `adopt()` can index (M7, plan §5.13).
 *
 * Contract written by the orchestrator; the exports, names and signatures are the contract.
 *
 * The body (tools/serve.py `_compact_rows`, M1): { v: 1, rev?, sources: [...], kinds: ["midi","video",
 * "audio"], langs: [...], cols: ["code","name","artist","source","kind","lang"], rows: [[code, name,
 * artist, sourceIdx, kindIdx, langIdx], …] }. Row i is the HOST's catalog.songs[i] (same order), which
 * is why a phone can name a song to the host as ref { i, code } (the host checks the code).
 *
 * Song packs M7 ("The phone remote groups songs the same way"): a grouped (phase 2) catalogue's body
 * also carries its songs (tools/serve.py `_compact_songs`): song_cols: ["title","artist","version",
 * "show","family","artists","featured","keywords","copies"], songs: [[title, artist, version, show,
 * family, [artistIdx…], [featuredIdx…], [keyword…], [row…]], …], artists: [[key, name], …]. A song's
 * copies are ROW indexes, ranked (the first plays first); its artist indexes index `artists`. The
 * server leaves out songs with no row, so these are the host's songs in the host's order. A phase-1
 * body has none of the three keys; decodeCompactSongs() then gives null and the phone lists records.
 *
 * The body also carries "songbooks": the library's songbook list ({tag, name, digits?} rows, in the
 * number search's order), the same list song-catalog.json holds under "songbooks"."books"; the key is
 * absent for an older catalogue.
 *
 * Pure apart from loadCompact's fetch. ~124k rows decode in one pass with no per-row allocation
 * beyond the record itself (the dictionaries are looked up, never copied).
 */

/**
 * rows → [{ i, code, name, artistName, source, kind, langName, type: "", id: `c:${i}`, _search }]
 *   source = sources[row[3]] ?? "" (an unknown index → ""); kind = kinds[row[4]] ?? "midi";
 *   langName = langs[row[5]] ?? "".
 *   _search is built EXACTLY as catalog.js builds it for a loaded record (read catalog.js: the same
 *   fields, order, separator and lower-casing — today title, artist, language, code, and the songbook
 *   when non-empty), so a phone search for "opm", "sba" or a number matches as on the host.
 * Returns null when the body is not an object, v !== 1, or rows/sources/kinds/langs are not arrays.
 * A malformed row (not an array) is KEPT as an empty record (code "", name "", artistName "") with its
 * index, so row i always stays song i — the host's index. The UI shows its own placeholder for "".
 *
 * A dictionary index counts only when it is an integer inside its array and names a string (an
 * index such as "length" or 1.5 is "unknown"). `code` keeps the type the row gives it (a number, as
 * song-catalog.json stores it, or a string); anything else becomes "". Names that are not strings are
 * stringified, as the server does.
 */
export function decodeCompact(body) {
  if (!body || typeof body !== "object" || Array.isArray(body) || body.v !== 1) return null;
  const { rows, sources, kinds, langs } = body;
  if (!Array.isArray(rows) || !Array.isArray(sources) || !Array.isArray(kinds) || !Array.isArray(langs)) return null;
  const out = new Array(rows.length);
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    let code = "", name = "", artistName = "", source = "", kind = "midi", langName = "";
    if (Array.isArray(r)) {
      code = codeOf(r[0]);
      name = textOf(r[1]);
      artistName = textOf(r[2]);
      source = pick(sources, r[3], "");
      kind = pick(kinds, r[4], "midi");
      langName = pick(langs, r[5], "");
    }
    // The haystack catalog.js tag() builds: title, artist, language, code, then the songbook.
    const _search = (`${name} ${artistName} ${langName} ${code ?? ""}` + (source ? ` ${source}` : "")).toLowerCase();
    out[i] = { i, code, name, artistName, source, kind, langName, type: "", id: `c:${i}`, _search };
  }
  return out;
}

/** The columns of a compact song (M7), in the order tools/serve.py `_COMPACT_SONG_COLS` sends them. */
export const SONG_COLS = Object.freeze(["title", "artist", "version", "show", "family", "artists", "featured",
  "keywords", "copies"]);

const SONG_TEXT = ["title", "artist", "version", "show", "family"];

/**
 * The songs part of a compact body (M7) → { songs, artists }, the input of song-groups.js
 * buildGroups({ songs, artists, recordOf: (i) => records[i] }) over decodeCompact()'s records — or
 * null when the body has no songs part (a phase-1 catalogue, a server from before M7) or it is
 * malformed. Never throws.
 *   songs:   [{ title, artist, version, show, family, artists, featured, keywords, copies }], in the
 *            body's order; copies are ROW indexes (= record i), ranked: the first plays first.
 *            (No `key`: the compact list does not carry the grouping key — nothing on the phone
 *            needs it; buildGroups reads it as "".)
 *   artists: [{ key, name, spellings: [] }], one per position of body.artists, so the songs'
 *            artist indexes stay valid (the phone matches artist names only: no spellings).
 * Columns are found by NAME in song_cols, so a server may add or reorder columns; a known column it
 * does not send reads as its default ("" or []) — except "copies": a body without it → null.
 * null too when body is not an object, v !== 1, or songs / song_cols / artists is not an array.
 * A malformed entry is skipped or defaulted, never fatal: a song that is not an array is skipped;
 * a text field that is not a string reads as "" (a number as its String); artists / featured /
 * copies keep only the integers >= 0, keywords only the non-empty strings (a non-array → []). An
 * artist that is not an array reads as { key: "", name: "" } (it keeps its position). A song left
 * with no copy, or whose copies resolve to no record, is dropped later by buildGroups.
 * @param {object} body  the parsed GET /api/catalog/compact body
 * @returns {{songs: object[], artists: Array<{key: string, name: string, spellings: string[]}>}|null}
 */
export function decodeCompactSongs(body) {
  if (!body || typeof body !== "object" || Array.isArray(body) || body.v !== 1) return null;
  const { songs, song_cols: cols, artists } = body;
  if (!Array.isArray(songs) || !Array.isArray(cols) || !Array.isArray(artists)) return null;
  const at = (name) => cols.indexOf(name);
  const copiesAt = at("copies");
  if (copiesAt < 0) return null;
  const textAt = SONG_TEXT.map(at);
  const artistsAt = at("artists"), featuredAt = at("featured"), keywordsAt = at("keywords");
  const out = [];
  for (const r of songs) {
    if (!Array.isArray(r)) continue;
    const s = {};
    for (let k = 0; k < SONG_TEXT.length; k++) s[SONG_TEXT[k]] = textAt[k] < 0 ? "" : songText(r[textAt[k]]);
    s.artists = artistsAt < 0 ? [] : indexes(r[artistsAt]);
    s.featured = featuredAt < 0 ? [] : indexes(r[featuredAt]);
    s.keywords = keywordsAt < 0 ? [] : words(r[keywordsAt]);
    s.copies = indexes(r[copiesAt]);
    out.push(s);
  }
  const artistRows = new Array(artists.length);
  for (let k = 0; k < artists.length; k++) {
    const a = artists[k];
    artistRows[k] = Array.isArray(a)
      ? { key: songText(a[0]), name: songText(a[1]), spellings: [] }
      : { key: "", name: "", spellings: [] };
  }
  return { songs: out, artists: artistRows };
}

/**
 * fetch(url) → JSON → decodeCompact. Returns { songs, rev, grouping, songbooks } (rev = body.rev ??
 * the ETag header ?? null; songbooks = body.songbooks when it is an array, else null; grouping =
 * decodeCompactSongs(body): { songs, artists } of a grouped catalogue, else null — M7) or null on any failure (network, non-2xx, bad JSON, decode null). Never throws.
 * A malformed songs part alone is not a failure: grouping is null and the records still load.
 * The browser's HTTP cache does the ETag revalidation (the server sends Cache-Control: no-cache
 * and an ETag, so a returning phone gets a 304 and the cached body, transparently).
 * @param {string} [url]
 * @param {Function} [fetchImpl]
 */
export async function loadCompact(url = "/api/catalog/compact", fetchImpl = globalThis.fetch) {
  try {
    if (typeof fetchImpl !== "function") return null;
    const res = await fetchImpl(url);
    if (!res || !res.ok) return null;
    const body = await res.json();
    const songs = decodeCompact(body);
    if (!songs) return null;
    let etag = null;
    try { etag = res.headers && typeof res.headers.get === "function" ? res.headers.get("ETag") : null; } catch (_) { etag = null; }
    return { songs, rev: body.rev ?? etag ?? null, grouping: decodeCompactSongs(body),
      songbooks: Array.isArray(body.songbooks) ? body.songbooks : null };
  } catch (_) {
    return null;
  }
}

function pick(dict, idx, fallback) {
  return Number.isInteger(idx) && idx >= 0 && idx < dict.length && typeof dict[idx] === "string" ? dict[idx] : fallback;
}

function codeOf(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : "";
  return typeof v === "string" ? v : "";
}

function textOf(v) {
  return v == null ? "" : (typeof v === "string" ? v : String(v));
}

// A song's text: the server sends strings; a number reads as its String, anything else as "".
function songText(v) {
  return typeof v === "string" ? v : (typeof v === "number" && Number.isFinite(v) ? String(v) : "");
}

const isIndex = (n) => Number.isInteger(n) && n >= 0;
const isWord = (w) => typeof w === "string" && w !== "";

// The list as it came when every entry fits (the server's case: no copy), else the entries that do.
function indexes(v) {
  if (!Array.isArray(v)) return [];
  return v.every(isIndex) ? v : v.filter(isIndex);
}

function words(v) {
  if (!Array.isArray(v)) return [];
  return v.every(isWord) ? v : v.filter(isWord);
}
