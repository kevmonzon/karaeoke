/*
 * song-copies-rows.test.js — M7 lane A: library-ui drawing a row that stands for a SONG
 * (renderRows / renderList `groupRows`): the song's title with its version tag, its artist line,
 * the "N copies" chip, the keyword hint, the picked copy's kind icon and star; per copy rows
 * unchanged; the same row height and virtual window; text only; "playing" for any copy of the
 * song; and replaceItem (a copy chosen in the sheet) swapping a row in place.
 * The fake DOM is artist-rows.test.js's. Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { createLibraryUI } from "../src/js/library-ui.js";

// --- a fake DOM (artist-rows.test.js's) -----------------------------------------------------------
function fakeDom() {
  const doc = { activeElement: null, focusLog: [] };
  const matches = (n, sel) => {
    if (!n || !n.classList) return false;
    if (sel.startsWith(".")) return n.classList.contains(sel.slice(1));
    const a = /^\[([\w-]+)\]$/.exec(sel);
    if (a) return a[1] in n.attrs;
    return n.tagName === sel.toUpperCase();
  };
  const make = (tag) => {
    const props = {};
    const el = {
      tagName: String(tag).toUpperCase(), className: "", dataset: {}, attrs: {}, children: [], parent: null,
      listeners: {}, innerHTML: "", title: "", _text: "",
      get textContent() { return el._text + el.children.map((c) => c.textContent).join(""); },
      set textContent(v) { for (const c of el.children) c.parent = null; el.children = []; el._text = String(v); },
      style: { props, setProperty(k, v) { props[k] = v; } },
      scrollTop: 0, clientHeight: 480,
      classList: {
        contains: (c) => el.className.split(/\s+/).includes(c),
        toggle: (c, on) => { const s = new Set(el.className.split(/\s+/).filter(Boolean)); if (on ?? !s.has(c)) s.add(c); else s.delete(c); el.className = [...s].join(" "); },
        add: (c) => el.classList.toggle(c, true), remove: (c) => el.classList.toggle(c, false),
      },
      set tabIndex(v) { el.attrs.tabindex = String(v); },
      get tabIndex() { return Number(el.attrs.tabindex ?? -1); },
      setAttribute(k, v) { el.attrs[k] = String(v); },
      getAttribute(k) { return el.attrs[k] ?? null; },
      appendChild(c) {
        const kids = c.tagName === "#FRAGMENT" ? c.children.splice(0) : [c];
        for (const k of kids) { if (k.parent) k.remove(); k.parent = el; el.children.push(k); }
        return c;
      },
      replaceChildren(...cs) { for (const c of el.children) c.parent = null; el.children = []; for (const c of cs) el.appendChild(c); },
      remove() { if (el.parent) el.parent.children = el.parent.children.filter((c) => c !== el); el.parent = null; },
      contains(n) { for (; n; n = n.parent) if (n === el) return true; return false; },
      closest(sel) { for (let n = el; n; n = n.parent) if (matches(n, sel)) return n; return null; },
      querySelectorAll(sel) {
        const out = [];
        const walk = (n) => { for (const c of n.children) { if (matches(c, sel)) out.push(c); walk(c); } };
        walk(el);
        return out;
      },
      querySelector(sel) {
        const m = /^\.song\[data-index="(\d+)"\]$/.exec(sel);
        if (m) return el.children.find((c) => String(c.dataset.index) === m[1]) || null;
        const found = el.querySelectorAll(sel)[0];
        if (found) return found;
        // The row template's spans (written with innerHTML, which the fake does not parse).
        if (/^\.[\w-]+$/.test(sel)) { const s = make("span"); s.className = sel.slice(1); el.appendChild(s); return s; }
        return null;
      },
      addEventListener(t, fn) { (el.listeners[t] ||= []).push(fn); },
      getBoundingClientRect: () => ({ height: 48 }),
      focus(opts) { doc.activeElement = el; doc.focusLog.push({ el, opts }); },
      scrollIntoView() {},
      onclick: null, ondblclick: null,
    };
    return el;
  };
  doc.createElement = make;
  doc.createDocumentFragment = () => make("#fragment");
  return { doc, make };
}

function withRig(fn, { favs = new Set() } = {}) {
  const { doc, make } = fakeDom();
  const list = make("ul");
  list.ownerDocument = doc;
  const byId = { "song-list": list, "list-count": make("em"), "queue-list": make("ul") };
  doc.getElementById = (id) => byId[id] || null;
  const saved = { document: globalThis.document, window: globalThis.window, raf: globalThis.requestAnimationFrame };
  globalThis.document = doc;
  globalThis.window = { addEventListener() {} };
  globalThis.requestAnimationFrame = (cb) => cb();
  try {
    const calls = { activate: [] };
    const lib = createLibraryUI({
      onPlay() {}, onQueue() {}, onRemoveFromQueue() {}, onToggleFavorite() {},
      isFavorite: (s) => favs.has(s.id),
      onActivate: (s, el) => calls.activate.push([s, el]),
    });
    const row = (i) => list.children.find((c) => String(c.dataset.index) === String(i));
    const deep = (li, cls) => li.querySelectorAll(`.${cls}`)[0] || null;
    return fn({ doc, list, lib, row, deep, calls });
  } finally {
    globalThis.document = saved.document; globalThis.window = saved.window; globalThis.requestAnimationFrame = saved.raf;
  }
}

// Records with their song (the shape buildGroups gives: record.group, group.copies).
function song(title, artist, n, { version = "", kind = "midi", start = 0 } = {}) {
  const g = { i: 0, key: `${artist}/${title}/${version}`, title, version, artist, copies: [] };
  for (let k = 0; k < n; k++) {
    g.copies.push({ id: `${kind}:${title}-${artist}-${version}-${start + k}`, kind: k === 0 ? kind : "midi",
      code: start + k, name: `${title} (as written ${k})`, artistName: `${artist} as written`, group: g });
  }
  return g;
}

test("a song row: title + version tag, the song's artist line, the copies chip, the pick's kind", () => {
  withRig(({ lib, row, deep }) => {
    const rox = song("Roxanne", "The Police", 5, { kind: "audio" });
    const copa = song("Copacabana", "Barry Manilow", 1, { version: "English Version" });
    lib.renderList([rox.copies[0], copa.copies[0]], null, { groupRows: true });
    const r0 = row(0), r1 = row(1);
    assert.ok(r0.classList.contains("song-group") && r0.classList.contains("has-copies"));
    assert.equal(deep(r0, "title").textContent, "Roxanne", "the song's title, not the file's");
    assert.equal(deep(r0, "artist").textContent, "The Police", "the song's artist line, not the file's");
    assert.equal(deep(r0, "copies-chip").textContent, "5 copies");
    // The kind icon is the row template's (innerHTML, built from the kind table, no data).
    assert.match(r0.innerHTML, /class="kind aud"[^>]*>🎵</, "the picked copy's kind");
    assert.equal(deep(r1, "ver-tag").textContent, "English Version");
    assert.equal(deep(r1, "title").textContent, "CopacabanaEnglish Version", "the tag sits in the title line");
    assert.equal(deep(r1, "copies-chip"), null, "one copy: no chip");
    assert.ok(!r1.classList.contains("has-copies"));
  });
});

test("the keyword hint goes on the artist line; the star is the picked copy's", () => {
  const g = song("Let It Go", "Idina Menzel", 2);
  withRig(({ lib, row, deep }) => {
    lib.renderList([g.copies[1]], null, { groupRows: true, hints: new Map([[g.copies[1], "from Frozen"]]) });
    const r = row(0);
    const artist = deep(r, "artist");
    assert.ok(artist.classList.contains("with-hint"));
    assert.equal(deep(r, "artist-name").textContent, "Idina Menzel");
    assert.equal(deep(r, "kw-hint").textContent, "from Frozen");
    const fav = r.children.find((c) => c.className.startsWith("fav"));
    assert.equal(fav.textContent, "★", "copy 1 is a favourite: its row's star is on");
  }, { favs: new Set([g.copies[1].id]) });
  withRig(({ lib, row }) => {
    lib.renderList([g.copies[0]], null, { groupRows: true });
    const fav = row(0).children.find((c) => c.className.startsWith("fav"));
    assert.equal(fav.textContent, "☆", "favourites are per copy: copy 0 is not starred");
  }, { favs: new Set([g.copies[1].id]) });
});

test("per copy rows look as before, even for a record that has a song", () => {
  withRig(({ lib, row, deep }) => {
    const g = song("Roxanne", "The Police", 3);
    lib.renderList(g.copies, null);                       // numbers, Recent, Favorites: no groupRows
    for (let i = 0; i < 3; i++) {
      assert.equal(deep(row(i), "title").textContent, `Roxanne (as written ${i})`);
      assert.equal(deep(row(i), "artist").textContent, "The Police as written");
      assert.equal(deep(row(i), "copies-chip"), null);
      assert.ok(!row(i).classList.contains("song-group"));
    }
    // A song list's YouTube row (no group) is drawn as itself.
    const yt = { id: "youtube:x", kind: "youtube", code: "", name: "YT title", artistName: "Channel" };
    lib.renderList([g.copies[0], yt], null, { groupRows: true });
    assert.equal(deep(row(1), "title").textContent, "YT title");
    assert.equal(deep(row(1), "artist").textContent, "Channel");
  });
});

test("song rows keep the row height and the virtual window", () => {
  withRig(({ list, lib }) => {
    const items = Array.from({ length: 20000 }, (_, i) => song(`T${i}`, "A", 3, { start: i * 3 }).copies[0]);
    lib.renderList(items, null, { groupRows: true });
    assert.equal(list.style.props["--vlist-h"], `${20000 * 48}px`);
    assert.ok(list.children.length <= 480 / 48 + 2 * 5 + 1, "only a screenful of <li>");
    assert.ok(list.children.every((c) => c.tagName === "LI"));
  });
});

test("titles render as text: nothing untrusted reaches innerHTML", () => {
  withRig(({ lib, row, deep }) => {
    const evil = '<img src=x onerror="alert(1)">';
    const g = song(evil, `<b>${evil}</b>`, 2, { version: `<i>${evil}</i>` });
    lib.renderList([g.copies[0]], null, { groupRows: true, hints: new Map([[g.copies[0], `<u>${evil}</u>`]]) });
    const r = row(0);
    assert.ok(!r.innerHTML.includes("img"), "the row's template carries no data");
    assert.equal(deep(r, "title").textContent, `${evil}<i>${evil}</i>`);
    assert.equal(deep(r, "artist-name").textContent, `<b>${evil}</b>`);
    assert.equal(deep(r, "kw-hint").textContent, `<u>${evil}</u>`);
    for (const el of r.querySelectorAll(".ver-tag")) assert.equal(el.innerHTML, "");
  });
});

test("a song row is 'playing' when any of its copies plays", () => {
  withRig(({ lib, row }) => {
    const g = song("Roxanne", "The Police", 3);
    lib.renderList([g.copies[0]], null, { groupRows: true });
    lib.setNowPlaying(g.copies[2]);
    assert.ok(row(0).classList.contains("playing"), "another copy of the song is on");
    lib.renderList([g.copies[0]], null);                 // per copy: only that copy
    assert.ok(!row(0).classList.contains("playing"));
    lib.setNowPlaying(g.copies[0]);
    assert.ok(row(0).classList.contains("playing"));
  });
});

test("replaceItem swaps a row in place: scroll, roving row and ≈ stay", () => {
  withRig(({ list, lib, row, deep }) => {
    const songs = Array.from({ length: 50 }, (_, i) => song(`T${i}`, "A", 2, { start: i * 2 }));
    const items = songs.map((g) => g.copies[0]);
    const close = new Set([items[30]]);
    lib.renderList(items, null, { groupRows: true, closeSet: close });
    list.scrollTop = 25 * 48;
    lib.focusRow(30);
    const top = list.scrollTop;
    const n = lib.replaceItem(items[30], songs[30].copies[1]);
    assert.equal(n, 1);
    assert.equal(lib.getList()[30], songs[30].copies[1]);
    assert.equal(list.scrollTop, top, "the scroll stays");
    assert.equal(row(30).getAttribute("tabindex"), "0", "the roving row stays");
    assert.ok(row(30).classList.contains("close-match"), "≈ moved with the row");
    assert.equal(deep(row(30), "title").textContent, "T30");
    assert.equal(lib.replaceItem(items[30], songs[30].copies[1]), 0, "the old record is gone");
    assert.equal(lib.replaceItem({ id: "nope" }, items[0]), 0);
  });
});
