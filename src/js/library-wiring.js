/*
 * library-wiring.js — the Songs panel's rows and the song sheet (M5 P23, M6, M7): a tap, a click or
 * Enter on a song row or a queue row opens ONE sheet above the panel (ui/song-sheet.js renders it
 * and reports the choice); this carries the choice out on the queue, the list and the overlays. An
 * artist row opens that artist's songs. Moved out of app.js (I10).
 *
 * It writes no playback state (§5.29 rule 1): Play now, Reserve / ＋ and Play next are `actions`
 * app.js implements, so enqueue's auto-start guard stays there (§5.29 rule 4). What it drives is
 * the queue (queue.js), the list (library-ui.js, built here) and what the list shows
 * (library-view.js); the overlays are app.js's, reached through `ui` at call time.
 *
 * Every sheet action closes the sheet; Play now also closes the panel; the others leave the panel
 * open with focus back on the row the sheet came from.
 *
 * No DOM access at import time.
 */

import { createLibraryUI, BACK_ROW } from "./library-ui.js";
import { createSongSheet } from "./ui/song-sheet.js";
import { songTitle } from "./playback.js";   // a song's name for a message, never its number

/** The actions that remember a copy chosen in the sheet (M7) — never Cancel. */
export const CHOOSING_ACTIONS = new Set(["reserve", "next", "now", "favorite"]);

/**
 * Where a queued song is NOW, or -1 when it is gone. The queue can change under an open sheet
 * (a phone adds or removes a song, a song ends and the queue moves on), so the index the sheet
 * was opened with may name a different song by the time a button is pressed — and a stale
 * index must never act on the wrong song (§5.22). The same position if it still holds this
 * song, else this song's nearest position (it can be queued twice).
 * @param {object} queue  queue.js: matches(i, id), list
 */
export function resolveQueueIndex(queue, index, id) {
  if (queue.matches(index, id)) return index;
  let best = -1;
  queue.list.forEach((s, j) => {
    if (s.id === id && (best < 0 || Math.abs(j - index) < Math.abs(best - index))) best = j;
  });
  return best;
}

/**
 * @param {object} o
 * @param {object} o.libraryView  library-view.js
 * @param {object} o.queue        queue.js
 * @param {object} o.ui  app.js, at call time: { openOverlay(id, opts), closeOverlay(id) (a no-op when
 *   closed), isOpen(id), queueTabShown() (the Songs panel shows its Queue tab), setStatus(msg) }
 * @param {object} o.actions  app.js — the playback state's: { playNow(song, by), enqueue(song),
 *   playNext(song, by) } (Play next: the head of the queue, and at once when nothing plays)
 * @param {Document} [o.doc]
 * @param {Function} [o.createList]   library-ui.js createLibraryUI (injected for tests)
 * @param {Function} [o.createSheet]  ui/song-sheet.js createSongSheet (injected for tests)
 * @returns {{ lib, songSheet, openSheet(song, rowEl, mode, index), onSheetAction(id, song, info),
 *   openArtist(key) }}
 */
export function createLibraryWiring({
  libraryView, queue, ui, actions, doc = globalThis.document,
  createList = createLibraryUI, createSheet = createSongSheet,
} = {}) {
  if (!libraryView || !queue || !ui || !actions) {
    throw new TypeError("createLibraryWiring: libraryView, queue, ui and actions are required");
  }
  const $ = (id) => (doc && typeof doc.getElementById === "function" ? doc.getElementById(id) : null);
  let lib = null, songSheet = null;

  /** `index`: the row the sheet came from — a song-list row, or a queue position. */
  function openSheet(song, rowEl, mode, index) {
    if (!song || !songSheet) return;
    // show() FIRST: the overlay's initial focus is the sheet's first button, so it must exist.
    songSheet.show(song, {
      mode, index,
      length: mode === "queue" ? queue.length : 0,
      isFavorite: libraryView.isFavorite(song),
    });
    ui.openOverlay("song", { opener: rowEl });
  }

  function onSheetAction(id, song, { mode, index, moved = false } = {}) {
    // Close first: overlays-dom hands focus back to the row (the opener) before the action
    // re-renders anything, so the list's own focus restore follows the song from there.
    ui.closeOverlay("song");
    if (!song) return;
    if (mode === "queue") { queueSheetAction(id, song, index); return; }
    // M7: the highlight was moved to this copy and then acted on: it plays first from now on, and a
    // song row on screen shows it (in place). A sheet acted on as it opened records nothing.
    if (moved && CHOOSING_ACTIONS.has(id)) libraryView.chooseCopy(song);
    // Reserve and Play next write their toast BEFORE acting: with nothing playing they start the
    // song at once, and anything the play path says (an error) should then win.
    switch (id) {
      case "reserve":
        ui.setStatus(`Reserved: ${songTitle(song)}`);
        actions.enqueue(song);               // fair play, the auto-start guard: as for ＋
        break;
      case "next":
        ui.setStatus(`Up next: ${songTitle(song)}`);
        actions.playNext(song, "");          // an explicit jump: fair play does not apply
        break;
      case "now":
        actions.playNow(song, "");
        ui.closeOverlay("search");           // a song was taken from the panel: it has done its job
        return;
      case "favorite":
        libraryView.toggleFavorite(song);
        break;
      default: break;                        // cancel
    }
    // Back on the row, if it still holds this song (a re-render — a late YouTube append,
    // un-starring in Favorites — can move it). Else overlays-dom's restore stands.
    if (ui.isOpen("search") && lib.getList()[index]?.id === song.id) lib.focusRow(index);
  }

  function queueSheetAction(id, song, index) {
    const i = resolveQueueIndex(queue, index, song.id);
    if (i < 0) {
      if (id !== "cancel") ui.setStatus("That song is no longer in the queue");
      return;
    }
    let focusAt = i;
    switch (id) {
      case "now": {
        const by = queue.listBy[i] || "";
        queue.removeAt(i);
        actions.playNow(song, by);
        ui.closeOverlay("search");
        return;
      }
      case "top": if (queue.moveToFront(i)) focusAt = 0; break;
      case "up": if (queue.move(i, i - 1)) focusAt = i - 1; break;
      case "down": if (queue.move(i, i + 1)) focusAt = i + 1; break;
      case "remove":
        queue.removeAt(i);
        focusAt = Math.min(i, queue.length - 1);   // the row that took its place; -1 = emptied
        break;
      default: break;                              // cancel
    }
    // Focus stays on the moved song (after Remove, on the row that took its place). An emptied
    // queue leaves focus where the re-render put it: the Queue tab.
    if (focusAt >= 0 && ui.queueTabShown()) lib.focusQueueRow(focusAt);
  }

  /** An artist row → that artist's songs; the "← Artists" row → the artist list, on the artist we
   *  came from (when the list had focus: a key or a click on a row). */
  function openArtist(key) {
    const list = $("song-list");
    const hadFocus = !!list && !!doc && list.contains(doc.activeElement);
    if (key === BACK_ROW) {
      const from = libraryView.artistShown;
      const field = $("search");
      const items = libraryView.showArtists(field ? field.value : "");
      const i = from == null ? -1 : items.findIndex((a) => a.key === from);
      if (i > 0 && hadFocus) lib.focusRow(i);   // row 0 already has it (the render restores focus there)
      return;
    }
    libraryView.showArtistSongs(key);           // focus, if the list had it, lands on "← Artists"
  }

  lib = createList({
    // The pre-M5 row path (double-click / Enter plays). With onActivate below no row calls it;
    // it stays so the list keeps a meaning for "play" if onActivate is ever dropped.
    onPlay: (s) => { actions.playNow(s, ""); ui.closeOverlay("search"); },
    onQueue: (s) => actions.enqueue(s),
    onRemoveFromQueue: (i) => queue.removeAt(i),
    onToggleFavorite: (s) => libraryView.toggleFavorite(s), isFavorite: (s) => libraryView.isFavorite(s),
    // P23 (M5): a click, a tap or Enter on a row body opens the song sheet. ★ / ＋ on a song row
    // and ✕ on a queue row keep their direct actions; Space still selects, "+" still queues.
    onActivate: (song, rowEl) => openSheet(song, rowEl, "library", +rowEl.dataset.index),
    onQueueActivate: (index, song, rowEl) => openSheet(song, rowEl, "queue", index),
    // M6: an artist row (or "← Artists") opens that artist's songs (or the artist list again).
    onArtist: (key) => openArtist(key),
  });
  // The one "what do you want to do with this song?" sheet. It only renders and reports the
  // choice; onSheetAction carries it out. M7: a copy of a song shows the song's copies, versions
  // and other singers (library-view).
  songSheet = createSheet({
    el: $("ov-song"), onAction: onSheetAction,
    songInfo: (s) => libraryView.songInfo(s),
    pick: (g) => libraryView.pick(g),
    isFavorite: (s) => libraryView.isFavorite(s),
  });

  return { lib, songSheet, openSheet, onSheetAction, openArtist };
}
