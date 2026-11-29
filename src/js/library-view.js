/*
 * library-view.js — what the song list is currently SHOWING, and everything that decides it.
 *
 * Search, Recent, Favorites and the YouTube append are one state machine, not four features:
 * the three views are mutually exclusive, typing leaves whichever is open, and a YouTube
 * result that lands after the query moved on must be dropped. Splitting them apart would mean
 * four modules reaching into each other's flags.
 *
 * The two flags are exposed as LIVE getters on purpose. A captured boolean fails silently here
 * — the wrong view refreshes and nothing throws — which is the worst kind of bug to inherit.
 *
 * A search result is up to three tiers in ONE list: the songs numbered exactly as typed (every
 * songbook), the exact matches Catalog.search gives today, then — a moment later, from the
 * search worker — close matches (typos), appended below and marked "≈". The close tier is a
 * reply that can arrive after the list moved on, so it carries the render it was asked for and
 * is dropped when any newer render happened, exactly like the YouTube append.
 *
 * M6 (browse): the Artists tab is two more views of the same virtual list: the artist index
 * (built lazily, cached per catalogue array) and one artist's songs under a "← Artists" row.
 * `view` says which of those is showing ("songs" | "artists" | "artist" | "none" while the
 * Rankings tab hides the list); every list still goes through one render generation, so a late
 * close-tier or YouTube reply can never draw songs over the artist list. The songbook / type chips
 * and the sort select are gone (2026-11-24): every list shows every song, in Relevance order.
 *
 * M7 (copies and versions): once the catalogue has its songs (`catalog.library`, the server's
 * phase 2) the All tab, a text search, the close tier and the Artists tab list SONGS, one row per
 * song: the row's item is still a record — the copy that plays first here (`chosen.pick`, this
 * browser's last choice, else the plays-first rule) — and library-ui draws it as its song
 * (`groupRows`). A digits-only search, Recent and Favorites stay per copy: every copy's number
 * still dials that exact copy, and favourites, the queue, scores and play counts are per copy.
 * Without a library (phase 1, an old catalogue) every list is one row per file, exactly as before.
 * The picks are cached per library (picking every song costs ~80 ms once this browser has chosen
 * copies); a choice in the song sheet updates its one song in place (chooseCopy).
 */
import { jsonStore } from "./store.js";
import { Catalog, resolveSongRef, keptRefs, normalizeCode, digitsOnly } from "./catalog.js";
import { numberOrder } from "./songbooks.js";
import { orderNumberMatches, mergeTiers } from "./search-core.js";
import { buildArtistIndex, songsByArtist, filterArtists } from "./library-browse.js";
import { createChosenCopies, searchGroups, groupArtistIndex, groupsByArtist } from "./song-groups.js";
import { BACK_ROW } from "./library-ui.js";

export const FAVORITES_KEY = "karaeoke.favorites.v1";
export const YOUTUBE_KEY = "karaeoke.youtube.v1";
export const YOUTUBE_BLOCKED_KEY = "karaeoke.youtube.blocked.v1";

const $ = (id) => document.getElementById(id);

export const EMPTY_LIBRARY = {
  title: "No songs in the library yet",
  hint: "Put song packs in data/song_packs/ and your own song files in data/songs/, then Settings → 📚 Library → Rebuild.",
};

/** Pure: local hits first, live YouTube results appended after them (never interleaved, so a
 *  network result can't push the song you were looking at down the list). */
export function mergeSearchRows(local, ytRecords) {
  const rows = Array.isArray(local) ? local : [];
  if (!ytRecords || !ytRecords.length) return rows;
  return [...rows, ...ytRecords];
}

/** Pure: the empty-state copy for a search that found nothing. */
export function emptyHint(query) {
  const q = (query || "").trim();
  return q
    ? { title: `No matches for "${q}"`, hint: "Try fewer words, or a dial number." }
    : EMPTY_LIBRARY;
}

/** The copy a song plays when nobody has chosen one: the plays-first rule's (copies[0]). */
const firstCopy = (group) => (group && Array.isArray(group.copies) ? group.copies[0] : undefined);

// The records of a catalogue that belong to no song (none in a valid phase-2 catalogue), per
// catalog.songs array: a reload replaces the array, and with it this list.
const looseCache = new WeakMap();
function looseRecords(catalog) {
  const songs = Array.isArray(catalog && catalog.songs) ? catalog.songs : [];
  let loose = looseCache.get(songs);
  if (!loose) { loose = songs.filter((s) => !s.group); looseCache.set(songs, loose); }
  return loose;
}

/** The loose records a text query matches, as Catalog.search matches (token-AND on _search). */
function looseMatches(catalog, query) {
  const loose = looseRecords(catalog);
  if (!loose.length) return loose;
  const tokens = String(query ?? "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!tokens.length) return loose.slice();
  return loose.filter((s) => tokens.every((t) => (s._search || "").includes(t)));
}

/**
 * Pure: how many songs the list shows on the All tab with an empty query (the status line's
 * "N songs", M7): the songs plus the records outside every song once the catalogue has its
 * songs (catalog.library), else one per record, as before.
 * @param {{songs: object[], library?: {groups: object[]}|null}} catalog
 */
export function songTotal(catalog) {
  if (!catalog) return 0;
  const lib = catalog.library;
  if (lib && Array.isArray(lib.groups)) return lib.groups.length + looseRecords(catalog).length;
  return Array.isArray(catalog.songs) ? catalog.songs.length : 0;
}

/**
 * Pure: the tiers a query gets at once (the close tier comes later, from the search worker).
 * A digits-only query lists every song numbered exactly that — leading zeros ignored, every
 * songbook and kind, in songbook order — and then today's code-prefix matches, without
 * repeats. Those rows are per COPY in every phase: every copy's number dials that exact copy.
 * Anything else, without the catalogue's songs (catalog.library null: phase 1, an old
 * catalogue), is exactly what Catalog.search returns, in its order.
 * M7: with catalog.library a text query searches SONGS (song-groups searchGroups: direct matches,
 * then keyword matches): one row per song, the record `pick(group)` gives (the copy that plays
 * first here; default copies[0]), and a keyword match's hint in `hints`; then any record that
 * belongs to no song and matches as Catalog.search would. An empty query lists every song.
 * `sources` is the songbook order of a number search (default: songbooks.js numberOrder(), read at search time).
 * @param {{catalog: object, query: string, sources?: string[], pick?: (group: object) => object}} o
 * @returns {{ rows: object[], numeric: boolean, grouped: boolean, hints: Map<object,string>|null }}
 *   grouped: the rows stand for songs (library-ui renderRows groupRows)
 */
export function searchTiers({ catalog, query, sources, pick = firstCopy }) {
  const q = String(query ?? "");
  if (/^\d+$/.test(q.trim())) {
    const exact = orderNumberMatches(catalog.lookupCode(normalizeCode(q), "all"), sources || numberOrder());
    return { rows: mergeTiers(exact, catalog.search(q)), numeric: true, grouped: false, hints: null };
  }
  const lib = catalog.library;
  if (!lib || !Array.isArray(lib.groups)) {
    return { rows: catalog.search(q), numeric: false, grouped: false, hints: null };
  }
  const rows = [];
  let hints = null;
  if (!q.trim()) {
    for (const g of lib.groups) { const r = pick(g); if (r) rows.push(r); }
  } else {
    for (const m of searchGroups(lib.groups, q)) {
      const r = pick(m.group);
      if (!r) continue;
      rows.push(r);
      if (m.hint) (hints || (hints = new Map())).set(r, m.hint);
    }
  }
  for (const s of looseMatches(catalog, q)) rows.push(s);
  return { rows, numeric: false, grouped: true, hints };
}

/**
 * Pure: what Enter in the search box does with the top hit. `enterAction` is the
 * search.enterAction setting: "now" always plays, "reserve" always queues, and "auto" (also
 * anything unknown) queues while a song is playing or loading (`busy`) and plays when idle —
 * so one mistyped number never cuts off the singer.
 * @returns {"play" | "reserve"}
 */
export function enterDecision(enterAction, busy) {
  if (enterAction === "now") return "play";
  if (enterAction === "reserve") return "reserve";
  return busy ? "reserve" : "play";
}

const DEFAULT_FUZZY_BELOW = 20;

/** Pure: "1 song", "12,345 songs", "2 artists". */
export function countLabel(n, noun) {
  const k = Math.max(0, Number(n) || 0);
  return `${k.toLocaleString()} ${noun}${k === 1 ? "" : "s"}`;
}

/**
 * @param {object} deps
 * @param {Catalog} deps.catalog
 * @param {object}  deps.settings
 * @param {() => object} deps.getLib          library-ui, which is created after this module
 * @param {(msg:string)=>void} deps.setStatus
 * @param {() => boolean} deps.youtubeSupported
 * @param {() => string[]} deps.getQueueIds   LIVE — see persistYoutubeCache
 * @param {() => string[]} deps.getRecentIds  LIVE
 * @param {() => object[]} deps.getRecentSongs
 * @param {() => void} [deps.warmYoutube]
 * @param {{ready:boolean, query:Function}} [deps.searchClient]  the close-match index (search-client.js)
 * @param {() => boolean} [deps.getFuzzy]     LIVE: search.fuzzy
 * @param {number | (() => number)} [deps.fuzzyBelow]  close matches only while the exact list is shorter
 * @param {() => boolean} [deps.showAllTab]   M8: make the Songs panel's All tab the active one; true
 *   when that switched tabs (the switch draws the All tab itself, from the field's text)
 * @param {object} [deps.chosen]  M7: the copies this browser chose (song-groups createChosenCopies);
 *   default: one over `storage` (karaeoke.chosen-copies.v1). One instance for the app.
 */
export function createLibraryView({
  catalog, settings, getLib, setStatus, youtubeSupported,
  getQueueIds, getRecentIds, getRecentSongs, warmYoutube = () => {}, storage,
  searchClient = null, getFuzzy = () => false, fuzzyBelow = DEFAULT_FUZZY_BELOW,
  showAllTab = () => false, chosen = createChosenCopies({ storage }),
}) {
  const favoritesStore = jsonStore(FAVORITES_KEY, [], storage);
  const youtubeStore = jsonStore(YOUTUBE_KEY, {}, storage);
  const blockedStore = jsonStore(YOUTUBE_BLOCKED_KEY, [], storage);

  let recentMode = false;
  let favoritesMode = false;
  let favorites = new Set();          // starred song ids
  const youtubeCache = new Map();     // id → YouTube record (favorites/recent/queue resolution)
  const blocked = new Set();          // videoIds that failed to embed
  let ytSearchTimer = null;           // the (long) debounce before actually querying YouTube
  let renderGen = 0;                  // bumped by every list this module shows (stale-reply guard)
  let lastClose = null;               // { query, songs, units } — the last close tier, for re-renders
  let indexOf = null;                 // Map song → its index in catalog.songs (the worker's ids)
  let indexedSongs = null;            // …for this catalog.songs array (a reload replaces the array)
  let shownGrouped = false;           // M7: the list on screen is one row per song (renderRows groupRows)

  // --- M7: the copy each song plays first here, cached for this catalog.library ---
  let picks = new Map();              // group → chosen.pick(group)
  let picksFor = null;                // …for this library (a reload builds a new one)
  let allRows = null;                 // the empty query's rows: every song's pick, then the loose records

  // --- browse state (M6): the Artists tab's views, never persisted ---
  let view = "songs";                 // "songs" (All tab) | "artists" | "artist" (one artist) | "none"
  let artistFilter = "";              // the typed artist filter the artist list was drawn with
  let artistShown = null;             // the artist whose songs are showing (view "artist")
  let artists = null;                 // groupArtistIndex(catalog.library), else buildArtistIndex(catalog.songs) …
  let artistsFor = null;              // …for this library / catalog.songs array (a rebuild replaces both)

  const lib = () => getLib();

  /** Every list goes through here, so a close tier still in flight knows it was overtaken. */
  function show(rows, empty, opts) {
    renderGen++;
    shownGrouped = !!(opts && opts.groupRows);
    lib().renderList(rows, empty, opts);
  }

  /** The artist list and one artist's songs (renderRows), through the same render generation. */
  function showRows(items, opts) {
    renderGen++;
    shownGrouped = !!(opts && opts.groupRows);
    lib().renderRows(items, opts);
  }

  /** M7: the pick caches belong to one library: a reload (a new catalog.library) drops them. */
  function syncPicks() {
    if (picksFor !== catalog.library) { picks = new Map(); picksFor = catalog.library; allRows = null; }
  }

  /** M7: the record song `g` plays first here (chosen.pick), cached until the library changes. */
  function pickOf(g) {
    syncPicks();
    if (!g || typeof g !== "object") return null;
    let r = picks.get(g);
    if (r === undefined) { r = chosen.pick(g) || null; picks.set(g, r); }
    return r;
  }

  /** The empty query's list: every song (its pick) then the loose records; else catalog.songs. */
  function allSongRows() {
    const library = catalog.library;
    if (!library) return catalog.songs;
    syncPicks();
    if (!allRows) {
      allRows = [];
      for (const g of library.groups) { const r = pickOf(g); if (r) allRows.push(r); }
      for (const s of looseRecords(catalog)) allRows.push(s);
    }
    return allRows;
  }

  /** The artist index — of the songs (M7) once the catalogue has them, else of every record —
   *  built on first use, rebuilt when the library / catalog.songs is replaced. */
  function artistIndex() {
    const library = catalog.library;
    const source = library || catalog.songs;
    if (artistsFor !== source) {
      artists = library ? groupArtistIndex(library) : buildArtistIndex(catalog.songs);
      artistsFor = source;
    }
    return artists;
  }

  // --- favorites ------------------------------------------------------------
  function loadFavorites() {
    const data = favoritesStore.read();
    const ids = (Array.isArray(data) ? data : [])
      .map((r) => resolveSongRef(catalog, r)).filter(Boolean).map((s) => s.id);
    favorites = new Set(ids);
  }
  function saveFavorites() {
    // Saved ids that don't resolve (old ids, a missing file) stay stored, hidden (keptRefs).
    const ids = [...favorites];
    favoritesStore.write([...ids, ...keptRefs(catalog, favoritesStore.read(), ids)]);
    persistYoutubeCache(); // a starred YouTube song must keep its pointer so it resolves on reload
  }

  // --- YouTube pointer cache ------------------------------------------------
  /** Register a YouTube record so catalog.getById() resolves it — WITHOUT adding it to the
   *  browse list. Used for live results and before persisting favorites/queue/recent. */
  function registerYoutube(rec) {
    if (!rec || rec.kind !== "youtube") return rec;
    youtubeCache.set(rec.id, rec);
    catalog.addExternal(rec);
    return rec;
  }

  /**
   * Persist only the YouTube records still referenced by a favorite, the queue or recents.
   *
   * The keep-set spans three owners, so the queue and recent ids MUST be read here, at call
   * time. Capturing them when this module was built would silently stop persisting whatever
   * was starred or queued afterwards — the song would simply fail to resolve after a reload.
   */
  function persistYoutubeCache() {
    const keep = new Set([...favorites, ...getQueueIds(), ...getRecentIds()]);
    const obj = {};
    for (const id of keep) {
      const rec = youtubeCache.get(id);
      if (rec && rec.kind === "youtube") obj[id] = rec;
    }
    youtubeStore.write(obj);
  }

  // --- rendering ------------------------------------------------------------
  /**
   * The number/exact tiers now, then (when the exact list is short) the close tier appended
   * once the search worker answers. YouTube rows always come last. Resolves when the close
   * step is settled; nothing awaits it in the app, so it never rejects.
   */
  function renderSearchResults(query, ytRecords, { announce = false } = {}) {
    view = "songs";
    // The empty query is the whole library: every song (catalog.songs) as it is, not the first
    // 100,000 that catalog.search("") returns — that cap hid every audio song at the array's end.
    // M7: with the catalogue's songs, one row per song (allSongRows), else one per record.
    if (!String(query ?? "").trim()) {
      const rows = allSongRows();
      show(mergeSearchRows(rows, ytRecords), EMPTY_LIBRARY, { groupRows: !!catalog.library });
      if (announce) say(rows.length);
      return;
    }
    const tiers = searchTiers({ catalog, query, pick: pickOf });
    const wanted = closeWanted(query, tiers);
    // A re-render of the same search (the YouTube append, a fuzzy toggle) reuses the close
    // tier it already has — re-asking would drop it for a frame and move the YouTube rows.
    if (wanted && lastClose && lastClose.query === query && lastClose.songs === catalog.songs) {
      showWithClose(tiers, closeRows(lastClose.units), ytRecords, query, announce);
      return;
    }
    const asking = wanted && !!searchClient && searchClient.ready;
    // Nothing exact but close matches on the way: say so, rather than flash "No matches" first.
    const looking = asking && !tiers.rows.length && !(ytRecords && ytRecords.length);
    show(mergeSearchRows(tiers.rows, ytRecords), looking ? lookingHint(query) : emptyHint(query), rowOpts(tiers));
    if (announce) say(tiers.rows.length);
    if (!asking) return;
    return appendClose(renderGen, query, tiers, ytRecords, looking, announce);
  }

  /** renderList options for a search's rows: one row per song when the tiers are songs (M7). */
  function rowOpts(tiers, closeSet = null) {
    const o = {};
    if (closeSet) o.closeSet = closeSet;
    if (tiers.grouped) { o.groupRows = true; if (tiers.hints) o.hints = tiers.hints; }
    return closeSet || tiers.grouped ? o : undefined;
  }

  /** A close tier's units → its rows: a song is re-picked (a choice may have moved it), a loose
   *  record is itself. */
  function closeRows(units) {
    const out = [];
    for (const u of units) { const r = u.group ? pickOf(u.group) : u.record; if (r) out.push(r); }
    return out;
  }

  /** The status line's count for a list a browse control (a tab, a rebuild) just changed. */
  function say(n, noun = "song") { setStatus(countLabel(n, noun)); }

  function lookingHint(query) {
    return { title: `No exact matches for "${String(query).trim()}"`, hint: "Looking for close spellings…" };
  }

  function closeWanted(query, tiers) {
    const below = Number(typeof fuzzyBelow === "function" ? fuzzyBelow() : fuzzyBelow);
    return !!getFuzzy() && !tiers.numeric && String(query ?? "").trim() !== ""
      && tiers.rows.length < (Number.isFinite(below) ? below : DEFAULT_FUZZY_BELOW);
  }

  /** catalog.songs index of each record — what the worker's hits and `exclude` speak in. */
  function songIndex() {
    if (indexedSongs !== catalog.songs) {
      indexedSongs = catalog.songs;
      indexOf = new Map();
      indexedSongs.forEach((s, i) => indexOf.set(s, i));
    }
    return indexOf;
  }

  /**
   * The close tier. The worker speaks in records (catalog.songs indexes); with songs (M7) each
   * hit is mapped to its song — the song's pick is its row, a song already listed (exact, or an
   * earlier hit) is dropped — and the exact songs' copies are all excluded from the query.
   */
  async function appendClose(gen, query, tiers, ytRecords, looking, announce) {
    const rows = tiers.rows;
    const songs = catalog.songs;       // the hits index THIS list; a reload during the wait drops them
    const at = songIndex();
    const exclude = [];
    const listed = new Set();          // the songs (M7) already in the list
    for (const s of rows) {
      const g = tiers.grouped ? s.group : null;
      if (g && Array.isArray(g.copies)) {
        if (listed.has(g)) continue;
        listed.add(g);
        for (const c of g.copies) { const i = at.get(c); if (i !== undefined) exclude.push(i); }
      } else {
        const i = at.get(s);
        if (i !== undefined) exclude.push(i);
      }
    }
    let hits = null;
    try { hits = await searchClient.query(query, { exclude }); } catch (e) {
      console.error("Close-match search failed:", e);
    }
    // A newer render (a keystroke, another tab), or a reloaded catalogue, overtook this reply:
    // the newer list stands.
    if (gen !== renderGen || catalog.songs !== songs) return;
    const units = [];
    if (hits) {                        // null = the client dropped it (a rebuild, a failed worker)
      for (const h of hits) {
        const s = songs[h.i];
        if (!s) continue;
        const g = tiers.grouped && s.group && Array.isArray(s.group.copies) ? s.group : null;
        if (g) {
          if (listed.has(g)) continue;
          listed.add(g);
          units.push({ group: g });
        } else units.push({ record: s });
      }
      lastClose = { query, songs, units };
    }
    const close = closeRows(units);
    if (close.length) showWithClose(tiers, close, ytRecords, query, announce);
    else if (looking) show(mergeSearchRows(rows, ytRecords), emptyHint(query), rowOpts(tiers));   // nothing close after all
  }

  /** Exact rows, then the close rows (appended, never above), then YouTube; "≈" on the close ones. */
  function showWithClose(tiers, close, ytRecords, query, announce = false) {
    const rows = tiers.rows;
    const merged = mergeTiers(rows, close);
    if (merged.length === rows.length) {
      show(mergeSearchRows(rows, ytRecords), emptyHint(query), rowOpts(tiers));
      if (announce) say(rows.length);
      return;
    }
    show(mergeSearchRows(merged, ytRecords), emptyHint(query), rowOpts(tiers, new Set(merged.slice(rows.length))));
    if (announce) say(merged.length);
  }

  /**
   * How many songs the local list has for `query`, up to `limit` (the YouTube gate). M7: with
   * the catalogue's songs a text query counts songs (searchGroups); a number, or no songs yet,
   * counts records as before.
   */
  function localCount(query, limit) {
    const library = catalog.library;
    if (!library || digitsOnly(query)) return catalog.search(query, limit).length;
    const n = searchGroups(library.groups, query, { limit }).length;
    return n >= limit ? n : n + looseMatches(catalog, query).length;
  }

  function youtubeOn() { return settings.get("youtube.enabled") && youtubeSupported(); }

  /** After a long idle, query YouTube — but only when enabled and the local list came up
   *  short (< autoThreshold hits). Appends the results if the query is still the active one. */
  function scheduleYoutubeSearch(query) {
    clearTimeout(ytSearchTimer);
    if (!youtubeOn() || !query.trim()) return;
    ytSearchTimer = setTimeout(async () => {
      if (view !== "songs") return;   // the Artists or Rankings tab: no song list to append to
      const threshold = settings.get("youtube.autoThreshold") || 2;
      // 11 = the ⚙ slider's max = "always" → skip the local-count gate and always query.
      if (threshold < 11 && localCount(query, threshold) >= threshold) return;
      let recs = [];
      try { recs = await searchYoutube(query); } catch (_) { recs = []; }
      recs.forEach(registerYoutube);
      // The query moved on, or the list is showing something else now (Recent, Favorites, the
      // Artists or Rankings tab): the answer is dropped.
      if ($("search").value !== query || recentMode || favoritesMode || view !== "songs") return;
      renderSearchResults(query, recs);
    }, settings.get("youtube.debounceMs") || 3000);
  }

  /** POST the query to serve.py's keyless-scrape proxy → transient YouTube records. The
   *  configured keyword (default "karaoke") is appended so YouTube filters to karaoke versions
   *  server-side — e.g. "tetoris" → "tetoris karaoke". */
  async function searchYoutube(query) {
    const url = settings.get("youtube.searchUrl") || "/api/youtube-search";
    const keyword = (settings.get("youtube.keyword") || "").trim();
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: keyword ? `${query} ${keyword}` : query, maxResults: settings.get("youtube.maxResults") }),
    });
    const data = await res.json();
    return ((data && data.items) || [])
      .map((it) => Catalog.makeYoutubeRecord(it))
      .filter((r) => r && !blocked.has(r.videoId)); // hide videos that already failed to embed
  }

  /** Push un-embeddable videoIds to the server's shared blocklist (fire-and-forget). The
   *  server filters them from /api/youtube-search for everyone. */
  function reportBlockedToServer(ids) {
    if (!ids || !ids.length) return;
    const url = settings.get("youtube.blockUrl") || "/api/youtube-block";
    try {
      fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                   body: JSON.stringify({ videoIds: ids }) }).catch(() => {});
    } catch (_) {}
  }

  return {
    // --- view flags: LIVE getters, never captured copies ---
    get recentMode() { return recentMode; },
    get favoritesMode() { return favoritesMode; },
    get blockedCount() { return blocked.size; },
    /** "songs" (the All tab) | "artists" (the artist list) | "artist" (one artist's songs) | "none". */
    get view() { return view; },
    /** The artist key whose songs are showing (view "artist"), else null. */
    get artistShown() { return view === "artist" ? artistShown : null; },

    // --- boot ---
    loadFavorites,
    loadYoutubeCache() {
      const data = youtubeStore.read();
      if (data && typeof data === "object") {
        for (const rec of Object.values(data)) {
          if (rec && rec.id && rec.kind === "youtube") registerYoutube(rec);
        }
      }
    },
    loadBlocked() {
      const a = blockedStore.read();
      if (Array.isArray(a)) a.forEach((id) => id && blocked.add(id));
    },
    /** Seed the server's shared blocklist from this browser's, once at boot. */
    seedServerBlocklist() {
      if (youtubeOn() && blocked.size) reportBlockedToServer([...blocked]);
    },
    /**
     * After catalog.load() replaced the song list in place (A7: the songs arrived after boot):
     * the YouTube records this page knows are registered again (load() cleared catalog.byId, and a
     * queued, starred or recent YouTube song must keep resolving). Every other cache here is
     * keyed by the library / catalog.songs it was built for and rebuilds itself on next use.
     */
    afterReload() {
      for (const rec of youtubeCache.values()) catalog.addExternal(rec);
    },

    // --- songs and their copies (M7) ---
    /** The record song `group` plays first here (this browser's last choice, else copies[0]). */
    pick: pickOf,
    /** The status line's song count (songTotal): songs once the catalogue has them, else records. */
    songCount() { return songTotal(catalog); },
    /**
     * What the song sheet shows about `record`'s song, or null when it belongs to none:
     * { group, copies: ranked (the copy that plays first here first), versions, alsoSungBy }.
     * The other songs are listed only for a song of the CURRENT library (a record kept from
     * before a reload belongs to an old one, whose lists would name this very song again).
     */
    songInfo(record) {
      const g = record && record.group;
      if (!g || typeof g !== "object" || !Array.isArray(g.copies) || !g.copies.length) return null;
      const library = catalog.library;
      const current = !!library && library.groups[g.i] === g;
      return {
        group: g,
        copies: chosen.rank(g),
        versions: current ? library.versionsOf(g) : [],
        alsoSungBy: current ? library.alsoSungBy(g) : [],
      };
    },
    /**
     * Remember `record` as the copy its song plays first (the song sheet: the highlight moved,
     * then Reserve / Play next / Play now / Favorite). The song's row on screen, if the list is
     * one row per song, now shows that copy — in place, the scroll and focus kept — and the
     * caches follow. When the choice pushed the oldest remembered one out (createChosenCopies'
     * cap), any song's pick may have changed, so the caches are dropped instead.
     */
    chooseCopy(record) {
      if (!record || typeof record !== "object") return;
      const g = record.group && Array.isArray(record.group.copies) ? record.group : null;
      // The copy that already plays first here is no choice: nothing to remember (the phone's rule
      // too, remote-browse.js), so moving away and back, or picking the default, pins nothing.
      if (g && chosen.pick(g) === record) return;
      const before = chosen.size;
      const mine = g ? g.copies.filter((c) => chosen.isChosen(c)).length : (chosen.isChosen(record) ? 1 : 0);
      chosen.choose(record);
      if (!g) return;
      syncPicks();
      if (chosen.size < before - mine + 1) {     // the cap dropped someone else's choice
        picks = new Map();
        allRows = null;
      }
      const next = chosen.pick(g) || null;
      picks.set(g, next);
      if (next && shownGrouped) {
        const l = lib();
        const shown = (l && l.getList && l.getList()) || [];
        const old = new Set();
        for (const it of shown) if (it && it !== next && it.group === g) old.add(it);
        if (l && typeof l.replaceItem === "function") for (const o of old) l.replaceItem(o, next);
      }
      // The empty query's list may not be the one on screen; keep it in step too.
      if (allRows && next && allRows[g.i] && allRows[g.i].group === g) allRows[g.i] = next;
    },

    // --- favorites ---
    isFavorite(song) { return !!song && favorites.has(song.id); },
    toggleFavorite(song) {
      if (!song) return;
      if (favorites.has(song.id)) favorites.delete(song.id);
      else favorites.add(song.id);
      saveFavorites();
      if (favoritesMode) this.showFavorites();  // in the Favorites view, un-starring drops the row
      else lib().refresh();                     // otherwise just repaint the star in place
    },
    persistYoutubeCache,
    registerYoutube,

    // --- the three views ---
    setRecentMode(on) {
      recentMode = on;
      $("btn-recent").classList.toggle("active", on);
      if (on && favoritesMode) this.setFavoritesMode(false); // the views are mutually exclusive
    },
    setFavoritesMode(on) {
      favoritesMode = on;
      $("btn-favorites").classList.toggle("active", on);
      if (on && recentMode) this.setRecentMode(false);
    },
    showRecent() {
      view = "songs";
      const songs = getRecentSongs();
      show(songs, { title: "Nothing played yet tonight", hint: "Songs you play show up here." });
      setStatus(songs.length ? `${songs.length} recently played` : "no recent songs yet");
    },
    showFavorites() {
      view = "songs";
      const songs = [...favorites].map((id) => catalog.getById(id)).filter(Boolean);
      show(songs, { title: "No favorites yet", hint: "Tap the ☆ on any song to keep it here." });
      setStatus(songs.length
        ? `${songs.length} favorite${songs.length === 1 ? "" : "s"}`
        : "no favorites yet — tap ☆ on a song");
    },
    /** Leave Recent/Favorites if either is open. True when one actually closed. */
    leaveSpecialViews() {
      const was = recentMode || favoritesMode;
      if (recentMode) this.setRecentMode(false);
      if (favoritesMode) this.setFavoritesMode(false);
      return was;
    },

    // --- search ---
    renderSearchResults,
    /** Instant local results + a scheduled YouTube append. */
    runSearch(query) {
      renderSearchResults(query, null);
      scheduleYoutubeSearch(query);
    },
    /** The search field's text right now (#search), "" without the field. */
    get query() {
      const field = $("search");
      return field ? field.value : "";
    },
    /**
     * M8: put `text` in the search field as if it had been typed there — a stage digit, a
     * remote's number key — and run the search at once (no debounce: the caller cancels any
     * pending one). A number is a song search, so the All tab is made active (from Artists or
     * Rankings) and Recent / Favorites are left, as typing does. Focus is never moved here.
     */
    typeDigits(text) {
      const value = String(text ?? "");
      const field = $("search");
      if (field) field.value = value;
      const clear = $("search-clear");
      if (clear) clear.classList.toggle("show", !!value);
      this.leaveSpecialViews();
      if (showAllTab()) return;            // the tab switch drew the All tab from the field's text
      this.runSearch(value);
    },
    scheduleYoutubeSearch,
    cancelYoutubeSearch() { clearTimeout(ytSearchTimer); },
    /** The whole library: every song, in catalogue order (see renderSearchResults). */
    renderAll() { renderSearchResults("", null); },
    /**
     * The first SONG of the list as it is rendered right now (what Enter in the search box
     * takes): the "← Artists" row is skipped, and the artist list has no song to take (null).
     */
    topHit() {
      if (view === "artists") return null;
      const list = (lib().getList && lib().getList()) || [];
      const first = list[0] && list[0].key === BACK_ROW ? list[1] : list[0];   // a back row only ever heads a list
      return first || null;
    },

    // --- browse (M6) ---
    /**
     * Draw the ACTIVE view again (the catalogue was rebuilt): the artist list, one artist's
     * songs, Recent, Favorites, or the search for `query`. The count goes to the status line.
     */
    rerender(query = "") {
      switch (view) {
        case "artists": return this.showArtists(artistFilter);
        case "artist":
          // M7: the songs arriving re-key the artists (song-catalog.json's own keys): an artist the
          // new index does not list goes back to the artist list rather than an empty one.
          if (!artistIndex().some((a) => a.key === artistShown)) return this.showArtists(artistFilter);
          return this.showArtistSongs(artistShown);
        case "none": return undefined;
        default:
          if (recentMode) return this.showRecent();
          if (favoritesMode) return this.showFavorites();
          return renderSearchResults(query, null, { announce: true });
      }
    },
    /** The All tab: Recent or Favorites if one is on, else the search for `query` (+ YouTube). */
    showAll(query = "") {
      view = "songs";
      if (recentMode) return this.showRecent();
      if (favoritesMode) return this.showFavorites();
      const done = renderSearchResults(query, null, { announce: true });
      scheduleYoutubeSearch(String(query ?? ""));
      return done;
    },
    /**
     * The Artists tab: the artist index of every song (built on first use), narrowed by
     * `filterText` (every word in the folded name). Returns the items shown.
     */
    showArtists(filterText = "") {
      clearTimeout(ytSearchTimer);
      view = "artists";
      artistShown = null;
      artistFilter = String(filterText ?? "");
      const items = filterArtists(artistIndex(), artistFilter);
      const q = artistFilter.trim();
      showRows(items, {
        rowKind: "artist",
        empty: q
          ? { title: `No artists match "${q}"`, hint: "Try fewer letters, or clear the search." }
          : { title: "No artists yet", hint: EMPTY_LIBRARY.hint },
      });
      say(items.length, "artist");
      return items;
    },
    /**
     * One artist's songs, by title, under a "← Artists" row at index 0 — a song list whose first
     * item is the BACK_ROW.
     */
    showArtistSongs(key) {
      clearTimeout(ytSearchTimer);
      // M7: the artist's SONGS (groupsByArtist, by title then version), each as its pick.
      const library = catalog.library;
      const rows = library
        ? groupsByArtist(library, key).map(pickOf).filter(Boolean)
        : songsByArtist(catalog.songs, key);
      // The index's spelling of the name ("(Unknown artist)" for the placeholder bucket). A
      // rebuilt catalogue that lost the artist has no entry and no songs: the row says only the count.
      const entry = artistIndex().find((a) => a.key === key);
      const name = entry ? entry.name : "";
      view = "artist";
      artistShown = key;
      showRows([{ key: BACK_ROW, name: "← Artists", artist: name, count: rows.length }, ...rows],
        library ? { rowKind: "song", groupRows: true } : { rowKind: "song" });
      setStatus(name ? `${name}: ${countLabel(rows.length, "song")}` : countLabel(rows.length, "song"));
      return rows;
    },
    /** The first artist of the artist list as shown (Enter in the search field), else null. */
    topArtist() {
      if (view !== "artists") return null;
      const list = (lib().getList && lib().getList()) || [];
      return list[0] && list[0].key != null ? list[0] : null;
    },
    /** The Rankings tab hides the list: nothing late may draw into it (a close tier, YouTube). */
    showNone() {
      clearTimeout(ytSearchTimer);
      view = "none";
      renderGen++;
    },
    renderCatalogError() {
      show([], {
        title: "Couldn't load the song list",
        hint: "Is the server running? Start it with: python3 tools/serve.py. Song packs go in data/song_packs/, your own song files in data/songs/; then Settings → 📚 Library → Rebuild.",
      });
    },

    // --- YouTube failures ---
    youtubeOn,
    isBlocked(videoId) { return blocked.has(videoId); },
    blockYoutube(videoId) {
      if (!videoId || blocked.has(videoId)) return;
      blocked.add(videoId);
      blockedStore.write([...blocked]);
      reportBlockedToServer([videoId]); // share it so every user's results omit it too
    },
    /** The next kind:"youtube" record after `song` in the CURRENTLY-RENDERED list, skipping any
     *  already blocked. null if there isn't one. */
    nextYoutubeInList(song) {
      const list = (lib().getList && lib().getList()) || [];
      const i = list.findIndex((s) => s.id === song.id);
      if (i < 0) return null;
      for (let j = i + 1; j < list.length; j++) {
        const s = list[j];
        if (s.kind === "youtube" && !blocked.has(s.videoId)) return s;
      }
      return null;
    },

    /** Reflect the 🌐 pill's on/off/unsupported state (and keep the ⚙ checkbox in step). */
    updateYoutubeToggle() {
      const b = $("btn-youtube");
      if (b) {
        const supported = youtubeSupported();
        b.classList.toggle("active", youtubeOn());
        b.disabled = !supported;
        b.title = !supported
          ? "YouTube search needs a Chromium-based browser (credentialless iframes)"
          : (settings.get("youtube.enabled")
              ? "YouTube search ON — searches also query YouTube"
              : "Search YouTube for karaoke videos");
      }
      const chk = $("set-youtube");
      if (chk) chk.checked = settings.get("youtube.enabled");
      // preload the YT IFrame API while enabled so the first play can autoplay
      if (youtubeOn()) warmYoutube();
    },
  };
}

// ---------------------------------------------------------------------------------------------
// M7 (A7): the songs arriving after boot
// ---------------------------------------------------------------------------------------------
// The server builds song-catalog.json in two phases: the files in seconds, then the songs (minutes
// on a big library). A TV that booted on phase 1 lists one row per file; once the phase-2 build
// is on disk, app.js loads it again IN PLACE — the playing song, the queue and every saved list
// carry on (they are kept by record id) — and the list becomes one row per song.

/** How often the TV asks whether the songs are ready, and how many unreadable answers in a row
 *  end the wait (about a minute at 3 s: the server is gone, or the list will not come). */
export const GROUPED_POLL_MS = 3000;
export const GROUPED_MAX_FAILURES = 20;
/** Reloads that did not bring the songs in (a throw, or still no library) before the TV stops
 *  trying: each one fetches and parses the whole list, so this stays small. */
export const GROUPED_MAX_RELOADS = 3;

/**
 * Replace each item of `list` IN PLACE by `resolve(item.id)` when that resolves (a record of the
 * reloaded catalogue); an item whose id no longer resolves keeps its old record. The array is the
 * queue's own (queue.js has no "replace" and every other mutation fires onChange), so order and
 * the parallel "who reserved it" array are untouched: nothing is lost, nothing moves.
 * @param {object[]} list
 * @param {(id: string) => object|undefined} resolve
 * @returns {number} how many items were replaced by a different record
 */
export function reresolveInPlace(list, resolve) {
  if (!Array.isArray(list) || typeof resolve !== "function") return 0;
  let n = 0;
  for (let i = 0; i < list.length; i++) {
    const old = list[i];
    if (!old || old.id == null || old.id === "") continue;
    let next;
    try { next = resolve(old.id); } catch { next = undefined; }
    if (next && typeof next === "object" && next !== old) { list[i] = next; n++; }
  }
  return n;
}

/**
 * Wait for a finished phase-2 build, then reload the song list in place (A7). Asks
 * GET /api/library/status (the JSON library-settings.js reads: ok, exists, building, phase, error)
 * every `everyMs`:
 *   - a phase-2 list exists and no build runs → `reload()`; it resolves true when the songs are in
 *     (the watch ends, `done` resolves true); false or a throw is a reload that failed, asked again
 *     on the next round, and `maxReloads` of them end the watch (false);
 *   - no build runs and there is no phase-2 list → nothing will write one: the watch ends (false);
 *   - a build runs → ask again;
 *   - an unreadable answer (a throw, not ok, ok !== true) is a failure; `maxFailures` in a row end
 *     the watch (false). A readable "still building" resets the count.
 * One request at a time; never throws; stop() ends it at once (done → false).
 * @param {object} o
 * @param {() => Promise<boolean>} o.reload
 * @param {Function} [o.fetchFn]
 * @param {(fn: Function, ms: number) => any} [o.setTimer]
 * @param {(t: any) => void} [o.clearTimer]
 * @param {number} [o.everyMs]
 * @param {number} [o.maxFailures]
 * @param {number} [o.maxReloads]
 * @returns {{ stop(): void, readonly running: boolean, done: Promise<boolean> }}
 */
export function watchForGroupedList({
  reload,
  fetchFn = (...a) => globalThis.fetch(...a),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (t) => clearTimeout(t),
  everyMs = GROUPED_POLL_MS,
  maxFailures = GROUPED_MAX_FAILURES,
  maxReloads = GROUPED_MAX_RELOADS,
} = {}) {
  let running = true;
  let timer = null;
  let failures = 0;
  let reloads = 0;                   // reloads that did not bring the songs in
  let finish;
  const done = new Promise((resolve) => { finish = resolve; });
  const end = (value) => {
    if (!running) return;
    running = false;
    if (timer !== null) clearTimer(timer);
    timer = null;
    finish(value);
  };
  const fail = () => { failures++; if (failures >= maxFailures) { end(false); return true; } return false; };
  const next = () => { if (running) timer = setTimer(() => { timer = null; ask(); }, everyMs); };

  async function ask() {
    if (!running) return;
    let j = null;
    try {
      const r = await fetchFn("/api/library/status", { cache: "no-store" });
      j = r && r.ok ? await r.json() : null;
    } catch { j = null; }
    if (!running) return;
    if (!j || j.ok !== true) { if (!fail()) next(); return; }
    const grouped = j.exists === true && j.phase === 2;
    if (j.building) { failures = 0; next(); return; }
    if (!grouped) { end(false); return; }
    let ok = false;
    try { ok = (await reload()) === true; } catch (e) {
      console.error("Reloading the song list failed:", e);
    }
    if (!running) return;
    if (ok) { end(true); return; }
    reloads++;
    if (reloads >= maxReloads) end(false);
    else next();
  }

  next();
  return {
    stop() { end(false); },
    get running() { return running; },
    done,
  };
}
