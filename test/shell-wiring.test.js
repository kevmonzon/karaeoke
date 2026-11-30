// The stage-first shell's integration seams that can be checked without a browser (M3, lane I).
//
// library-ui.js measures a real row instead of parsing --row-h, because --row-h is now an
// expression over the viewport-driven scale unit. The list lives in a panel that is display:none
// until it opens, so the first measurements are 0. Caching that would lay the first open out on
// the wrong grid; these tests pin "never cache a zero, cache a real height until refresh".
import { test } from "node:test";
import assert from "node:assert/strict";
import { measureRow, createLibraryUI } from "../src/js/library-ui.js";

/** A <ul> stand-in: a probe appended to it measures `list.rowHeight`; detached, it measures 0. */
function fakeList() {
  const listeners = {};
  const list = {
    rowHeight: 0,
    children: [],
    probes: 0,
    style: { props: {}, setProperty(k, v) { this.props[k] = v; } },
    scrollTop: 0,
    clientHeight: 400,
    addEventListener(type, fn) { listeners[type] = fn; },
    appendChild(el) { el.parent = list; list.children.push(el); if (el.className === "song") list.probes++; return el; },
    replaceChildren(...els) { list.children = []; for (const el of els) list.appendChild(el); },
    contains: () => false,
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  const makeEl = (tag) => ({
    tagName: String(tag).toUpperCase(),
    className: "",
    attrs: {},
    innerHTML: "",
    textContent: "",
    parent: null,
    children: [],
    style: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    appendChild(c) { this.children.push(c); return c; },
    getBoundingClientRect() { return { height: this.parent === list ? list.rowHeight : 0 }; },
    remove() {
      if (!this.parent) return;
      const i = this.parent.children.indexOf(this);
      if (i >= 0) this.parent.children.splice(i, 1);
      this.parent = null;
    },
  });
  list.ownerDocument = { createElement: makeEl };
  return { list, makeEl, listeners };
}

/** Just enough of document/window for createLibraryUI + refresh() on an empty list. */
function withFakeDom(fn) {
  const { list, makeEl } = fakeList();
  const win = {};
  const saved = { document: globalThis.document, window: globalThis.window, raf: globalThis.requestAnimationFrame };
  globalThis.document = {
    activeElement: null,
    getElementById: (id) => (id === "song-list" ? list : null),
    createElement: makeEl,
    createDocumentFragment: () => makeEl("#fragment"),
  };
  globalThis.window = { addEventListener(type, f) { win[type] = f; } };
  globalThis.requestAnimationFrame = (f) => f();
  try {
    return fn({ list, win });
  } finally {
    globalThis.document = saved.document;
    globalThis.window = saved.window;
    globalThis.requestAnimationFrame = saved.raf;
  }
}

const noop = () => {};
const libDeps = { onPlay: noop, onQueue: noop, onRemoveFromQueue: noop, onToggleFavorite: noop, isFavorite: () => false };

// Runs first: the module-level cache is still empty in this process.
test("library-ui: a zero-height probe is not cached", () => {
  const { list } = fakeList();
  list.rowHeight = 0;                       // the panel is display:none
  assert.equal(measureRow(list), 48, "a zero measurement falls back to 48");
  assert.equal(list.children.length, 0, "the probe is removed again");
  assert.equal(list.probes, 1);

  list.rowHeight = 72;                      // the panel opened (1080p, medium)
  assert.equal(measureRow(list), 72, "the fallback was not cached: the next call measures again");
  assert.equal(list.probes, 2);
  assert.equal(list.children.length, 0);
});

test("library-ui: a measured height is cached until refresh", () => {
  withFakeDom(({ list }) => {
    const lib = createLibraryUI(libDeps);
    list.rowHeight = 60;
    lib.refresh();                          // clears the cache, then re-measures for --vlist-h
    assert.equal(measureRow(list), 60);
    const probes = list.probes;

    list.rowHeight = 90;                    // the CSS changed, but nothing told the list yet
    assert.equal(measureRow(list), 60, "a real height is cached");
    assert.equal(list.probes, probes, "…and cached means no new probe (no forced layout per scroll)");

    lib.refresh();                          // the font-size path and the panel's onOpen call this
    assert.equal(measureRow(list), 90, "refresh() re-measures");
    assert.equal(list.style.props["--vlist-h"], "0px", "the scroll extent is re-sized from the new height");
  });
});

test("library-ui: a window resize clears the cached height", () => {
  withFakeDom(({ list, win }) => {
    const lib = createLibraryUI(libDeps);
    list.rowHeight = 72;
    lib.refresh();
    assert.equal(measureRow(list), 72);

    list.rowHeight = 44;                    // the scale unit follows the viewport
    assert.equal(typeof win.resize, "function", "library-ui listens for resize");
    win.resize();
    assert.equal(measureRow(list), 44);
  });
});

test("library-ui: the probe is an invisible, aria-hidden song row", () => {
  withFakeDom(({ list }) => {
    const lib = createLibraryUI(libDeps);
    list.rowHeight = 0;
    lib.refresh();                          // empty cache and a hidden panel → every call probes
    let seen = null;
    const append = list.appendChild;
    list.appendChild = (el) => { if (el.className === "song") seen = el; return append(el); };
    measureRow(list);
    list.appendChild = append;
    assert.ok(seen, "a probe row was appended to the list");
    assert.equal(seen.tagName, "LI");
    assert.equal(seen.attrs["aria-hidden"], "true");
    assert.match(seen.attrs.style, /visibility:\s*hidden/);
    assert.equal(seen.parent, null, "and taken out again");
  });
});

// The seek bar stays on screen while the footer auto-hides (Rae, 2026-11-28: "the seekbar should
// always be visible"). The footer fades as a whole (opacity on #stage-foot), and a parent's opacity
// takes every child with it, so the bar must be the footer's sibling — and stay inside #stage (the
// layer a modal makes inert).
test("the seek bar is the footer's sibling inside #stage, not its child", async () => {
  const { readFileSync } = await import("node:fs");
  const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
  const html = read("../src/index.html");
  const css = read("../src/css/stage.css");
  const foot = html.slice(html.indexOf('<footer id="stage-foot"'), html.indexOf("</footer>"));
  assert.ok(foot.length > 0, "the footer is found");
  assert.doesNotMatch(foot, /id="seek-track"/, "not inside the footer");
  const stage = html.slice(html.indexOf('<main id="stage"'), html.indexOf("</main>"));
  const at = stage.indexOf('id="seek-track"');
  assert.ok(at > stage.indexOf("</footer>"), "inside #stage, after the footer");
  // The footer's auto-hide must not reach it; while hidden it is display-only.
  assert.doesNotMatch(css, /body\.foot-hidden[^{]*\.seek-track\s*\{[^}]*(opacity|visibility|display)/, "nothing hides it with the footer");
  assert.match(css, /body\.foot-hidden \.seek-track \{ pointer-events: none; \}/);
  assert.match(css, /#stage \{ --seek-h:/, "its thickness is defined where both the footer and the bar can read it");
});

// Any side panel open (Songs, Mixer, Settings) hides the panel buttons and the status line (Rae,
// 2026-11-30). By visibility, not opacity alone: #status is never inert (overlays-dom.js), so a
// faded footer would still take taps and Tab. The seek bar, a sibling, is left alone.
test("an open panel hides the stage footer (visibility too); the lyrics take the strip; the seek bar stays", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../src/css/stage.css", import.meta.url), "utf8");
  const rule = css.match(/body\[data-panel="right"\] \.stage-foot \{([^}]*)\}/);
  assert.ok(rule, "the rule exists");
  assert.match(rule[1], /visibility: hidden/, "hidden, not only faded");
  assert.match(rule[1], /opacity: 0/);
  assert.match(css, /body\[data-panel="right"\] \.stage-flow \{ padding-bottom: var\(--edge-b\); \}/);
  assert.doesNotMatch(css, /body\[data-panel="right"\][^{]*\.seek-track/, "the seek bar does not hide with it");
  // The base rule must not transition visibility, or a closing panel would hand focus back to a
  // Songs button that is still hidden (and the focus would fall to #stage).
  const base = css.match(/\n\.stage-foot \{ transition:([^}]*)\}/);
  assert.ok(base, "the base transition is found");
  assert.doesNotMatch(base[1], /visibility/);
});

// Touch, the Songs list (Rae, 2026-11-30: "on small touch screens, alignment, buttons look awkward"): the
// touch-target rule made a row's ★ and ＋ 44 × 44 in a 44-px row with 7-px padding — each stuck 7 px out and
// the ＋ boxes stacked into a column. They keep their drawn size and get a 44-px ::after; the search field
// stretches to the filter group's height; ⟲ is a sprite icon. Both touch blocks (data-input and the
// coarse-pointer fallback) must carry the same rules, or a phone before its first tap is still awkward.
test("touch: a song row's ★ / ＋ keep their size with a 44-px hit area; the search row lines up; ⟲ is an icon", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../src/css/style.css", import.meta.url), "utf8");
  const html = readFileSync(new URL("../src/index.html", import.meta.url), "utf8");
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  for (const pre of ['html[data-input="touch"]', "html:not([data-input])"]) {
    const row = css.match(new RegExp(`${esc(pre)} \\.song :is\\(button\\.fav, button\\.add\\) \\{([^}]*)\\}`));
    assert.ok(row, `${pre}: the row-button rule exists`);
    assert.match(row[1], /min-width: 0; min-height: 0;/, `${pre}: not stretched to 44 px`);
    assert.match(row[1], /margin-inline: max\(0px, calc\(\(var\(--hit\) - var\(--glyph\)\) \/ 2\)\)/, `${pre}: 44 px reserved across`);
    const hit = css.match(new RegExp(`${esc(pre)} \\.song :is\\(button\\.fav, button\\.add\\)::after \\{([^}]*)\\}`));
    assert.ok(hit, `${pre}: the hit-area rule exists`);
    assert.match(hit[1], /width: var\(--hit\); height: var\(--hit\);/, `${pre}: a 44-px target`);
    assert.match(css, new RegExp(`${esc(pre)} \\.search-row \\{ align-items: stretch; \\}`), `${pre}: one height for field and filters`);
  }
  assert.match(css, /button\.add \{[^}]*--glyph: calc\(28 \/ 16 \* var\(--u\)\); width: var\(--glyph\); height: var\(--glyph\);/);
  assert.match(css, /button\.fav \{[^}]*--glyph: calc\(26 \/ 16 \* var\(--u\)\); width: var\(--glyph\); height: var\(--glyph\);/);
  assert.match(html, /<button id="btn-recent"[^>]*><svg class="icon" aria-hidden="true"><use href="#i-recent"><\/use><\/svg><\/button>/);
  assert.match(html, /<symbol id="i-recent" viewBox="0 0 24 24">/);
});

// A phone either way up (Rae, 2026-11-30): no ＋ on a song row, no ✕ on a queue row — the row's tap opens the
// sheet (Reserve / Remove). Each grid must lose the column too, or the empty track's gap pads the right edge.
test("small screens hide the song row's ＋ and the queue row's ✕, and drop their grid column", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../src/css/style.css", import.meta.url), "utf8");
  const q = "@media (orientation: portrait) and (max-width: 799px), (orientation: landscape) and (max-height: 499px) {";
  const at = css.indexOf(q);
  assert.ok(at >= 0, "the small-screen block exists");
  const block = css.slice(at, css.indexOf("\n}\n", at));
  assert.match(block, /\.song button\.add, \.queue-list button\.add \{ display: none; \}/);
  assert.match(block, /\.song \{ grid-template-columns: var\(--song-lead\) 1fr auto; \}/, "★ is the last column");
  assert.match(block, /\.song\.close-match, \.song\.has-copies \{ grid-template-columns: var\(--song-lead\) 1fr auto auto; \}/);
  assert.match(block, /\.song\.has-copies\.close-match \{ grid-template-columns: var\(--song-lead\) 1fr auto auto auto; \}/);
  assert.match(block, /\.queue-list li \{ grid-template-columns: calc\(30 \/ 16 \* var\(--u\)\) 1fr; \}/);
  // The block comes after the base rules it overrides (same specificity: the later one wins).
  assert.ok(at > css.indexOf(".song.has-copies.close-match { grid-template-columns:"), "after the base templates");
  assert.ok(at > css.indexOf(".queue-list li { display: grid;"), "after the queue row's base template");
  // The "+" key does not need the button: library-ui queues the focused row itself.
  const lib = readFileSync(new URL("../src/js/library-ui.js", import.meta.url), "utf8");
  assert.match(lib, /case "\+": case "=":\s*if \(row\) \{ e\.preventDefault\(\); onQueue\(songs\[i\]\); \}/);
});

// A landscape phone (Rae, 2026-11-30: "1 straight line?"): tighter gaps put the − + line and the panel buttons on
// one line wherever they fit at 44 px; the wrap stays the fallback (never an overlap), so no nowrap here.
test("landscape phone, touch: the footer's gaps tighten in both touch blocks, targets untouched, wrap kept", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../src/css/stage.css", import.meta.url), "utf8");
  const blocks = [
    ['@media (orientation: landscape) and (max-height: 499px) {', 'html[data-input="touch"]'],
    ['@media (orientation: landscape) and (max-height: 499px) and (pointer: coarse) {', "html:not([data-input])"],
  ];
  for (const [q, pre] of blocks) {
    const at = css.indexOf(q);
    assert.ok(at >= 0, `${q} exists`);
    const block = css.slice(at, css.indexOf("\n}\n", at));
    for (const rule of [`${pre} .stage-foot { column-gap: var(--s-2); }`, `${pre} .st-line.st-ctls { column-gap: var(--s-2); }`,
      `${pre} .st-item.st-step { column-gap: 2px; }`, `${pre} .st-step > .st-lbl { letter-spacing: .06em; }`]) {
      assert.ok(block.includes(rule), `${pre}: ${rule}`);
    }
    assert.doesNotMatch(block.slice(block.indexOf("{") + 1), /nowrap|min-width|width:|height:/, "no forced line, no smaller targets");
    // Later than the landscape touch step layout it tightens (same specificity).
    assert.ok(at > css.indexOf('html:not([data-input]) .st-step > .st-btn:last-of-type { grid-area: up; }'));
  }
});

// M7 (copies and versions): app.js cannot be imported in Node (it boots on load), so its wiring of
// the songs is pinned by its text: the sheet gets the song's facts, a moved highlight is remembered
// only for the four acting buttons, the counts are songs, and the phase-2 reload is in place.
test("app.js wires the songs: sheet facts, the chosen copy, song counts, the in-place reload", async () => {
  const { readFileSync } = await import("node:fs");
  const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");
  const body = (name) => {
    const at = app.indexOf(`function ${name}(`);
    assert.ok(at >= 0, `${name} is defined`);
    const end = app.indexOf("\n}\n", at);
    return app.slice(at, end);
  };
  // The sheet and its actions moved to library-wiring.js (I10; driven in library-wiring.test.js):
  // these pins read it there, and app.js builds it.
  const wiring = readFileSync(new URL("../src/js/library-wiring.js", import.meta.url), "utf8");
  assert.match(app, /libWiring = createLibraryWiring\(\{/);
  assert.match(app, /songSheet = libWiring\.songSheet;/);
  const sheet = wiring.slice(wiring.indexOf("songSheet = createSheet({"), wiring.indexOf("});", wiring.indexOf("songSheet = createSheet({")));
  assert.match(sheet, /songInfo: \(s\) => libraryView\.songInfo\(s\)/);
  assert.match(sheet, /pick: \(g\) => libraryView\.pick\(g\)/);
  assert.match(sheet, /isFavorite: \(s\) => libraryView\.isFavorite\(s\)/);

  assert.match(wiring, /export const CHOOSING_ACTIONS = new Set\(\["reserve", "next", "now", "favorite"\]\);/);
  const onActionAt = wiring.indexOf("function onSheetAction(");
  assert.ok(onActionAt >= 0, "onSheetAction is defined");
  const onAction = wiring.slice(onActionAt, wiring.indexOf("\n  }\n", onActionAt));
  const choose = onAction.indexOf("if (moved && CHOOSING_ACTIONS.has(id)) libraryView.chooseCopy(song);");
  assert.ok(choose > 0, "a moved highlight is remembered");
  assert.ok(choose > onAction.indexOf('if (mode === "queue")'), "…never for a queue row's sheet");
  assert.ok(choose < onAction.indexOf("switch (id)"), "…before the action re-renders anything");

  const boot = body("boot");
  assert.match(boot, /setSongCount\(libraryView\.songCount\(\)\)/, "the status line counts songs");
  assert.match(boot, /if \(catalog\.phase === 1\) watchForSongs\(\);/, "a phase-1 boot waits for the songs");

  const reload = body("reloadSongList");
  for (const step of ["await catalog.load();", "libraryView.afterReload();",
    "reresolveInPlace(queue.list, (id) => catalog.getById(id))", "setSongCount(libraryView.songCount());",
    'libraryView.rerender($("search").value);', "buildSearchIndex();", "return !!catalog.library;"]) {
    assert.ok(reload.includes(step), `reloadSongList: ${step}`);
  }
  for (const never of ["playNow", "stopSong", "queue.restore", "queue.clear", "advanceQueue", "location.reload"]) {
    assert.ok(!reload.includes(never), `reloadSongList never calls ${never}: the song plays on, the queue stays`);
  }
  assert.match(body("watchForSongs"), /watchForGroupedList\(\{ reload: reloadSongList \}\)/);
});
