/*
 * unplayable.js — song files that would not play in the app (Rae, 2026-11-30 — CLAUDE.md §5.60).
 *
 * When a copy fails, app.js plays the song's next copy (song-groups.js nextCopy) and, when the
 * failure is the FILE's own fault, reports it here: POST /api/unplayable {filename, kind, reason}.
 * serve.py keeps the list in DATA_DIR/unplayable.json for Rae to review and remove later; the app
 * never reads it back to pick copies.
 *
 * The file's fault: the synth refused it, it could not be decoded, it is not in the library any
 * more (404), or its bytes could not be read as MIDI. NOT the file's fault: the network, the
 * server, or a page that cannot run the synth at all (an insecure page) — those still try the next
 * copy, but nothing is written down.
 */

/** The longest reason sent (serve.py keeps the same). */
export const UNPLAYABLE_REASON_MAX = 200;

/**
 * Pure: was a failed song-file read the file's fault? An HTTP 404 / 410 (not in the library) is;
 * any other HTTP status (the server) and a network failure (fetch's TypeError) are not; an error
 * with no status that is not a network error (the bytes would not inflate as MIDI) is.
 */
export function readFailureIsFile(err) {
  if (!err) return false;
  const status = Number(err.status);
  if (Number.isInteger(status) && status > 0) return status === 404 || status === 410;
  return !(err instanceof TypeError);
}

/** Pure: a media element's MediaError code that blames the file — 3 DECODE, 4 SRC_NOT_SUPPORTED
 *  (the browser says 4 for a file it cannot play, and for a 404). 1 ABORTED and 2 NETWORK do not. */
export function mediaFailureIsFile(code) {
  return code === 3 || code === 4;
}

/** Pure: the body POST /api/unplayable takes, or null when there is nothing to report. */
export function unplayableBody(song, reason) {
  if (!song || typeof song.filename !== "string" || !song.filename) return null;
  if (!["midi", "audio", "video"].includes(song.kind)) return null;
  const why = [...String(reason ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim()]
    .slice(0, UNPLAYABLE_REASON_MAX).join("");
  return { filename: song.filename, kind: song.kind, reason: why };
}

/** Report one failed file. Fire and forget: a failure here must never reach the player. */
export function reportUnplayable(song, reason, fetchImpl = (...a) => globalThis.fetch(...a)) {
  const body = unplayableBody(song, reason);
  if (!body) return Promise.resolve(false);
  try {
    return Promise.resolve(fetchImpl("/api/unplayable", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      keepalive: true,
    })).then((r) => !!(r && r.ok), () => false);
  } catch (_) {
    return Promise.resolve(false);
  }
}
