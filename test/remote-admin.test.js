// The phone's Host tab (Rae, 2026-11-30 — CLAUDE.md §5.59): the phone's pure helpers
// (remote-admin.js), the TV's control description + value gate (settings-ui.js), the glue's `admin`
// command and settings document (remote-glue.js), the host's publishAdmin (remote-host.js), and the
// wiring that keeps the secret name from ever becoming a display name (pinned by text).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  ADMIN_TOKENS_KEY, ADMIN_HEADER, ADMIN_HOLD_MS, readAdminTokens, withAdminToken, createTokenStore,
  helloVerdict, loginMessage, adminRows, docStructureKey, matchesFilter, holdWins,
} from "../src/js/remote-admin.js";
import { describeControl, remoteControlValue, REMOTE_CONTROL_IDS, REMOTE_LOCKED_IDS } from "../src/js/settings-ui.js";
import { createRemoteGlue } from "../src/js/remote-glue.js";
import { createRemoteHost, ADMIN_TRIES } from "../src/js/remote-host.js";

const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
const TOKEN = "A".repeat(43);
const TOKEN2 = "b_-".repeat(15);
const settle = () => new Promise((r) => setImmediate(r));

// --- tokens ------------------------------------------------------------------------------------
test("readAdminTokens keeps only ROOM → token pairs; junk, arrays and __proto__ are dropped", () => {
  assert.deepEqual({ ...readAdminTokens(JSON.stringify({ ABC123: TOKEN })) }, { ABC123: TOKEN });
  for (const raw of [null, "", "not json", "[]", "5", JSON.stringify([TOKEN])]) {
    assert.deepEqual({ ...readAdminTokens(raw) }, {}, String(raw));
  }
  const m = readAdminTokens(JSON.stringify({ abc123: TOKEN, ABC123: "short", XYZ789: 5, OK1234: TOKEN2, __proto__: TOKEN }));
  assert.deepEqual({ ...m }, { OK1234: TOKEN2 });
  assert.equal(Object.getPrototypeOf(m), null);
});

test("withAdminToken: set, replace, remove; the newest five rooms are kept", () => {
  let m = withAdminToken({}, "ABC123", TOKEN);
  assert.deepEqual({ ...m }, { ABC123: TOKEN });
  m = withAdminToken(m, "ABC123", TOKEN2);
  assert.deepEqual({ ...m }, { ABC123: TOKEN2 });
  m = withAdminToken(m, "ABC123", "");
  assert.deepEqual({ ...m }, {});
  assert.deepEqual({ ...withAdminToken({}, "bad room", TOKEN) }, {}, "a malformed room is not stored");
  assert.deepEqual({ ...withAdminToken({}, "ABC123", "x") }, {}, "a malformed token is not stored");
  for (const r of ["ROOMAA", "ROOMBB", "ROOMCC", "ROOMDD", "ROOMEE", "ROOMFF"]) m = withAdminToken(m, r, TOKEN);
  assert.deepEqual(Object.keys(m), ["ROOMBB", "ROOMCC", "ROOMDD", "ROOMEE", "ROOMFF"]);
});

test("createTokenStore reads and writes one localStorage key, and survives a storage that throws", () => {
  const data = {};
  const st = createTokenStore({ getItem: (k) => data[k] ?? null, setItem: (k, v) => { data[k] = v; } });
  assert.equal(st.get("ABC123"), "");
  st.set("ABC123", TOKEN);
  assert.equal(st.get("ABC123"), TOKEN);
  assert.deepEqual(Object.keys(data), [ADMIN_TOKENS_KEY]);
  st.forget("ABC123");
  assert.equal(st.get("ABC123"), "");
  const broken = createTokenStore({ getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } });
  assert.equal(broken.get("ABC123"), "");
  assert.doesNotThrow(() => broken.set("ABC123", TOKEN));
});

// --- what the server said ----------------------------------------------------------------------
test("helloVerdict: only an explicit admin:true asks for a password; busy and offline save nothing", () => {
  assert.equal(helloVerdict(200, { ok: true, admin: true }), "admin");
  assert.equal(helloVerdict(200, { ok: true, admin: false }), "no");
  assert.equal(helloVerdict(200, { ok: true, admin: "true" }), "no");
  assert.equal(helloVerdict(404, null), "no", "a server without the Host tab: an ordinary name");
  assert.equal(helloVerdict(403, { ok: false, error: "no-room" }), "no");
  assert.equal(helloVerdict(429, { ok: false, error: "busy" }), "busy");
  assert.equal(helloVerdict(0, null, true), "offline");
});

test("loginMessage: success is silent; each refusal says what to do", () => {
  assert.equal(loginMessage(200, { ok: true, token: TOKEN }), "");
  assert.equal(loginMessage(401, { ok: false, error: "denied", left: 4 }), "Wrong password.");
  assert.match(loginMessage(401, { ok: false, error: "denied", left: 2 }), /2 tries left/);
  assert.match(loginMessage(401, { ok: false, error: "denied", left: 1 }), /1 try left/);
  assert.match(loginMessage(429, { ok: false, error: "locked", retryIn: 61 }), /wait 2 minutes/);
  assert.match(loginMessage(429, { ok: false, error: "locked", retryIn: 30 }), /wait 1 minute\./);
  assert.match(loginMessage(403, {}), /isn't connected/);
  assert.match(loginMessage(404, {}), /turned off/);
  assert.match(loginMessage(0, null, true), /Couldn't reach/);
  assert.notEqual(loginMessage(200, { ok: true }), "", "a 200 without a token is not a login");
});

// --- the document ------------------------------------------------------------------------------
const DOC = {
  v: 1,
  cats: [
    { title: "🎬 Display", secs: [{ title: "Screen", rows: [
      { id: "set-theme", label: "Theme", type: "select", options: [{ v: "dark", t: "Dark" }, { v: "light", t: "Light" }], value: "dark", text: "Dark" },
      { type: "sub", label: "Edges" },
      { id: "set-overscan", label: "TV edge", type: "range", min: 0, max: 5, step: 0.5, value: 1, text: "1%" },
      { id: "", label: "no id", type: "check" },
      { id: "x", label: "unknown", type: "slider" },
      null,
    ] }] },
    { title: "🎵 Music", secs: [{ title: "Sound", rows: [{ id: "set-loudness", label: "Even out loudness", type: "check", value: true, text: "On" }] }] },
    "junk",
  ],
};

test("adminRows: every usable row with its category and section, in order", () => {
  const rows = adminRows(DOC);
  assert.deepEqual(rows.map((r) => [r.cat, r.sec, r.row.id ?? r.row.type]),
    [["🎬 Display", "Screen", "set-theme"], ["🎬 Display", "Screen", "sub"], ["🎬 Display", "Screen", "set-overscan"],
      ["🎵 Music", "Sound", "set-loudness"]]);
  assert.deepEqual(adminRows(null), []);
  assert.deepEqual(adminRows({ cats: "x" }), []);
});

test("docStructureKey ignores values and their words, and changes with anything else", () => {
  const k = docStructureKey(DOC);
  const vals = structuredClone(DOC);
  vals.cats[0].secs[0].rows[0].value = "light"; vals.cats[0].secs[0].rows[0].text = "Light";
  vals.cats[1].secs[0].rows[0].value = false;
  assert.equal(docStructureKey(vals), k);
  const opts = structuredClone(DOC);
  opts.cats[0].secs[0].rows[0].options.push({ v: "auto", t: "Auto" });
  assert.notEqual(docStructureKey(opts), k);
  const hid = structuredClone(DOC);
  hid.cats[0].secs[0].rows[2].hidden = true;
  assert.notEqual(docStructureKey(hid), k, "a row the TV hides (EQ bands) rebuilds the panel");
});

test("matchesFilter is the TV panel's token-AND rule", () => {
  assert.equal(matchesFilter("Theme Screen Display", ""), true);
  assert.equal(matchesFilter("Theme Screen Display", "display theme"), true);
  assert.equal(matchesFilter("Theme Screen Display", "theme lyrics"), false);
  assert.equal(matchesFilter("Sung colour", "COLOUR"), true);
});

test("holdWins: a phone's change shows until the document agrees or the hold runs out", () => {
  const hold = { v: 3, t: 1000 };
  assert.equal(holdWins(hold, 1, 1000 + 10), true);
  assert.equal(holdWins(hold, 3, 1000 + 10), false, "the TV caught up");
  assert.equal(holdWins(hold, 1, 1000 + ADMIN_HOLD_MS), false, "too old: the TV refused it");
  assert.equal(holdWins(undefined, 1, 0), false);
  assert.equal(holdWins({ v: false, t: 0 }, true, 1), true, "false is a real value");
});

// --- the TV: what a control is, and what it takes -------------------------------------------------
const sel = (opts) => ({ tagName: "SELECT", options: opts.map(([value, textContent, disabled]) => ({ value, textContent, disabled: !!disabled })) });
const input = (type, extra = {}) => ({ tagName: "INPUT", type, ...extra });

test("describeControl reads the element: select options (disabled ones marked), range bounds, the rest", () => {
  assert.deepEqual(describeControl(sel([["dark", " Dark "], ["camera", "Camera", true]])),
    { type: "select", options: [{ v: "dark", t: "Dark" }, { v: "camera", t: "Camera", off: true }] });
  assert.deepEqual(describeControl(input("range", { min: "-12", max: "12", step: "1" })), { type: "range", min: -12, max: 12, step: 1 });
  assert.deepEqual(describeControl(input("range", { min: "", max: "", step: "" })), { type: "range", min: 0, max: 100, step: 1 }, "HTML's defaults");
  assert.deepEqual(describeControl(input("range", { min: "0", max: "1", step: "any" })), { type: "range", min: 0, max: 1, step: 0 });
  assert.deepEqual(describeControl(input("checkbox")), { type: "check" });
  assert.deepEqual(describeControl(input("color")), { type: "color" });
  assert.deepEqual(describeControl(input("text", { maxLength: 24 })), { type: "text", maxLength: 24 });
  assert.deepEqual(describeControl(input("text", { maxLength: -1 })), { type: "text", maxLength: 200 });
  assert.deepEqual(describeControl(input("text", { maxLength: 5000 })), { type: "text", maxLength: 200 });
  assert.deepEqual(describeControl({ tagName: "BUTTON" }), { type: "button" });
  assert.equal(describeControl({ tagName: "DIV" }), null);
  assert.equal(describeControl(null), null);
});

test("remoteControlValue: the second gate — wrong types, unknown options and junk are undefined", () => {
  const check = { type: "check" };
  assert.equal(remoteControlValue(check, true), true);
  assert.equal(remoteControlValue(check, false), false);
  for (const v of ["true", 1, null, undefined]) assert.equal(remoteControlValue(check, v), undefined);

  const select = { type: "select", options: [{ v: "dark" }, { v: "light" }, { v: "camera", off: true }] };
  assert.equal(remoteControlValue(select, "light"), "light");
  for (const v of ["camera", "auto", "", 1, null, "__proto__"]) assert.equal(remoteControlValue(select, v), undefined, String(v));

  const range = { type: "range", min: -12, max: 12, step: 1 };
  assert.equal(remoteControlValue(range, 3), 3);
  assert.equal(remoteControlValue(range, 2.6), 3, "snapped to the step");
  assert.equal(remoteControlValue(range, 1e9), 12, "clamped");
  assert.equal(remoteControlValue(range, -1e9), -12);
  for (const v of [NaN, Infinity, "3", null, true]) assert.equal(remoteControlValue(range, v), undefined, String(v));
  const fine = { type: "range", min: 0, max: 1, step: 0.05 };
  assert.equal(remoteControlValue(fine, 0.35), 0.35, "no float noise");
  assert.equal(remoteControlValue(fine, 0.36), 0.35);
  assert.equal(remoteControlValue({ type: "range", min: -2000, max: 2000, step: 10 }, 0), 0, "0 is a value, not a refusal");
  assert.equal(remoteControlValue({ type: "range", min: 0, max: 1, step: 0 }, 0.333), 0.333, "step any");
  assert.equal(remoteControlValue({ type: "range", min: 0, max: 1, step: 0 }, 5), 1, "step any is clamped too");
  assert.equal(remoteControlValue({ type: "range", min: 0, max: 1, step: 0 }, -5), 0);

  const color = { type: "color" };
  assert.equal(remoteControlValue(color, "#FF2D95"), "#ff2d95");
  for (const v of ["red", "#fff", "#ff2d9", "#ff2d95ff", "javascript:x", 5]) assert.equal(remoteControlValue(color, v), undefined, String(v));

  const text = { type: "text", maxLength: 5 };
  assert.equal(remoteControlValue(text, "Kai"), "Kai");
  assert.equal(remoteControlValue(text, ""), "", "an empty string is a value");
  assert.equal(remoteControlValue(text, "a\u0000b\nc\u007fd"), "abcd", "no control characters on the TV");
  assert.equal(remoteControlValue(text, "123456789"), "12345");
  assert.equal(remoteControlValue(text, "🎤🎤🎤🎤🎤🎤"), "🎤🎤🎤🎤🎤", "cut by code point");
  assert.equal(remoteControlValue(text, 5), undefined);

  assert.equal(remoteControlValue({ type: "button" }, "anything"), true);
  assert.equal(remoteControlValue({ type: "other" }, 1), undefined);
  assert.equal(remoteControlValue(null, 1), undefined);
});

test("REMOTE_CONTROL_IDS: the panel's settings, the melody level and Reset offset — nothing device-bound", () => {
  assert.equal(Object.getPrototypeOf(REMOTE_CONTROL_IDS), null);
  assert.ok(Object.isFrozen(REMOTE_CONTROL_IDS));
  for (const id of ["set-theme", "set-offset", "set-eq-0", "set-eq-9", "set-stage-color", "set-score-host", "set-remote",
    "set-gv-level", "reset-offset"]) assert.equal(REMOTE_CONTROL_IDS[id], true, id);
  for (const id of ["__proto__", "constructor", "mic-enable", "mic-calibrate", "export-data", "import-data", "import-file",
    "settings-reset", "erase-all", "set-search", "volume"]) assert.equal(REMOTE_CONTROL_IDS[id], undefined, id);
  assert.deepEqual([...REMOTE_LOCKED_IDS], ["set-remote"], "Remote itself is changed on the TV only");
});

test("every phone control exists in the TV panel's markup, inside the settings body", () => {
  const html = read("../src/index.html");
  const body = html.slice(html.indexOf('class="settings-body"'));
  for (const id of Object.keys(REMOTE_CONTROL_IDS)) assert.ok(body.includes(`id="${id}"`), id);
});

// --- the glue: the admin command and the settings document ----------------------------------------
function glue(over = {}) {
  const calls = [];
  const timers = [];
  let doc = over.doc || { v: 1, cats: [] };
  const published = [];
  const g = createRemoteGlue({
    settings: { get: () => undefined },
    catalog: { songs: [] }, queue: { list: [], listBy: [], countBy: () => 0, matches: () => false },
    reactions: { handle() {} }, libraryView: {}, durations: { get: () => null },
    getNowPlaying: () => null,
    setStatus: (m) => calls.push(["status", m]),
    storage: { getItem: () => "ROOM42", setItem() {} },
    actions: { applySetting: (...a) => calls.push(["setting", ...a]) },
    admin: over.noAdmin ? null : {
      describe: () => doc,
      apply: (id, value) => { calls.push(["apply", id, value]); return over.apply ? over.apply(id, value) : { id, label: "Theme", text: "Light" }; },
    },
    publishAdmin: (d) => published.push(d),
    setTimer: (fn) => { timers.push(fn); return timers.length; },
  });
  const fire = () => { const fns = timers.splice(0); fns.forEach((f) => f()); };
  return { g, calls, published, fire, setDoc: (d) => { doc = d; } };
}

test("an admin command goes to the panel and the TV says who changed what", () => {
  const { g, calls } = glue();
  g.applyCommand({ type: "admin", id: "set-theme", value: "light", by: "Kai", seq: 1 });
  assert.deepEqual(calls, [["apply", "set-theme", "light"], ["status", "Kai: Theme: Light"]]);
});

test("a refused admin command says nothing; a malformed one never reaches the panel", () => {
  const { g, calls } = glue({ apply: () => null });
  g.applyCommand({ type: "admin", id: "erase-all", value: true, by: "Kai", seq: 1 });
  assert.deepEqual(calls, [["apply", "erase-all", true]]);
  const two = glue();
  two.g.applyCommand({ type: "admin", id: 5, value: true, seq: 1 });
  two.g.applyCommand({ type: "admin", value: true, seq: 2 });
  assert.deepEqual(two.calls, []);
  const none = glue({ noAdmin: true });
  none.g.applyCommand({ type: "admin", id: "set-theme", value: "light", seq: 1 });
  assert.deepEqual(none.calls, []);
});

test("an admin command never reaches the guest `setting` path, and a guest `setting` never the panel", () => {
  const { g, calls } = glue();
  g.applyCommand({ type: "setting", path: "ui.theme", value: "light", seq: 1 });
  assert.deepEqual(calls, [], "ui.theme is not a guest setting");
});

test("adminChanged: settles, publishes only what changed, and `force` re-sends the same document", () => {
  const { g, published, fire, setDoc } = glue({ doc: { v: 1, cats: [{ title: "A" }] } });
  g.adminChanged();
  g.adminChanged();
  assert.equal(published.length, 0, "not at once: the panel syncs after settings.set returns");
  fire();
  assert.equal(published.length, 1, "two changes, one publish");
  g.adminChanged(); fire();
  assert.equal(published.length, 1, "unchanged → not re-sent");
  g.adminChanged(true); fire();
  assert.equal(published.length, 2, "forced");
  setDoc({ v: 1, cats: [{ title: "B" }] });
  g.adminChanged(); fire();
  assert.deepEqual(published.at(-1), { v: 1, cats: [{ title: "B" }] });
});

test("an applied admin command re-describes the panel", () => {
  const { g, published, fire } = glue();
  g.applyCommand({ type: "admin", id: "set-theme", value: "light", by: "Kai", seq: 1 });
  fire();
  assert.equal(published.length, 1);
});

// --- the host: publishAdmin ------------------------------------------------------------------------
function hostWith(fetchImpl) {
  const timers = [];
  const host = createRemoteHost({
    getSnapshot: () => ({ room: "ABC123", now: null, queue: [], settings: {} }),
    applyCommand() {},
    push: false,
    fetchImpl,
    setIntervalImpl: (fn) => { timers.push(fn); return 1; },
    clearIntervalImpl() {},
  });
  return { host, tick: () => timers.forEach((f) => f()) };
}

test("publishAdmin waits for an accepted host POST, then sends {room, doc}; the newest document wins", async () => {
  const posts = [];
  let live = false;
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    posts.push([url, body]);
    if (url === "/api/remote/host") { live = true; return { ok: true, status: 200, json: async () => ({ ok: true, rev: posts.length, commands: [] }) }; }
    return { ok: live, status: live ? 200 : 403, json: async () => ({ ok: live }) };
  };
  const { host } = hostWith(fetchImpl);
  host.publishAdmin({ n: 1 });
  host.publishAdmin({ n: 2 });
  await settle();
  assert.deepEqual(posts.filter(([u]) => u === "/api/remote/admin/doc"), [], "not before the room exists");
  host.start();
  await settle(); await settle();
  assert.deepEqual(posts.filter(([u]) => u === "/api/remote/admin/doc").map(([, b]) => b), [{ room: "ABC123", doc: { n: 2 } }]);
});

test("publishAdmin retries after the next accepted POSTs, then gives up", async () => {
  let docPosts = 0;
  const fetchImpl = async (url) => {
    if (url === "/api/remote/host") return { ok: true, status: 200, json: async () => ({ ok: true, rev: 1 + docPosts * 2, commands: [] }) };
    docPosts++;
    return { ok: false, status: 400, json: async () => ({ ok: false, error: "doc" }) };
  };
  const { host, tick } = hostWith(fetchImpl);
  host.start();
  host.publishAdmin({ n: 1 });
  for (let i = 0; i < ADMIN_TRIES + 3; i++) { await settle(); await settle(); tick(); }
  await settle(); await settle();
  assert.equal(docPosts, ADMIN_TRIES);
});

// --- wiring, pinned by text -----------------------------------------------------------------------
test("the phone checks a name with the server BEFORE it can become the display name", () => {
  const js = read("../src/js/remote.js");
  const submit = js.slice(js.indexOf('$("name-form").onsubmit'), js.indexOf("showToast(`Hi, ${name}!`"));
  const hello = submit.indexOf("await adminHello(name)");
  const save = submit.indexOf("prefs.nickname = name");
  assert.ok(hello > 0 && save > hello, "hello first, then save");
  assert.ok(submit.slice(hello, save).includes('if (verdict !== "no")'), "unsure → nothing saved");
  const nick = js.slice(js.indexOf('$("s-nick").onchange'), js.indexOf('$("s-theme").onchange'));
  assert.ok(nick.indexOf("await adminHello(name)") < nick.indexOf("prefs.nickname = name"));
  assert.ok(!/\$\("s-nick"\)\.oninput/.test(js), "the nickname is not saved per keystroke");
  assert.ok(!/adminPending[^;\n]*savePrefs|prefs\.\w+\s*=\s*adminPending/.test(js), "the secret name is never stored");
});

test("the password field is a password field, and the token rides a header, never a URL", () => {
  const html = read("../src/remote.html");
  assert.match(html, /<input id="admin-pass" type="password" autocomplete="off"/);
  const js = read("../src/js/remote.js");
  assert.ok(!/admin\/doc\?[^`]*token/i.test(js) && !/[?&]token=/.test(js), "no token in a query string");
  assert.match(js, /\[ADMIN_HEADER\]: token/);
  const py = read("../tools/serve.py");
  assert.match(py, new RegExp(`ADMIN_HEADER = "${ADMIN_HEADER}"`), "the phone and the server name the same header");
});

test("app.js re-describes the panel on every settings change, a relay reset and Remote coming on", () => {
  const js = read("../src/js/app.js");
  assert.match(js, /settings\.onChange\(\(\) => remoteGlue\.adminChanged\(\)\)/);
  assert.match(js, /onRelayReset: \(\) => \{ publishCurrentSong\(\); remoteGlue\.adminChanged\(true\); \}/);
  assert.match(js, /remoteHost\.start\(\); publishCurrentSong\(\); remoteGlue\.adminChanged\(true\);/);
  assert.match(js, /publishAdmin: \(doc\) => \{ if \(remoteHost && remoteHost\.running\) remoteHost\.publishAdmin\(doc\); \}/);
});
