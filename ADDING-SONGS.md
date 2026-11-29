# Adding your own songs

Ka-Rae-oke plays the song files you give it. This guide says where they go, how to name them, what
the app tidies up when it shows them, and when two files count as one song. The
[README](README.md#5-adding-songs--backgrounds) has the rest (song packs, backgrounds).

- [The short version](#the-short-version)
- [Where the files go](#where-the-files-go)
- [Kinds of song](#kinds-of-song)
- [Naming a song file](#naming-a-song-file)
- [What the app tidies up](#what-the-app-tidies-up)
- [When two files are one song](#when-two-files-are-one-song)
- [Your review answers](#your-review-answers)
- [Check files first](#check-files-first)
- [Pack my songs](#pack-my-songs)
- [The trash](#the-trash)
- [Under Docker](#under-docker)

## The short version

1. On the computer running Ka-Rae-oke, copy your song files into **`data/songs/`**. Any sub-folders
   you like.
2. Name each file **`Artist - Title`**, for example `Ben&Ben - Leaves.mp3`, with its lyrics beside it
   as `Ben&Ben - Leaves.lrc`.
3. Open **⚙ Settings → 📚 Library**, press **↻ Rebuild the song list**, then **Reload**.

Your songs then show in Songs like any other. Their songbook is **My songs**: a number search lists
them first, and a song's copies list says "My songs".

Adding, checking and packing songs all happen on the computer running the app. A phone or a TV box
can play your songs but cannot add any.

## Where the files go

- `data/` is in the Ka-Rae-oke folder, next to `src/` and `tools/`, and `songs/` is inside it. If
  you set `KARAEOKE_DATA_DIR`, it is the `songs` folder there. Under Docker it is `./data/songs` on
  the host.
- Sub-folders are only for you. They change nothing about how a song is named or grouped. A song file
  and its lyrics must be in the **same** folder.
- Skipped without a word: hidden files and folders (a name starting with `.`), `desktop.ini`,
  `Thumbs.db` and `.DS_Store`. Symbolic links are not followed, and Settings → Library notes each
  one.
- If two sub-folders hold a file with the same name, only the first one (in path order) plays.
  Settings → Library notes the other. If a pack and `data/songs/` both have a name, the one in
  `data/songs/` plays.

## Kinds of song

| You have | It plays as |
|---|---|
| `.mid` `.midi` `.kar` | a MIDI song, with the lyrics from the file itself |
| an audio file (`.mp3` `.m4a` `.aac` `.wav` `.flac` `.ogg` `.oga` `.opus` `.weba`) and a lyrics file with the same name | an audio song with those lyrics (no lyrics file: it plays without lyrics) |
| a video (`.mp4` `.m4v` `.webm` `.mov` `.ogv`) | a video song (an `.mp4` with no picture plays as audio) |

If an audio file has several lyrics files, they are tried in this order: `.lrc` (timed, the best),
then `.kar` / `.mid`, then `.vtt` / `.srt`, then `.txt`. A lyrics file with no song, and formats like
`.wma`, `.avi`, `.mkv` or `.cdg`, are not songs. They show as **problems** in Settings → Library and
are never dropped silently.

## Naming a song file

```
[number - ]Artist - Title[ (Version)][ - genre - SONGBOOK].ext
```

For your own songs only `Artist - Title` matters. The rest is optional.

- The fields are separated by **` - `** (space, hyphen, space). A hyphen without spaces is part of the
  name: `Jay-Z`, `Gloc-9`.
- One field is a title with no artist: `Leaves.mp3`. It shows under **Unknown Artist**.
- With two fields or more, the first is the artist and everything after it is the title.
  `Ben&Ben - Leaves - Live.mp3` is the title "Leaves - Live". To mark a version, put it in brackets:
  `Ben&Ben - Leaves (Live).mp3`.
- A number at the front is a **dial number** only when two more fields follow it.
  `123 - Ben&Ben - Leaves.mp3` is number 123. `311 - Amber.mp3` is the artist "311" and the title "Amber".
- A **songbook** tag can be the last field, in exact capitals: `MIDI`, `MY`, or a songbook declared
  in `data/songbooks.json` ([README §5.2](README.md#52-naming-a-song-file)). Your files need none: an
  untagged file in `data/songs/` is in My songs. `Midi` or `my` in any other case is part of the title.
- A **genre** field goes only before `MIDI`, or before a songbook declared with `genre_field`:
  `… - OPM - MIDI.mid`.

| File name | Number | Artist | Title | Songbook |
|---|---|---|---|---|
| `Ben&Ben - Leaves.mp3` | | Ben&Ben | Leaves | My songs |
| `Ben&Ben - Leaves (Acoustic).mp3` | | Ben&Ben | Leaves, version Acoustic | My songs |
| `Leaves.mp3` | | (none) | Leaves | My songs |
| `123 - Ben&Ben - Leaves.mp3` | 123 | Ben&Ben | Leaves | My songs |
| `311 - Amber.mp3` | | 311 | Amber | My songs |
| `05973 - Police - Roxanne - SBA.kar` | 5973 | Police | Roxanne | Songbook A (tag `SBA`, declared in `data/songbooks.json`) |
| `1 - Bryan Chong - Tahan - International - MIDI.mid` | 1 | Bryan Chong | Tahan (genre International) | MIDI |

## What the app tidies up

Your file names are never changed. The song list tidies only what it **shows** (these are the
"repairs"):

- An accent typed as a backtick before its letter: ``Jos`e Mari Chan`` shows as **José Mari Chan**.
  Garbled accents such as `BeyoncÃ©` show as **Beyoncé**.
- `R,Carlos` shows as **R. Carlos**. `Pag~Ibig` shows as **Pag-Ibig** (some songbooks write `~`
  for `-`).
- Curly quotes become straight ones, and extra spaces go.
- A title of two words or more in all capitals shows in Title Case, unless another copy spells it
  better: `SOMEONE LIKE YOU` → **Someone Like You**.
- Brackets after the title:
  - a **version**, such as `(Live)`, `(Acoustic)`, `(Remix)`, `(Demo)`, `(Cover)`, `(Tagalog Version)`
    or `(Female Key)`, becomes the song's version;
  - `(feat. Someone)` moves to the artist line: **Calvin Harris feat. Rihanna**;
  - a show, such as `(From Frozen)` or `(Frozen OST)`, is kept as the song's show, and a search for
    "Frozen" finds the song;
  - `(A)`, `(B)`, `(1)` or `(Part 2)` stay in the title: they are different songs.
- Different spellings of one artist (`Police`, `The Police`, `THE POLICE`, `Ben&Ben`, `Ben and Ben`)
  are one artist, shown with the spelling most of the files use. A title works the same way.

## When two files are one song

Only the names decide, never what is inside the files.

- **Same title, same artist, same version: copies of one song.** `Police - Roxanne.mp3` and
  `05973 - The Police - Roxanne - SBA.kar` are one song with 2 copies. Titles are compared without
  accents, capitals, punctuation or spaces; "&" counts as "and", and a leading "The" is ignored.
- Songs also join when the artists are spellings or short forms of one name:
  `Moira - Paubaya.kar` and `Moira Dela Torre - Paubaya.mp3` are one song.
- A title cut short by an old file-name limit, or spelled a little differently, joins the song when
  the artist and the version are the same. For example, `Queen - Bohemian Rapsody.mid` joins
  `Queen - Bohemian Rhapsody.mid`.
- With no artist, files with the same title and version are one song.
- **A different version is a song of its own.** `Leaves (Acoustic)` is not `Leaves`. It is listed
  right after the plain song, and the song's sheet shows it under *Other versions*.
- **The same title by another artist is another song.** The sheet shows it under *Also sung by*.
- `Part 1` and `Part 2` stay apart.

To keep two files apart that would join, put a version in brackets on one of them:
`Leaves (Live)`, `Leaves (Demo)`. Words without brackets can still join it as a cut-off title:
`Bohemian Rhapsody Live At Wembley` joins `Bohemian Rhapsody`.

**Which copy plays first.** It is the copy you last chose in that song's sheet (each browser
remembers its own). Before you choose, the order is: a copy that is not broken; a recording (audio
or video) before MIDI; then by songbook, in the `plays_first` order of `data/songbooks.json` (default: My songs, your
songbooks, MIDI); a copy with lyrics before one without; the lowest number.

## Your review answers

Your answers to the grouping review travel **inside the song packs**. Each pack carries, in a file
`karaeoke-answers.csv` beside its song list, every answer keyed by artist names, every answer about
one of its own files, and the few that name no file at all. Every rebuild reads them, so the song
list groups your library exactly as you reviewed it, and a pack copied to another computer groups
the same way there. Answers name files by their **file name**, so they keep working whichever pack
or folder a file is in.

To put your answers into packs you already have:

```bash
python3 tools/pack.py add-answers data/song_packs/*.zip --answers ~/review-answers.csv --out ~/new-packs
```

It writes a new pack of the same name for each zip into `~/new-packs` (make that folder first): the same songs, byte for byte
(it checks that before each pack is put in place), plus the answers about it. Move the new packs over
the old ones in `data/song_packs/`, then Rebuild. It refuses to replace a file without `--force`, and
it writes into the packs' own folder only when `--out` is that folder and you add `--force`. A new
pack gets them with `python3 tools/pack.py build … --answers ~/review-answers.csv`.

**`data/review-answers.csv` is optional**: your own later fixes. It is your own file, never
committed, and every rebuild reads it after the packs. A row with the same *Answer id* as an answer
a pack carries replaces that answer; a row with a new id, or with no id, is added. The columns that
matter for the lines below are *Answer id*, *Kind*, *Read as*, *A*, *B*, *Keyed by*, *Files A* and
*Files B*; any other column may stay empty, and *Answer id* may be left out.

```csv
Answer id,Kind,Read as,A,B,Keyed by,Files A,Files B
RA00012,artist: one letter apart,keep apart,Vince Gill,Vince Hill,names,,
,artist: one letter apart,merge,Taylor Swifft,Taylor Swift,names,,
,song: lyrics check of near-same titles,same song,,,files,Rolling Stones - Satisfaction.mid,Rolling Stones - I Can't Get No Satisfaction.mid
```

Here `RA00012` changes the packs' answer of that id; the other two lines are new answers.

- An **artist** line (*Kind* starts with `artist:`) names two spellings in *A* and *B*.
  `keep apart` keeps them two artists; `merge` makes them one.
- A **song** line (*Kind* starts with `song:`, *Keyed by* `files`) lists file names in *Files A* and
  *Files B*, one per line inside the cell. `same song` makes them one song. `keep as two songs`
  answers the review's "the same song?" so it is not asked again. It cannot split files whose names
  already make them one song. For that, rename one of them (add a version in brackets, as above).

A pack whose answers cannot be read, or a `data/review-answers.csv` that cannot be read, shows as a
**problem** in Settings → Library. The songs still play, and the song list is grouped without those
answers.

## Check files first

Before copying anything in, you can see what the app will make of the files. In **⚙ Settings → 📚
Library → Add songs → Check files first**, type the full path of a folder or a `.zip` on this
computer and press **Check**. On the command line it is:

```bash
python3 tools/pack.py add /home/me/Downloads/new-songs        # a readable summary
python3 tools/pack.py add /home/me/Downloads/new-songs.zip --json   # the whole report as JSON
```

The check reads the files where they are and **writes nothing**. A folder is read as `data/songs/` is
read, sub-folders included. A `.zip` is read as a song pack. For each file it shows:

- how the name **reads** (number, artist, title, version, songbook) and how it will **show** after the
  tidying, with each **repair** it made (such as the backtick accent above);
- the song it **joins** ("Joins Ben&Ben – Leaves (2 copies)"), or **New song**, and **new artist**
  when the library has no such artist yet;
- **Replaces** *file*: the library already has a file with exactly this name, and only one of them can
  play (a file in `data/songs/` wins over a pack's);
- **Exact copy of** *file*: the library already has a file with the same contents. This is only a
  warning, so you don't add a duplicate. It never changes how songs are grouped;
- the **problems**: lyrics with no song file, formats that are not supported, names that cannot be
  used.

The check can say which songs the files join only when the song list is grouped. When it is not
(yet), the check says so: let the build finish, then check again. While a rebuild or a pack is
running, Settings asks you to check again when it has finished. Settings lists the first 200 files,
then "… and N more"; the `--json` report has them all. From Settings a folder or `.zip` of more than 20,000 files
is refused: check a smaller one, or use the command, which has no limit.

If you like what you see, copy the files into `data/songs/` and Rebuild.

## Pack my songs

Once your songs are settled, you can turn `data/songs/` into one song pack: **⚙ Settings → 📚
Library → Add songs → 📦 Pack my songs (N)**, or on the command line:

```bash
python3 tools/pack.py my-songs                      # today's date in the names
python3 tools/pack.py my-songs --date 2026-11-29    # a date of your choice
```

The app asks before it starts. Then it does this:

1. It builds **`data/song_packs/<date>-my-songs.zip`** from everything in `data/songs/`
   (`-2`, `-3` … are added when that name is taken). In the pack the songs keep their songbook, My
   songs, and the pack carries the answers in `data/review-answers.csv` about them (and those keyed
   by artist names, and the few that name no file); `data/review-answers.csv` itself stays as it is.
2. It checks the new pack **byte for byte** against your files.
3. It moves the whole `data/songs/` folder in one step to **`data/.trash/<date>/songs`** (`songs-2`
   … when that is taken), and makes a new, empty `data/songs/`.
4. It rebuilds the song list (from Settings; after the command, press Rebuild yourself).

The songs keep their names, and the app knows a song copy by its kind and its file name. So
favorites, the queue and scores keep working.

Pack my songs **refuses** if any file would cause a problem, and then nothing is written or moved.
That happens when two files have the same name (in different sub-folders), a file would not be used
(lyrics with no song, a format not supported), a name cannot go in a zip, or a MIDI song and an audio
or video song have the same name. Settings lists the reasons. Fix them, then pack again. With nothing
in `data/songs/` there is nothing to pack.

## The trash

`data/.trash/` holds the original files of each Pack my songs, one folder per date. The app never
reads it and never empties it. Delete a dated folder yourself once you are sure the pack plays.

To undo a pack: delete the pack from `data/song_packs/`, put the trashed `songs` folder back as
`data/songs/` (in place of the new, empty one), and Rebuild.

## Under Docker

Under Docker, the server cannot tell this computer from any other: every request reaches it through
Docker's network. So Settings shows no Rebuild, no check and no Pack my songs there. Run them inside
the container instead. The service is `karaeoke`, and `/data` in the container is `./data` on the
host:

```bash
# Check files first: put the folder (or .zip) under ./data first, e.g. ./data/incoming/
docker compose exec karaeoke python3 tools/pack.py add /data/incoming

# Pack my songs (then rebuild, below)
docker compose exec karaeoke python3 tools/pack.py my-songs

# Rebuild the song list, then restart, so the server serves the files the new list names
docker compose exec karaeoke python3 -c "import sys; sys.path.insert(0, 'tools'); import song_catalog; song_catalog.build('/data')"
docker compose restart karaeoke
```

Then reload the app's page.
