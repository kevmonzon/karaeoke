// asset-cache.js revalidation (2026-12-09): the SoundFont's URL never changes, so a file swapped in
// DATA_DIR used to be ignored by any device that had cached the old one. audio.js now asks with
// { revalidate: true }: one HEAD compares size + date, a changed file replaces the cached copy.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// --- fakes, installed BEFORE the module loads (it reads `caches` once) --------------------------
class FakeCache {
  constructor() { this.store = new Map(); }
  async match(url) {
    const e = this.store.get(String(url));
    return e ? new Response(e.bytes.slice(0), { headers: e.headers }) : undefined;
  }
  async put(url, res) {
    this.store.set(String(url), { bytes: new Uint8Array(await res.arrayBuffer()), headers: [...res.headers] });
  }
  async delete(url) { return this.store.delete(String(url)); }
  async keys() { return [...this.store.keys()].map((u) => ({ url: u })); }
}
const cache = new FakeCache();
globalThis.caches = { open: async () => cache, keys: async () => ["karaeoke-assets-v1"], delete: async () => true };
const ls = new Map();
globalThis.localStorage = { getItem: (k) => (ls.has(k) ? ls.get(k) : null), setItem: (k, v) => ls.set(k, String(v)), removeItem: (k) => ls.delete(k) };

/** The server: one file per URL; `calls` records every request as "METHOD url". */
const server = { files: new Map(), calls: [], offline: false, headStatus: 200 };
function serve(url, bytes, lastModified) { server.files.set(url, { bytes: new Uint8Array(bytes), lastModified }); }
globalThis.fetch = async (url, opts = {}) => {
  const method = opts.method || "GET";
  server.calls.push(`${method} ${url}`);
  if (server.offline) throw new TypeError("Failed to fetch");
  const f = server.files.get(url);
  if (!f) return new Response(null, { status: 404 });
  if (method === "HEAD" && server.headStatus !== 200) return new Response(null, { status: server.headStatus });
  const headers = { "content-length": String(f.bytes.length), "last-modified": f.lastModified };
  return new Response(method === "HEAD" ? null : f.bytes.slice(0), { headers });
};

const { cachedArrayBuffer, validatorOf } = await import("../src/js/asset-cache.js");

const SF = "/soundfont.sf2";
const bytesOf = (buf) => [...new Uint8Array(buf)];
function reset() { cache.store.clear(); server.files.clear(); server.calls = []; server.offline = false; server.headStatus = 200; }

test("validatorOf: size, date and ETag as the server sent them; empty when none", () => {
  assert.equal(validatorOf(new Headers({ "content-length": "5", "last-modified": "Tue, 09 Dec 2026 14:00:00 GMT" })),
    "5|Tue, 09 Dec 2026 14:00:00 GMT|");
  assert.equal(validatorOf(new Headers({ etag: "\"abc\"" })), "||\"abc\"");
  assert.equal(validatorOf(new Headers()), "");
  assert.equal(validatorOf(undefined), "");
});

test("a miss downloads, returns the bytes and stores them with their validator", async () => {
  reset(); serve(SF, [1, 2, 3], "Mon, 01 Dec 2026 00:00:00 GMT");
  const buf = await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  assert.deepEqual(bytesOf(buf), [1, 2, 3]);
  assert.deepEqual(server.calls, [`GET ${SF}`]);
  const stored = await cache.match(SF);
  assert.equal(stored.headers.get("x-karaeoke-validator"), "3|Mon, 01 Dec 2026 00:00:00 GMT|");
});

test("revalidate, same file: one HEAD, no download, the cached bytes", async () => {
  reset(); serve(SF, [1, 2, 3], "Mon, 01 Dec 2026 00:00:00 GMT");
  await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  server.calls = [];
  let progress = null;
  const buf = await cachedArrayBuffer(SF, (f) => { progress = f; }, { revalidate: true });
  assert.deepEqual(bytesOf(buf), [1, 2, 3]);
  assert.deepEqual(server.calls, [`HEAD ${SF}`]);
  assert.equal(progress, 1, "a hit completes the progress bar");
});

test("revalidate, the file was swapped: downloads the new one and replaces the cached copy", async () => {
  reset(); serve(SF, [1, 2, 3], "Mon, 01 Dec 2026 00:00:00 GMT");
  await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  serve(SF, [9, 8, 7, 6], "Tue, 09 Dec 2026 15:00:00 GMT");     // Rae drops a different SoundFont in
  server.calls = [];
  const buf = await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  assert.deepEqual(bytesOf(buf), [9, 8, 7, 6]);
  assert.deepEqual(server.calls, [`HEAD ${SF}`, `GET ${SF}`]);
  assert.deepEqual(bytesOf(await (await cache.match(SF)).arrayBuffer()), [9, 8, 7, 6]);
  server.calls = [];
  await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  assert.deepEqual(server.calls, [`HEAD ${SF}`], "and the next load is a plain hit again");
});

test("a copy cached before revalidation existed (no validator) is refreshed once", async () => {
  reset(); serve(SF, [4, 5], "Mon, 01 Dec 2026 00:00:00 GMT");
  await cache.put(SF, new Response(new Uint8Array([1, 1, 1, 1, 1])));   // the old code stored no headers
  const buf = await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  assert.deepEqual(bytesOf(buf), [4, 5]);
  assert.deepEqual(server.calls, [`HEAD ${SF}`, `GET ${SF}`]);
  server.calls = [];
  await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  assert.deepEqual(server.calls, [`HEAD ${SF}`]);
});

test("revalidate offline, or on a server error: keeps the cached copy (the app must still start)", async () => {
  reset(); serve(SF, [1, 2, 3], "Mon, 01 Dec 2026 00:00:00 GMT");
  await cachedArrayBuffer(SF, () => {}, { revalidate: true });
  server.offline = true; server.calls = [];
  assert.deepEqual(bytesOf(await cachedArrayBuffer(SF, () => {}, { revalidate: true })), [1, 2, 3]);
  assert.deepEqual(server.calls, [`HEAD ${SF}`]);
  server.offline = false; server.headStatus = 500; server.calls = [];
  assert.deepEqual(bytesOf(await cachedArrayBuffer(SF, () => {}, { revalidate: true })), [1, 2, 3]);
  assert.deepEqual(server.calls, [`HEAD ${SF}`]);
});

test("without revalidate (songs) a hit never touches the network, even if the file changed", async () => {
  reset(); const SONG = "/song/a.kar?rev=1"; serve(SONG, [7], "Mon, 01 Dec 2026 00:00:00 GMT");
  await cachedArrayBuffer(SONG);
  serve(SONG, [8, 8], "Tue, 09 Dec 2026 15:00:00 GMT");
  server.calls = [];
  assert.deepEqual(bytesOf(await cachedArrayBuffer(SONG)), [7]);
  assert.deepEqual(server.calls, []);
});

test("audio.js asks for the SoundFont with { revalidate: true }", () => {
  const src = readFileSync(new URL("../src/js/audio.js", import.meta.url), "utf8");
  assert.match(src, /cachedArrayBuffer\(soundfontUrl,[\s\S]{0,120}?\{ revalidate: true \}\s*\)/);
});
