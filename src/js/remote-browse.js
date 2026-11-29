/*
 * remote-browse.js — the pure half of the phone's Search sub-tabs, All · Artists (Rae, 2026-11-28:
 * "the remote app -> search, this should also have All / Artists tab").
 *
 * The grouping is the TV's own: library-browse.js has no imports and no DOM, so the phone builds
 * the artist index, one artist's songs and the typed artist filter with exactly the functions the
 * TV's Artists tab uses (§5.37) — the same artists, the same counts, "(Unknown artist)" last.
 * What lives here is only the phone's view of them: the index cached per catalogue array (built on
 * the first visit to Artists, never before — most phones never open it), the "← Artists" row that
 * heads one artist's songs, and where the artist list lands when that row brings it back.
 *
 * Song packs M7 ("The phone remote groups songs the same way"): when the compact list carries the
 * songs (a grouped catalogue), the phone lists SONGS as the TV does — the library song-groups.js
 * buildGroups() makes, searched with its searchGroups(), its artists counted in songs
 * (groupArtistIndex / groupsByArtist) — and the song sheet lists a song's copies (createSongSheet).
 * The pieces here are the phone's: what a song row and a copy line say, the close tier mapped to
 * songs, and which copy the sheet names to the host. Without the songs (phase 1, an older server)
 * every function here takes the records as before and the phone behaves exactly as it did.
 *
 * Pure: no DOM, no clock. Storage only through the createChosenCopies() a caller hands in. The
 * sub-tab is view state and is never persisted, as on the TV.
 */
import { buildArtistIndex, songsByArtist, filterArtists, UNKNOWN_ARTIST, UNKNOWN_ARTIST_LABEL } from "./library-browse.js";
import { groupArtistIndex, groupsByArtist, searchGroups } from "./song-groups.js";

/** The Search tab's sub-tabs, in order. */
export const SEARCH_TABS = Object.freeze(["all", "artists"]);

/**
 * The key of the "← Artists" row. Never an artistKey: those are folded names (control characters
 * collapse to spaces, so none starts with U+0000) or UNKNOWN_ARTIST, which is a different string.
 */
export const BACK_KEY = "\u0000back";

/** Pure: the sub-tab a value names — "artists", else "all". */
export function searchTabOf(v) {
  return v === "artists" ? "artists" : "all";
}

/** Pure: "1 song", "1,234 songs" (the TV's artist-row wording). */
export function songCountLabel(n) {
  const k = Math.max(0, Number(n) || 0);
  return `${k.toLocaleString()} song${k === 1 ? "" : "s"}`;
}

/** Pure: is this item the "← Artists" row? */
export function isBackRow(item) {
  return !!item && item.key === BACK_KEY;
}

/** Pure: the row of artist `key` in a list of artist items, else -1. */
export function artistRowIndex(items, key) {
  if (!Array.isArray(items) || key == null) return -1;
  for (let i = 0; i < items.length; i++) if (items[i] && items[i].key === key) return i;
  return -1;
}

/** Is `source` a library (song-groups.js buildGroups() output) rather than a record array? */
function isLibrary(source) {
  return !!source && !Array.isArray(source) && typeof source === "object" && Array.isArray(source.groups);
}

/**
 * The phone's artist browser over a catalogue: a record array (as before M7), or — when the compact
 * list carries the songs — the library buildGroups() made of it, whose artists are counted in songs
 * (song-groups.js groupArtistIndex / groupsByArtist: the TV's Artists tab since M7). The index is
 * built on first use and rebuilt only when a DIFFERENT array or library is passed (a new
 * songbook), never per keystroke.
 */
export function createArtistBrowse() {
  let index = null;
  let indexFor = null;

  function artistIndex(source) {
    const src = isLibrary(source) || Array.isArray(source) ? source : [];
    if (!index || indexFor !== src) {
      index = isLibrary(src) ? groupArtistIndex(src) : buildArtistIndex(src);
      indexFor = src;
    }
    return index;
  }

  return {
    /** The whole artist index of `source` (cached). */
    index: artistIndex,
    /** Is the index for `source` already built (the next call costs nothing)? */
    ready(source) {
      return !!index && indexFor === (isLibrary(source) || Array.isArray(source) ? source : null);
    },
    /** The artist list, narrowed by `filter`: every typed word must occur in the folded name. */
    artists(source, filter = "") {
      return filterArtists(artistIndex(source), String(filter ?? ""));
    },
    /**
     * One artist's songs by title (then number; for a library: then version), headed by the
     * "← Artists" row, which carries the index's spelling of the name and the count:
     * `{ name, count, rows: [back, ...songs] }` — songs are records, or groups for a library.
     * An artist the songbook no longer has → no songs and an empty name (the row says only the count).
     */
    artistSongs(source, key) {
      const own = isLibrary(source) ? groupsByArtist(source, key) : songsByArtist(Array.isArray(source) ? source : [], key);
      const entry = artistIndex(source).find((a) => a.key === key);
      const name = entry ? entry.name : (key === UNKNOWN_ARTIST && own.length ? UNKNOWN_ARTIST_LABEL : "");
      return { name, count: own.length, rows: [{ key: BACK_KEY, name, count: own.length }, ...own] };
    },
  };
}

// ---------------------------------------------------------------------------------------------
// Songs with their copies (M7)
// ---------------------------------------------------------------------------------------------

/**
 * The browser storage key of the copies the phone chose last (song-groups.js createChosenCopies):
 * its own, not the TV's CHOSEN_KEY — a phone's copy keys (kind|source|code|name|artist) never match
 * the TV's filenames, and a /remote opened on the TV's own browser must not crowd the TV's list.
 */
export const REMOTE_CHOSEN_KEY = "karaeoke.remote.chosen-copies.v1";

/** "Also sung by" lists at most this many songs (the plan's sheet: a few, not a second search). */
export const ALSO_SUNG_MAX = 8;

/** A copy's format as the sheet names it. */
export const FORMAT_LABEL = Object.freeze({ midi: "MIDI", audio: "Audio", video: "Video" });

/**
 * How many digits a songbook prints its numbers with: as its filenames do (the real library's
 * SBA and SBB files are "05973 - …", SBC's "000400 - …"; MIDI's are not padded).
 */
export const NUMBER_DIGITS = Object.freeze({ SBA: 5, SBB: 5, SBC: 6 });

/**
 * A songbook as a copy line names it ("Songbook A" …, "My songs" for your own; an
 * unlisted tag as itself) — the TV sheet's table (ui/song-sheet.js SONGBOOK_NAME), so both screens
 * print the same line.
 */
export const SONGBOOK_NAME = Object.freeze({ MY: "My songs", SBA: "Songbook A", SBB: "Songbook B", SBC: "Songbook C" });

/** Pure: is this list item a song (a group of buildGroups) rather than a record? */
export function isGroup(item) {
  return !!item && typeof item === "object" && Array.isArray(item.copies);
}

/**
 * Pure: a list item as a song row `{ group, hint }` — a group, or a searchGroups() match (which
 * carries a hint) — else null (a record: a number-tier copy, a record in no song, a YouTube result;
 * a record has a `kind`, a match never does).
 */
export function songRowOf(item) {
  if (isGroup(item)) return { group: item, hint: "" };
  if (item && typeof item === "object" && item.kind === undefined && isGroup(item.group)) {
    return { group: item.group, hint: typeof item.hint === "string" ? item.hint : "" };
  }
  return null;
}

/** Pure: "1 copy", "7 copies". */
export function copyCountLabel(n) {
  const k = Math.max(0, Number(n) || 0);
  return `${k.toLocaleString()} cop${k === 1 ? "y" : "ies"}`;
}

/** Pure: a copy's format — "MIDI", "Audio" or "Video" ("" for a kind the phone does not know). */
export function copyFormat(record) {
  return (record && FORMAT_LABEL[record.kind]) || "";
}

/**
 * Pure: a copy's songbook and number as its filename spells them — "SBA 05973", "MIDI 1686",
 * "SBC 000400"; the songbook alone when it has no number ("My songs"), the number alone when it
 * has no songbook, "" for neither. Songbook "MY" prints as "My songs" (M8). The plan's sheet mockup
 * shows these (Rae approved them for the copies list, though song rows print no numbers since 24 Nov).
 */
export function copyNumber(record) {
  if (!record || typeof record !== "object") return "";
  const source = typeof record.source === "string" ? record.source : "";
  const code = record.code === "" || record.code == null ? "" : String(record.code);
  const digits = NUMBER_DIGITS[source];
  const num = digits && /^\d+$/.test(code) ? code.padStart(digits, "0") : code;
  const book = Object.prototype.hasOwnProperty.call(SONGBOOK_NAME, source) ? SONGBOOK_NAME[source] : source;
  return [book, num].filter(Boolean).join(" ");
}

/**
 * Pure: what a song row says — `{ title, version, artist, copies, hint }`: the song's title, its
 * version tag, its artist line, "N copies" when it has 2 or more ("" for one) and the keyword hint
 * ("from Frozen"; "" for a direct match).
 */
export function songRowText(group, hint = "") {
  const n = group && Array.isArray(group.copies) ? group.copies.length : 0;
  return {
    title: (group && group.title) || "",
    version: (group && group.version) || "",
    artist: (group && group.artist) || "",
    copies: n >= 2 ? copyCountLabel(n) : "",
    hint: typeof hint === "string" ? hint : "",
  };
}

/** Pure: token-AND over the records' `_search` haystacks (Catalog.search's rule), in their order. */
export function searchRecords(records, query, limit = Infinity) {
  const q = String(query ?? "").trim().toLowerCase();
  if (!q || !Array.isArray(records)) return [];
  const tokens = q.split(/\s+/).filter(Boolean);
  const out = [];
  for (const r of records) {
    const hay = r && typeof r._search === "string" ? r._search : "";
    if (tokens.every((t) => hay.includes(t))) { out.push(r); if (out.length >= limit) break; }
  }
  return out;
}

/**
 * Pure: a typed (not digits-only) search in songs mode — the songs of searchGroups() (direct
 * matches, then keyword matches with their hint), then the records in no song (`loose`, matched as
 * Catalog.search matches) — at most `limit` rows. `total` is how many there were before the cut.
 * @returns {{rows: Array<object>, total: number}}  rows: searchGroups matches, then records
 */
export function searchSongRows(library, loose, query, limit = Infinity) {
  const groups = library && Array.isArray(library.groups) ? library.groups : [];
  const songs = searchGroups(groups, query);
  const extra = searchRecords(loose, query);
  const all = extra.length ? [...songs, ...extra] : songs;
  return { rows: all.length > limit ? all.slice(0, limit) : all, total: all.length };
}

/**
 * Pure: the record indexes (row i) a list of rows covers — every copy of a song row, a record's
 * own — so the close tier can skip them.
 */
export function rowRecordIndexes(rows) {
  const out = [];
  for (const item of Array.isArray(rows) ? rows : []) {
    const song = songRowOf(item);
    if (song) { for (const c of song.group.copies) if (Number.isInteger(c.i)) out.push(c.i); }
    else if (item && Number.isInteger(item.i)) out.push(item.i);
  }
  return out;
}

/**
 * Pure: the close tier (records, best first, from the search worker) as list items: each record's
 * song once, in the order its first copy came (a record in no song stands for itself), skipping
 * the songs and records `shown` (the exact tier's rows) already lists; at most `max`.
 */
export function closeSongRows(records, shown = [], max = Infinity) {
  const seen = new Set();
  for (const item of Array.isArray(shown) ? shown : []) {
    const song = songRowOf(item);
    seen.add(song ? song.group : item);
  }
  const out = [];
  for (const r of Array.isArray(records) ? records : []) {
    if (!r || typeof r !== "object") continue;
    const item = isGroup(r.group) ? r.group : r;
    if (seen.has(item)) continue;
    seen.add(item);
    out.push(item);
    if (out.length >= max) break;
  }
  return out;
}

/**
 * Pure: what one copy line of the sheet says — `{ format, number, artist }`: its format, its
 * songbook and number, and the artist as its filename writes it when that differs from the song's
 * artist line, case aside ("" when it is the same) — the TV sheet's rule (ui/song-sheet.js
 * copyFacts), so both screens show the same lines. (The phone has no copy lengths: the compact
 * rows carry none.)
 */
export function copyLineText(record, group) {
  const own = record && typeof record.artistName === "string" ? record.artistName.trim() : "";
  const song = group && typeof group.artist === "string" ? group.artist.trim() : "";
  return {
    format: copyFormat(record),
    number: copyNumber(record),
    artist: own && own.toLowerCase() !== song.toLowerCase() ? own : "",
  };
}

/**
 * Pure: the songs the sheet links to — `{ versions, also }`: the song's other versions
 * (library.versionsOf: the plain song first) and the same title by other artists
 * (library.alsoSungBy, at most ALSO_SUNG_MAX). [] each without a library or for a record.
 */
export function relatedSongs(library, group) {
  if (!library || !isGroup(group)) return { versions: [], also: [] };
  const versions = typeof library.versionsOf === "function" ? library.versionsOf(group) : [];
  const also = typeof library.alsoSungBy === "function" ? library.alsoSungBy(group) : [];
  return { versions, also: also.slice(0, ALSO_SUNG_MAX) };
}

/**
 * The song sheet's state (pure): which song it shows, its copies in the order the sheet lists them
 * and which copy is selected — the one Reserve / Play next / Play now name to the host.
 *   open(item)  item: a song (a group or a search match) → its copies as `chosen.rank(group)`, the
 *               copy that plays first here selected; a record of a song (a number-tier row: every
 *               number dials that exact copy) → its song, with THAT copy selected; a record in no
 *               song (phase 1, YouTube) → itself alone. Returns the state.
 *   select(r)   moves the selection to copy r (a copy of the open song; anything else is ignored).
 *   act()       the selected copy, to name to the host; if the guest moved the selection and it is
 *               not already the copy that plays first here, it is remembered with chosen.choose()
 *               — so it plays first next time (plan: "the copy you last chose plays first").
 *   state       { group, copies, selected, moved } (group null for a record in no song)
 * @param {{chosen: {pick: Function, rank: Function, choose: Function}}} o  createChosenCopies()
 */
export function createSongSheet({ chosen }) {
  let state = { group: null, copies: [], selected: null, moved: false };
  return {
    get state() { return state; },
    open(item) {
      const song = songRowOf(item);
      if (song) {
        const copies = chosen.rank(song.group);
        state = { group: song.group, copies, selected: copies[0] || null, moved: false };
      } else if (item && typeof item === "object" && isGroup(item.group) && item.group.copies.includes(item)) {
        state = { group: item.group, copies: chosen.rank(item.group), selected: item, moved: false };
      } else {
        state = { group: null, copies: item && typeof item === "object" ? [item] : [], selected: item || null, moved: false };
      }
      return state;
    },
    select(record) {
      if (!record || record === state.selected || !state.copies.includes(record)) return state;
      state = { ...state, selected: record, moved: true };
      return state;
    },
    act() {
      const { group, selected, moved } = state;
      if (selected && group && moved && selected !== chosen.pick(group)) chosen.choose(selected);
      return selected;
    },
  };
}

/**
 * Pure: the command naming a song to the host — a library copy by its compact row (ref { i, code }:
 * the host checks the code, then falls back to the code + songbook), a YouTube result by its video
 * id. With songs (M7) the record is the copy the sheet selected, so the host plays THAT copy.
 */
export function songCommand(type, s) {
  if (s.kind === "youtube") return { type, kind: "youtube", videoId: s.videoId || "", name: s.name || "", artist: s.artistName || "" };
  return { type, ref: { i: s.i, code: s.code }, source: s.source || "", name: s.name || "", artist: s.artistName || "", kind: s.kind };
}
