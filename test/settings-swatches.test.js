/*
 * settings-swatches.test.js — the Sung colour presets beside the colour picker (2026-11-30): a game
 * controller cannot open the browser's colour picker (no user activation), so Settings → Lyrics offers
 * round swatches a D-pad reaches and OK picks. The presets table, the match rule, and the markup + wiring
 * (settings-ui.js is a DOM module: the wiring is pinned by text, as shell-wiring.test.js does).
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { SUNG_COLOUR_PRESETS, isPresetColor } from "../src/js/settings-ui.js";
import { DEFAULT_CONFIG } from "../src/config.js";

test("eight presets, the default blue first, every one a lowercase #rrggbb (what an <input type=color> reports)", () => {
  assert.equal(SUNG_COLOUR_PRESETS.length, 8);
  assert.ok(Object.isFrozen(SUNG_COLOUR_PRESETS) && SUNG_COLOUR_PRESETS.every(Object.isFrozen));
  assert.equal(SUNG_COLOUR_PRESETS[0].color, String(DEFAULT_CONFIG.lyrics.stage.color).toLowerCase(), "the default is a preset");
  for (const { name, color } of SUNG_COLOUR_PRESETS) {
    assert.match(color, /^#[0-9a-f]{6}$/, name);
    assert.ok(name.length > 0);
  }
  assert.equal(new Set(SUNG_COLOUR_PRESETS.map((p) => p.color)).size, 8, "no colour twice");
});

test("isPresetColor: case and spaces aside; empty never matches", () => {
  assert.equal(isPresetColor("#FF2D95", "#ff2d95"), true);
  assert.equal(isPresetColor(" #ff2d95 ", "#ff2d95"), true);
  assert.equal(isPresetColor("#ff2d96", "#ff2d95"), false);
  assert.equal(isPresetColor("", ""), false);
  assert.equal(isPresetColor(null, "#0000ff"), false);
  assert.equal(isPresetColor("#0000ff", undefined), false);
});

test("index.html: one button per preset, in order, labelled, beside the picker, never inside its <label>", () => {
  const html = readFileSync(new URL("../src/index.html", import.meta.url), "utf8");
  const row = html.slice(html.indexOf('id="set-stage-swatch-row"'), html.indexOf("</div>\n        </div>", html.indexOf('id="set-stage-swatch-row"')));
  const btns = [...row.matchAll(/<button type="button" class="swatch" data-color="([^"]+)" aria-label="([^"]+)" title="([^"]+)" aria-pressed="false" style="--sw: ([^"]+)"><\/button>/g)];
  assert.deepEqual(btns.map((m) => [m[2], m[1]]), SUNG_COLOUR_PRESETS.map((p) => [p.name, p.color]));
  for (const m of btns) { assert.equal(m[2], m[3]); assert.equal(m[1], m[4]); }
  assert.ok(html.indexOf('id="set-stage-color"') < html.indexOf('id="set-stage-swatch-row"'), "right after the picker");
  const label = html.slice(html.lastIndexOf("<label", html.indexOf('id="set-stage-color"')), html.indexOf("</label>", html.indexOf('id="set-stage-color"')));
  assert.doesNotMatch(label, /swatch/, "buttons inside a <label> would be invalid and steal its clicks");
  assert.match(html, /role="group" aria-labelledby="set-stage-swatches-label"/);
});

test("settings-ui: a swatch sets the picker and fires its change; the matching swatch is pressed after every sync", () => {
  const js = readFileSync(new URL("../src/js/settings-ui.js", import.meta.url), "utf8");
  const wire = js.slice(js.indexOf("function wireSwatches()"), js.indexOf("function wireSettings()"));
  assert.match(wire, /picker\.value = b\.dataset\.color;\s*picker\.dispatchEvent\(new Event\("change", \{ bubbles: true \}\)\);/,
    "the picker's own binding (autoBind, on change) saves it — one path for picker and swatch");
  assert.match(wire, /picker\.addEventListener\("input", markSwatches\);\s*picker\.addEventListener\("change", markSwatches\);/);
  assert.match(js, /function wireSettings\(\) \{\s*autoBind\(\);\s*wireSwatches\(\);\s*wireSearch\(\);/, "before the search index is built");
  assert.match(js, /function syncSettingsUI\(\) \{\s*autoSync\(\);\s*markSwatches\(\);/);
  assert.match(js, /"set-stage-swatch-row": "highlight sung wipe colour color preset/, "findable in the settings search");
  const css = readFileSync(new URL("../src/css/style.css", import.meta.url), "utf8");
  assert.match(css, /\.swatch\[aria-pressed="true"\] \{/);
  assert.match(css, /\.swatches \{[^}]*justify-content: flex-start;/, "under the picker, or Down from it skips them");
});
