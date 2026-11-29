/*
 * library-settings.js — Settings → Library (song packs, step M4): what data/song-catalog.json
 * holds, whether the songs on disk changed since it was built, and a Rebuild button.
 *
 * The server builds the catalog (tools/song_catalog.py, in two phases: the files in seconds, then
 * the songs). This module only reads and asks:
 *   GET  /api/library/status   counts, the build's progress, "changed", canRebuild
 *   GET  /api/library/notices  the problems and notes, problems first (read when they are opened)
 *   POST /api/library/rebuild  202, and the build runs on the server
 * The button shows only when the server says canRebuild: the request came from this computer,
 * the same check as the kiosk Exit button (kiosk.js). A phone or a TV box never sees it, and the
 * server refuses their POST anyway.
 *
 * Polling: once at app start (a small dot on the gear when the songs changed), on opening
 * Settings, every 2 s while a build runs, and every 60 s while Settings stays open.
 * The app never rebuilds on its own.
 *
 * When a rebuild this page started has finished (no build running, phase 2, no error), a line
 * "Song list rebuilt." with a Reload button shows under the button (M5): the song list in use is
 * the one loaded at start, and Reload loads the new one. There is no live re-index.
 */

export const POLL_BUILDING_MS = 2000;
export const POLL_OPEN_MS = 60000;
export const NOTICES_SHOWN = 200;
export const CHANGED_HINT = "Your songs changed since the last build.";
export const GEAR_CHANGED_TITLE = "Settings: your songs changed since the last build";
export const REBUILT_TEXT = "Song list rebuilt.";
export const RELOAD_LABEL = "Reload";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const defaultFetch = (...a) => globalThis.fetch(...a);

/** 51469 → "51,469" (the same in every locale, unlike toLocaleString). */
export function formatCount(n) {
  const v = Math.round(Number(n) || 0);
  return String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** (1, "song") → "1 song"; (2, "song") → "2 songs". */
export function plural(n, one, many = `${one}s`) {
  return `${formatCount(n)} ${Number(n) === 1 ? one : many}`;
}

/**
 * The server's "built" time as it reads on the server's own clock:
 * "2026-11-29T14:02:31+08:00" → "29 Nov, 14:02". "" when it is not such a time.
 */
export function formatBuilt(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso || ""));
  if (!m) return "";
  const month = MONTHS[Number(m[2]) - 1];
  if (!month) return "";
  return `${Number(m[3])} ${month}, ${m[4]}:${m[5]}`;
}

const isCount = (v) => Number.isFinite(v) && v >= 0;

/** The summary line: "51,469 songs · 99,309 files · 4 sources · built 29 Nov, 14:02". */
export function summaryText(status) {
  if (!status || status.ok !== true) return "The song list's status could not be read.";
  if (!status.exists) return "No song list yet.";
  const parts = [];
  if (isCount(status.songs)) parts.push(plural(status.songs, "song"));
  if (isCount(status.files)) parts.push(plural(status.files, "file"));
  if (isCount(status.sources)) parts.push(plural(status.sources, "source"));
  const built = formatBuilt(status.built);
  if (built) parts.push(`built ${built}`);
  return parts.join(" · ");
}

/** A build's progress: "Reading files…" (phase 1), "Grouping songs… 40%" (phase 2). */
export function progressText(progress) {
  if (!progress) return "";
  if (progress.phase === 2) {
    const { done, total } = progress;
    if (Number.isFinite(done) && Number.isFinite(total) && total > 0) {
      const pct = Math.max(0, Math.min(100, Math.floor((done * 100) / total)));
      return `Grouping songs… ${pct}%`;
    }
    return "Grouping songs…";
  }
  return "Reading files…";
}

/** "3 problems · 12 notes"; "" when there are none at all. */
export function noticeCountText(problems, notes) {
  const p = isCount(problems) ? problems : 0;
  const n = isCount(notes) ? notes : 0;
  if (!p && !n) return "";
  return `${plural(p, "problem")} · ${plural(n, "note")}`;
}

/** Problems first, then notes, each kept in the order given; at most `limit`. */
export function orderNotices(list, limit = NOTICES_SHOWN) {
  const rows = Array.isArray(list) ? list.filter((n) => n && typeof n === "object") : [];
  const problems = rows.filter((n) => n.level === "problem");
  const notes = rows.filter((n) => n.level !== "problem");
  return problems.concat(notes).slice(0, Math.max(0, limit));
}

/** One notice as a line of text: "Problem · songs/Old Song - Tape.wma: format not supported". */
export function noticeText(n) {
  const level = n && n.level === "problem" ? "Problem" : "Note";
  const path = String((n && n.path) || "");
  const text = String((n && n.text) || "");
  return path ? `${level} · ${path}: ${text}` : `${level}: ${text}`;
}

/** The gear's dot: the songs changed since the last build, and no build is running. */
export function showsDot(status) {
  return !!(status && status.ok === true && status.changed === true && !status.building);
}

/** When to ask again: 2 s while a build runs, 60 s while Settings is open, else not at all. */
export function nextPollMs(status, open) {
  if (status && status.ok === true && status.building) return POLL_BUILDING_MS;
  return open ? POLL_OPEN_MS : null;
}

/** GET /api/library/status → the status, or null when it cannot be read. Never throws. */
export async function fetchStatus({ fetchFn = defaultFetch } = {}) {
  try {
    const r = await fetchFn("/api/library/status", { cache: "no-store" });
    if (!r || !r.ok) return null;
    const j = await r.json();
    return j && j.ok === true ? j : null;
  } catch {
    return null;
  }
}

/** GET /api/library/notices → {total, notices}, or null. Never throws. */
export async function fetchNotices({ fetchFn = defaultFetch } = {}) {
  try {
    const r = await fetchFn("/api/library/notices", { cache: "no-store" });
    if (!r || !r.ok) return null;
    const j = await r.json();
    return j && j.ok === true && Array.isArray(j.notices) ? j : null;
  } catch {
    return null;
  }
}

/** POST /api/library/rebuild. Resolves "started" (202) or "running" (409); rejects otherwise. */
export async function requestRebuild({ fetchFn = defaultFetch } = {}) {
  const r = await fetchFn("/api/library/rebuild", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  if (r.status === 202) return "started";
  if (r.status === 409) return "running";
  let j = null;
  try { j = await r.json(); } catch { /* not JSON: the status says enough */ }
  throw new Error((j && j.error) || `HTTP ${r.status}`);
}

/**
 * Wire Settings → Library and the gear's dot. Resolves the controller, or null when the page has
 * no Library section. Elements (by id): #settings-panel (its "open" class says Settings is open),
 * #btn-settings, and inside the section #lib-summary, #lib-changed, #lib-progress, #lib-error,
 * #lib-rebuild, #lib-notices (a <details>), #lib-notices-count, #lib-notices-list. The rebuilt
 * line (#lib-rebuilt) is made here, beside #lib-rebuild, the first time it shows.
 * @param {object} [o]
 * @param {Document} [o.doc]
 * @param {Function} [o.fetchFn]
 * @param {(fn: Function, ms: number) => any} [o.setTimer]
 * @param {(t: any) => void} [o.clearTimer]
 * @param {Function} [o.Observer]  MutationObserver (absent: Settings is checked on each poll only)
 * @param {() => void} [o.reload]  the Reload button's action (default location.reload())
 */
export function initLibrarySettings({
  doc = globalThis.document,
  fetchFn = defaultFetch,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (t) => clearTimeout(t),
  Observer = globalThis.MutationObserver,
  reload = () => globalThis.location.reload(),
} = {}) {
  const $ = (id) => (doc && typeof doc.getElementById === "function" ? doc.getElementById(id) : null);
  const el = {
    panel: $("settings-panel"), gear: $("btn-settings"),
    summary: $("lib-summary"), changed: $("lib-changed"), progress: $("lib-progress"),
    error: $("lib-error"), rebuild: $("lib-rebuild"), notices: $("lib-notices"),
    noticesCount: $("lib-notices-count"), noticesList: $("lib-notices-list"),
  };
  if (!el.summary) return null;
  const gearTitle = el.gear ? el.gear.title : "";
  let status = null;
  let timer = null;
  let pending = null;
  let noticesFor = null;          // the "built" whose notices the list shows
  let wasOpen = false;
  let message = "";               // a refused rebuild: shown until the next press or build
  let startedHere = false;        // this page's Rebuild started the build that is running
  let rebuilt = false;            // …and it finished: "Song list rebuilt." + Reload
  let rebuiltLine = null;

  const isOpen = () => !!(el.panel && el.panel.classList && el.panel.classList.contains("open"));
  const show = (node, on) => { if (node) node.hidden = !on; };

  function render() {
    const s = status;
    el.summary.textContent = summaryText(s);
    show(el.changed, !!(s && s.ok && s.exists && s.changed && !s.building));
    if (el.progress) el.progress.textContent = s && s.building ? progressText(s.progress) : "";
    show(el.progress, !!(s && s.building));
    const err = message || (s && s.error ? `The last rebuild failed: ${s.error}` : "");
    if (el.error) el.error.textContent = err;
    show(el.error, !!err);
    if (el.rebuild) {
      show(el.rebuild, !!(s && s.canRebuild === true));
      el.rebuild.disabled = !!(s && s.building);
    }
    if (rebuilt) show(rebuiltEl(), true);
    else show(rebuiltLine, false);
    const counts = s ? noticeCountText(s.problems, s.notes) : "";
    if (el.noticesCount) el.noticesCount.textContent = counts;
    show(el.notices, !!counts && !!(s && s.exists));
    if (el.gear) {
      const dot = showsDot(s);
      if (dot) el.gear.setAttribute("data-lib-changed", "");
      else el.gear.removeAttribute("data-lib-changed");
      el.gear.title = dot ? GEAR_CHANGED_TITLE : gearTitle;
    }
  }

  /** The rebuilt line, made on first use and put after the Rebuild button (or the summary). */
  function rebuiltEl() {
    if (rebuiltLine) return rebuiltLine;
    const line = doc.createElement("div");
    line.id = "lib-rebuilt";
    line.className = "hint sub";
    line.setAttribute("role", "status");
    const text = doc.createElement("span");
    text.textContent = `${REBUILT_TEXT} `;
    const button = doc.createElement("button");
    button.type = "button";
    button.className = "reset-btn";
    button.textContent = RELOAD_LABEL;
    button.addEventListener("click", () => reload());
    line.appendChild(text);
    line.appendChild(button);
    const anchor = el.rebuild || el.summary;
    const parent = anchor.parentNode;
    if (parent && typeof parent.insertBefore === "function") parent.insertBefore(line, anchor.nextSibling);
    else if (parent && typeof parent.appendChild === "function") parent.appendChild(line);
    rebuiltLine = line;
    return line;
  }

  async function loadNotices() {
    if (!el.noticesList || !status || noticesFor === status.built) return;
    const built = status.built;
    const got = await fetchNotices({ fetchFn });
    if (!got) return;
    const rows = orderNotices(got.notices);
    el.noticesList.textContent = "";
    for (const n of rows) {
      const li = doc.createElement("li");
      li.textContent = noticeText(n);          // filenames are data: text, never markup
      if (n.level === "problem") li.className = "lib-problem";
      el.noticesList.appendChild(li);
    }
    if (got.total > rows.length) {
      const li = doc.createElement("li");
      li.textContent = `… and ${formatCount(got.total - rows.length)} more`;
      el.noticesList.appendChild(li);
    }
    noticesFor = built;
  }

  function schedule() {
    if (timer !== null) clearTimer(timer);
    timer = null;
    const ms = nextPollMs(status, isOpen());
    if (ms !== null) timer = setTimer(() => { timer = null; refresh(); }, ms);
  }

  function refresh() {
    if (pending) return pending;
    pending = (async () => {
      try {
        const was = status;
        status = await fetchStatus({ fetchFn });
        if (was && status && was.building && !status.building) message = "";
        if (startedHere && status && status.ok === true && !status.building) {
          startedHere = false;
          rebuilt = status.phase === 2 && !status.error;
        }
        render();
        if (el.notices && el.notices.open && isOpen()) await loadNotices();
      } catch (e) {
        console.error("Settings → Library:", e);   // a display problem must not stop the polling
      }
    })().finally(() => { pending = null; schedule(); });
    return pending;
  }

  if (el.rebuild) {
    el.rebuild.addEventListener("click", async () => {
      if (el.rebuild.disabled) return;
      el.rebuild.disabled = true;
      message = "";
      rebuilt = false;
      try {
        if ((await requestRebuild({ fetchFn })) === "started") startedHere = true;
      } catch (e) {
        message = `Couldn't rebuild: ${(e && e.message) || e}`;
      }
      await refresh();
    });
  }
  if (el.notices) {
    el.notices.addEventListener("toggle", () => { if (el.notices.open) loadNotices(); });
  }
  if (el.panel && typeof Observer === "function") {
    new Observer(() => {
      const open = isOpen();
      if (open === wasOpen) return;
      wasOpen = open;
      if (open) refresh(); else schedule();
    }).observe(el.panel, { attributes: true, attributeFilter: ["class"] });
  }

  const ready = refresh();          // once at app start: the gear's dot
  return {
    ready,
    refresh,
    status: () => status,
    stop() { if (timer !== null) clearTimer(timer); timer = null; },
  };
}
