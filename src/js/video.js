/*
 * video.js — VideoEngine: the playback path for VIDEO karaoke songs.
 *
 * A karaoke video already has its lyrics burned into the picture and carries no
 * MIDI note data, so there is no synth, no soundfont, no lyric/melody parsing — it
 * is just a <video> element. VideoEngine exposes the SAME transport surface as
 * AudioEngine (play/pause/toggle/stop/restart/seek + currentTime/duration/paused +
 * setVolume/setTempo) so app.js can drive whichever engine owns the current song
 * through one `media` handle.
 *
 * OFFSET (the one twist): the offset feature is retained for video, but it can only
 * move the AUDIO — the lyrics are painted into the frames, so the picture is the
 * fixed reference. We therefore split the two streams: the <video> element plays the
 * PICTURE (muted), and a separate <audio> element plays the SOUND from the same file,
 * its clock shifted relative to the picture. Sign matches MIDI:
 *   offsetMs > 0  → picture/lyrics LEAD the sound (audio lags behind the picture)
 *   offsetMs < 0  → sound leads the picture
 * i.e. audioTime = pictureTime − offsetMs/1000 (clamped ≥ 0). We re-align on
 * load/seek/offset-change and gently correct drift while playing.
 *
 * KEY / VOLUME: the sound element (#kva) is routed through the shared KeyShiftChain
 * (pitch-chain.js) so a video can be transposed in real time (stereo) and boosted past
 * 100%. The chain is an effect in the graph — it doesn't touch the element's clock, so
 * the offset/drift sync below is unaffected. #kva still STREAMS over HTTP (videos are
 * large); only its decoded output is tapped into WebAudio.
 */

import { KeyShiftChain } from "./pitch-chain.js";
import { MediaEngineBase } from "./media-engine.js";

const DRIFT_TOLERANCE = 0.08; // seconds of picture↔sound drift we allow before nudging
// A15: a lead-in shorter than this counts as done, so a picture that stalls a hair short of the
// offset never re-arms a near-zero timer over and over.
const LEAD_MIN = 0.02;

export class VideoEngine extends MediaEngineBase {
  /**
   * @param {HTMLVideoElement} videoEl  the picture element (#kv), kept muted
   * @param {HTMLAudioElement} audioEl  the sound element (#kva)
   * @param {import('./audio.js').AudioEngine} audioEngine  shared engine (context + worklet)
   */
  constructor(videoEl, audioEl, audioEngine) {
    super();
    this.video = videoEl;
    this.audio = audioEl;
    this.chain = new KeyShiftChain(audioEngine); // key-shift + >100% volume on #kva
    this._offsetSec = 0;
    this._volume = 0.9;
    this._rate = 1;
    this._driftTimer = null;
    this._held = false;           // the sound waits for the picture to reach a positive offset (A15)
    this._holdTimer = null;       // starts the held sound when the picture gets there
    this._live = false;           // true between load() and unload() — see _bindErrors
    this._started = false;        // has the LOADED clip been played? (scopes `ended` to it — A2)
    this.onError = null;          // set by app.js: (reason) => skip this song

    this.video.muted = true;      // the picture never makes sound
    this.video.playsInline = true;
    this.video.loop = false;
    this.audio.preload = "auto";
    this.audio.volume = Math.min(1, this._volume);
    this._bindErrors();
  }

  /**
   * Report a dead file instead of hanging. A 404/corrupt clip fires `error` on the element,
   * but `_ready()`'s 4 s timeout resolves anyway and duration stays 0 — so nothing downstream
   * ever noticed and the stage sat blank forever.
   * `_live` gates the handler: unload() removes .src and calls .load(), which itself fires a
   * spurious "Empty src" error we must not mistake for a real failure. Fires once per load.
   */
  _bindErrors() {
    const fail = (which) => (ev) => {
      if (!this._live) return;
      this._live = false;
      const err = ev && ev.target && ev.target.error;
      if (this.onError) this.onError(`${which} ${err ? (err.message || "error " + err.code) : "error"}`, err ? err.code : 0);
    };
    this.video.addEventListener("error", fail("picture"));
    this.audio.addEventListener("error", fail("sound"));
  }

  // --- loading --------------------------------------------------------------
  /** Point both elements at the same file. Setting .src schedules the load; we do
   *  NOT call the .load() method here — doing so would abort the play() that
   *  playVideo() issues right after, leaving the clip loaded-but-paused. */
  load(url) {
    this._stopDriftTimer();
    this._clearHold();
    this._live = true;            // arm error reporting for this file
    this._started = false;        // `ended` speaks for this clip only once it has been played
    this.video.src = url;
    this.audio.src = url;
    this.video.playbackRate = this.audio.playbackRate = this._rate;
    // Once routed through the chain the GainNode owns the level (element stays at 1) —
    // clamping here too would double-attenuate. Only clamp while still on the bare element.
    this.audio.volume = this.chain.wired ? 1 : Math.min(1, this._volume);
  }

  /** Detach sources (called when switching away to a MIDI song) — frees decoders. */
  unload() {
    this.stop();
    this._live = false;           // the src-removal below fires a spurious error — ignore it
    this.video.removeAttribute("src");
    this.audio.removeAttribute("src");
    this.video.load();
    this.audio.load();
  }

  // --- transport ------------------------------------------------------------
  async play() {
    this._started = true;     // from here on, the picture's `ended` describes the clip we play
    await this._ready();      // wait for the freshly-set src so play() isn't aborted
    const wired = await this.chain.ensure(this.audio); // route #kva through WebAudio (key + volume)
    if (wired) { this.audio.volume = 1; this.chain.setVolume(this._volume); } // level → the chain gain
    this._resyncAudio();
    try { await this.video.play(); } catch (_) {} // muted picture → autoplay allowed
    if (this._soundLead() > LEAD_MIN) this._gateSound();  // A15: the sound starts when the picture reaches it
    else { this._held = false; try { await this.audio.play(); } catch (_) {} } // sound needs a prior user gesture
    this._startDriftTimer();
  }

  /** Resolve once the picture has enough data to start (or a safety timeout). */
  _ready() {
    const v = this.video;
    if (v.readyState >= 3) return Promise.resolve(); // HAVE_FUTURE_DATA
    return new Promise((res) => {
      const done = () => { v.removeEventListener("canplay", done); clearTimeout(t); res(); };
      const t = setTimeout(done, 4000); // never hang if the file can't load
      v.addEventListener("canplay", done, { once: true });
    });
  }

  pause() {
    this.video.pause();
    this.audio.pause();
    this._stopDriftTimer();
    this._clearHold();            // a held sound waits for the next play(), not for a timer
  }


  stop() {
    this.pause();
    this._started = false;
    try { this.video.currentTime = 0; } catch (_) {}
    try { this.audio.currentTime = this._audioTargetFor(0); } catch (_) {}
  }


  /** Seek to a picture time; the sound follows the offset. */
  seek(seconds) {
    const t = Math.max(0, seconds);
    try { this.video.currentTime = t; } catch (_) {}
    try { this.audio.currentTime = this._audioTargetFor(t); } catch (_) {}
    if (!this.video.paused) this._gateSound();   // A15: a seek into, or out of, the offset's lead-in
  }

  // --- performance controls -------------------------------------------------
  /** Offset in ms (same sign as MIDI: >0 = picture/lyrics lead the sound). */
  setOffset(ms) {
    this._offsetSec = (ms || 0) / 1000;
    this._resyncAudio();
    if (!this.video.paused) this._gateSound();   // A15: a bigger offset can put the picture back in the lead-in
  }

  /** KEY change = real (stereo) pitch-shift of the sound, via the shared chain. */
  setKey(semitones) { this.chain.setKey(semitones); }
  get key() { return this.chain.key; }

  /** Once routed through the chain, volume goes through the GainNode (to 200%); until then
   *  a bare media element can't boost past 100%, so clamp. */
  setVolume(v) {
    this._volume = v;
    this.chain.setVolume(v);
    this.audio.volume = this.chain.wired ? 1 : Math.max(0, Math.min(1, v));
  }
  get volume() { return this._volume; }

  setTempo(rate) {
    this._rate = rate;
    this.video.playbackRate = rate;
    this.audio.playbackRate = rate;
  }
  get tempo() { return this._rate; }

  // --- state for the UI loop (the PICTURE is the visual reference) ----------
  get currentTime() { return this.video.currentTime || 0; }
  get duration() { return this.video.duration || this.audio.duration || 0; }
  get paused() { return this.video.paused; }
  /** The picture reached the end of the clip this engine loaded AND played (A2). An element pauses
   *  itself at its end, so `paused` cannot tell app.js the clip is over; `ended` can. Song-scoped
   *  the way AudioEngine's is (§5.14): `_started` is cleared by load()/stop() and set by play(),
   *  `_live` by load() and cleared by unload() or an error, so a previous clip's end never counts. */
  get ended() { return !!(this._live && this._started && this.video.ended); }

  // --- internals ------------------------------------------------------------
  _audioTargetFor(pictureTime) {
    return Math.max(0, pictureTime - this._offsetSec);
  }

  /** Seconds of picture still to play before the sound's first moment (> 0 only while a positive
   *  offset's lead-in is on screen). */
  _soundLead() {
    return this._offsetSec - (this.video.currentTime || 0);
  }

  /**
   * A15. With a positive offset the sound starts `offset` s into the picture. Before that its target
   * is clamped to 0, so a sound left playing was dragged back to 0 by the drift timer every 400 ms
   * — the clip's first `offset` of sound stuttered. Instead: while the picture is in the lead-in the
   * sound waits PAUSED at its top, and a timer starts it, aligned, when the picture gets there.
   * Called while the picture plays: from play(), a seek, an offset change, the hold timer and (as a
   * fallback for a throttled timer) the drift tick. pause() clears the timer; play() asks again.
   */
  _gateSound() {
    this._clearHold();
    const lead = this._soundLead();
    if (lead > LEAD_MIN) {
      this._held = true;
      this.audio.pause();
      try { this.audio.currentTime = 0; } catch (_) {}
      this._holdTimer = setTimeout(() => {
        this._holdTimer = null;
        if (!this.video.paused) this._gateSound();
      }, (lead / (this._rate || 1)) * 1000);
      return;
    }
    if (!this._held) return;      // only ever start a sound WE held (an ended one must stay ended)
    this._held = false;
    try { this.audio.currentTime = this._audioTargetFor(this.video.currentTime || 0); } catch (_) {}
    try {
      const p = this.audio.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    } catch (_) {}
  }

  _clearHold() {
    if (this._holdTimer) { clearTimeout(this._holdTimer); this._holdTimer = null; }
  }

  /** Snap the sound back onto the offset relative to the current picture time. */
  _resyncAudio() {
    try { this.audio.currentTime = this._audioTargetFor(this.video.currentTime || 0); } catch (_) {}
    if (this.audio.playbackRate !== this._rate) this.audio.playbackRate = this._rate;
  }

  _startDriftTimer() {
    this._stopDriftTimer();
    // Two independent media clocks drift a little; nudge the sound only when it
    // strays past the tolerance (constant re-seeking would stutter).
    this._driftTimer = setInterval(() => {
      if (this.video.paused || this.audio.seeking) return;
      // A15: a held sound is the hold timer's to start; this only catches a timer that slipped.
      if (this._held) { if (this._soundLead() <= LEAD_MIN) this._gateSound(); return; }
      const target = this._audioTargetFor(this.video.currentTime || 0);
      if (Math.abs((this.audio.currentTime || 0) - target) > DRIFT_TOLERANCE) {
        try { this.audio.currentTime = target; } catch (_) {}
      }
    }, 400);
  }

  _stopDriftTimer() {
    if (this._driftTimer) { clearInterval(this._driftTimer); this._driftTimer = null; }
  }
}
