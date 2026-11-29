/*
 * song-sheet.js — the one "what do you want to do with this song?" sheet (M5, plan §5.4, P23).
 *
 * CONTRACT STUB written by the orchestrator. Lane A (sheet UI) fills the bodies; the exports,
 * their names, signatures and the action ids/labels below are the contract lane I codes against —
 * do not change them.
 *
 * Two modes:
 *   library — opened from a song row in the Songs panel (or a home/favourites list later);
 *   queue   — opened from a row of the Queue panel.
 * The sheet itself never touches the queue, the player or the overlay stack: it renders, and it
 * reports the chosen action through onAction. app.js (lane I) opens/closes the `song` overlay and
 * carries the action out.
 *
 * Wiring note for the caller: call show() BEFORE opening the `song` overlay. overlays-dom moves
 * focus in the same turn as the open, through initialFocus → firstButton(), so the buttons must
 * already be the new song's.
 *
 * M7 (copies and versions), library mode, for a record that belongs to a song (`songInfo`):
 *   header      the song's title (+ its version tag) and artist line, "· N copies"
 *   Copies      (2+ copies) one <button data-copy aria-pressed> per copy, ranked (the copy that
 *               plays first here first, marked "plays first"): format, songbook + number as the
 *               filename writes it, length m:ss, and the copy's own artist when it differs.
 *               The highlight starts on the copy the sheet was shown with; choosing another moves
 *               it, and the actions then report THAT copy (with ctx.moved: true — the caller
 *               remembers the choice; a sheet acted on without moving the highlight records nothing).
 *   actions     as before; "★ Favorite" follows the highlighted copy (favourites stay per copy)
 *   Other versions / Also sung by (at most ALSO_MAX)   one <button data-song> per song; pressing
 *               one shows the sheet again, in place, for that song's pick, focus on its first action.
 * DOM order — and so Tab order, and the D-pad's geometry in the one-column sheet — is header ·
 * Copies · actions · Other versions · Also sung by. Initial focus stays the first action.
 * Every new button is guarded like the actions: the 250 ms click guard, the held-Enter guard,
 * and nothing after the show's one action.
 */

/** Clicks this soon after show() are ignored: the second click of a habitual double-click. */
const CLICK_GUARD_MS = 250;

/** How many "Also sung by" songs the sheet lists (M7). */
export const ALSO_MAX = 8;

// The format a copy is, as its button says it (M7).
const FORMAT = { midi: "MIDI", audio: "Audio", video: "Video", youtube: "YouTube" };

// Kind icon per song kind — the same glyphs, classes and names as library-ui.js's KIND_ICON
// (🎤 MIDI · 🎞️ video · 🌐 YouTube · 🎵 audio), so the sheet's header reads like the row it
// came from. That table is not exported, hence the copy; keep the two in step.
const KIND_ICON = {
  video:   { glyph: "🎞️", cls: "vid", title: "Video" },
  youtube: { glyph: "🌐", cls: "yt",  title: "YouTube" },
  midi:    { glyph: "🎤", cls: "kar", title: "MIDI" },
  audio:   { glyph: "🎵", cls: "aud", title: "Audio + lyrics" },
};
const kindIcon = (kind) => (Object.prototype.hasOwnProperty.call(KIND_ICON, kind) ? KIND_ICON[kind] : KIND_ICON.midi);

/** Pure: a length in seconds → "m:ss" (rounded to the second); "" when it is not a length. */
export function formatLength(seconds) {
  const n = Number(seconds);
  if (seconds == null || seconds === "" || !Number.isFinite(n) || n <= 0) return "";
  const t = Math.round(n);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

// A songbook as a copy's button names it: "Songbook A" … and "My songs" for your own (M8). A tag
// not listed ("MIDI") shows as itself. remote-browse.js SONGBOOK_NAME is the phone's copy of this
// table and library-settings.js the check's: keep the three equal.
export const SONGBOOK_NAME = Object.freeze({ MY: "My songs", SBA: "Songbook A", SBB: "Songbook B", SBC: "Songbook C" });

/**
 * Pure: what one copy's button says (M7). `format` MIDI / Audio / Video; `number` the songbook
 * and the number as the filename writes it ("SBA 05973", "SBB 00005", "MIDI 1406" — leading
 * zeros and all; the dial code when the filename starts with no digits; just the songbook, or
 * "", without a number; songbook "MY" prints as "My songs", M8); `length` m:ss when length_s is
 * known, else ""; `artist` the copy's own artist as written when it differs from the song's
 * artist line (case aside), else "".
 * @param {object} record
 * @param {string} [songArtist]
 * @returns {{format: string, number: string, length: string, artist: string}}
 */
export function copyFacts(record, songArtist = "") {
  const r = record && typeof record === "object" ? record : {};
  const format = Object.prototype.hasOwnProperty.call(FORMAT, r.kind) ? FORMAT[r.kind] : FORMAT.midi;
  const lead = typeof r.filename === "string" ? /^\d+/.exec(r.filename) : null;
  const num = lead ? lead[0] : (r.code === "" || r.code == null ? "" : String(r.code));
  const source = typeof r.source === "string" ? r.source : "";
  const book = Object.prototype.hasOwnProperty.call(SONGBOOK_NAME, source) ? SONGBOOK_NAME[source] : source;
  const number = [book, num].filter(Boolean).join(" ");
  const own = typeof r.artistName === "string" ? r.artistName.trim() : "";
  const artist = own && own.toLowerCase() !== String(songArtist || "").trim().toLowerCase() ? own : "";
  return { format, number, length: formatLength(r.length_s), artist };
}

/**
 * The actions a mode offers, in display order. Pure.
 *   mode "library": reserve "Reserve" · next "Play next" · now "Play now" ·
 *                   favorite ("★ Favorite" when not a favourite | "★ Remove favorite" when it is) ·
 *                   cancel "Cancel"
 *   mode "queue":   now "Play now" · top "Move to top" (omitted when index is 0) ·
 *                   up "Move up" (omitted when index is 0) · down "Move down" (omitted when
 *                   index is the last, i.e. index >= length - 1) · remove "Remove" · cancel "Cancel"
 *   any other mode → [{ id: "cancel", label: "Cancel" }]
 * (US spelling, matching the app's "Favorites" — amendment A12 of plan v2.4.)
 * An index that cannot name a row (negative, NaN, fractional) offers no moves at all:
 * now · remove · cancel.
 * @param {"library"|"queue"} mode
 * @param {{isFavorite?: boolean, index?: number, length?: number}} [o]
 * @returns {Array<{id: string, label: string}>}
 */
export function sheetActions(mode, { isFavorite = false, index = -1, length = 0 } = {}) {
  if (mode === "library") {
    return [
      { id: "reserve", label: "Reserve" },
      { id: "next", label: "Play next" },
      { id: "now", label: "Play now" },
      { id: "favorite", label: isFavorite ? "★ Remove favorite" : "★ Favorite" },
      { id: "cancel", label: "Cancel" },
    ];
  }
  if (mode === "queue") {
    const row = Number.isInteger(index) && index >= 0;
    const out = [{ id: "now", label: "Play now" }];
    if (row && index > 0) out.push({ id: "top", label: "Move to top" }, { id: "up", label: "Move up" });
    if (row && index < length - 1) out.push({ id: "down", label: "Move down" });
    out.push({ id: "remove", label: "Remove" }, { id: "cancel", label: "Cancel" });
    return out;
  }
  return [{ id: "cancel", label: "Cancel" }];
}

/**
 * @param {object} o
 * @param {HTMLElement} o.el   #ov-song (the sheet's overlay element; its children are owned here)
 * @param {(id: string, song: object, ctx: {mode: string, index: number, moved?: true}) => void} o.onAction
 * @param {Document} [o.doc]
 * @param {() => number} [o.now]  clock in ms (default performance.now / Date.now), injected for tests
 * @param {(song: object) => ({group: object, copies: object[], versions?: object[], alsoSungBy?: object[]}|null)} [o.songInfo]
 *        M7: what the sheet shows about a record's song (library-view songInfo) — null for a record
 *        that belongs to none. Without it every sheet is a copy's, as before M7.
 * @param {(group: object) => object} [o.pick]  M7: the record a song plays first here (default copies[0])
 * @param {(song: object) => boolean} [o.isFavorite]  M7: is this copy a favourite? (the label follows
 *        the highlight; without it a moved highlight reads "★ Favorite")
 * @returns {{
 *   show(song: object, opts?: {mode?: "library"|"queue", index?: number, length?: number, isFavorite?: boolean}): void,
 *   readonly song: object|null,
 *   firstButton(): HTMLElement|null,
 * }}
 *   show(): replaces el's content with
 *     - a header: the kind icon (same glyphs as library-ui: 🎤 MIDI · 🎞️ video · 🌐 YouTube · 🎵 audio),
 *       title, artist (no number, no songbook: Rae removed them on 2026-11-24); for a song (M7) the
 *       song's title with its version tag (.ver-tag) and its artist line with "· N copies";
 *     - M7, a song with 2+ copies: the Copies list (see the module header);
 *     - one <button type="button" data-act="<id>"> per sheetActions(mode, …) entry, in order;
 *     - M7, a song: Other versions and Also sung by, when there are any.
 *     All text via textContent (song titles are untrusted). Wires its own click handling (one
 *     delegated listener on el, added once — no inline handlers).
 *   A click on a [data-act] button calls onAction(id, song, { mode, index }) — EXCEPT during the
 *   first 250 ms after show(), when clicks are ignored (the second click of a habitual
 *   double-click on a row must not press a sheet button). Keyboard activation of a button
 *   (Enter/Space produce a click too) is guarded the same way; 250 ms is short enough not to matter.
 *   `song` is the copy the actions act on: the song shown, or the copy the highlight moved to
 *   (null before the first show). With a moved highlight the ctx also carries `moved: true`.
 *   firstButton() = the first [data-act] button (initial focus — the overlay's initialFocus uses it).
 *
 *   One show(), one action: after a button has reported, further clicks are ignored until the
 *   next show() (every action closes the sheet, and the sheet is still on screen while it slides
 *   out — a double-click on "Remove" must not remove two songs). If onAction throws, the sheet
 *   re-arms so the user can try again.
 *   A held Enter (an auto-repeat keydown — a TV remote's OK held a moment too long on the row
 *   that opened the sheet) never presses a button: the sheet prevents the repeat, which also
 *   tells the key router to leave it alone.
 *   A focused button is kept in view inside the sheet (its own scrollTop only — never the page:
 *   overlays-dom focuses with preventScroll while the sheet slides in), so a long Copies list
 *   never leaves the first action, which has initial focus, below the screen.
 *   `mode` defaults to "library"; header layout: kind · title / artist — the song row's order.
 */
export function createSongSheet({ el, onAction, doc = globalThis.document, now, songInfo = null, pick = null, isFavorite: favoriteOf = null } = {}) {
  if (!el || typeof el.addEventListener !== "function") {
    throw new TypeError("createSongSheet: `el` (the #ov-song element) is required");
  }
  const clock = typeof now === "function" ? now
    : (globalThis.performance && typeof globalThis.performance.now === "function"
      ? () => globalThis.performance.now()
      : () => Date.now());

  let current = null;           // the copy the actions act on (the song shown, or the highlighted copy)
  let ctx = null;               // { mode, index, length } of the last show
  let shownAt = -Infinity;      // clock() at the last show
  let armed = false;            // false before the first show and after an action has reported
  let buttons = [];             // the [data-act] buttons of the last show, in order
  const actOf = new Map();      // button → action id (this show's buttons only)
  const copyOf = new Map();     // M7: Copies button → its record
  const songOf = new Map();     // M7: Other versions / Also sung by button → its song (group)
  let moved = false;            // M7: the highlight moved in this show
  let headIcon = null;          // M7: the header's kind icon (it follows the highlighted copy)
  let favButton = null;         // M7: the "favorite" action (its label follows the highlighted copy)

  const D = () => {
    const d = doc || el.ownerDocument;
    if (!d || typeof d.createElement !== "function") {
      throw new TypeError("createSongSheet: no document to render into");
    }
    return d;
  };
  const add = (parent, child) => {
    if (typeof parent.appendChild === "function") parent.appendChild(child);
    else parent.append(child);
    return child;
  };
  const make = (d, tag, className, text) => {
    const n = d.createElement(tag);
    if (className) n.className = className;
    if (text != null) n.textContent = text;
    return n;
  };
  // A title and, when there is one, its version tag as a child span (a space first, when the
  // document can make a text node, so it reads "Copacabana English Version").
  const titled = (d, n, title, version) => {
    n.textContent = title;
    if (version) {
      if (typeof d.createTextNode === "function") add(n, d.createTextNode(" "));
      add(n, make(d, "span", "ver-tag", version));
    }
    return n;
  };

  function paintIcon(icon, kind) {
    const k = kindIcon(kind);
    icon.textContent = k.glyph;
    icon.className = `kind ${k.cls}`;
    icon.setAttribute("aria-label", k.title);
    icon.setAttribute("title", k.title);
  }

  function renderHead(d, song, group) {
    const head = make(d, "div", "sheet-head");

    const icon = make(d, "span", "", "");
    icon.setAttribute("role", "img");
    paintIcon(icon, song.kind);
    headIcon = icon;
    add(head, icon);

    // No song number or songbook here: Rae removed the numbers from the screen (2026-11-24).
    // (A song's Copies list names each copy's songbook and number — the plan's approved mockup.)

    const meta = add(head, make(d, "div", "sheet-meta"));
    if (group) {
      const name = group.title || (song.name ? String(song.name) : "(untitled)");
      const title = titled(d, make(d, "h2", "sheet-title"), name, group.version || "");
      title.setAttribute("title", group.version ? `${name} (${group.version})` : name);
      add(meta, title);
      const n = Array.isArray(group.copies) ? group.copies.length : 0;
      if (group.artist || n > 1) {
        const p = add(meta, make(d, "p", "sheet-artist", group.artist || ""));
        if (n > 1) add(p, make(d, "span", "sheet-count", `${group.artist ? " · " : ""}${n.toLocaleString()} copies`));
      }
      return head;
    }
    const name = song.name ? String(song.name) : "(untitled)";
    const title = make(d, "h2", "sheet-title", name);
    title.setAttribute("title", name);
    add(meta, title);
    if (song.artistName) add(meta, make(d, "p", "sheet-artist", String(song.artistName)));
    return head;
  }

  function renderActions(d, actions) {
    const box = make(d, "div", "sheet-actions");
    for (const a of actions) {
      const b = make(d, "button", "", a.label);
      b.setAttribute("type", "button");
      b.setAttribute("data-act", a.id);
      actOf.set(b, a.id);
      buttons.push(b);
      if (a.id === "favorite") favButton = b;
      add(box, b);
    }
    return box;
  }

  // A titled section of the sheet (Copies, Other versions, Also sung by): a heading, then a group
  // of buttons named by it.
  function section(d, cls, heading) {
    const box = make(d, "div", `sheet-section ${cls}`);
    const h = add(box, make(d, "h3", "sheet-sub", heading));
    const list = add(box, make(d, "div", "sheet-list"));
    list.setAttribute("role", "group");
    list.setAttribute("aria-label", heading);
    return { box, list, h };
  }

  // M7: one button per copy, ranked; the highlighted one is aria-pressed.
  function renderCopies(d, group, copies, selected) {
    const { box, list } = section(d, "sheet-copies", "Copies");
    copies.forEach((rec, n) => {
      const f = copyFacts(rec, group.artist);
      const b = make(d, "button", "copy");
      b.setAttribute("type", "button");
      b.setAttribute("data-copy", String(n));
      b.setAttribute("aria-pressed", rec === selected ? "true" : "false");
      add(b, make(d, "span", "copy-fmt", f.format));
      const main = add(b, make(d, "span", "copy-main"));
      const line = add(main, make(d, "span", "copy-line"));
      add(line, make(d, "span", "copy-num", f.number || f.format));
      if (n === 0) add(line, make(d, "span", "copy-first", "plays first"));
      if (f.artist) add(main, make(d, "span", "copy-artist", f.artist));
      add(b, make(d, "span", "copy-len", f.length));
      copyOf.set(b, rec);
      add(list, b);
    });
    return box;
  }

  // M7: Other versions (title + version) or Also sung by (artist line + version) — one button each.
  function renderSongs(d, cls, heading, groups, label) {
    const { box, list } = section(d, cls, heading);
    for (const g of groups) {
      const b = make(d, "button", "song-link");
      b.setAttribute("type", "button");
      b.setAttribute("data-song", "");      // a marker only: the song is in songOf, never in the DOM
      label(d, b, g);
      songOf.set(b, g);
      add(list, b);
    }
    return box;
  }

  function show(song, { mode = "library", index = -1, length = 0, isFavorite = false } = {}) {
    if (!song || typeof song !== "object") throw new TypeError("songSheet.show: a song object is required");
    const d = D();
    buttons = [];
    actOf.clear();
    copyOf.clear();
    songOf.clear();
    moved = false;
    headIcon = null;
    favButton = null;
    // M7: the song this copy belongs to. A record its own song does not list (should not happen)
    // is shown as a copy alone, so the actions can never report a record the sheet was not given.
    let info = mode === "library" && typeof songInfo === "function" ? songInfo(song) : null;
    if (info && !(info.group && Array.isArray(info.copies) && info.copies.includes(song))) info = null;
    const group = info ? info.group : null;
    const parts = [renderHead(d, song, group)];
    if (info && info.copies.length > 1) parts.push(renderCopies(d, group, info.copies, song));
    parts.push(renderActions(d, sheetActions(mode, { isFavorite, index, length })));
    if (info) {
      const versions = Array.isArray(info.versions) ? info.versions : [];
      const also = (Array.isArray(info.alsoSungBy) ? info.alsoSungBy : []).slice(0, ALSO_MAX);
      if (versions.length) {
        parts.push(renderSongs(d, "sheet-versions", "Other versions", versions,
          (dd, b, g) => titled(dd, b, g.title || "(untitled)", g.version || "")));
      }
      if (also.length) {
        parts.push(renderSongs(d, "sheet-also", "Also sung by", also,
          (dd, b, g) => titled(dd, b, g.artist || "(Unknown artist)", g.version || "")));
      }
    }
    if (typeof el.replaceChildren === "function") el.replaceChildren(...parts);
    else { el.textContent = ""; for (const p of parts) add(el, p); }
    if (typeof el.scrollTop === "number") el.scrollTop = 0;   // a new song's sheet starts at its top
    current = song;
    ctx = { mode, index, length };
    shownAt = clock();
    armed = true;
  }

  // M7: the highlight moves to `rec`: aria-pressed, the header's icon, the Favorite label.
  function select(rec) {
    if (!rec || rec === current) return;
    current = rec;
    moved = true;
    for (const [b, r] of copyOf) b.setAttribute("aria-pressed", r === rec ? "true" : "false");
    if (headIcon) paintIcon(headIcon, rec.kind);
    if (favButton) {
      const fav = typeof favoriteOf === "function" ? !!favoriteOf(rec) : false;
      favButton.textContent = sheetActions("library", { isFavorite: fav }).find((a) => a.id === "favorite").label;
    }
  }

  // M7: another song's sheet, in place (the overlay stays open), focus on its first action.
  function showSong(group) {
    const rec = typeof pick === "function" ? pick(group) : (Array.isArray(group.copies) ? group.copies[0] : null);
    if (!rec) return;
    show(rec, {
      mode: "library", index: ctx ? ctx.index : -1, length: 0,
      isFavorite: typeof favoriteOf === "function" ? !!favoriteOf(rec) : false,
    });
    const first = buttons[0];
    if (first && typeof first.focus === "function") {
      try { first.focus({ preventScroll: true }); } catch { /* not focusable here */ }
    }
  }

  // Keep a focused button in view by moving the sheet's own scroll, never the page's.
  function keepInView(target) {
    if (!target || typeof target.getBoundingClientRect !== "function" || typeof el.getBoundingClientRect !== "function") return;
    const view = Number(el.clientHeight);
    if (!(view > 0) || typeof el.scrollTop !== "number") return;
    const box = el.getBoundingClientRect();
    const r = target.getBoundingClientRect();
    const top = r.top - box.top - (Number(el.clientTop) || 0);
    if (top < 0) el.scrollTop += top;
    else if (top + r.height > view) el.scrollTop += Math.min(top, top + r.height - view);
  }

  // The delegated listeners (added once, here — never per show): click, the held-Enter guard,
  // and (M7) keeping a focused button in view.
  // Walked up by hand (no selector list, so a minimal DOM works too): the nearest of this show's
  // buttons at or above the target — only this show's buttons count, never someone else's
  // [data-act] outside the sheet.
  function findButton(target) {
    const own = (n) => actOf.has(n) || copyOf.has(n) || songOf.has(n);
    for (let n = target; n; n = n.parentElement) {
      if (own(n)) return n;
      if (n === el) return null;
    }
    return null;
  }
  el.addEventListener("click", (ev) => {
    const btn = findButton(ev && ev.target);
    if (!btn || !armed || !current) return;
    if (clock() - shownAt < CLICK_GUARD_MS) return;
    if (copyOf.has(btn)) { select(copyOf.get(btn)); return; }
    if (songOf.has(btn)) { showSong(songOf.get(btn)); return; }
    if (typeof onAction !== "function") return;
    armed = false;
    const report = { mode: ctx.mode, index: ctx.index };
    if (moved) report.moved = true;
    try {
      onAction(actOf.get(btn), current, report);
    } catch (e) {
      armed = true;
      throw e;
    }
  });
  el.addEventListener("keydown", (ev) => {
    if (!ev || !ev.repeat || (ev.key !== "Enter" && ev.keyCode !== 13)) return;
    if (findButton(ev.target) && typeof ev.preventDefault === "function") ev.preventDefault();
  });
  el.addEventListener("focusin", (ev) => {
    const btn = findButton(ev && ev.target);
    if (btn) keepInView(btn);
  });

  return {
    show,
    get song() { return current; },
    firstButton() { return buttons[0] || null; },
  };
}
