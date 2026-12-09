/*
 * config.js — DEFAULT settings for the offline Ka-Rae-oke player.
 *
 * Edit these values to change the built-in defaults. At runtime the app merges
 * your saved settings (localStorage) OVER these defaults, so:
 *   - a fresh browser (or after "Reset to defaults") uses exactly what's here;
 *   - any option you never touched in the UI keeps following this file.
 * To make an edit here take effect for settings you've already changed in the
 * UI, open the ⚙ panel and click "Reset to defaults".
 */

export const DEFAULT_CONFIG = {
  // Where the app fetches its content from. This is a URL PATH that tools/serve.py maps
  // to its DATA_DIR (the mounted data/ volume) — see the routing in serve.py. It is a
  // config-file default only (there's no ⚙ panel control): change it only if you serve
  // the app under a different path layout (e.g. behind a reverse proxy on a sub-path). Keep
  // it absolute ("/…") so it resolves from the site root, not the current page. (The song
  // list is /song-catalog.json and the songs are /song/<filename>: see catalog.js.)
  data: {
    soundfontUrl:    "/soundfont.sf2",      // General MIDI SoundFont (~31 MB)
  },

  lyrics: {
    // Timing offset in milliseconds. Positive = lyrics appear EARLIER (lead the
    // music); negative = later. Use the ⚙ panel or the [ and ] keys to nudge.
    offsetMs: 0,

    // Smooth karaoke "wipe": each syllable fills left-to-right in real time.
    // false = simple hard highlight (whole syllable flips colour at its cue).
    smooth: true,

    // How many lyric lines are visible in the scrolling viewport.
    lineCount: 5,

    // Concatenate N consecutive source lines into one display line (1–4).
    // Higher = longer lines and fewer, less-distracting line changes.
    mergeLines: 2,

    // Width of the lyric block as a percentage of the stage (50–100).
    lineWidthPct: 90,

    // Multiplier on the lyric font size (0.6–1.8).
    fontScale: 1.0,

    // Lyric style: "stage" = the videoke look — two fixed rows that take turns, outlined
    // text, a hard-edged wipe and a 4-3-2-1 count-in (lyrics-stage.js); "scroll" = the
    // smooth-scrolling column (lineCount / mergeLines / lineWidthPct apply to it only).
    style: "stage",

    // The stage style's options. color / randomColor / outline / shadow are the LOOK of both
    // styles: the scroll column wears it too (Rae, 2026-11-24; ⚙ → Lyrics → Lyrics).
    stage: {
      rows: "auto",       // "auto" (2 rows; 4 when the screen is portrait) | "2" | "4"
      align: "center",    // "center" | "split" (top row left, bottom right) | "close" (split, pulled in)
      position: "center", // "center" (rows centred vertically on the screen — the default, Rae 2026-11-24) | "bottom" (the videoke layout)
      animation: "none",  // line change: "none" | "fade" | "wipe" | "crossfade" | "flip" | "bounce"
      color: "#0000ff",   // sung-text colour (it gets a white outline; unsung text is white, outlined black)
      randomColor: false, // pick a highlight colour per song from a 20-colour palette instead
      outline: 6,         // outline thickness (0–12, relative to the font)
      shadow: true,       // drop shadow under the outline
      countdown: true,    // 4-3-2-1-GO before the first line and after breaks longer than 8 s
      interlude: true,    // "♪ Instrumental" pill while the rows are blank during a break
    },
  },

  audio: {
    volume: 0.9, // 0–1
    tempo: 1.0, // playback rate, 0.5–1.5
    key: 0, // semitone transpose, -12..+12

    // M10 (plan §5.18): the Key control leaves a MIDI song's drum channel alone, so a key change
    // no longer swaps the kit's instruments. true = transpose the drums too (the old behaviour).
    transposeDrums: false,

    // The MIDI songs' own reverb and chorus, 0–4: 0 off · 1 low · 2 normal (as authored, the
    // pre-M10 sound) · 3 high · 4 max. Synth only (audio / video songs carry their own effects).
    reverb: 2,
    chorus: 2,

    // How heavy the MIDI synth may be (synth-quality.js): "auto" = Light inside the Android app on a
    // 4-core-or-fewer chip, else Full; "full" = SpessaSynth's own defaults; "light" = 32 kHz, linear
    // interpolation, 64 voices, no reverb / chorus, no per-channel meters. Read at start-up.
    synthQuality: "auto",

    // The music's 10-band EQ (31 Hz … 16 kHz), for MIDI, audio and video songs (not YouTube, which
    // can't be processed; never the microphone). preset: "flat" (the EQ is bypassed — the pre-M10
    // path) | "warm" | "bright" | "vocal" | "bass" | "small" (small speakers) | "tv" (TV speakers) |
    // "custom" (uses `gains`). gains = ten dB values, −12…+12, used only by "custom".
    eq: { preset: "flat", gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0] },

    // Even out song loudness (plan §5.20): each song's music level is learned while it plays and
    // stored per song (karaeoke.loudness.v1); its next play starts at the gain that brings it to
    // `targetDb` (−9…+6 dB). On a first play the gain eases toward the target as the song goes.
    // targetDb = the music's mean level, in dB of mean-square, −30…−12. −24 is where a typical
    // song already sits, so evening out leaves the typical song's volume where it was.
    loudness: { enabled: true, targetDb: -24 },
  },

  // Key detection + display.
  key: {
    autoDetect: true, // analyse each song's key from the MIDI on load
    showBadge: true, // show the key beside the song title (current → transposed)
  },

  // Chord follow-along (for guitarists) — auto-detected chords shown in a tick-synced
  // lane above the lyrics. MIDI-only (video/YouTube carry no note data). These KAR files
  // embed no chords, so they're DERIVED from the MIDI notes (see src/js/chords.js). Roots
  // relabel live with the Key transpose control, in sharps.
  chords: {
    enabled: false, // show the chord lane (off by default)
    // Collapse 7ths/sus to the bare triad a strummer plays (display-only, reversible).
    simplify: false,
  },

  // Title card shown over the lyrics area when a song starts (title/artist/key),
  // then fades to the lyrics. seconds = how long it stays (0 = off).
  titleCard: { seconds: 5 },

  // Bluetooth mode: BT speakers/headphones add output latency, so enabling this
  // auto-sets the lyric/guide offset to -260 ms (delays the visuals to match the
  // delayed sound) and disables the mic features (singing through a ~260 ms delayed
  // output isn't practical). The offset stays adjustable afterward.
  bt: { enabled: false },

  // The stage and its controls. (Songs and Queue are panels opened from the footer's buttons; the
  // old `library` / `queue` toggles and the control bar's `playback` / `autoHideSec` are gone. A
  // stored value for any of them is ignored.)
  //   footer = the stage footer (panel buttons, status line, seek bar): `autoHide` = while a song
  //            plays it hides after `hideSec` idle seconds (1–15) and comes back on a tap, a mouse
  //            move or a key (Back excepted); it never hides while idle, paused or under a panel.
  //   fontSize = overall text/UI size: "xsmall" | "small" | "medium" | "large" (×0.65 / ×0.9 /
  //              ×1 / ×1.3 on the stage's scale unit). The Lyrics "Lyrics size" slider fine-tunes
  //              just the lyrics on top of this.
  //   theme = the color theme: "auto" (follow the device / OS preference), "dark", or "light".
  //           The whole player is designed for both; "auto" tracks prefers-color-scheme live.
  //   overscanPct = extra inset (0–5, % of the screen) around the stage, for a TV that crops
  //              the picture's edges.
  //   keyHints = show short key / remote-button hints (they appear only in keyboard / remote use).
  ui: { footer: { autoHide: true, hideSec: 3 }, fontSize: "medium", theme: "auto", overscanPct: 0, keyHints: true },

  // The background behind the lyrics (plan §5.22): looping videos from data/bgv/, a photo
  // slideshow from data/bgphoto/ (one level of sub-folders = a category), or the live camera.
  // Shown for MIDI and audio songs and on the home screen; never behind a video or YouTube song.
  //   mode = "auto" (videos if there are any, else photos, else nothing — never the camera) |
  //          "off" | "video" | "photo" | "camera". With no media folders, "auto" shows nothing.
  //   category = "all", or one sub-folder's name (the list comes from the server).
  //   dim = how much the background is darkened under the lyrics, 0–0.8.
  //   changeOnSong = move to the next clip / photo when a new song starts.
  //   photo.intervalSec = seconds per photo (3–60); photo.animation = "none" | "fade" | "slide" | "zoom".
  //   camera.facing = "environment" (back) | "user" (front); camera.mirror = "auto" (the front
  //          camera only) | "on" | "off". The camera needs https or localhost and asks for
  //          permission only when you pick it (or tap "Tap to start camera"); nothing is recorded
  //          or sent.
  bg: {
    mode: "auto",
    category: "all",
    dim: 0.35,
    changeOnSong: true,
    photo: { intervalSec: 8, animation: "fade" },
    camera: { facing: "environment", mirror: "auto" },
  },

  // Song search. A result is one list of up to three tiers: a typed NUMBER (every songbook's
  // song with exactly that number, then numbers that start with it), the EXACT matches (every
  // word found, as always), then CLOSE matches — words a typo or two away, marked "≈". Close
  // matches are looked for only while the exact list is short, and always come after it.
  search: {
    fuzzy: true,         // also list close matches (typos) after the exact ones
    fuzzyBelow: 20,      // …only while the exact list has fewer rows than this (config only)
    // Enter in the search box takes the top row: "auto" = reserve it while a song is playing
    // or loading, play it at once when the stage is idle · "reserve" = always queue it ·
    // "now" = always play it at once (interrupts the current song, as before).
    enterAction: "auto",
  },

  // Song numbers from the keys (plan §5.3). A digit pressed on the stage opens the Songs panel
  // with that digit in the search field, where the number tier lists every songbook's match.
  //   enabled = number keys open the song search (off: digits on the stage do nothing)
  //   idleSec = a panel a digit opened, still holding only digits, clears and closes after this
  //             many seconds with no key or tap in it (3–30). A panel opened any other way never does.
  keypad: { enabled: true, idleSec: 8 },

  // Keyboard shortcuts (Rae, 2026-11-24; ⚙ → Keys & controller). Stored as the DIFFERENCE from the
  // defaults in ui/keymap.js (DEFAULT_BINDINGS): { actionId: [key names] }. Empty = the defaults.
  //   gamepad = a game controller (Xbox, Steam Deck) drives the app like a remote (ui/gamepad.js,
  //             2026-11-30): D-pad / left stick move, A = OK, B = Back, the other buttons are shortcuts
  keys: { bindings: {}, gamepad: true },

  // YouTube search (BYOC): live-query YouTube for karaoke videos and append the results to
  // the song list while you search. ON by default (toggle with the 🌐 pill in the search row).
  // It still only queries YouTube when the local library comes up short (< autoThreshold hits),
  // so the app stays offline-first in practice. BYOC-clean: results are live metadata only,
  // playback is the official YouTube embed, favorites store just a pointer (never content).
  // Chromium-only (needs the credentialless-iframe escape hatch under the app's cross-origin
  // isolation — see src/js/youtube.js); the feature self-disables on browsers without it.
  youtube: {
    enabled: true,                     // master toggle (mirrors the 🌐 search-row pill)
    searchUrl: "/api/youtube-search",  // server-side keyless-scrape proxy (serve.py)
    blockUrl:  "/api/youtube-block",   // report un-embeddable videoIds → shared server blocklist
    autoThreshold: 2,                  // only query YouTube when the local search has < this many hits
    debounceMs: 3000,                  // wait this long after typing stops before querying
    maxResults: 20,                    // cap on appended YouTube rows
    // Appended to every YouTube query ("<your search> karaoke") so results are filtered to
    // karaoke versions on YouTube's side. Blank to search the raw term. Editable in ⚙.
    keyword: "karaoke",
  },

  // Queue behaviour (party fairness). `fairPlay` round-robins each NEW reservation by singer
  // — everyone gets one song before anyone gets two — which is the digital form of the
  // reserve-and-wait-your-turn etiquette a videoke night already runs on. Songs already in
  // the queue never move. `maxPerGuest` caps pending reservations per phone (0 = no cap).
  queue: {
    fairPlay: false, // off by default: plain FIFO is what people expect until they ask for fair
    maxPerGuest: 0, // 0 = unlimited; 2–3 is a friendly cap at a busy party
  },

  // Reactions — a guest can send an emoji (and applause) from their phone to the host screen.
  // The applause is SYNTHESIZED with WebAudio (no audio files ship with the app).
  reactions: {
    enabled: true,
    sound: true, // play the applause burst for 👏 (the emoji still floats when off)
  },

  // Remote control (phones). A QR code (home screen, ⚙ Remote) opens a mobile page (/remote)
  // where guests queue/search and control playback. serve.py relays it in memory (host stays
  // the authoritative player; see src/js/remote-host.js). ON by default. FREE-FOR-ALL: while
  // enabled, anyone who can reach the URL can control playback — keep it to a trusted LAN, or
  // be aware that a public tunnel exposes control to anyone with the link (turn it off in ⚙ for
  // an untrusted network).
  remote: {
    enabled: true, // master toggle — shows the QR and starts the host↔phone sync loop
    // Override the auto-detected QR URL. Blank = auto: the host page's own origin when it
    // isn't localhost (covers LAN-IP / cloudflared), else the server-detected LAN IP. Set this
    // to your public/tunnel origin (e.g. "https://karaoke.example.com") if auto-detect is wrong.
    baseUrl: "",
    // The QR on the stage itself (⚙ → Phones & party → Remote always shows one): "idle" = the
    // large QR on the home screen only · "always" = also a small code beside the pitch guide while a song is loaded, for guests
    // who arrive mid-song · "never" = no QR on the stage at all.
    qrOnStage: "idle",
    // Instant updates: phones and the host hear each other over the relay's event stream (SSE)
    // in a fraction of a second. Off = the 1 s polling only. A stream a proxy holds back is
    // noticed and falls back to polling by itself (plan §5.10).
    push: true,
    // A guest's "Play now" stops whoever is singing, so it is OFF until the host allows it
    // (plan P11; Q9 kept the default). The host's own Play now is never affected.
    guestPlayNow: false,
    // A guest's "Play next" puts their song first in the queue. Refused while queue.fairPlay is
    // on; queue.maxPerGuest still counts it (plan §5.11).
    guestPriority: true,
  },

  // Pitch guide — reads the guide melody from the MIDI and shows a scrolling
  // piano-roll of the notes to sing. Optionally overlays your live mic pitch and
  // a score. All parts are toggles.
  guide: {
    enabled: true, // master toggle for the guide band
    windowSec: 5, // seconds of melody visible across the band
    height: 100, // band height, in 16ths of the stage's scale unit (≈ px at 1280×720; the slider starts at 90)
    channel: -1, // -1 = auto-detect the melody channel; 0–15 = manual override
    showMic: true, // overlay the singer's detected pitch (needs mic enabled)
    trail: true, // soft fading ribbon tracing where the voice has been
    scoring: true, // show the live score number on the guide band (the score engine itself is score.*)

    // The audible guide melody (the detected melody channel in the song).
    // volume 1 + no mute/solo = the song plays as authored (non-intrusive).
    // Turn the melody up to learn a song, mute it to perform, solo it to isolate.
    vocal: { volume: 1, mute: false, solo: false },
  },

  // Score (videoke) — the mic is scored against the song's own guide melody, per note,
  // octave-invariantly, on a deliberately generous curve. See src/js/scoring.js for why
  // each of those choices matters. MIDI songs only (a baked video carries no note data),
  // and nothing is scored unless the mic is on.
  score: {
    enabled: true, // run the scorer + show the end-of-song score card
    card: true, // the full-stage score card when a song ends (off = live number only)
    golden: true, // weight the longest notes (the hooks: "golden" notes) double
    // The leaderboard (Songs → Rankings): one row per scored song, kept across nights in
    // karaeoke.rankings.v1 (so Backup / Restore / Erase all cover it). Off = nothing is recorded.
    rankings: true,
    // Who a host-added song is ranked under (a phone's song keeps its guest nickname). Trimmed,
    // at most 24 characters; empty = "Host".
    hostPlayer: "Host",
    // What the singer sees while singing (plan §5.15): "note" = a PERFECT / EXCELLENT / GREAT /
    // GOOD / MISS chip as each note ends · "line" = the per-line chip (Perfect! / Great! / …) ·
    // "both" · "off". The score, and the five tallies on the score card, are the same whichever.
    feedback: "note",
    // "easy" | "normal" | "hard" | "pro" (plan §5.16): how close counts as on pitch, and the score
    // curve. "normal" is the original numbers; "pro" scores each note by its verdict, no curve. A
    // change applies from the NEXT song (the song on stage keeps the level it started with).
    // Rankings record the level; bests stay per song. In fun mode it sets how generous the dice are.
    difficulty: "normal",
    // Scoring mode, read once per song: "real" = pitch against the MIDI melody (MIDI songs with the
    // mic on, as before) · "fun" = dice for every song, mic optional ("just for fun") · "auto" =
    // real when the song can be scored, dice otherwise.
    mode: "real",
    // Fun / Auto only: how wild the dice are, 0–100 % (0 = always the same number), and the chance
    // of a JACKPOT 100, 0–10 %.
    randomness: 50,
    jackpot: 3,
    // The comment under the score, both modes, from the next card: family friendly (false, the
    // default) or trash talk (true), in English ("en") or Filipino / Taglish ("fil").
    trashTalk: false,
    commentLang: "en",
    // The card (S5): mark fun scores "🎲 Fun" (off = the room has to guess whether the number is
    // real; Fun / Auto only), and roll the number up to the score (~1.2 s, both modes; reduced
    // motion shows it at once).
    funLabel: true,
    reveal: true,
    // Rae's rule: the lowest score ever shown. No control; it can be raised (to 99), never lowered
    // under 50 (fun-score.js floorOf).
    floor: 50,
  },

  // MIDI mode — a per-channel mixer (the Mixer panel, opened from the stage's panel buttons)
  // for the current MIDI song: all 16 channels with a volume slider, mute/solo,
  // and a live VU meter fed by the channel's real audio level. Off by default;
  // MIDI-only (hidden for video/YouTube). Per-channel slider positions are
  // transient (reset per song), so only this master toggle persists.
  midiMode: {
    enabled: false, // master toggle for the channel mixer band
  },

  // Microphone + voice effects. The mic starts OFF and must be enabled from the
  // ⚙ panel (browsers require a user gesture + permission). Enabling also needs a
  // secure context — http://localhost / 127.0.0.1 counts, so serve.py is fine.
  mic: {
    enabled: false, // reflects live state; actual enable needs a click
    volume: 0.9, // mic monitor level (0–1.5)
    // How late the voice reaches the pitch detector, in ms (0–500; plan §5.17). The scorer and the
    // per-note verdicts read the melody this much earlier, and the guide draws the mic trace with
    // the same shift. Settings → Singing → "Calibrate…" measures it. The 100 ms default (P13)
    // moves scores slightly for anyone who sang before M9; 0 restores the old behaviour exactly.
    latencyMs: 100,

    // Feedback / noise control -------------------------------------------------
    // Browser constraints. Changing these re-acquires the mic. echoCancellation
    // is the biggest anti-feedback lever on speakers, but it colors singing —
    // turn off for the cleanest vocal (and use headphones).
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: false,
    highpass: true, // cut low rumble
    highpassHz: 100,
    gate: true, // noise gate: mute below threshold (stops amplifying room noise)
    gateThresholdDb: -50,

    // Voice effects ------------------------------------------------------------
    echo: { enabled: false, timeMs: 300, feedback: 0.35, mix: 0.35 },
    reverb: { enabled: false, mix: 0.3, seconds: 2.2 },
    chorus: { enabled: false, depth: 0.006, rateHz: 1.5, mix: 0.4 },
    // Manual pitch shift. enabled + semitones.
    pitch: { enabled: false, semitones: 0 },

    // Auto-tune: bends the voice to the correct note in real time.
    //   mode "melody"    → snap to the song's own guide melody note (best for karaoke)
    //   mode "scale"     → snap to key + scale
    //   mode "chromatic" → snap to the nearest semitone
    // strength 0 = off, 1 = full correction. (Shares the pitch-shift worklet, so its
    // quality/artifacts apply.) Needs the mic on; melody mode needs a playing song.
    // key "auto" = derive both the key AND the scale from the song's detected key
    // (the melody.detectKey result); a numeric 0–11 pins the key and uses `scale`.
    autotune: { enabled: false, strength: 1.0, mode: "melody", key: "auto", scale: "major" },
  },
};
