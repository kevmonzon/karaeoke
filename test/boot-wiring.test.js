/*
 * boot-wiring.test.js — what boot wires before the catalogue loads (R36), and the lyric offset's one
 * writer of ⚙'s slider (R38).
 *
 * app.js cannot be imported in Node (it boots on load), so these are pinned by its TEXT, as
 * playback-wiring.test.js does. A pin proves the call is there and in the right order; the browser
 * check (the report lists it) proves the effect.
 * Run with:  node --test
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const app = readFileSync(new URL("../src/js/app.js", import.meta.url), "utf8");

/** The text of a top-level `function name(` … up to its closing brace at column 0. */
function body(name) {
  const at = app.search(new RegExp(`\\n(?:async )?function ${name}\\(`));
  assert.ok(at >= 0, `${name} is defined`);
  const end = app.indexOf("\n}\n", at);
  assert.ok(end > at, `${name} ends`);
  return app.slice(at, end);
}

/** `a` occurs in `text`, before `b`. */
function before(text, a, b, msg) {
  const i = text.indexOf(a), j = text.indexOf(b);
  assert.ok(i >= 0, `${msg}: has ${a}`);
  assert.ok(j >= 0, `${msg}: has ${b}`);
  assert.ok(i < j, `${msg}: ${a} comes before ${b}`);
}

test("R36: the search field, ⚙ and the settings fan-out are wired before the catalogue loads", () => {
  const boot = body("boot");
  const load = "await loadSongList();";
  for (const step of ["wireUI();", "shortcutsUI.render();", "settingsUI.wireSettings();",
    "settings.onChange(onSettingChanged);", "settings.onChange(() => remoteGlue.adminChanged());"]) {
    before(boot, step, load, "boot");
    assert.equal(boot.split(step).length, 2, `${step} once`);
  }
  // The shortcut list goes in before settings-ui builds its search index (it is built once).
  before(boot, "shortcutsUI.render();", "settingsUI.wireSettings();", "boot");
  // No await between the keys (buildShell) and the fan-out: no input can land in between.
  const gap = boot.slice(boot.indexOf("buildShell();"), boot.indexOf("settings.onChange(onSettingChanged);"));
  assert.ok(gap.length > 0, "buildShell comes first");
  assert.doesNotMatch(gap, /\bawait\b/);
  // The list is drawn from the catalogue once it is in — what was typed meanwhile included.
  before(boot, load, "catalogReady = true;", "boot");
  before(boot, "catalogReady = true;", "libraryView.showAll(typed);", "boot");
  assert.match(boot, /const typed = \$\("search"\)\.value;\n\s*if \(typed\.trim\(\) \|\| libraryView\.recentMode \|\| libraryView\.favoritesMode\) libraryView\.showAll\(typed\);\n\s*else libraryView\.renderAll\(\);/);
});

test("R36: before the catalogue is in, nothing draws a search over an empty list — the request waits", () => {
  assert.match(app, /\nlet catalogReady = false;\n/);
  assert.equal((app.match(/catalogReady = true;/g) || []).length, 1, "set once, by boot");
  const ui = body("wireUI");
  const input = ui.slice(ui.indexOf("search.oninput = () => {"), ui.indexOf("\n  };", ui.indexOf("search.oninput = () => {")));
  before(input, "toggleClear();", "if (!catalogReady) return;", "the field: its ✕ still shows");
  before(input, "if (!catalogReady) return;", "debounceSearch(", "the field");
  for (const btn of ["btn-recent", "btn-favorites"]) {
    const h = ui.slice(ui.indexOf(`$("${btn}").onclick`), ui.indexOf("\n  };", ui.indexOf(`$("${btn}").onclick`)));
    before(h, "Mode(!libraryView.", "if (!catalogReady) return;", `${btn}: the mode is kept`);
    before(h, "if (!catalogReady) return;", "libraryView.show", `${btn}: drawn later`);
  }
  assert.match(app, /const showingSearch = \(\) => catalogReady && /, "a setting change does not re-run a search yet");
  const digits = body("typeIntoSearch");
  before(digits, "if (!catalogReady) {", "libraryView.typeDigits(text);", "a digit");
  assert.match(body("clearSearch"), /const tab = catalogReady \? browseTab\(\) : null;/);
  // …and the list says it is loading meanwhile.
  assert.match(body("boot"), /lib\.renderList\(\[\], \{ title: "Loading the song list…"/);
});

test("R38: the lyric offset's step writes the setting only; applyVisualSettings moves ⚙'s slider and label", () => {
  // The step is the footer's since I10 (driven for real in stage-footer.test.js): it never touches
  // ⚙'s slider, and nothing else in app.js writes it but applyVisualSettings.
  const footer = readFileSync(new URL("../src/js/stage-footer.js", import.meta.url), "utf8");
  assert.match(footer, /settings\.set\("lyrics\.offsetMs", v\);/);
  assert.doesNotMatch(footer, /set-offset/, "no second write of the slider or its label");
  assert.equal((app.match(/\$\("set-offset"\)/g) || []).length, 1, "one writer in app.js");
  const vis = body("applyVisualSettings");
  assert.match(vis, /const off = \$\("set-offset"\);[\s\S]*off\.value = ms;[\s\S]*lbl\.textContent = `\$\{ms\} ms`;/);
  assert.match(body("onSettingChanged"), /if \(path === "\*" \|\| path\.startsWith\("lyrics\."\)\) applyVisualSettings\(\);/);
});
