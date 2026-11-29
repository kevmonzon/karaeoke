/*
 * song-end.js — the end-of-song decision, as a pure function of what app.js reads from the
 * active engine at call time (§5.14, §5.23).
 *
 * app.js keeps the state (`current`, `media`, `loadingSong`, …) and asks this ONE predicate from
 * both of its clocks: the rAF loop and the 1 s hidden-tab watchdog. They must agree, which is why
 * the decision lives in one function; it lives in a module of its own so it can be tested in Node,
 * where app.js cannot be imported.
 *
 * YouTube is not decided here: it has no `ended` and fires its own onEnded.
 */

/**
 * @param {object} s
 * @param {boolean} s.loading  a play* has started but does not own the stage yet
 * @param {boolean} s.midi     the active engine is the synth (AudioEngine)
 * @param {boolean} s.ended    the engine's song-scoped `ended` (AudioEngine, VideoEngine, AudioFileEngine)
 * @param {boolean} s.paused   the engine's `paused`
 * @param {number}  s.t        the engine's currentTime, in seconds
 * @param {number}  s.d        the engine's duration, in seconds (0 = not known yet)
 * @returns {boolean} true when the current song has reached its end
 */
export function songHasEnded({ loading, midi, ended, paused, t, d }) {
  // A song that is still LOADING is judged by the PREVIOUS song's engine state. `playMidi`
  // sets `current`/`media` before `await cachedArrayBuffer(url)`, and for that whole window the
  // Sequencer still holds the last song's `isFinished` + its plateaued clock — so the MIDI
  // branch below fired a spurious end on a song that had not started. clearStage() then wiped
  // the lyrics that had just loaded (and np-title, which playMidi never re-sets), and the
  // scheduled advanceQueue() ate the song. MEASURED: three songs burned in 1.5 s.
  // `loading` is exactly "a play* started but doesn't own the stage yet", for all four
  // engines — and the 1 s hidden-tab watchdog inherits the guard because it lives in here.
  if (loading) return false;
  // MIDI. MEASURED IN A BROWSER, and it contradicts what §5.14 used to claim: at the natural
  // end the Sequencer BOTH pauses itself AND raises `isFinished`, with the clock landing
  // exactly on duration (paused:true, ended:true, t === d). So a `!paused` guard vetoes the
  // precise event it was meant to catch, and the queue never advances — the song just sits
  // there finished. Anchor on the CLOCK instead.
  //
  // CORRECTED AGAIN 2026-08-21: that fix then used `t > 0.5` as the stale-flag guard, on the
  // belief that "the title-card hold parks the clock at 0". It does not.
  // `t > 0.5` used to stand in for "this is not a stale flag", and it does not hold: the
  // Sequencer keeps `isFinished` from the PREVIOUS song across loadNewSongList, and the
  // title-card hold leaves ~1.5 s of auto-play residual on the new song's clock — so a
  // just-loaded song read as finished. MEASURED: {ended:true, t:1.55, d:179.46}. Anchor on the
  // clock reaching THIS song's duration, the same way every other engine does; `audio.ended`
  // is now song-scoped too (audio.js `_started`), so both halves have to agree.
  if (midi) return !!ended && d > 0 && t >= d - 0.5;
  // Video/audio elements (A2, 2026-11-29). A media element pauses ITSELF at its end, so the
  // `!paused` test below only catches an end that a check happens to sample in the last 0.15 s
  // while the element still plays. The rAF loop usually does; the 1 s watchdog of a hidden tab
  // mostly does not, and a seek to the very end skips that window at once — the queue stalled.
  // `ended` is the element's own flag, scoped by the engine to the song it loaded AND played
  // (VideoEngine/AudioFileEngine `_started` + `_live`), so it cannot speak for a previous song.
  // A user pause never sets it: a paused element short of its end has ended === false.
  if (ended) return true;
  // `paused` here means the USER paused, so it still guards correctly.
  if (paused) return false;
  return d > 0 && t >= d - 0.15;
}
