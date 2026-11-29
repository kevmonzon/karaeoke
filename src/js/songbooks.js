/*
 * songbooks.js — the songbooks this library knows, as the server lists them. Shared by the TV and
 * the phone.
 *
 * A songbook is a tag at the end of a filename ("05973 - Police - Roxanne - SBA.kar"). The code
 * names only the two built in — MY (your own songs, "My songs") and MIDI. Every other songbook is
 * the library's own (data/songbooks.json, tools/songbooks.py) and reaches the browser as a list:
 * song-catalog.json "songbooks"."books" (catalog.js load) and the compact body's "songbooks"
 * (compact-catalog.js → remote.js). Each row: {tag, name, digits?}; the list's order is the number
 * search's order. setSongbooks() replaces the table this module answers from; until it is called
 * (or for a catalogue that has no list) only the built-ins are known.
 */

/** The songbooks every library has, in their default order. */
export const BUILTIN_SONGBOOKS = Object.freeze([
  Object.freeze({ tag: "MY", name: "My songs" }),
  Object.freeze({ tag: "MIDI", name: "MIDI" }),
]);

const TAG = /^[A-Z][A-Z0-9]{0,15}$/;

/**
 * Pure: a server's list → a frozen table `{ order: string[], names: {tag: name}, digits: {tag: n} }`
 * (null-prototype maps). A row that is not `{tag: a tag, name?: string, digits?: 1–9}` is skipped, as
 * is a tag seen before; a missing or blank name is the tag. MY and MIDI are added when the list
 * leaves them out (MY first, MIDI last), with their built-in names. Anything not an array → the
 * built-ins alone.
 */
export function readSongbooks(list) {
  const order = [];
  const names = Object.create(null);
  const digits = Object.create(null);
  for (const row of Array.isArray(list) ? list : []) {
    if (!row || typeof row !== "object" || typeof row.tag !== "string" || !TAG.test(row.tag)) continue;
    if (row.tag in names) continue;
    const name = typeof row.name === "string" && row.name.trim() ? row.name.trim() : row.tag;
    order.push(row.tag);
    names[row.tag] = name;
    if (Number.isInteger(row.digits) && row.digits >= 1 && row.digits <= 9) digits[row.tag] = row.digits;
  }
  for (const b of BUILTIN_SONGBOOKS) {
    if (b.tag in names) continue;
    if (b.tag === "MY") order.unshift(b.tag); else order.push(b.tag);
    names[b.tag] = b.name;
  }
  return Object.freeze({ order: Object.freeze(order), names: Object.freeze(names), digits: Object.freeze(digits) });
}

let table = readSongbooks([]);

/** Replace the table (catalog.js load, remote.js after the compact catalogue). Returns the new table. */
export function setSongbooks(list) {
  table = readSongbooks(list);
  return table;
}

/** A songbook's screen name: the table's; a tag it does not know as itself; "" (no songbook) → "". */
export function songbookName(tag) {
  if (typeof tag !== "string" || !tag) return "";
  return tag in table.names ? table.names[tag] : tag;
}

/** How many digits a songbook pads its numbers to ("05973"); 0 when it sets none or is unknown. */
export function numberDigits(tag) {
  return typeof tag === "string" && tag in table.digits ? table.digits[tag] : 0;
}

/** The tags in number-search order (a new array each call: callers may keep it). */
export function numberOrder() {
  return table.order.slice();
}
