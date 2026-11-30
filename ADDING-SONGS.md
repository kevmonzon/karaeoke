# Adding songs

Ka-Rae-oke plays the song files you give it. This guide covers where they go, how to name them,
how the app groups them, and the tools for a large library. The
[README](README.md) covers installing and using the app.

**Start here**

- [The short version](#the-short-version)
- [Where the files go](#where-the-files-go)
- [Naming a song file](#naming-a-song-file)
- [Rebuild the song list](#rebuild-the-song-list)

**When you need it**

- [What the app tidies up](#what-the-app-tidies-up)
- [When two files are one song](#when-two-files-are-one-song)
- [Check files before adding them](#check-files-before-adding-them)
- [Songbooks and dial numbers](#songbooks-and-dial-numbers)
- [Song packs](#song-packs)
- [Pack my songs, and the trash](#pack-my-songs-and-the-trash)
- [Grouping answers](#grouping-answers)
- [Under Docker](#under-docker)
- [Command reference](#command-reference)

---

## The short version

1. On the computer running Ka-Rae-oke, copy your song files into **`data/songs/`** (any
   sub-folders).
2. Name each file **`Artist - Title`**, for example `Ben&Ben - Leaves.mp3`, with its lyrics beside
   it as `Ben&Ben - Leaves.lrc`.
3. Open **⚙ Settings → 📚 Library**, press **↻ Rebuild the song list**, then **Reload**.

Your songs then show in Songs under the songbook **My songs**. Song numbers are not shown on any
screen, but typing a number in search still finds the song.

Adding, checking and packing happen on the computer running the app. A phone or a TV box can play
your songs but cannot add any, and the server never accepts uploads.

## Where the files go

| Place | Holds |
|---|---|
| `data/songs/` | your own loose files, in any sub-folders |
| `data/song_packs/` | [song packs](#song-packs): `.zip` files, read in place and never unpacked |
| `data/songbooks.json` | optional: [your songbooks](#songbooks-and-dial-numbers) |
| `data/review-answers.csv` | optional: [your grouping answers](#grouping-answers) |
| `data/song-catalog.json` | the song list the app builds. Never edit it |

- `data/` is in the Ka-Rae-oke folder next to `src/` and `tools/`. With `KARAEOKE_DATA_DIR` set,
  it is that folder. Under Docker it is `./data` on the host.
- Sub-folders are only for you. A song and its lyrics file must be in the **same** folder.
- Skipped without a word: hidden files and folders (a name starting with `.`), `desktop.ini`,
  `Thumbs.db`, `.DS_Store`. Symbolic links are not followed; Settings → Library notes each one.
- **One name, one file.** If two files have the same name, one plays and Settings → Library notes
  the other. `data/songs/` wins over a pack, and a newer pack wins over an older one.

### Kinds of song

| You have | It plays as |
|---|---|
| `.mid` `.midi` `.kar` | a MIDI song with the lyrics from the file itself (compressed MIDI is fine) |
| `.mp3` `.m4a` `.aac` `.wav` `.flac` `.ogg` `.oga` `.opus` `.weba` + a lyrics file of the same name | an audio song with those lyrics. Without a lyrics file it plays with none |
| `.mp4` `.m4v` `.webm` `.mov` `.ogv` | a video song (an `.mp4` with no picture plays as audio) |

Lyrics files for an audio song, best first: `.lrc` (timed; per-word timing gives the wipe), then
`.kar` / `.mid`, then `.vtt` / `.srt`, then `.txt` (untimed, spread over the song).

A lyrics file with no song, and formats such as `.wma`, `.avi`, `.mkv` or `.cdg`, are not songs.
They show as **problems** in Settings → Library.

## Naming a song file

```
[number - ]Artist - Title[ (Version)][ - genre - SONGBOOK].ext
```

For your own songs only `Artist - Title` matters.

- Fields are separated by **` - `** (space, hyphen, space). A hyphen without spaces is part of the
  name: `Jay-Z`, `Gloc-9`.
- One field alone is a title with no artist. It shows under **Unknown Artist**.
- With two or more fields, the first is the artist and the rest is the title.
- To mark a version, use brackets: `Ben&Ben - Leaves (Live).mp3`.
- A leading number is a **dial number** only when two more fields follow it.
- A **songbook** tag can be the last field, in exact capitals. See
  [Songbooks and dial numbers](#songbooks-and-dial-numbers).

| File name | Number | Artist | Title | Songbook |
|---|---|---|---|---|
| `Ben&Ben - Leaves.mp3` | | Ben&Ben | Leaves | My songs |
| `Ben&Ben - Leaves (Acoustic).mp3` | | Ben&Ben | Leaves, version Acoustic | My songs |
| `Ben&Ben - Leaves - Live.mp3` | | Ben&Ben | Leaves - Live | My songs |
| `Leaves.mp3` | | (none) | Leaves | My songs |
| `123 - Ben&Ben - Leaves.mp3` | 123 | Ben&Ben | Leaves | My songs |
| `311 - Amber.mp3` | | 311 | Amber | My songs |
| `05973 - Police - Roxanne - SBA.kar` | 5973 | Police | Roxanne | Songbook A (tag `SBA`, declared) |
| `1 - Bryan Chong - Tahan - International - MIDI.mid` | 1 | Bryan Chong | Tahan (genre International) | MIDI |

## Rebuild the song list

The app builds `data/song-catalog.json` by itself only when there is none. After you add, remove
or rename songs:

- **Settings → 📚 Library → ↻ Rebuild the song list**, then **Reload** when it says *Song list
  rebuilt.*
- The same section shows a hint (and a dot on the ⚙) when your songs changed since the last
  build, and lists the problems and notes the build found.
- Editing `data/review-answers.csv` raises no hint. Rebuild by hand.

The Rebuild button shows only on the computer running the server, on a page at `localhost`. From
anywhere else, rebuild on the command line:

```bash
python3 tools/rebuild.py              # the same as the button; prints progress and a summary
python3 tools/rebuild.py --data DIR   # a data folder other than the default
```

It writes `data/song-catalog.json` whether the server runs or not. Restart the server afterwards, so
it serves the files the new list names. Or stop the server, delete `data/song-catalog.json`, and
start it again: a start builds the list when there is none. For Docker, see
[Under Docker](#under-docker).

---

## What the app tidies up

Your file names are never changed. The song list tidies only what it **shows**:

| In the file name | Shown as |
|---|---|
| a backtick before a letter: ``Jos`e Mari Chan`` | **José Mari Chan** |
| garbled accents: `BeyoncÃ©` | **Beyoncé** |
| `R,Carlos` · `Pag~Ibig` | **R. Carlos** · **Pag-Ibig** |
| curly quotes, extra spaces | straight quotes, single spaces |
| an all-capitals title of two or more words: `SOMEONE LIKE YOU` | **Someone Like You** (unless another copy spells it better) |
| `(Live)`, `(Acoustic)`, `(Remix)`, `(Demo)`, `(Cover)`, `(Tagalog Version)`, `(Female Key)` | the song's **version** |
| `(feat. Someone)` | moved to the artist line: **Calvin Harris feat. Rihanna** |
| `(From Frozen)`, `(Frozen OST)` | the song's **show**; searching "Frozen" finds it |
| `(A)`, `(B)`, `(1)`, `(Part 2)` | kept in the title: different songs |

Different spellings of one artist (`Police`, `The Police`, `THE POLICE`; `Ben&Ben`, `Ben and
Ben`) are one artist, shown with the spelling most files use. Titles work the same way.

## When two files are one song

Only the names decide, never what is inside the files.

**They are one song (copies) when:**

- the title, artist and version are the same. Titles are compared without accents, capitals,
  punctuation or spaces; "&" counts as "and"; a leading "The" is ignored.
  `Police - Roxanne.mp3` + `05973 - The Police - Roxanne - SBA.kar` = one song, 2 copies;
- the artists are spellings or short forms of one name:
  `Moira - Paubaya.kar` + `Moira Dela Torre - Paubaya.mp3`;
- one title is cut short or spelled a little differently, with the same artist and version:
  `Queen - Bohemian Rapsody.mid` joins `Queen - Bohemian Rhapsody.mid`;
- neither has an artist and the title and version match.

**They stay separate when:**

- the version differs. `Leaves (Acoustic)` is listed right after `Leaves`, and the sheet shows it
  under *Other versions*;
- the artist differs. The sheet shows it under *Also sung by*;
- they are `Part 1` and `Part 2`.

To keep two files apart that would join, give one a version in brackets: `Leaves (Demo)`. Words
without brackets can still join as a cut-off title (`Bohemian Rhapsody Live At Wembley` joins
`Bohemian Rhapsody`).

**Which copy plays first.** The copy you last chose in that song's sheet (each browser remembers
its own). Before you choose:

1. a copy that is not broken;
2. a recording (audio or video) before MIDI;
3. by songbook, in the `plays_first` order (default: My songs, your songbooks, MIDI);
4. a copy with lyrics before one without;
5. the lowest number.

## Check files before adding them

See what the app will make of new files without changing anything.

- **⚙ Settings → 📚 Library → Add songs → Check files first**: type the full path of a folder or a
  `.zip` on this computer and press **Check**.
- Or on the command line:

```bash
python3 tools/pack.py add /home/me/Downloads/new-songs              # a readable summary
python3 tools/pack.py add /home/me/Downloads/new-songs.zip --json   # the whole report
```

A folder is read as `data/songs/` is (sub-folders included); a `.zip` is read as a song pack. For
each file the check shows:

| It says | Meaning |
|---|---|
| how the name **reads** and **shows** | number, artist, title, version, songbook, and each tidy-up applied |
| **Joins** *song* / **New song** / **new artist** | where it lands in your library |
| **Replaces** *file* | the library already has a file of exactly this name; only one can play |
| **Exact copy of** *file* | the library has a file with the same contents. A warning only; it never changes grouping |
| **problems** | lyrics with no song, unsupported formats, names that cannot be used |

- The check can say what a file joins only once the song list is fully built. If not, it says so:
  let the build finish and check again. It also waits while a rebuild or a pack is running.
- Settings lists the first 200 files (then "… and N more") and refuses more than 20,000 files at
  once. The command has no limit, and `--json` lists every file.

If you like what you see, copy the files into `data/songs/` and Rebuild.

## Songbooks and dial numbers

A **songbook** is a numbered collection: the tag at the end of a file name, such as
`05973 - Police - Roxanne - SBA.kar`. The number is the **dial number**. It is not unique: the same
number can exist in several songbooks, and a number search lists them all.

The app knows two songbooks by itself:

| Tag | Shown as | Notes |
|---|---|---|
| `MY` | My songs | every untagged file in `data/songs/` |
| `MIDI` | MIDI | names carry a genre before the tag: `… - OPM - MIDI.mid` |

Tags are exact capitals. `Midi` or `my` is part of the title, and so is any last field that is not
a songbook. Typing a tag in search finds its songs.

Declare the others your files use in **`data/songbooks.json`**, then rebuild:

```json
{
  "format": 1,
  "songbooks": [
    {"tag": "SBA", "name": "Songbook A", "number_digits": 5},
    {"tag": "SBB", "name": "Songbook B", "number_digits": 5, "audio_title_junk": true},
    {"tag": "SBC", "name": "Songbook C", "number_digits": 6, "genre_field": true}
  ],
  "plays_first":  ["MY", "SBA", "MIDI", "SBB", "SBC"],
  "number_order": ["MY", "SBA", "SBB", "SBC", "MIDI"]
}
```

| Key | Meaning |
|---|---|
| `tag` | what the file names end in: capitals and digits, a capital first, at most 16 characters; not `MY` or `MIDI`; each once |
| `name` | how the screen names it, 1–40 characters (a copy's line reads *Songbook A*). Default: the tag |
| `number_digits` | 1–9: how many digits the songbook's numbers have (`05973`). Accepted so older files stay valid; no screen shows song numbers any more |
| `genre_field` | `true`: a name with three fields left reads *artist - title - genre* |
| `audio_title_junk` | `true`: an audio file's title loses up to 3 stray characters before its first letter |
| `plays_first` | songbooks, best first, for choosing which copy plays |
| `number_order` | the order a number search lists the songbooks in |

- Both lists are optional. A tag they leave out follows the ones they name (default: MY, your
  songbooks in file order, MIDI).
- If the file breaks a rule, the whole file is ignored: Settings → Library lists one problem and
  the song list is built with MY and MIDI only.
- Editing the file raises the *your songs changed* hint.

## Song packs

Hundreds of thousands of loose files are slow to copy and back up. A **song pack** is an ordinary
`.zip` the app reads in place: your song files with their names unchanged and no sub-folders, plus
a song list (`karaeoke-pack.json`) and, optionally, [grouping answers](#grouping-answers)
(`karaeoke-answers.csv`). Drop packs in `data/song_packs/` and rebuild.

```bash
python3 tools/pack.py build SRC --out data/song_packs/NAME.zip          # make a pack from folder SRC
python3 tools/pack.py verify data/song_packs/NAME.zip --against SRC     # compare byte for byte
python3 tools/pack.py export data/song_packs/NAME.zip --out NAME.csv    # a sheet, one row per song
```

`build` checks everything first and **writes nothing** if it finds a problem. It refuses when:

- two files would have the same name in the flat zip;
- a MIDI song and an audio or video song share a name (without the extension);
- a file would not be used (lyrics with no song, an unsupported format);
- a name cannot go in a zip, or the output already exists (add `--force`).

Each pack is verified against its source files before it is moved into place.

| Option | Effect |
|---|---|
| `--dry-run` | check and plan only |
| `--songbook SB` | keep one songbook's songs |
| `--split BYTES` | split into `NAME-1.zip`, `NAME-2.zip`, … (default 2,000,000,000). A song's files stay in one part |
| `--answers CSV` | carry the grouping answers about these songs |
| `--version YYYY-MM-DD` | the pack's date. The same files and version give an identical zip |
| `--id ID`, `--title T` | the pack's id and title in its song list (default: the file name) |
| `--facts SHEET.csv` | take each file's length, lyric lines, health and language from a sheet with a `filename` column, such as the one `export` writes. A file with no row simply has no facts |
| `--force` | replace an existing output |

MIDI and lyrics are compressed in the pack. Audio and video are stored as they are, so seeking
works without unpacking.

## Pack my songs, and the trash

Once `data/songs/` is settled you can turn it into one pack: **⚙ Settings → 📚 Library → Add songs
→ 📦 Pack my songs (N)**, or:

```bash
python3 tools/pack.py my-songs                      # today's date in the names
python3 tools/pack.py my-songs --date 2026-11-29
```

It asks first, then:

1. builds **`data/song_packs/<date>-my-songs.zip`** from everything in `data/songs/` (`-2`, `-3` …
   when the name is taken). The songs stay in My songs, and the pack carries the rows of
   `data/review-answers.csv` about them. That file itself stays as it is;
2. checks the pack **byte for byte** against your files;
3. moves the whole `data/songs/` folder in one step to **`data/.trash/<date>/songs`** (`songs-2` … when
   that is taken) and makes a new, empty `data/songs/`;
4. rebuilds the song list (from Settings; after the command, rebuild yourself, as
   [above](#rebuild-the-song-list)).

A song copy is known by its kind and file name, so favorites, the queue and scores keep working.

It **refuses**, and writes and moves nothing, for the same reasons `build` does. The most common:
two files of the same name in different sub-folders. Settings lists the reasons. With nothing in
`data/songs/` there is nothing to pack.

**The trash.** `data/.trash/` holds the originals, one folder per date. The app never reads it and
never empties it. Delete a dated folder yourself once you are sure the pack plays.

**To undo a pack:** delete it from `data/song_packs/`, put the trashed `songs` folder back as
`data/songs/`, and Rebuild.

## Grouping answers

Most libraries never need this. When the name rules group two artists or two songs the wrong way,
a **grouping answer** overrides them. Answers are rows of a CSV file:

- **`data/review-answers.csv`**: your own answers. Optional, never committed, read on every
  rebuild.
- **`karaeoke-answers.csv` inside a pack**: the answers that pack carries, so a pack copied to
  another computer groups the same way there.

```csv
Answer id,Kind,Read as,A,B,Keyed by,Files A,Files B
RA00012,artist: one letter apart,keep apart,Vince Gill,Vince Hill,names,,
,artist: one letter apart,merge,Taylor Swifft,Taylor Swift,names,,
,song: lyrics check of near-same titles,same song,,,files,Rolling Stones - Satisfaction.mid,Rolling Stones - I Can't Get No Satisfaction.mid
```

| Row | Columns | *Read as* |
|---|---|---|
| **artist** (*Kind* starts with `artist:`, *Keyed by* `names`) | two spellings in *A* and *B* | `keep apart` or `merge` |
| **song** (*Kind* starts with `song:`, *Keyed by* `files`) | file names in *Files A* and *Files B*, one per line inside the cell | `same song`, or `keep as two songs` |

- *Answer id* may be empty. A row in `data/review-answers.csv` with the same id as a pack's row
  replaces it; rows with a new id or no id are added.
- Answers name files by **file name**, so they keep working whichever pack or folder a file is in.
- `keep as two songs` cannot split files whose names already make them one song. Rename one
  instead (add a version in brackets).
- A file of answers that cannot be read shows as a **problem** in Settings → Library. The songs
  still play, grouped without those answers.

To carry answers in packs:

```bash
# a new pack
python3 tools/pack.py build SRC --out data/song_packs/NAME.zip --answers ~/review-answers.csv
# packs you already have: writes new packs of the same names into an existing folder
python3 tools/pack.py add-answers data/song_packs/*.zip --answers ~/review-answers.csv --out ~/new-packs
```

Each pack takes every answer keyed by artist names, every answer about one of its own files, and
the few that name no file. `add-answers` keeps the songs byte for byte (checked before each pack is
put in place). Move the new packs over the old ones, then Rebuild. It refuses to replace a file
without `--force`, and writes into the packs' own folder only when `--out` is that folder and you
add `--force`.

## Under Docker

Under Docker every request reaches the server through Docker's network, so it cannot tell this
computer from any other, and Settings shows no Rebuild, Check or Pack my songs. Run them in the
container. The service is `karaeoke`, and `/data` there is `./data` on the host:

```bash
# Check files first: put the folder (or .zip) under ./data, e.g. ./data/incoming/
docker compose exec karaeoke python3 tools/pack.py add /data/incoming

# Pack my songs (then rebuild, below)
docker compose exec karaeoke python3 tools/pack.py my-songs

# Rebuild the song list, then restart so the server serves the files the new list names
docker compose exec karaeoke python3 tools/rebuild.py
docker compose restart karaeoke
```

Then reload the app's page.

## Command reference

Run from the project folder. All of them find your data folder the way the server does: `--data`
where a command has it, else `KARAEOKE_DATA_DIR`, else `<project>/data`.

| Command | Does | Writes |
|---|---|---|
| `rebuild.py [--data DIR]` | rebuilds the song list | `data/song-catalog.json` |
| `pack.py add SRC [--data DIR] [--json]` | the check | nothing |
| `pack.py build SRC… --out DIR/NAME.zip [options]` | makes a pack | the pack |
| `pack.py verify ZIP… --against SRC… [--songbook SB]` | compares packs with their source | nothing |
| `pack.py export ZIP… --out SHEET.csv [--force]` | lists a pack's songs as a sheet | the sheet |
| `pack.py my-songs [--data DIR] [--date YYYY-MM-DD]` | packs `data/songs/` and moves it to the trash | a pack, the trash |
| `pack.py add-answers ZIP… --answers CSV --out DIR [--force]` | puts answers into existing packs | new packs in DIR |
