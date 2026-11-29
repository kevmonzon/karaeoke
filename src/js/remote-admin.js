/*
 * remote-admin.js — the phone's Host tab (Rae, 2026-11-30; CLAUDE.md §5.59).
 *
 * A phone that types the host's secret NAME where it is asked for a name is asked for the
 * PASSWORD. serve.py checks both against one-way hashes (tools/remote_admin.py) and gives back a
 * token for this one room; with it the phone gets a Host tab: the TV's ⚙ panel, published by the
 * host as data (settings-ui.js remoteDescribe), drawn here, and changed control by control (an
 * `admin` command the relay accepts only with the token, applied on the TV through the same
 * control — remoteApply).
 *
 * Nothing secret lives on the phone: the name and password go to the server once and are dropped;
 * only the token is kept (per room, `karaeoke.remote.admin.v1`). The secret name is never used as
 * the phone's display name — it would show on the TV and on every queue badge.
 *
 * The pure parts are unit-tested (test/remote-admin.test.js); buildAdminPanel draws the DOM.
 */
import { SUNG_COLOUR_PRESETS, isPresetColor } from "./sung-colours.js";

export const ADMIN_TOKENS_KEY = "karaeoke.remote.admin.v1";
export const ADMIN_HEADER = "X-Karaeoke-Admin";
export const ADMIN_HOLD_MS = 4000;   // a phone's change holds against the host's document this long
const ADMIN_ROOMS_MAX = 5;
const TOKEN_RE = /^[A-Za-z0-9_-]{32,64}$/;
const ROOM_RE = /^[A-Z0-9]{4,12}$/;

// ---------------------------------------------------------------------------
// Tokens, per room
// ---------------------------------------------------------------------------
/** Pure: the stored {ROOM: token} map, junk dropped (a null-prototype object). */
export function readAdminTokens(raw) {
  const out = Object.create(null);
  let data = null;
  try { data = typeof raw === "string" ? JSON.parse(raw) : raw; } catch (_) { data = null; }
  if (!data || typeof data !== "object" || Array.isArray(data)) return out;
  for (const [room, token] of Object.entries(data)) {
    if (ROOM_RE.test(room) && typeof token === "string" && TOKEN_RE.test(token)) out[room] = token;
  }
  return out;
}

/** Pure: the map with `room` set to `token` ("" / null removes it), newest last, at most 5 rooms. */
export function withAdminToken(tokens, room, token) {
  const entries = Object.entries(tokens || {}).filter(([r]) => r !== room);
  if (token && TOKEN_RE.test(token) && ROOM_RE.test(room)) entries.push([room, token]);
  return Object.assign(Object.create(null), Object.fromEntries(entries.slice(-ADMIN_ROOMS_MAX)));
}

export function createTokenStore(storage) {
  const read = () => { try { return readAdminTokens(storage && storage.getItem(ADMIN_TOKENS_KEY)); } catch (_) { return readAdminTokens(null); } };
  const write = (m) => { try { storage && storage.setItem(ADMIN_TOKENS_KEY, JSON.stringify(m)); } catch (_) {} };
  return {
    get: (room) => read()[room] || "",
    set: (room, token) => write(withAdminToken(read(), room, token)),
    forget: (room) => write(withAdminToken(read(), room, "")),
  };
}

// ---------------------------------------------------------------------------
// What the server said
// ---------------------------------------------------------------------------
/**
 * Pure: the name check's verdict. "admin" → ask for the password; "no" → an ordinary name (also any
 * answer from a server without the Host tab: an older serve.py, the TV app's own server); "busy" →
 * too many checks, wait; "offline" → the server could not be reached. Only "no" lets a name be saved:
 * the others leave the phone unable to tell, and the secret name must never become a display name.
 */
export function helloVerdict(status, body, failed = false) {
  if (failed) return "offline";
  if (status === 429) return "busy";
  return status === 200 && body && body.ok === true && body.admin === true ? "admin" : "no";
}

/** Pure: the line under the password field for a refused login ("" when it was not refused). */
export function loginMessage(status, body, failed = false) {
  if (failed) return "Couldn't reach the karaoke server — try again.";
  if (status === 200 && body && body.ok === true && body.token) return "";
  if (status === 401) {
    const left = body && Number.isInteger(body.left) ? body.left : null;
    return left !== null && left <= 2
      ? `Wrong password — ${left} ${left === 1 ? "try" : "tries"} left before a 10-minute wait.`
      : "Wrong password.";
  }
  if (status === 429) {
    const mins = Math.max(1, Math.ceil((body && +body.retryIn > 0 ? +body.retryIn : 600) / 60));
    return `Too many tries — wait ${mins} minute${mins === 1 ? "" : "s"}.`;
  }
  if (status === 403) return "The karaoke screen isn't connected right now.";
  if (status === 404) return "Host settings are turned off on this server.";
  return "That didn't work — try again.";
}

// ---------------------------------------------------------------------------
// The document
// ---------------------------------------------------------------------------
const CONTROL_TYPES = new Set(["check", "select", "range", "color", "text", "button", "sub"]);

/** Pure: every row of a settings document with its category and section, in order; rows of an
 *  unknown type and malformed parts are skipped (the document came over the network). */
export function adminRows(doc) {
  const out = [];
  const cats = doc && Array.isArray(doc.cats) ? doc.cats : [];
  cats.forEach((cat, ci) => {
    const secs = cat && Array.isArray(cat.secs) ? cat.secs : [];
    secs.forEach((sec, si) => {
      for (const row of sec && Array.isArray(sec.rows) ? sec.rows : []) {
        if (!row || !CONTROL_TYPES.has(row.type)) continue;
        if (row.type !== "sub" && (typeof row.id !== "string" || !row.id)) continue;
        out.push({ ci, si, cat: String(cat.title || ""), sec: String(sec.title || ""), row });
      }
    });
  });
  return out;
}

/** Pure: the document without its values — when this changes the panel is rebuilt; when only the
 *  values change they are patched in place (a slider being dragged keeps its place and focus). */
export function docStructureKey(doc) {
  const shape = adminRows(doc).map(({ ci, si, cat, sec, row }) => {
    const { value, text, ...rest } = row;
    return [ci, si, cat, sec, rest];
  });
  return JSON.stringify(shape);
}

/** Pure: token-AND, case-insensitive (the TV panel's own search rule). */
export function matchesFilter(text, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return true;
  const hay = String(text || "").toLowerCase();
  return q.split(/\s+/).every((t) => hay.includes(t));
}

/** Pure: is a phone's held change still in charge of what a control shows? It hands over the moment
 *  the host's document shows the same value, or after ADMIN_HOLD_MS. */
export function holdWins(hold, docValue, now, ms = ADMIN_HOLD_MS) {
  return !!hold && now - hold.t < ms && hold.v !== docValue;
}

// ---------------------------------------------------------------------------
// Drawing it
// ---------------------------------------------------------------------------
/**
 * Build the Host tab's panel for `doc` into `body` (its old children replaced).
 * @param {HTMLElement} body
 * @param {object} doc
 * @param {{onSet: (id: string, value: any) => void, openCats: Set<string>}} o
 * @returns {Map<string, {row, input: HTMLElement|null, val: HTMLElement|null, wrap: HTMLElement}>} by control id
 */
export function buildAdminPanel(body, doc, { onSet, openCats }) {
  const d = body.ownerDocument;
  const mk = (tag, cls, text) => {
    const e = d.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const controls = new Map();
  const frag = d.createDocumentFragment();
  let catEl = null, secEl = null, lastCi = -1, lastSi = -1;
  for (const { ci, si, cat, sec, row } of adminRows(doc)) {
    if (ci !== lastCi) {
      catEl = mk("details", "adm-cat");
      catEl.dataset.title = cat;
      catEl.open = openCats.has(cat);
      // "toggle" fires after the change, asynchronously: a filter's own opening is told apart by the
      // panel's data-filtering, set for as long as the search field holds text.
      const thisCatEl = catEl;
      catEl.addEventListener("toggle", () => {
        if (body.dataset.filtering === "1") return;
        if (thisCatEl.open) openCats.add(cat); else openCats.delete(cat);
      });
      catEl.appendChild(mk("summary", "", cat));
      frag.appendChild(catEl);
      lastCi = ci; lastSi = -1;
    }
    const thisCat = catEl;
    if (si !== lastSi) {
      secEl = mk("div", "adm-sec");
      secEl.appendChild(mk("h4", "", sec));
      thisCat.appendChild(secEl);
      lastSi = si;
    }
    if (row.hidden) continue;
    if (row.type === "sub") { secEl.appendChild(mk("div", "adm-sub", row.label || "")); continue; }

    const id = row.id;
    const search = `${row.label || ""} ${row.note || ""} ${sec} ${cat}`;
    let wrap, input = null, val = null;
    const head = mk("span", "", row.label || id);
    if (row.note) { head.append(" "); head.appendChild(mk("em", "muted", row.note)); }
    if (row.locked) { head.append(" "); head.appendChild(mk("em", "muted", "(on the TV only)")); }

    if (row.type === "button") {
      wrap = mk("div", "frow adm-btn-row");
      input = mk("button", "btn", row.label || id);
      input.type = "button";
      input.addEventListener("click", () => onSet(id, true));
      wrap.appendChild(input);
    } else if (row.type === "check") {
      wrap = mk("label", "frow toggle");
      input = mk("input");
      input.type = "checkbox";
      input.addEventListener("change", () => onSet(id, input.checked));
      wrap.append(head, input);
    } else if (row.type === "select") {
      wrap = mk("label", "frow");
      input = mk("select");
      for (const o of Array.isArray(row.options) ? row.options : []) {
        const opt = mk("option", "", String(o.t ?? o.v));
        opt.value = String(o.v);
        if (o.off) opt.disabled = true;
        input.appendChild(opt);
      }
      input.addEventListener("change", () => onSet(id, input.value));
      wrap.append(head, input);
    } else if (row.type === "range") {
      wrap = mk("label", "frow");
      val = mk("em", "adm-val");
      head.append(" ");
      head.appendChild(val);
      input = mk("input");
      input.type = "range";
      input.min = String(row.min); input.max = String(row.max);
      input.step = row.step > 0 ? String(row.step) : "any";
      input.addEventListener("input", () => { val.textContent = input.value; });
      input.addEventListener("change", () => onSet(id, +input.value));
      wrap.append(head, input);
    } else if (row.type === "color") {
      wrap = mk("div", "frow adm-color");
      input = mk("input");
      input.type = "color";
      input.setAttribute("aria-label", row.label || id);
      input.addEventListener("change", () => onSet(id, input.value.toLowerCase()));
      const sw = mk("div", "swatches");
      sw.setAttribute("role", "group");
      sw.setAttribute("aria-label", `${row.label || id} presets`);
      for (const p of SUNG_COLOUR_PRESETS) {
        const b = mk("button", "swatch");
        b.type = "button";
        b.dataset.color = p.color;
        b.setAttribute("aria-label", p.name);
        b.title = p.name;
        b.style.setProperty("--sw", p.color);
        b.addEventListener("click", () => { if (!input.disabled) { input.value = p.color; onSet(id, p.color); } });
        sw.appendChild(b);
      }
      const line = mk("div", "adm-color-line");
      line.append(head, input);
      wrap.append(line, sw);
    } else {
      wrap = mk("label", "frow");
      input = mk("input", "adm-text");
      input.type = "text";
      input.maxLength = row.maxLength > 0 ? row.maxLength : 200;
      input.autocomplete = "off";
      input.spellcheck = false;
      input.addEventListener("change", () => onSet(id, input.value));
      wrap.append(head, input);
    }
    if (input && row.locked) input.disabled = true;
    wrap.dataset.search = search;
    wrap.classList.add("adm-row");
    secEl.appendChild(wrap);
    controls.set(id, { row, input, val, wrap });
  }
  body.replaceChildren(frag);
  return controls;
}

/** Put a value on a control (and its label) without firing anything. */
export function showAdminValue(entry, value, text) {
  const { row, input, val, wrap } = entry;
  if (!input) return;
  if (row.type === "check") input.checked = !!value;
  else if (row.type === "select" || row.type === "text") input.value = String(value ?? "");
  else if (row.type === "range") input.value = String(value);
  else if (row.type === "color") {
    input.value = String(value || "#000000");
    for (const b of wrap.querySelectorAll(".swatch")) b.setAttribute("aria-pressed", String(isPresetColor(input.value, b.dataset.color)));
  }
  if (val) val.textContent = text != null && text !== "" ? String(text) : String(value);
}

/** Show only the rows that match `query`; categories with a match open while it is typed. */
export function filterAdminPanel(body, query, openCats) {
  const active = String(query || "").trim() !== "";
  body.dataset.filtering = active ? "1" : "";
  let any = false;
  for (const cat of body.querySelectorAll(".adm-cat")) {
    let catHas = false;
    for (const sec of cat.querySelectorAll(".adm-sec")) {
      let secHas = false;
      for (const r of sec.querySelectorAll(".adm-row")) {
        const ok = matchesFilter(r.dataset.search, query);
        r.hidden = !ok;
        if (ok) secHas = true;
      }
      for (const s of sec.querySelectorAll(".adm-sub")) s.hidden = active;
      sec.hidden = !secHas;
      if (secHas) catHas = true;
    }
    cat.hidden = !catHas;
    cat.open = active ? catHas : openCats.has(cat.dataset.title);
    if (catHas) any = true;
  }
  return any;
}
