# 🎤 Ka-Rae-oke

A karaoke player that runs in your browser from your own computer. It plays your MIDI/KAR, audio
and video songs with lyrics that light up as you sing, and guests reserve songs from their phones
by scanning a QR code. There are no accounts and no build step, and after the first run your own
songs play with no internet. It also has a microphone with voice effects and auto-tune, a pitch
guide and scoring, your own video or photo backgrounds, and it works with a keyboard, a TV remote or
a game controller.

Ka-Rae-oke ships **no songs**. You bring your own files.

**Contents**

1. [Quick start](#1-quick-start)
2. [Add songs](#2-add-songs)
3. [Phones as remotes](#3-phones-as-remotes)
4. [Everyday use](#4-everyday-use)
5. [Other screens: TVs, tunnels, Steam Deck](#5-other-screens-tvs-tunnels-steam-deck)
6. [Troubleshooting](#6-troubleshooting)
7. [Reference: settings](#7-reference-settings)
8. [Reference: keys and TV remotes](#8-reference-keys-and-tv-remotes)
9. [Reference: the server](#9-reference-the-server)
10. [Reference: project layout and how it works](#10-reference-project-layout-and-how-it-works)
11. [Credits and license](#11-credits-and-license)

---

## 1. Quick start

You need **Python 3.8 or newer** (standard library only, nothing to `pip install`) and a current
**Chrome, Edge, Brave or Firefox**. The first run needs internet once, to download a 31 MB
SoundFont (the instrument sounds for MIDI songs).

### With Python

```bash
git clone <this repository> && cd karaoke-clone
python3 tools/serve.py          # on Windows: python tools\serve.py
```

The first run:

- downloads the SoundFont (GeneralUser GS) to `data/soundfont.sf2`;
- creates the two song folders, `data/song_packs/` and `data/songs/`;
- builds the song list, `data/song-catalog.json`, in the background (empty until you add songs);
- opens your browser at **`http://127.0.0.1:52723/`**.

Press **Ctrl+C** to stop.

| Option | What it does |
|---|---|
| `--port 9000` | use another port (default **52723**) |
| `--host 0.0.0.0` | let other devices on your network connect. It prints the network address and still opens `http://127.0.0.1:52723/` on this computer ([§5](#5-other-screens-tvs-tunnels-steam-deck)) |
| `--no-open` | don't open the browser |
| `--no-setup` | skip the downloads and the folder creation (the song list is still built when there is none) |
| `--kiosk` | show an Exit button on this computer's screen that stops the server (used by the Steam Deck launcher) |

> **Always open the app through the server.** Opening `src/index.html` as a file does not work: the
> MIDI synthesizer needs headers that only the server sends.

### With Docker

```bash
docker compose up --build       # then open http://localhost:52723/
```

- The image holds only the app. Your library is the host's **`./data`** folder, mounted at `/data`.
- The first start downloads the SoundFont into `./data`. To start with no network, put a General
  MIDI SoundFont at `./data/soundfont.sf2` first.
- Building the image needs internet (it minifies the app with `npx`).
- Under Docker, Settings has no **Rebuild**, **Check** or **Pack my songs** button. Run them with
  `docker compose exec` ([ADDING-SONGS.md](ADDING-SONGS.md#under-docker)).
- Compose checks the server every 30 seconds (`GET /api/library/status`). `docker compose ps` shows
  whether the container is healthy. The container restarts only when the server exits.

### What works where

| Where the page is opened | MIDI songs | Audio and video songs | Microphone, scoring, camera |
|---|---|---|---|
| `http://localhost:52723` or `http://127.0.0.1:52723` on the server's computer | ✅ | ✅ | ✅ |
| an `https://` address (a tunnel, [§5](#5-other-screens-tvs-tunnels-steam-deck)) | ✅ | ✅ | ✅ |
| `http://<LAN-IP>:52723` on another device | ❌ skipped with a message | ✅ (audio without key change) | ❌ disabled, with the reason |
| a phone on `/remote` | not needed: the phone only controls | | |
| the Android app ([§5](#5-other-screens-tvs-tunnels-steam-deck)): the server runs on the phone and the page opens `http://127.0.0.1:52723` | ✅ | ✅ | ✅ (the camera is not offered) |

Browsers allow the synthesizer, the microphone and the camera only on a *secure page*: localhost,
or HTTPS.

---

## 2. Add songs

1. Copy your song files into **`data/songs/`** (any sub-folders).
2. Name each file **`Artist - Title`**, with the lyrics file beside it under the same name:
   `Ben&Ben - Leaves.mp3` + `Ben&Ben - Leaves.lrc`.
3. Open **⚙ Settings → 📚 Library → ↻ Rebuild the song list**, then press **Reload**.

| Kind | Files | Lyrics |
|---|---|---|
| 🎤 MIDI | `.mid` `.midi` `.kar` | inside the file |
| 🎵 Audio | `.mp3` `.m4a` `.aac` `.wav` `.flac` `.ogg` `.oga` `.opus` `.weba` | a file of the same name: `.lrc` (best), `.kar`/`.mid`, `.vtt`/`.srt`, `.txt`. Without one the song plays with no lyrics |
| 🎞️ Video | `.mp4` `.m4v` `.webm` `.mov` `.ogv` | in the picture |

Songs live in two places under `data/`, and both are read where they are (nothing is copied or
unpacked):

| Folder | Holds |
|---|---|
| `data/songs/` | your own loose files, shown as the songbook **My songs** |
| `data/song_packs/` | **song packs**: ordinary `.zip` files of songs made with `tools/pack.py` |

A file the app cannot use (lyrics with no song, an unsupported format) is listed under Settings →
📚 Library as a problem. It is never dropped silently.

**[ADDING-SONGS.md](ADDING-SONGS.md)** has the rest: the full naming rules, songbooks and dial
numbers, what makes two files one song, checking files before you add them, song packs, Pack my
songs, and the Docker commands.

### Backgrounds

The stage can show your own looping videos or a photo slideshow behind the lyrics. Nothing shows
until you create the folders:

| Folder | Files |
|---|---|
| `data/bgv/` | `.mp4` `.webm` `.m4v` (`.mov` is listed, but `.mov`/HEVC clips may not play in Chrome and are skipped) |
| `data/bgphoto/` | `.jpg` `.jpeg` `.png` `.webp` |

- One level of sub-folders is a **category** (`data/bgv/beach/`), picked under ⚙ → Display →
  Background → Category. Files directly in the folder show under **All**.
- No rebuild is needed. **Reload the page** after adding files.
- Use 720p clips on a TV box or other small device.
- These folders, like the songs, can be read by anyone who can reach the server. Don't put private
  photos there.

---

## 3. Phones as remotes

Guests search, reserve and control from their own phones. Nothing is installed on the phone.

1. Start the server so phones can reach it: `python3 tools/serve.py --host 0.0.0.0`
   (or `tools/serve-lan.sh`). Both print the network address.
2. On the computer running the server, use `http://127.0.0.1:52723/`. The start opens it for you,
   and it is the address a plain start uses, so your settings and favorites are the same ones.
3. Guests join the same Wi-Fi and **scan the QR code** on the home screen (also under ⚙ → Phones &
   party → Remote). Someone typing the address by hand opens `http://<LAN-IP>:52723/remote` and
   enters the **room code** shown on screen.
4. The phone asks for a name the first time. The name goes on the songs that guest reserves.

The phone has five tabs, and a sixth for the host ([below](#change-the-tvs-settings-from-a-phone)):

| Tab | What it does |
|---|---|
| **Now** | play/pause and next, the song's progress, **− value ＋** steps for Volume (10 %), Key, Tempo and 🎵 Melody (Off · 25 · 50 · 75 · 100 %), the live score, and reactions 👏 🎉 🔥 ❤️ 😂 🙌 |
| **🎤 Lyrics** | the current song's lyrics on the phone, in time with the room, in the phone's own colour. **Sync nudge − ＋** (25 ms a tap, up to ±1 s) moves only that phone |
| **Search** | **All** (every song; the same search as the TV) and **Artists**. Tap a song for **Reserve**, **Play next** and **Play now**. Its copies and other versions are listed there too |
| **Queue** | the live queue with who added each song and a rough wait, plus move up/down, remove and **⤒ Play next** |
| **You** | nickname, theme, text size, and how lyrics look on this phone: style (**Scroll** by default, or **Stage**), **Lyric lines − ＋** (2–8, default 6), **Lyrics size − ＋** (70–180 %, 10 % a tap) and **Sung colour** (the TV's eight presets or any colour). Also the connection status and room code |

Every change a guest makes shows as a short message on the phone and on the TV with their name
("Kai: Volume 80%").

**What guests may do** (⚙ → Phones & party → Remote):

| Setting | Default | Effect |
|---|---|---|
| Guests can play a song now | **off** | Play now stops whoever is singing, so the host must allow it |
| Guests can jump the queue | on | Play next puts their song first. Refused while **Fair play** is on, and counted against the per-guest cap |
| Instant updates | on | a live event stream. Off: phones check once a second |

A refused request says so on the phone ("not allowed by the host").

> ⚠️ **The room code is not security.** Anyone on your network who has the code can control
> playback and edit the queue. Use the remote on a network you trust, and turn it off (⚙ → Phones &
> party → Remote → Enabled) on one you don't. Behind a public tunnel the code is weak protection.

Good to know:

- The room code is made once per host browser and stays the same across restarts. Each host
  browser has its own, so several karaoke stations can share one server.
- Keep the TV's browser tab (the host) in the foreground. A background tab is slowed down by the browser and phones
  then show "waiting for host".
- If something on the network holds the live stream back, phones switch to checking once a second
  by themselves and try the stream again a minute later. The state shows as **Phones: instant /
  connecting… / polling** on the Songs panel's Queue tab, under ⚙ → Phones & party → Remote, and on
  the phone's You tab.
- The QR address is found automatically. If it shows `127.0.0.1`, set ⚙ → Phones & party → Remote →
  **URL override** to `http://<LAN-IP>:52723`.
- **Second screen:** `/remote?room=CODE&kiosk=1` on a spare tablet shows the stage lyrics alone.
- Phone lyrics work for MIDI and audio songs. Video and YouTube songs have theirs in the picture.
- The phone's lyric look and colour stay on that phone. The TV's Sung colour does not reach it, and
  the phone's choice does not reach the TV.
- The phone downloads a compact copy of the song list (a couple of megabytes for a very large
  library), keeps its screen awake where the browser allows it (secure pages only), and has
  pull-to-refresh turned off.

### Change the TV's settings from a phone

The host's own phone can change **every setting of the TV's ⚙ panel**. It takes a secret name and a
password, set once on the computer running the server:

```bash
python3 tools/remote_admin.py set       # asks for the name, then the password (hidden, twice)
python3 tools/remote_admin.py status    # is it on?
python3 tools/remote_admin.py clear     # turn it off
```

Under Docker, run it with `docker compose exec karaeoke python3 tools/remote_admin.py set`. No
restart is needed.

1. On the phone, type the **secret name** where the remote asks for your name (the first-join prompt,
   or **You → Nickname**). Case and spaces around it don't matter.
2. The phone then asks for the **password**. With it, a sixth tab, **🔧 Host**, appears: the TV's own
   settings, in the same categories and sections, with the same choices and ranges, and a search box.
3. A change applies on the TV at once, for everyone, and the TV names who made it.

The phone stays unlocked until you tap **🔒 Lock**, leave it idle for 12 hours, or restart the server.
The unlock is for one room.

- **Nothing secret is stored.** `data/remote-admin.json` holds only salted one-way hashes of the name
  and the password (PBKDF2, 600,000 rounds), and the server compares hashes. The file is never
  committed and never served. A hash cannot be turned back into the password, but a guessable
  password can still be found by trying guesses against the file. Keep the file private and pick a
  password that is not easy to guess.
- **The secret name is never your display name.** Typing it would otherwise show it on the TV and on
  every song you reserve. After you unlock, the phone keeps (or asks for) an ordinary name.
- **Five wrong passwords** lock that device out for 10 minutes.
- **Not on the phone**, because they need the TV itself: the microphone and its calibration, backup
  and restore, Erase all app data, Reset to defaults, the song library (add, pack, rebuild) and the
  keyboard shortcuts. **Remote → Enabled** shows on the phone but changes on the TV only: turned off
  from a phone, it would cut that phone off.
- With no `data/remote-admin.json` there is no Host tab, and nobody is ever asked for a password.

---

## 4. Everyday use

### The screen

One full-screen **stage** shows the lyrics. Everything else sits on top of it.

- **Home screen** (nothing playing): the logo, "Select a song", and the QR + room code.
- **Queue bar** (top): the song, artist, singer and key, then **NEXT** and **⏭ N** for the songs
  waiting. Tap the count to open the queue.
- **Status line** (bottom-left): the song with a **⏭ Next song** button, and five values each
  between **−** and **+**: **VOL** (steps of 5), **KEY**, **TEMPO** (0.50×–1.50×, steps of 0.05),
  **MELODY** (Off/25/50/75/100) and **OFFSET** (lyric offset, 10 ms steps).
- **Panel buttons** (bottom-right; above the status line on an upright phone): **Songs**,
  **Mixer** (MIDI songs, when the channel mixer is on), **Next background**, **Settings**, **Full
  screen**.
- **Seek bar**: the thin line on the bottom edge. Press or drag to move in the song.
- While a song plays, the status line and buttons fade after a few idle seconds and return on a
  tap, a mouse move or a key. The seek bar stays. While they are hidden, the first tap only brings
  them back.
- **Panels** slide in from the right, one at a time. **Back** (Esc, the browser's Back, a TV
  remote's Back, a controller's B) closes the top one and never leaves the app. On a small screen,
  an open panel hides the status line and the panel buttons, so nothing beside the panel can be
  tapped by mistake. The seek bar stays.
- There is no play/pause button on screen: use **Space**, a TV remote's media keys, a controller's
  **X**, or a phone.
- Messages show for 2.5 s. An error (a song that cannot play, a song list that failed to load)
  shows for 6 s with a red edge.

Size the app for the room with ⚙ → Display → **Font size**. The browser's own zoom barely changes
the stage. **Overscan** pulls the stage in from the edges of a TV that crops the picture. On a
touch screen every button is at least 44 px. On a phone (upright and under 800 px wide, or on its
side and under 500 px tall) song rows and queue rows show no **＋** or **✕**: tap the row for its
sheet, which has Reserve and Remove.

### Find and queue songs

Open **Songs** with the 🔍 button, **S**, **/**, **F1**, or by typing a number.

| Tab | Shows |
|---|---|
| **All** | every song, best match first. Pills: **★ Favorites**, **Recently played** (a clock icon), **🌐** YouTube search |
| **Artists** | every artist with a song count. Enter opens their songs; typing filters the names |
| **Rankings** | the leaderboard |
| **Queue** | what's waiting and who added it. A song's sheet has Play now · Move to top · Move up · Move down · Remove; **✕** removes at once; **Clear all** asks first |

Search results come in this order:

1. **A number** lists every song with exactly that number, in every songbook, then the numbers
   that start with it. Leading zeros don't matter.
2. **Exact matches**: every word you typed is in the title, version or artist, or in a copy's
   name, songbook, language or the song's keywords (its show, other titles, genre, writers). A song
   found through a keyword says why under its title (*from Frozen*).
3. **Close matches**, marked **≈**: words a typo or two away (`barcelna` → Barcelona). Looked for
   only when the exact list is short and a word has 4 or more letters.

**One song, one row.** The same song in several songbooks, or as MIDI and as audio, is one row with
an **N copies** chip. A version (Acoustic, Live …) is its own row, right after the plain song.

**Tap, click or press Enter on a song** for its sheet: **Reserve** (add to the queue), **Play
next**, **Play now**, **★ Favorite**. A double-click does not play. The row's own **★** and **＋**
act directly.

- The sheet lists a song's **copies** (format, songbook, length), best first, and marks the one that
  **plays first**. Pick one and the actions use that copy; this browser then plays it first for that
  song. It also lists **Other versions** and **Also sung by**.
- **A copy that won't play gives way to the next.** If the copy cannot play (the synthesizer refuses
  the file, it won't decode, or it is gone from the library), the TV says *Couldn't play this copy of
  … — trying the next one* and plays the song's next copy, for the same singer in the same place in
  the queue. A copy that already failed is not tried again. Only when every copy has failed does the
  queue move on to the next song.
  - A file that was itself at fault is written to **`data/unplayable.json`**: its name, what went
    wrong, when it first and last failed, and how often. Use it to remove or replace the file. The
    app never reads the list back, and `GET /api/unplayable` shows the same list.
  - A dropped network, or a page that cannot run the synthesizer, is not the file's fault. The next
    copy is still tried, but nothing is written.
- **Enter in the search box** takes the top row: it reserves while a song is playing and plays at
  once when idle (changeable under ⚙ → Songs & search → Search).
- **Numbers:** no screen shows a song's number, but a number still finds the song. Press digits
  anywhere on the stage and Songs opens with them in the search box. A panel opened this way that
  still holds only a number closes after 8 s untouched (⚙ → Songs & search → Search → **Clear an
  untouched number after**). A panel you opened yourself never closes by itself.
- The queue, favorites, scores and play counts are kept per copy. The queue moves on by itself
  between songs.

### Remote, keyboard and game controller

Every screen works with the **arrows, OK (Enter) and Back** alone, so a TV remote, a keyboard or a
game controller can drive the whole app.

- **Arrows** move to the nearest control. With nothing focused, the first arrow lands on the Songs
  button. **OK** presses the focused control (on a song row, it opens the song's sheet).
- **Back** does one step per press: clears a search box, then closes the top panel or dialog, then
  leaves the bottom buttons. It never stops the song.
- **Colour keys and media keys** work as on a TV remote ([§8](#8-reference-keys-and-tv-remotes)).
- **Key hints** show on the home screen and in panels while you use the keys (⚙ → Display → Show
  key hints).

**Game controller.** An Xbox-style controller, a Steam Deck, or any controller the browser sees as a
standard gamepad works like the remote. The **D-pad or left stick** moves (hold to repeat), **A** is
OK and **B** is Back. The other buttons are shortcuts: **X** play/pause, **Y** Songs, **LB** / **RB**
restart / next song, **LT** / **RT** key − / +, **right stick up / down** volume, **View** the queue,
**Menu** Settings, **L3** melody level ([§8](#8-reference-keys-and-tv-remotes) has the table).

- Change a button under ⚙ → **Keys & controller**. Controller buttons show there as "Pad …". Turn the
  controller off with **Use a game controller**. The line under it names the controller the browser
  sees and says whether its layout is standard.
- **Menu** works on a short tap. Holding the ☰ button, as a Steam Deck does to switch between its
  keyboard and mouse mode and its gamepad mode, does nothing.
- On a dropdown, **A** moves to the next choice (back to the first after the last), as ◄ ► do. A
  browser will not open a dropdown's list for a controller.
- If the browser loses the controller for a moment, it picks it up again by itself.
- Two limits. A browser does not count a controller press as a user action, so on a normal browser
  the **first sound may need one key, click or tap**. The Steam Deck launcher below starts its
  browser without that rule. And some browsers show controllers only on a secure page: `localhost`
  or an `https` address.

### Lyrics

Two layouts (⚙ → Lyrics → Lyrics → **Style**):

- **Stage** (default): two fixed rows that take turns (four in portrait), with a **4 · 3 · 2 · 1 ·
  GO!** count-in before the first line and after a break longer than 8 s. "♪ Instrumental" shows
  during a break. Rows can sit centered on the screen (default) or at the bottom.
- **Scroll**: a column that glides upward as lines finish.

In both, each syllable turns from white to the **sung colour** as it is sung. Duet lines use the
singers' colours and backing vocals fill orange. Change the sung colour under ⚙ → Lyrics → Lyrics:
pick any colour, or one of the eight swatches below it (the only way with a game controller).

- **Timing:** nudge the lyrics with **`[`** / **`]`** (10 ms) or OFFSET on the status line. A video
  song has its lyrics in the picture, so there the offset moves the sound against the picture.
- **Title card:** when a song starts, its title and artist show and the lyrics stay hidden until
  the card goes (after its time, 0–10 s, or at the first count-in).
- **Bluetooth mode** (⚙ → Lyrics → Timing): Bluetooth speakers lag about 260 ms, so this delays
  the visuals to match. It turns the microphone and calibration off.

### Singing: microphone, pitch guide, score

- **Microphone:** ⚙ → Singing → Microphone & voice → **Enable microphone**. Your voice mixes with
  the music, with optional echo, reverb, chorus, pitch shift and **auto-tune** (to the song's
  melody, a key and scale, or the nearest semitone). For feedback on speakers: keep echo
  cancellation and the noise gate on, lower the mic volume, or best, use headphones.
- **Mic latency** (default 100 ms) shifts scoring to match how late your voice arrives.
  **Calibrate…** measures it: hold the microphone 20 cm from the speaker, press Start, stay quiet
  for two seconds while it plays 8 clicks. If it can't hear enough clicks it says "Could not
  measure" and saves nothing.
- **Pitch guide** (on by default, MIDI songs): a scrolling piano-roll of the melody, with your live
  pitch drawn over it when the mic is on.
- **Score** (MIDI songs, mic on): every note gets **PERFECT**, **EXCELLENT**, **GREAT**, **GOOD**
  or **MISS**. A score card at the end shows the number, the tallies and your personal best, and
  each scored song adds a row to **Songs → Rankings**. Difficulty is Easy, Normal, Hard or **Pro**
  and applies from the next song.
- Scoring is forgiving on purpose: the right note an octave away counts, credit tapers off instead
  of pass/fail, silence costs nothing, and the longest notes count double. **Pro** is the strict
  one: each note is judged by where its pitch centres — within 10 cents PERFECT, 20 EXCELLENT,
  30 GREAT, 45 GOOD, else MISS — and earns that verdict's points with no curve, so the number
  follows the tallies (and, like every score, is never shown below 50). Vibrato averages out, so
  it never costs you; singing steadily off pitch does.
- **The lowest score shown is 50**, in every mode — a rough night still gets a score worth
  laughing about.
- **Scoring mode** (⚙ → Singing → Score → Scoring, from the next song):
  - **Real** (the default): your pitch against the song's melody, as above — MIDI songs with the
    mic on.
  - **Fun**: just for fun — every song ends with a dice score, MIDI, audio, video and YouTube, mic
    on or off. With the mic on, singing more scores higher; **Randomness** (0–100 %) sets how much
    is luck, and Difficulty how generous the dice are. 100 only comes as a rare **JACKPOT** (a gold
    card; **Jackpot chance** 0–10 %). The card says **🎲 Fun** — turn **Mark fun scores with 🎲**
    off and let the room argue whether the number is real.
  - **Auto**: real when the song can be scored, fun otherwise, so every song gets a card.
  - Fun scores never set a personal best, and **Songs → Rankings** keeps them apart: **Real** and
    **Fun 🎲** chips appear once a fun score exists, with Real shown first (a night of fun scores
    only opens on the Fun table). A full list makes room from whichever kind has more rows, so dice
    scores never crowd out real ones.
- **The line under the score** varies, in **English** or **Filipino (Taglish)**, and **family
  friendly** (the default) or **trash talk** — which roasts the singing, never the singer. The
  number **counts up** to the score (turn it off with Count up the score; reduced motion skips it).
- Audio, video and YouTube songs have no note data, so they have no pitch guide, real score or
  chords; in Fun or Auto mode they still get a fun score.

### Sound

- **Key ±** transposes MIDI instruments (the drums stay put) and pitch-shifts audio and video
  songs in real time. Shifting a video adds 30–40 ms of audio delay; nudge the offset if needed.
- **Melody** has five levels (Off to 100 %): up to learn a song, off to perform. **F2**, **M** or
  the Blue key or a controller's **L3** step through them. **Solo melody** isolates the tune.
- **Equalizer:** Flat, Warm, Bright, Vocal, Bass boost, Small speakers, TV speakers, or Custom (ten
  bands, ±12 dB). It shapes MIDI, audio and video songs, never YouTube or the microphone.
- **Even out song loudness** (on): each song's level is learned the first time it plays through,
  and from then on it starts at the loudness target (−24 dB).
- **Reverb** and **Chorus** for MIDI songs: Off · Low · Normal · High · Max.
- **Channel mixer** (⚙ → Music → MIDI): a Mixer button for MIDI songs with all 16 channels, each
  with volume, mute, solo and a live meter. It resets with each song.
- **Chords** (⚙ → Music → Chords): a chord lane above the lyrics, worked out from the MIDI notes.
  It follows Key ±. **Simplify** reduces 7ths and sus chords to plain triads.
- Volume goes past 100 % for audio and video songs.

### Backgrounds

⚙ → Display → Background: **Auto** (videos if there are any, else photos, else nothing), **Off**,
**Videos**, **Photos** or **Camera**. Dim darkens it under the lyrics. The **Yellow** key or the
Next background button changes it. The camera asks permission only when you pick it, needs a secure
page, and nothing is recorded or sent. Backgrounds show behind MIDI and audio songs and on the home
screen, never behind a video or YouTube song.

### YouTube karaoke

On by default, and asked only when your own library has fewer than 2 matches. Results are marked
**🌐** and play in the official YouTube player. Nothing is downloaded; a favorite keeps only the
video's id, title and channel. It works in **Chromium browsers only** and needs internet. Turn it
off with the 🌐 pill or under ⚙ → Songs & search → YouTube search.

### Party features

- **Fair play** (⚙ → Phones & party → Queue, off by default): each new request joins the back of
  its singer's round, so everyone sings once before anyone sings twice. Songs already waiting never
  move.
- **Max reservations per guest:** how many songs one phone may have waiting (off, or 1–6).
- **Reactions:** a guest's emoji floats up the screen, and 👏 plays applause.

### Backup and reset

The queue, recents, favorites, settings, scores, rankings and learned loudness live **only in this
browser**, per address (`localhost:52723` and `127.0.0.1:52723` are two addresses).

- ⚙ → Application → **Backup**: export everything to one JSON file, and import it back.
- **Reset to defaults** asks first, restores the settings (custom shortcuts, mic latency and EQ
  too) and keeps your library data.
- **Erase all app data** (two clicks) wipes everything, including the cached SoundFont.

---

## 5. Other screens: TVs, tunnels, Steam Deck

### On your network

```bash
tools/serve-lan.sh                       # macOS, Linux, Git Bash: prints your network address
python3 tools/serve.py --host 0.0.0.0    # any system
```

Other devices open `http://<LAN-IP>:52723/`. On Windows, allow Python through the firewall on
Private networks.

With `--host 0.0.0.0` (and in `serve-lan.sh`) the server prints this computer's address,
`http://127.0.0.1:52723/`, and the network address, `http://<LAN-IP>:52723/`, and opens the first.
Use the `127.0.0.1` one on the server's own computer: the network address is not a secure page.

### A TV box or second laptop

A page at `http://<LAN-IP>:52723/` is not a secure page ([what works where](#what-works-where)).
Two ways to get everything on the big screen:

1. **Run the server on the machine plugged into the TV** and open `localhost` there.
2. **Put an HTTPS tunnel in front** and open its address on the TV, for example
   `cloudflared tunnel --url http://localhost:52723`.
   - The TV then loads everything through the internet, including the 31 MB SoundFont once.
   - The QR now shows the https address, so phones go through the tunnel too. To keep phones on
     your network, set the **URL override** to `http://<LAN-IP>:52723`.
   - Anyone with the public address and the room code can reach the remote.

The server speaks plain HTTP only. Behind a reverse proxy that rewrites the `Host` header, set
`KARAEOKE_ALLOWED_ORIGINS` ([§9](#9-reference-the-server)).

### Steam Deck (nothing installed)

1. On a computer with internet, run `python3 tools/serve.py` once, add your songs, then copy the
   whole folder to a USB stick or SD card. Format it **ext4**; on exFAT/FAT start it with
   `bash tools/serve-lan.sh`.
2. On the Deck in Desktop Mode, start a Wi-Fi hotspot, plug into the TV, and run
   `./tools/serve-lan.sh`. On SteamOS this starts **kiosk mode**: no downloads, and a browser you
   already have (Chromium, Chrome, Brave or Firefox as Flatpak) opens full screen at
   `http://localhost:52723/`. Pick one with `KARAEOKE_BROWSER=org.mozilla.firefox`.
3. Guests join the hotspot and scan the QR (the Deck is usually `http://10.42.0.1:52723/`).
4. **The Deck's controls drive the app** (D-pad, A = OK, B = Back; the table is in
   [§8](#8-reference-keys-and-tv-remotes)). The script starts the browser so that it can see them:
   a Flatpak browser gets read access to `/run/udev` for that launch only (Linux browsers find
   controllers through it, and the sandbox hides it), and sound is allowed without a click, because a
   controller press alone cannot unlock it (Firefox: touch the screen once).
   - **In Game Mode:** add `tools/serve-lan.sh` to Steam as a non-Steam game and start it from there.
     While it runs, press the **Steam** button → **Controller Settings** → the current layout →
     **Templates** → **Gamepad with Mouse Trackpad** (or **Gamepad**). Web Browser and Desktop turn
     the controls into mouse and keys, so the page sees no controller. Restart the shortcut once
     after changing the template.
   - **In Desktop Mode:** Steam turns the controls into mouse and keys too. Hold **☰** to switch to
     gamepad mode.
   - ⚙ → **Keys & controller** says, under **Use a game controller**, which controller the browser
     sees, if any.
   - If you open the browser yourself instead of through the script, give it the same access once,
     in Konsole: `flatpak override --user --filesystem=/run/udev:ro org.chromium.Chromium` (use your
     browser's id).
5. **Quit with the controller:** the **Exit** (⏻) button at the bottom-right asks, then stops the
   server and closes the browser. It shows only on the Deck's own screen.

`./tools/serve-lan.sh --kiosk` does the same on any Linux machine.

### An Android phone or TV box (the app)

`android/` builds an Android app with this server inside it: the phone (or a TV box) is the
karaoke machine, no computer needed at the party. It runs `tools/serve.py` unchanged and shows this
page full screen; guests scan the QR as usual, including on the phone's own hotspot.

1. **Build** (needs JDK 17 and the Android SDK; with mise both are found automatically):
   `npm run android`. The APKs land in `android/app/build/outputs/apk/`; their version names the
   commit they were built from, e.g. `0.4 (a64fad1)`, with `-dirty` when `tools/`, `src/` or
   `android/` had uncommitted changes.
2. **Install**: `npm run android -- --install` (USB debugging on), or copy `app-release.apk` to the
   phone and open it. A `-dirty` build is refused unless you add `--allow-dirty`.
3. **Songs**: a folder named `karaeoke` in the phone's *Internal storage* (or on an SD card), holding
   what `data/` holds. `npm run android -- --sync-data` copies the SoundFont, the song list, your
   songbooks and every pack except the audio ones (add `--with-audio` for those).
4. **First start**: allow *All files access* (the folder holds zips and the song list, and the
   server writes play counts into it), then the microphone when you first turn it on.
5. **Back** closes panels; **Exit** (⏻) or **Stop** in the notification saves play counts and closes
   the app. The server keeps running while the app is in the background, so guests stay connected.

More in [`android/README.md`](android/README.md). `npm test` checks that `tools/` still gives the app
everything it needs.

---

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| Blank page, or "SharedArrayBuffer is not defined" | The page was opened as a file. Start `python3 tools/serve.py` and use its address |
| `python: command not found` | Use `python3` (macOS and most Linux) |
| Port 52723 in use | `python3 tools/serve.py --port 9000` |
| The first-run download fails | Internet is needed once. Run again, or put any General MIDI `.sf2` at `data/soundfont.sf2` |
| No sound on the first MIDI song | The SoundFont takes a few seconds to load the first time. If it stays silent, check that `data/soundfont.sf2` exists |
| MIDI songs stutter or play too slowly on a TV box | ⚙ → Music → **Synth quality** → Light, then restart the app (Auto already picks Light in the Android app on a box with 4 cores or fewer). Light trades a little sound for speed: no reverb or chorus, at most 64 notes at once, and the mixer's level meters stay still |
| "MIDI songs need a secure page" | Open the app on `localhost` or an https address ([§5](#5-other-screens-tvs-tunnels-steam-deck)) |
| Mic, Calibrate… or Camera is greyed out | They need a secure page and your permission. Calibrate is also off in Bluetooth mode |
| "Could not measure" in Calibrate | Turn the volume up, hold the mic 20 cm from the speaker, keep the room quiet, Retry |
| Howling on speakers | Use headphones, or keep echo cancellation and the noise gate on and lower the mic volume |
| A song was skipped to another copy, or a file is listed in `data/unplayable.json` | That copy could not play in the app (the list says why). Remove the file from `data/songs/`, or make its pack again without it, then rebuild the song list ([ADDING-SONGS.md](ADDING-SONGS.md#song-packs)). Delete its entry from the list when you do |
| The controller does nothing | Check ⚙ → Keys & controller: **Use a game controller** is on, and the line under it names your controller. The browser may need a key press first, or an `https`/`localhost` page. On a Steam Deck, see [§5](#5-other-screens-tvs-tunnels-steam-deck) |
| A phone asks for a password | It was given the host's secret name as its name. Use another name ([§3](#change-the-tvs-settings-from-a-phone)) |
| A song is missing from search | Check its folder and name, rebuild the song list, and read the problems under Settings → 📚 Library ([ADDING-SONGS.md](ADDING-SONGS.md)) |
| The status line says "No catalogue" | The song list did not load. Let the first build finish (Settings → 📚 Library shows it), rebuild, reload |
| "Invalid MIDI Header" | That file is not valid MIDI. Remove it from `data/songs/`, or make its pack again without it |
| A video won't seek | Serve it with `tools/serve.py`; other static servers lack the byte-range support seeking needs |
| A double-click doesn't play | By design. A click opens the song's sheet; Play now is one tap there |
| Browser zoom doesn't enlarge the stage | Use ⚙ → Display → Font size, and Lyrics size for the lyrics alone |
| The TV cuts off the edges | ⚙ → Display → Overscan |
| No background shows | Create `data/bgv/` or `data/bgphoto/`, reload the page, and check Background isn't Off. Re-encode `.mov`/HEVC clips to `.mp4` (H.264) |
| A phone won't connect | Remote on? Server started with `--host 0.0.0.0`? Same Wi-Fi? The TV's browser tab in the foreground? If the QR shows `127.0.0.1`, set the URL override |
| Phones say "polling" | A proxy or tunnel is holding the live stream back. Everything works, up to a second slower |
| A guest's Play now or Play next is missing or refused | See [what guests may do](#3-phones-as-remotes) |
| The remote stops working behind your own reverse proxy | The server refuses POSTs whose `Origin` differs from `Host`. Set `KARAEOKE_ALLOWED_ORIGINS` ([§9](#9-reference-the-server)) |
| The QR image doesn't show | `src/vendor/qrcode.min.js` is missing. Run `python3 tools/serve.py` once with internet. The address is shown as text anyway |
| Settings and favorites are gone after changing the port or address | They are kept per address. Start on the old one, ⚙ → Application → Export app data, then Import on the new one |
| F1–F8 change the brightness on a Mac | Hold **fn**, or rebind the keys under ⚙ → Keys & controller |

---

## 7. Reference: settings

Settings (⚙) is a panel with collapsible categories and a search box that filters every control
(it knows synonyms: "latency" finds Offset, "transpose" finds Key). Values are saved in this
browser. Built-in defaults come from `src/config.js`; after editing it, use **Reset to defaults**.
Typing "reset" or "erase" in the search box finds the reset and erase buttons. Defaults are in
*italics*.

| Category → section | Controls |
|---|---|
| 📚 **Library → Song list** | what the song list holds (and the Songs panel's song count) · a hint when your songs changed · ↻ Rebuild · the problems and notes of the last build · this browser's offline cache |
| 📚 **Library → Add songs** | **Check files first** · **📦 Pack my songs (N)**. Both only on the server's own computer |
| 🎬 **Display → Screen** | Theme (*Auto* / Dark / Light) · Font size (Extra small / Small / *Medium* / Large) · Overscan (*0*–5 %) · Show key hints (*on*) |
| 🎬 **Display → Footer** | Auto-hide while a song plays (*on*) · Hide after (1–15 s, *3 s*) |
| 🎬 **Display → Background** | Background (*Auto* / Off / Videos / Photos / Camera) · Category (*All*) · Dim (0–80 %, *35 %*) · Next background on each song (*on*) · Each photo (3–60 s, *8 s*) · Photo animation (None / *Fade* / Slide / Zoom) · Which camera (*Back* / Front) · Mirror (*Auto* / On / Off) |
| 🎤 **Lyrics → Lyrics** | Style (*Stage* / Scroll) · Smooth wipe (*on*) · Lyrics size (0.6–1.8×) · Title card (0–10 s, *5 s*) · Sung colour (*blue*) with eight swatches below it · Random colour per song (*off*) · Outline (0–12, *6*) · Shadow (*on*). The last four style both lyric styles |
| 🎤 **Lyrics → Stage lyrics** | Rows (*Auto: 4 in portrait* / 2 / 4) · Alignment (*Center* / Left-Right Split / Close Split) · Position (Bottom / *Centered on screen*) · Line animation (*None* / Fade / Wipe / Crossfade / Flip / Pop bounce) · Count-in (*on*) · "Instrumental" during breaks (*on*) |
| 🎤 **Lyrics → Scroll lyrics** | Visible lines (2–8, *5*) · Merge lines (1–4, *2*) · Line width (50–100 %, *90 %*) |
| 🎤 **Lyrics → Timing** | Offset (±2000 ms, *0*) + Reset offset · Bluetooth mode (*off*) |
| 🎵 **Music → Sound** | Reverb and Chorus (Off / Low / *Normal* / High / Max) · Equalizer (*Flat* …) · Even out song loudness (*on*) · Loudness target (−30 to −12 dB, *−24*) |
| 🎵 **Music → Melody guide** | Melody volume (Off / 25 / 50 / 75 / *100 %*) · Solo melody (*off*) |
| 🎵 **Music → MIDI** | Channel mixer (*off*) · Transpose drums with the key (*off*) |
| 🎵 **Music → Key detection** | Auto-detect key (*on*) · Show key by title (*on*) |
| 🎵 **Music → Chords** | Show chord lane (*off*) · Simplify (*off*) |
| 🎙️ **Singing → Microphone & voice** | Enable microphone · Mic volume (0–150 %, *90 %*) · Echo cancellation (*on*) · Noise suppression (*on*) · Auto gain (*off*) · High-pass (*on*) · Noise gate (*on*) · Gate threshold (−70 to −20 dB, *−50*) · Mic latency (0–500 ms, *100*) + Calibrate… · Echo / Reverb / Chorus (*off*) with their mix · Pitch shift (*off*, ±12) · Auto-tune (*off*) · Strength (*100 %*) · Snap to (*Melody guide* / Key and scale / Chromatic) · Key (*Auto*) · Scale (*Major* / Minor / Pentatonic / Chromatic) |
| 🎙️ **Singing → Pitch guide** | Show pitch guide (*on*) · Look-ahead (2–10 s, *5 s*) · Band height · Melody channel (*auto* or 1–16) · Overlay my pitch (*on*) · Soft pitch trail (*on*) · Live score on the guide (*on*) |
| 🎙️ **Singing → Score** | Score my singing (*on*) · Scoring (*Real* / Fun / Auto) · Score card when a song ends (*on*) · Golden notes count double (*on*) · Feedback while singing (*Per note* / Per line / Both / Off) · Difficulty (Easy / *Normal* / Hard / Pro) · Randomness (0–100 %, *50 %*, Fun and Auto) · Jackpot chance (0–10 %, *3 %*, Fun and Auto) · Mark fun scores with 🎲 (*on*, Fun and Auto) · Trash-talk comments (*off*) · Comment language (*English* / Filipino (Taglish)) · Count up the score (*on*) · Keep rankings (*on*) · Host singer name (*Host*) |
| 🔎 **Songs & search → Search** | Also show close matches (*on*) · Enter in search (*reserve while singing, play when idle* / Always reserve / Always play now) · Number keys open the song search (*on*) · Clear an untouched number after (3–30 s, *8 s*) |
| 🔎 **Songs & search → YouTube search** | Enabled (*on*) · Query YouTube when local has fewer than (1–10 hits, or always; *2*) · Debounce (0.5–10 s, *3 s*) · Max results (5–40, *20*) · Append keyword (*karaoke*) |
| 📱 **Phones & party → Remote** | Enabled (*on*) · QR on the stage (*When idle* / Always / Never) · URL override (*blank = automatic*) · Instant updates (*on*) · Guests can play a song now (*off*) · Guests can jump the queue (*on*) |
| 📱 **Phones & party → Queue** | Fair play (*off*) · Max reservations per guest (*off*, 1–6) |
| 📱 **Phones & party → Reactions** | Let phones send reactions (*on*) · Play applause (*on*) |
| ⌨️ **Keys & controller** | Use a game controller (*on*) and which controller the browser sees · every rebindable action with its keys and controller buttons ("Pad …") · Reset shortcuts |
| ⚙️ **Application** | Export / Import app data · Reset to defaults · Erase all app data |

---

## 8. Reference: keys and TV remotes

Everything works with **arrows, OK (Enter) and Back** alone. Letter shortcuts are ignored while you
type in a text field, and a key held with Ctrl, ⌘ or Alt is left to the browser.

| Key | Action |
|---|---|
| **← ↑ → ↓** | move to the nearest control (on a slider, ← → change it). With nothing focused, the first arrow lands on the Songs button |
| **Enter / OK** | press the focused control; on a song row, open its sheet |
| **Esc / Backspace / Back** | one step per press: clear a search box → close the top panel or dialog → leave the bottom buttons. Never stops the song |
| **Space** or **K** | play / pause |
| **N** | next song |
| **P** | restart the song |
| **F4 / F3** or **+ / −** | key up / down |
| **F6 / F5** or **. / ,** | tempo up / down (0.05×) |
| **] / [** | lyric offset +/− 10 ms |
| **F2** or **M** | melody level: Off → 25 → 50 → 75 → 100 % → Off |
| **F8** | pitch guide on / off |
| **F1** | Songs open / close |
| **S** or **/** | open Songs (or focus its search box) |
| **Q** | open the queue |
| **F** | full screen |
| **0–9** | open Songs with that number |

Change any of these under ⚙ → Keys & controller: select a key to change it (＋ adds one), press the
new key or a controller button, and **Swap** or **Move** when another action already has it. Arrows,
Enter, Back and 0–9 are fixed. **Reset shortcuts** restores the table. Volume has only the
controller's right stick by default, and melody up / down have no key. Both can be given one.

| TV remote / media key | Action |
|---|---|
| **Red** · **Green** · **Yellow** · **Blue** | Songs · queue · next background · melody level |
| **Play / Pause / Play-Pause** | play · pause · toggle |
| **Stop** | stop the song and show the home screen; the queue is kept |
| **Next / Previous track** | next song / restart |
| **Channel + / −** | key up / down |

Headset buttons and the operating system's media controls do the same.

| Game controller | Action |
|---|---|
| **D-pad** / **left stick** | move (hold to repeat) |
| **A** / **B** | OK / Back (fixed) |
| **X** | play / pause |
| **Y** | Songs open / close |
| **LB** / **RB** | restart the song / next song |
| **LT** / **RT** | key down / up |
| **Right stick up / down** | volume up / down |
| **View** | open the queue |
| **Menu** (a tap) | Settings open / close |
| **L3** | melody level (next) |

| In the Songs search box | |
|---|---|
| **Enter** | take the top row |
| **↓ / ↑** | into the list / up to the controls above |
| **← / →** at the end of the text | on to the buttons beside the box |

| In a song list | |
|---|---|
| **↑ / ↓**, **PageUp / PageDown**, **Home / End** | move one row, ten rows, to the first or last |
| **Enter** | the song's sheet |
| **Space** / **+** | select the song / add it to the queue (Songs list) |
| any other letter or digit | jump to the search box and type it |

---

## 9. Reference: the server

`tools/serve.py` is a Python server with no dependencies (a few sibling modules in `tools/` hold the
phone relay, play counts, YouTube search and the library API). It serves `src/` as the site, your
`data/` folder for songs and backgrounds, and a small API.

**Environment variables**

| Variable | Meaning |
|---|---|
| `KARAEOKE_DATA_DIR` | where your content lives (default `<project>/data`; `/data` in Docker). The `tools/` commands read it too |
| `KARAEOKE_ALLOWED_ORIGINS` | comma-separated origins (`https://sing.example.com`) allowed to POST. Needed only behind a reverse proxy that rewrites `Host` |
| `KARAEOKE_APP_DIR` | the project folder, if `tools/` is run from somewhere else |
| `KARAEOKE_BROWSER` | the browser `serve-lan.sh` opens in kiosk mode |

**Endpoints**

| Path | Purpose |
|---|---|
| `GET /song/<filename>` | one song file from `data/songs/` or a pack, by name, with byte ranges for seeking |
| `GET /song-catalog.json` | the song list |
| `GET /api/library/status`, `/api/library/notices` | the list's state and the build's problems and notes |
| `POST /api/library/rebuild`, `/check`, `/pack-my-songs` | Settings → 📚 Library's actions. **This computer only** |
| `GET /api/catalog/compact` | the phones' compact song list |
| `/api/remote/*` | the phone relay: the host posts its state and each song's lyrics, guests send commands, and `/api/remote/events` pushes updates. Kept in memory only |
| `GET /api/backgrounds` | the `bgv/` and `bgphoto/` listing |
| `POST /api/youtube-search`, `/api/youtube-block` | the YouTube search (no API key) and the list of videos that refuse to embed |
| `POST /api/played`, `GET /api/playcounts` | play counts, kept in `data/playcounts.json` (a song counts after 30 s of playback or at its natural end; not shown in the app yet) |
| `POST /api/unplayable`, `GET /api/unplayable` | song files that would not play, kept in `data/unplayable.json` |
| `/api/remote/admin/*` | the phone's Host tab: name check, password login, and the TV's settings document. Needs `data/remote-admin.json` |
| `GET /api/kiosk`, `POST /api/quit` | the kiosk Exit button (`--kiosk`, this computer only) |

"This computer only" means the request comes from the same machine, addressed as `localhost`, with
no proxy in between. That is why those buttons are missing under Docker and through a tunnel.

**Who can reach what.** Anyone who can reach the server can read every song, background and the
song list, and can use the phone relay with a room code. Run it on a network you trust.

---

## 10. Reference: project layout and how it works

```
karaoke-clone/
├── README.md · ADDING-SONGS.md
├── tools/                 scripts, run from the project root (Python standard library only)
│   ├── serve.py           the server and the first-run setup            ← start here
│   ├── relay.py           the phone relay: rooms, live updates, the Host tab's logins
│   ├── library_api.py     the song list's endpoints: /song/, rebuild, check, pack
│   ├── playcounts.py      play counts and the unplayable list
│   ├── yt_search.py       the YouTube search and its blocklist
│   ├── serve-lan.sh       network launcher, kiosk mode on a Steam Deck
│   ├── rebuild.py         rebuilds the song list from the command line
│   ├── remote_admin.py    sets the Host tab's secret name and password
│   ├── pack.py            song packs, the command: build · verify · export · add · my-songs · add-answers
│   ├── pack_build.py · pack_answers.py · pack_check.py · pack_mysongs.py    what pack.py's commands do
│   ├── song_files.py      how a file name becomes a song: naming and pairing
│   ├── songbooks.py       reads data/songbooks.json
│   ├── song_index.py      finds every song file in data/songs/ and the packs
│   ├── song_catalog.py    builds data/song-catalog.json
│   ├── song_groups.py     groups files into songs and artists
│   ├── song_facts.py      a file's length, lyric lines, health and content hash
│   └── check-*.py         local checks against a real library (not run in CI)
├── android/               the Android app: the server + this page in one APK (npm run android)
├── data/                  everything of yours (the Docker volume); all git-ignored except the folder
│   ├── songs/ · song_packs/ · songbooks.json · review-answers.csv
│   ├── song-catalog.json  generated
│   ├── bgv/ · bgphoto/    backgrounds (you create them)
│   ├── .trash/            the originals Pack my songs moved
│   ├── remote-admin.json  optional: the Host tab's name and password, as hashes
│   ├── playcounts.json · unplayable.json · youtube-blocklist.json    written by the server
│   └── soundfont.sf2      downloaded on the first run
├── src/                   the app, served at /
│   ├── index.html         the stage, its panels and Settings
│   ├── remote.html        the phone page, served at /remote
│   ├── config.js          the default settings
│   ├── css/ · js/ · js/ui/ · js/workers/ · js/worklets/
│   └── vendor/            SpessaSynth, pako, qrcode-generator (committed)
├── test/                  *.test.js (Node) and test_*.py (Python)
└── Dockerfile · docker-compose.yml
```

`src/` and `tools/` never change at run time. Everything you supply is in `data/`.

```
data/song_packs/*.zip + data/songs/ ─► song-catalog.json ─► the song list and its search
  pick a song
   ├─ MIDI   ─► /song/<file> ─► inflate ─► SpessaSynth (WebAssembly synthesizer) ─┐
   │                                   └─► lyrics read from the same file          │
   ├─ AUDIO  ─► /song/<file> + its lyrics file ─► key shift ──────────────────────┼─► EQ ─► loudness ─► limiter ─► speakers
   ├─ VIDEO  ─► /song/<file> (byte ranges) ─► picture + offset-shifted sound ─────┘
   └─ YOUTUBE ─► the official embedded player (Chromium, online)
  microphone ─► voice effects ─► speakers   (never through the EQ or loudness)
```

- The app is plain JavaScript modules with no framework and no build step. `src/js/app.js` starts
  the app and connects the modules; `src/js/playback.js` is the playback state machine (a song is
  picked, ends, fails or is skipped, and the queue moves on). Each other module owns one thing, and
  its header comment says what.
- The browser caches the SoundFont and the MIDI and audio songs it has played, so they load
  without the network next time.
- The host browser is the player. Phones send requests and the host applies them.

**Tests** need Node.js (CI uses 20) and Python 3:

```bash
npm test             # both suites
npm run test:js      # node --test            (test/*.test.js)
npm run test:py      # python3 -m unittest    (test/test_*.py)
```

CI runs the Python suite on Python 3.8 (the oldest version this project supports) and 3.12, and the
JavaScript suite once.

---

## 11. Credits and license

This project's own code is **MIT-licensed** ([LICENSE](LICENSE)). The components in `src/vendor/`
keep their own licenses (texts in `src/vendor/`, summary in `src/vendor/NOTICE`):

- **SpessaSynth** (Apache-2.0), SoundFont synthesis: <https://github.com/spessasus/SpessaSynth>
- **pako** (MIT), inflate: <https://github.com/nodeca/pako>
- **qrcode-generator** (MIT) by Kazuhiko Arase: <https://github.com/kazuhikoarase/qrcode-generator>
- **GeneralUser GS** by S. Christian Collins, a freely redistributable General MIDI SoundFont,
  downloaded on the first run and not bundled

Built with [Claude](https://www.anthropic.com/claude) (Anthropic).

**Now go sing.** 🎶
