/*
 * playback.js — the playback state machine: a song is picked and takes the stage, ends, fails, is
 * skipped or stopped, and the queue moves on (§5.14, §5.23, §5.60). No DOM: the engines, the queue,
 * the timers and every effect on the screen are injected, so node --test drives it
 * (test/playback.test.js) — app.js itself cannot be imported in Node.
 *
 * Who owns what. The machine owns the state only it writes: the end-of-song hand-off (`endGuard`,
 * `endTimer`), the play ticket (`playGen`), `loadingSong`, `armed` and the copies tried
 * (`copyTries`); app.js reads the first three through getters. The rest of the player state —
 * `current`, `currentBy`, `media`, `userPaused`, `autoAdvancing` — is written by app.js's play*
 * paths and its transport too, so it stays app.js's and comes in as `state`: live accessors, read
 * and written at call time, never captured (§5.29 rule 3). A copy taken at construction would
 * describe whatever song was current then.
 *
 * What stays in app.js: the play* paths (they take the stage: they write `current` / `media`),
 * ensureEngine, the rAF loop and the transport. The machine asks them through the deps below.
 */

import { songHasEnded as endDecision } from "./song-end.js";
import { nextCopy } from "./song-groups.js";
import { SCORE_CARD_MS } from "./score-presentation.js";

/** The end-of-song hand-off when no score card shows: the stage holds this long before the queue moves. */
export const END_HOLD_MS = 700;

/** A song's name for a message, never its number (Rae, 2026-11-30). */
export const songTitle = (s) => (s && s.name) || "a song";

/**
 * @param {object} o
 * @param {object} o.state  app.js's player state as live accessors: `current`, `currentBy`,
 *   `userPaused`, `autoAdvancing` (get/set) and `media` (get) — the engine driving the song
 * @param {object} o.synth  the MIDI engine (AudioEngine): `media === synth` is a MIDI song
 * @param {object} o.players  { youtube, video, audio, midi }: (song, gen) => Promise — app.js's
 *   play* paths, each of which takes the stage and bails at `isStale(gen)` after every await
 * @param {() => Promise<boolean>} o.ensureEngine  starts the synth (false: it could not)
 * @param {object} o.queue  queue.js: shift(), length
 * @param {(song: object) => ({group: string, copies: object[]}|null)} o.songInfo  the song's copies,
 *   in the song sheet's order (library-view.js)
 * @param {(song: object, reason: string) => unknown} o.reportUnplayable  writes a file at fault down
 *   (unplayable.js); fire and forget
 * @param {object} o.counter  play-counts.js: start(song), ended(), stop()
 * @param {object} o.durations  duration-hints.js: arm()
 * @param {object} o.score  score-presentation.js: hideCard(), showCard(res)
 * @param {() => (object|null)} o.finishSong  closes out the scoring of the song that just ended (its
 *   card's result, or null) — while `current` / `currentBy` still describe it
 * @param {object} o.settings  get(path) — score.card, read live
 * @param {object} o.ui  { setIdle(on), setStageKind(kind), clearStage(), setPlayIcon(),
 *   setStatus(msg, {error}), showAdjust(msg), push() } — push: the phones hear of it now
 * @param {() => void} [o.onPick]  app.js's own per-pick reset (an AUDIO song's unsynced lines)
 * @param {object} [o.timers]  { setTimeout, clearTimeout } (injected for tests)
 * @param {object} [o.log]  { error(...) }
 */
export function createPlayback({
  state, synth, players, ensureEngine, queue, songInfo, reportUnplayable, counter, durations, score,
  finishSong, settings, ui, onPick = () => {}, timers = null, log = console,
} = {}) {
  if (!state || !queue || !players || !ui) {
    throw new TypeError("createPlayback: state, queue, players and ui are required");
  }
  const T = {
    setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
    clearTimeout: (h) => globalThis.clearTimeout(h),
    ...(timers || {}),
  };

  // Every play* awaits a fetch (and, on the first song, the ~32 MB soundfont) BEFORE it writes the
  // shared player state. Without a generation token the chain that resolves LAST wins even if it was
  // requested first — so a double-click, or picking a second song during a cold start, can leave the
  // title, lyrics and audio describing different songs. Each call takes a ticket; anything stale
  // bails out at its next checkpoint instead of writing.
  let playGen = 0;
  const isStale = (gen) => gen !== playGen;
  // True while a play* is between its first await and actually owning the stage. `armed` flips the
  // instant a user picks a song, but on a COLD START `current` stays null for the seconds the ~32 MB
  // soundfont takes — and the rAF idle branch reads exactly that gap as "nothing playing, something
  // queued" and auto-advances. The user's double-clicked song then loses to whatever was in the
  // queue. Found in a browser, not by a test: it needs a real soundfont load to reproduce.
  let loadingSong = false;
  let armed = false;         // true once the user has started playback (gates the idle auto-advance)
  let endGuard = false, endTimer = null;   // the end-of-song hand-off (endOfSong → advanceQueue)
  let copyTries = null;      // { group, tried: Set<id> } — the copies of one song tried since it was picked (§5.60)

  // Dispatch on the song's kind: VIDEO songs take the (synth-free) video path; MIDI
  // songs take the existing SpessaSynth path.
  async function playNow(song, by = "", { fallback = false } = {}) {
    if (!fallback) copyTries = null;   // a new pick: every copy of it may be tried again (§5.60)
    ui.setIdle(false);   // a song is coming: the home layer gives way (the only setIdle(false))
    // A song picked during the previous song's end-of-song hand-off (the score card's 4.5 s, else
    // 0.7 s) REPLACES that hand-off: its timer would otherwise advance the queue over this song —
    // stop it on an empty queue, or swap in the next one (review R1, 2026-11-24). advanceQueue →
    // playNow from that timer arrives with endTimer already null.
    T.clearTimeout(endTimer); endTimer = null; endGuard = false;
    const gen = ++playGen;
    counter.start(song);   // a new play (Restart is not a new play and does not come through here)
    loadingSong = true;    // suppress the idle auto-advance until this song owns the stage
    durations.arm();       // re-arm the song-length learner for the incoming song
    score.hideCard();      // a new song takes the stage back from the previous song's verdict
    armed = true;          // the user has started playback → the idle queue auto-advance is allowed
    state.currentBy = by || "";   // who queued this song from the remote ("" for host-picked songs)
    onPick();              // drop any pending audio-lyric distribution from a prior song
    try {
      if (song.kind === "youtube") return await players.youtube(song, gen);
      if (song.kind === "video") return await players.video(song, gen);
      if (song.kind === "audio") return await players.audio(song, gen);
      return await players.midi(song, gen);
    } catch (e) {
      // A play* that throws (corrupt file, engine refusal) must not strand the stage.
      log.error("Playback failed:", e);
      if (!isStale(gen)) {
        // e.userMessage: the page cannot run the synth at all (insecure) — another copy may still play
        // (audio, video), but this file is not at fault.
        onSongFailed({ song, fault: !(e && e.userMessage), reason: String((e && (e.userMessage || e.message)) || e),
          message: e && e.userMessage
            ? `Could not play "${song.name || "that song"}": ${e.userMessage}.`
            : `Could not play "${song.name || "that song"}" — skipping.` });
      }
    } finally {
      if (gen === playGen) loadingSong = false;   // a newer play owns the flag now
      // A song change is the one transition phones can't extrapolate through (their local
      // lyric clock has to re-base and their Lyrics tab refetches), so push the moment the
      // new song is loaded instead of waiting for the next ~1 s host tick.
      ui.push();
    }
  }

  function advanceQueue() {
    const taken = queue.shift();
    if (taken) playNow(taken.song, taken.by);
    else {
      state.media.stop();      // nothing more queued → halt the active engine
      state.current = null; state.autoAdvancing = false;
      ui.clearStage();         // blank the lyrics + reset the seek bar/time once playback ends
      ui.setPlayIcon();
      // Nothing loaded, nothing queued → the home layer. One of EXACTLY three places the stage goes
      // idle (the others: onSongFailed with an empty queue, and stopSong — MediaStop). Never
      // clearStage(), which also runs between queued songs, where the home layer must not flash.
      // playNow() ends idle.
      ui.setIdle(true);
      ui.setStageKind("");
      // `current` is cleared: the phones hear of it now, as after stopSong — no playNow follows to
      // push, and the next ~1 s tick would leave the ended song on their screens until then.
      ui.push();
    }
  }

  // End the current song: clear the stage (which also unloads the video / YouTube player, so
  // YouTube never gets to paint its suggested-videos end screen) then advance the queue. Guarded
  // so the rAF end-detection and YouTube's ENDED event can't both fire it.
  function endOfSong() {
    if (endGuard) return;
    endGuard = true;
    counter.ended();   // a natural end counts the play (if it ever sounded)
    // Close out scoring BEFORE clearStage(), which drops the singer (currentBy) the card needs.
    // `current` stays the ended song through the hand-off below (the keys and the phone's ▶ ignore
    // it while endGuard is set); advanceQueue replaces or clears it.
    // A throw here (the scoring) must not strand the hand-off: endGuard is already set, and without
    // the timer below nothing would clear it — every later end, ▶ and seek would be refused.
    let res = null;
    try { res = finishSong(); }
    catch (e) { log.error("Could not close out the song's score:", e); }
    ui.clearStage();
    if (res) {
      score.showCard(res);
      // The card is role=status, but a modal panel makes the stage (the footer's status line
      // included) inert, which hides it from assistive tech; the toast is outside the stage, so it
      // says the same thing.
      if (settings.get("score.card")) {
        const title = (res.song && res.song.name) || "(untitled)";
        // The card's words — and its 🎲, so a fun score is not heard as a real one (score.funLabel).
        const dice = res.mode === "fun" && settings.get("score.funLabel") !== false ? "🎲 " : "";
        ui.setStatus(`${title}: ${dice}${res.score}, ${res.comment || res.band.label}`);
      }
    }
    // Hold the stage while the score is up — the verdict is half the point of a videoke night,
    // and the next song's title card would otherwise land on top of it.
    const hold = res && settings.get("score.card") ? SCORE_CARD_MS : END_HOLD_MS;
    endTimer = T.setTimeout(() => { endGuard = false; endTimer = null; advanceQueue(); }, hold);
  }

  // The ONE path for "move on to the next song now" — the ⏭ button, the phone's Next, and any
  // failure. endGuard only ever protected endOfSong from itself, so a Next click inside the
  // 700 ms hand-off window used to land a SECOND advanceQueue() and skip an extra song.
  function skipCurrent() {
    counter.stop();          // skipped before 30 s: not a play
    // A song still loading is skipped too (review R37): its play* bails at its next checkpoint and
    // its `finally` no longer owns the flag — as stopSong does. Without this, Next with an empty
    // queue showed the home layer and the loading song then took the stage anyway.
    if (loadingSong) { playGen++; loadingSong = false; }
    T.clearTimeout(endTimer);
    endTimer = null;
    endGuard = false;
    score.hideCard();
    advanceQueue();
  }

  // A song that cannot play must not strand the stage. Its next copy plays instead, sung by the same
  // singer, when the song has one not yet tried (Rae, 2026-11-30 — §5.60; song-groups.js nextCopy);
  // else the queue moves on as before. A file at fault (`fault`: refused, undecodable, missing) is
  // reported to the server's list (unplayable.js) for Rae to remove later.
  // o.song: the song that failed (`current` when absent) · o.message: the toast when no copy is left.
  function onSongFailed({ song = state.current, fault = false, reason = "", message = "" } = {}) {
    const by = state.currentBy;
    counter.stop();
    // Silence whatever still sounds, in BOTH branches below (A3). A MIDI song that fails had written
    // `current`/`media` without pausing the MIDI song it was replacing, and clearStage() unloads the
    // video / YouTube / audio-file engines but never the synth: the old song played on under the home
    // layer (empty queue) with every control dead — they all need `current` — or under the next song's
    // title while its file downloaded (queued). advanceQueue's empty branch and stopSong stop it too.
    state.media.stop();
    state.current = null;
    ui.clearStage();
    ui.setPlayIcon();
    if (song && fault) reportUnplayable(song, reason);
    const next = song ? nextCopyOf(song) : null;
    if (next) {
      ui.setStatus(`Couldn't play this copy of "${songTitle(song)}" — trying the next one.`, { error: true });
      playNow(next, by, { fallback: true });
      return;
    }
    if (message) ui.setStatus(message, { error: true });
    if (queue.length) skipCurrent();
    else {   // nothing to fall back to → the home layer; the phones hear it now, as at a song's end (F1)
      ui.setIdle(true); ui.setStageKind("");
      ui.push();
    }
  }

  /** The copy of `song`'s song to try after `song` failed, or null (none left, or no song group). */
  function nextCopyOf(song) {
    const info = songInfo(song);
    if (!info) return null;
    if (!copyTries || copyTries.group !== info.group) copyTries = { group: info.group, tried: new Set() };
    copyTries.tried.add(song.id);
    return nextCopy(info.copies, song, copyTries.tried);
  }

  // True when the active engine has reached the end of the current song. MIDI reports via
  // `ended` (song-scoped, §5.14) with the clock on its duration — the Sequencer pauses itself at its
  // natural end, so `paused` alone proves nothing; video/audio report through their own song-scoped
  // `ended` too (A2), else a sample in their last 0.15 s while still playing; YouTube fires its own
  // onEnded. The decision itself is pure (song-end.js, where the measurements behind each branch are
  // written down); the state goes in as call-time values (§5.29 rules 1–2).
  function songHasEnded() {
    const current = state.current, media = state.media;
    if (!current || !media) return false;
    return endDecision({
      loading: loadingSong,
      midi: media === synth,
      ended: !!media.ended,          // YouTube has none: it ends through onEnded
      paused: media.paused,
      t: media.currentTime,
      d: media.duration,
    });
  }

  // MediaStop: stop and clear the stage; the queue is kept (§4.3).
  function stopSong() {
    if (!state.current && !loadingSong) return false;
    playGen++;               // a play* still awaiting its file or engine bails at its next checkpoint
    loadingSong = false;     // …and its `finally` no longer owns the flag, so release it here
    T.clearTimeout(endTimer); endTimer = null; endGuard = false;   // no hand-off to the next song
    score.hideCard();
    counter.stop();
    state.media.stop();
    state.current = null;
    armed = false;           // the idle auto-advance must not start the kept queue again
    state.autoAdvancing = false;
    state.userPaused = false;
    ui.clearStage();
    ui.setPlayIcon();
    // The THIRD deliberate setIdle(true) caller, beside advanceQueue's empty branch and
    // onSongFailed with an empty queue: a stopped stage is the home layer, whatever is queued.
    ui.setIdle(true);
    ui.setStageKind("");
    ui.push();
    ui.showAdjust("Stopped");
    return true;
  }

  async function remotePlay() {
    // The end-of-song hand-off: the ended song is still `current`, but there is nothing to play
    // or pause until the next one takes the stage (review R12).
    if (endGuard) return;
    // Nothing on the stage yet: start the queue — unless a song is already on its way (the first
    // MIDI song waits for the soundfont with `current` still null), which ▶ must not replace (R3).
    if (!state.current) { if (!loadingSong && queue.length) advanceQueue(); return; }
    if (state.media === synth && !(await ensureEngine())) return;
    if (state.media.paused) state.media.play();
    state.userPaused = false;
    ui.setPlayIcon();
  }

  // The rAF loop's idle branch: nothing is playing and it wasn't a deliberate pause → play the next
  // queued song. (`armed` gates this to after the user has started playback, so a restored queue
  // on a fresh load is NOT auto-played — there's no user gesture yet.)
  function idleAdvance() {
    if (armed && !state.current && !loadingSong && !state.autoAdvancing && !state.userPaused && queue.length) {
      state.autoAdvancing = true;
      advanceQueue();
    }
  }

  return {
    playNow, advanceQueue, endOfSong, skipCurrent, onSongFailed, songHasEnded, stopSong, remotePlay,
    idleAdvance,
    /** Is the play that took ticket `gen` outlived by a newer one (or a skip / stop)? */
    isStale,
    /** The newest play's ticket. */
    get playGen() { return playGen; },
    /** A play* has started but does not own the stage yet. */
    get loadingSong() { return loadingSong; },
    /** The end-of-song hand-off is running: `current` is still the song that ended. */
    get endGuard() { return endGuard; },
  };
}
