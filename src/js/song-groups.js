/*
 * song-groups.js — songs with their copies (song packs M7, plan "Copies and versions").
 *
 * CONTRACT written by the orchestrator (Elaina), implemented here; both lanes code against it and
 * must not change the exports, names or signatures. Shared by the TV (Catalog.load builds
 * `catalog.library` from song-catalog.json) and the phone (compact-catalog.js decodes the same
 * songs from /api/catalog/compact). Pure: no DOM, no fetch; storage only through
 * createChosenCopies (store.js jsonStore, failure-tolerant).
 *
 * A song (a "group") is one entry of song-catalog.json "songs": the copies of one song and version
 * (MIDI, audio and video files alike). Its copies arrive ranked by the PLAYS FIRST rule
 * (tools/song_catalog.py ranked_copies: copies[0] plays first); this browser's last choice can
 * move one copy ahead of them (createChosenCopies). Queue, favourites, scores and play counts stay
 * per copy — every action names a copy (a record), never a group — and every copy's number still
 * dials that exact copy (Catalog.lookupCode, unchanged).
 *
 * A group:
 *   { i, key, family, title, version, show, artist, artists: [int], featured: [int],
 *     keywords: [string], copies: [record], _shown: string, _hay: string, _kw: string }
 *   i         its position in `groups` (the document's order: the reviewed Songs-sheet order)
 *   key       the grouping key (song-catalog.json); family = the key without the version
 *   artist    the shown artist line ("Idina Menzel & Kristen Bell"); artists / featured index
 *             library.artists
 *   copies    the group's records, ranked (copies[0] plays first); never empty
 *   _shown    lower-cased text the song's row shows: title, version, artist line
 *   _hay      lower-cased text a query is matched against: _shown, then every copy's own record
 *             haystack (its parsed title with its brackets, artist, language, code, songbook)
 *   _kw       lower-cased keywords joined by "\n" (a token never spans two keywords)
 * Each copy's record gets `record.group = <its group>` (a record in no group keeps none: the
 * caller lists it on its own, as before M7).
 */
import { jsonStore } from "./store.js";
import { normName, scoreMatch } from "./catalog.js";
import { UNKNOWN_ARTIST, UNKNOWN_ARTIST_LABEL } from "./library-browse.js";

/** localStorage key of the copies this browser chose last (the store's APP_PREFIX is "karaeoke."). */
export const CHOSEN_KEY = "karaeoke.chosen-copies.v1";
/** How many choices are remembered (most recent first; the oldest drop off). */
export const CHOSEN_MAX = 2000;
/** Above this many matches a tier is returned in groups order, unsorted (as Catalog.search). */
export const GROUP_RANK_CAP = 2000;

const COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const compare = COLLATOR.compare;

const text = (v) => (typeof v === "string" ? v : v == null ? "" : String(v));
const ints = (v) => (Array.isArray(v) ? v.filter((n) => Number.isInteger(n) && n >= 0) : []);

/**
 * The songs of a catalog, with their copies resolved to records.
 *
 * @param {object} o
 * @param {Array<object>} o.songs   song-catalog.json "songs" (or the phone's decoded songs): each
 *   { key, family, title, version, show, artist, artists, featured, keywords, copies } where
 *   copies are refs that recordOf resolves, ranked (the first plays first). Missing text fields
 *   read as "", missing lists as [].
 * @param {Array<object>} [o.artists]  song-catalog.json "artists": [{ key, name, spellings }]
 * @param {(ref: number) => object|undefined} o.recordOf  a copy ref → its record (undefined: skipped)
 * @returns {{
 *   groups: object[],
 *   artists: Array<{key: string, name: string, spellings: string[]}>,
 *   versionsOf(group: object): object[],
 *   alsoSungBy(group: object): object[],
 * }}
 *   groups: one per song with at least one resolvable copy, in the given order (`i` renumbered
 *   to stay the position in this array). A ref that does not resolve, or a record already taken
 *   by an earlier song, is skipped. Sets record.group on every copy.
 *   versionsOf(g): the other songs of g's family (the same artist and title, another version):
 *   the plain song first, then by version (collator). [] when there are none.
 *   alsoSungBy(g): songs with g's title (the family's part after "/") by other artists (another
 *   family), by artist line (collator), then version. [] when there are none.
 */
export function buildGroups({ songs, artists = [], recordOf }) {
  const list = Array.isArray(songs) ? songs : [];
  const groups = [];
  const taken = new Set();
  for (const s of list) {
    if (!s || typeof s !== "object") continue;
    const copies = [];
    for (const ref of Array.isArray(s.copies) ? s.copies : []) {
      const rec = typeof recordOf === "function" ? recordOf(ref) : undefined;
      if (!rec || typeof rec !== "object" || taken.has(rec)) continue;
      taken.add(rec);
      copies.push(rec);
    }
    if (!copies.length) continue;
    const g = {
      i: groups.length,
      key: text(s.key), family: text(s.family),
      title: text(s.title), version: text(s.version), show: text(s.show), artist: text(s.artist),
      artists: ints(s.artists), featured: ints(s.featured),
      keywords: (Array.isArray(s.keywords) ? s.keywords : []).map(text).filter(Boolean),
      copies,
      _shown: "", _hay: "", _kw: "",
    };
    g._shown = `${g.title} ${g.version} ${g.artist}`.toLowerCase();
    let hay = g._shown;
    for (const c of copies) hay += " " + (typeof c._search === "string" ? c._search : "");
    g._hay = hay;
    g._kw = g.keywords.join("\n").toLowerCase();
    for (const c of copies) c.group = g;
    groups.push(g);
  }

  const artistRows = (Array.isArray(artists) ? artists : []).map((a) => ({
    key: text(a && a.key), name: text(a && a.name),
    spellings: Array.isArray(a && a.spellings) ? a.spellings.map(text) : [],
  }));

  let byFamily = null;
  let byTitle = null;
  const titleKey = (g) => { const at = g.family.indexOf("/"); return at < 0 ? g.family : g.family.slice(at + 1); };
  function index() {
    if (byFamily) return;
    byFamily = new Map();
    byTitle = new Map();
    for (const g of groups) {
      if (g.family) push(byFamily, g.family, g);
      const t = titleKey(g);
      if (t) push(byTitle, t, g);
    }
  }

  return {
    groups,
    artists: artistRows,
    versionsOf(group) {
      if (!group || !group.family) return [];
      index();
      return (byFamily.get(group.family) || []).filter((g) => g !== group)
        .sort((a, b) => (a.version === "" ? 0 : 1) - (b.version === "" ? 0 : 1) || compare(a.version, b.version) || a.i - b.i);
    },
    alsoSungBy(group) {
      if (!group) return [];
      const t = titleKey(group);
      if (!t) return [];
      index();
      return (byTitle.get(t) || []).filter((g) => g.family !== group.family)
        .sort((a, b) => compare(a.artist, b.artist) || compare(a.version, b.version) || a.i - b.i);
    },
  };
}

function push(map, key, value) {
  const l = map.get(key);
  if (l) l.push(value);
  else map.set(key, [value]);
}

// ---------------------------------------------------------------------------------------------
// The copy this browser chose last
// ---------------------------------------------------------------------------------------------

/**
 * A copy that would not play gives way to the song's next copy (Rae, 2026-11-30 — §5.60): the one
 * after `failed` in `copies` (the song sheet's order), wrapping round, skipping every copy already
 * tried for this song. Pure. Null when none is left — then the queue moves on as before.
 * @param {object[]} copies   the song's copies, ranked as the sheet shows them (libraryView.songInfo)
 * @param {object} failed     the copy that failed
 * @param {Set<string>} tried the ids of the copies already tried (failed included)
 * @returns {object|null}
 */
export function nextCopy(copies, failed, tried) {
  if (!Array.isArray(copies) || !copies.length) return null;
  const seen = tried instanceof Set ? tried : new Set();
  const at = copies.indexOf(failed);
  for (let step = 1; step <= copies.length; step++) {
    const c = copies[((at < 0 ? -1 : at) + step) % copies.length];
    if (c && c !== failed && typeof c.id === "string" && !seen.has(c.id)) return c;
  }
  return null;
}

/**
 * What a remembered choice is keyed by: on the TV a record's filename (its id,
 * `${kind}:${normName(filename)}`, stable across rebuilds and pack moves); on the phone, whose
 * records carry no filename, `${kind}|${source}|${code}|${name}|${artistName}` (the parsed
 * filename fields, also stable across rebuilds). Never the group key, which can shift.
 */
export function copyKey(record) {
  if (!record || typeof record !== "object") return "";
  let k = keyMemo.get(record);
  if (k !== undefined) return k;
  if (typeof record.filename === "string" && record.filename) {
    k = `${record.kind || "midi"}:${normName(record.filename)}`;
  } else {
    k = [record.kind || "midi", text(record.source), text(record.code), text(record.name),
      text(record.artistName)].join("|");
  }
  keyMemo.set(record, k);
  return k;
}
// copyKey per record, computed once: a list picks every song's copy (normName on ~99,000
// filenames costs ~80 ms cold). Records never change their name fields after a load; a reload
// makes new records, so a stale entry cannot be read.
const keyMemo = new WeakMap();

/**
 * The copies this browser chose last, one per song: the copy you last chose plays first next
 * time (plan: "The app remembers, in your browser, the filename of the copy you last chose").
 * Stored as copy keys, most recent first, at most `max`; a corrupt or missing value reads as none.
 *
 * @param {object} [o]
 * @param {Storage} [o.storage]  default localStorage (store.js)
 * @param {string} [o.key]
 * @param {number} [o.max]
 * @returns {{
 *   pick(group: object): object,
 *   rank(group: object): object[],
 *   choose(record: object): void,
 *   isChosen(record: object): boolean,
 *   readonly size: number,
 * }}
 *   pick(g): the copy of g that plays first here — the most recently chosen of its copies, else
 *   g.copies[0]. (A group-less record passed as g → undefined.)
 *   rank(g): pick(g), then g's other copies in their order (a new array).
 *   choose(r): remember r as the chosen copy of its song: r's key goes first, the keys of r's
 *   group's other copies are dropped (one choice per song), the list is cut to `max`, and it is
 *   written at once. A record with no group is remembered on its own key alone.
 *   isChosen(r): r's key is remembered.
 */
export function createChosenCopies({ storage, key = CHOSEN_KEY, max = CHOSEN_MAX } = {}) {
  const store = jsonStore(key, [], storage);
  const raw = store.read();
  let keys = (Array.isArray(raw) ? raw : []).filter((k) => typeof k === "string" && k);
  keys = [...new Set(keys)].slice(0, max);
  let rankOf = new Map(keys.map((k, n) => [k, n]));

  function pick(group) {
    if (!group || !Array.isArray(group.copies) || !group.copies.length) return undefined;
    let best = group.copies[0];
    let bestRank = Infinity;
    if (rankOf.size) {
      for (const c of group.copies) {
        const n = rankOf.get(copyKey(c));
        if (n !== undefined && n < bestRank) { best = c; bestRank = n; }
      }
    }
    return best;
  }

  return {
    pick,
    rank(group) {
      const first = pick(group);
      if (!first) return [];
      return [first, ...group.copies.filter((c) => c !== first)];
    },
    choose(record) {
      const k = copyKey(record);
      if (!k) return;
      const drop = new Set([k]);
      const g = record.group;
      if (g && Array.isArray(g.copies)) for (const c of g.copies) drop.add(copyKey(c));
      keys = [k, ...keys.filter((x) => !drop.has(x))].slice(0, max);
      rankOf = new Map(keys.map((x, n) => [x, n]));
      store.write(keys);
    },
    isChosen(record) { return rankOf.has(copyKey(record)); },
    get size() { return keys.length; },
  };
}

// ---------------------------------------------------------------------------------------------
// Search
// ---------------------------------------------------------------------------------------------

/**
 * The hint a keyword match shows on its row: "from <show>" when the keyword is the song's show
 * (compared case-insensitively), else the keyword as it is ("Taylor's Version", "OPM").
 */
export function keywordHint(group, keyword) {
  const kw = text(keyword);
  if (!kw) return "";
  if (group && group.show && group.show.toLowerCase() === kw.toLowerCase()) return `from ${kw}`;
  return kw;
}

/**
 * Text search over songs (plan: "Search finds keywords too"). The query is lower-cased and split
 * into words; a song matches when EVERY word occurs in its _hay or its keywords. A DIRECT match
 * has every word in what its row shows (_shown: title, version, artist line); the others matched
 * through a keyword or a copy's own text (a bracket in its filename, its songbook, a spelling).
 * Direct matches come first, then the others; within each, ranked by Catalog's scoreMatch over
 * the song's title and artist line when the tier has at most GROUP_RANK_CAP songs (else in groups
 * order). Ties keep groups order.
 * A non-direct match carries `hint`: keywordHint() of the first keyword (in the song's keyword
 * order) holding a word the row does not show, so the row can say why it is there ("from
 * Frozen"); "" when no keyword holds one (it matched a copy's songbook or spelling). A direct
 * match's hint is "". Keywords come from the same filenames as the copies' own text, so most of
 * them are in _hay too: the hint is judged against _shown, never against _hay.
 * An empty query → []. A digits-only query is matched like any text (it finds dial numbers in the
 * copies' haystacks); the lists that dial numbers use Catalog.lookupCode for copies instead.
 *
 * @param {object[]} groups  buildGroups().groups
 * @param {string} query
 * @param {{limit?: number}} [o]
 * @returns {Array<{group: object, hint: string}>}
 */
export function searchGroups(groups, query, { limit = Infinity } = {}) {
  const q = text(query).trim().toLowerCase();
  if (!q || !Array.isArray(groups)) return [];
  const tokens = q.split(/\s+/).filter(Boolean);
  const direct = [];
  const viaKeyword = [];
  next: for (const g of groups) {
    if (!g) continue;
    let missing = null;                 // the words the row does not show
    for (const t of tokens) {
      if (g._shown.includes(t)) continue;
      if (!g._hay.includes(t) && !g._kw.includes(t)) continue next;
      (missing || (missing = [])).push(t);
    }
    if (!missing) { direct.push({ group: g, hint: "" }); continue; }
    let hint = "";
    for (const kw of g.keywords) {
      const low = kw.toLowerCase();
      if (missing.some((t) => low.includes(t))) { hint = keywordHint(g, kw); break; }
    }
    viaKeyword.push({ group: g, hint });
  }
  const ranked = (tier) => {
    if (tier.length < 2 || tier.length > GROUP_RANK_CAP) return tier;
    const score = new Map(tier.map((m) => [m, scoreMatch({ name: m.group.title, artistName: m.group.artist }, q, tokens)]));
    return tier.map((m, n) => [m, n]).sort((a, b) => (score.get(b[0]) - score.get(a[0])) || (a[1] - b[1])).map((x) => x[0]);
  };
  const out = [...ranked(direct), ...ranked(viaKeyword)];
  return out.length > limit ? out.slice(0, limit) : out;
}

// ---------------------------------------------------------------------------------------------
// Artists, counted in songs
// ---------------------------------------------------------------------------------------------

/**
 * The Artists tab's list, counted in songs, not files (plan: "The Artists tab counts songs").
 * One row per artist of `library.artists` credited as a main or featured artist on at least one
 * song: { key, name, count, spellings }, sorted by name (collator), then key. Songs with no main
 * and no featured artist are counted in one last row { key: UNKNOWN_ARTIST, name:
 * UNKNOWN_ARTIST_LABEL, count, spellings: [] } (library-browse.js, as before M7).
 * The rows have the shape library-browse buildArtistIndex() gives, so filterArtists() and the
 * artist rows of library-ui work on them unchanged.
 * @param {{groups: object[], artists: object[]}} library  buildGroups() output
 */
export function groupArtistIndex(library) {
  const groups = library && Array.isArray(library.groups) ? library.groups : [];
  const artists = library && Array.isArray(library.artists) ? library.artists : [];
  const counts = new Map();
  let unknown = 0;
  for (const g of groups) {
    const credited = new Set([...g.artists, ...g.featured].filter((a) => a < artists.length));
    if (!credited.size) { unknown++; continue; }
    for (const a of credited) counts.set(a, (counts.get(a) || 0) + 1);
  }
  const out = [];
  for (const [a, count] of counts) {
    const row = artists[a];
    out.push({ key: row.key, name: row.name, count, spellings: row.spellings.slice() });
  }
  out.sort((x, y) => compare(x.name, y.name) || (x.key < y.key ? -1 : x.key > y.key ? 1 : 0));
  if (unknown) out.push({ key: UNKNOWN_ARTIST, name: UNKNOWN_ARTIST_LABEL, count: unknown, spellings: [] });
  return out;
}

/**
 * One artist's songs: the groups crediting the artist whose key is `key` (main or featured), or
 * for UNKNOWN_ARTIST the songs with neither; sorted by title (collator), then version, then groups
 * order. [] for a key no artist has.
 * @param {{groups: object[], artists: object[]}} library
 * @param {string} key
 * @returns {object[]} groups
 */
export function groupsByArtist(library, key) {
  const groups = library && Array.isArray(library.groups) ? library.groups : [];
  const artists = library && Array.isArray(library.artists) ? library.artists : [];
  let hits;
  if (key === UNKNOWN_ARTIST) {
    hits = groups.filter((g) => ![...g.artists, ...g.featured].some((a) => a < artists.length));
  } else {
    const want = new Set();
    artists.forEach((a, n) => { if (a.key === key) want.add(n); });
    if (!want.size) return [];
    hits = groups.filter((g) => g.artists.some((a) => want.has(a)) || g.featured.some((a) => want.has(a)));
  }
  return hits.sort((a, b) => compare(a.title, b.title) || compare(a.version, b.version) || a.i - b.i);
}
