# The Android app

An Android app that is Ka-Rae-oke: it runs this repo's server (`tools/serve.py`, unchanged) inside
the phone with Chaquopy (Python 3.11) and shows this repo's page (`src/`) full screen in a WebView at
`http://127.0.0.1:52723/`. The songs come from a folder named **`karaeoke`** on the device: a copy
of `data/`. The user guide is in the main [README](../README.md#an-android-phone-or-tv-box-the-app);
this file is for building and changing the app.

## Build

```bash
npm run android                          # from the repo root: debug + release APKs
npm run android -- --smoke               # + install on the emulator and check the server starts
npm run android -- --install [SERIAL]    # + install the release APK on the connected device
npm run android -- --sync-data [SERIAL]  # + copy the song library to the device (--with-audio adds ~6.8 GB)
npm run android -- --no-build --install  # install what is already built
```

- **One commit = one web app + one APK.** Each build copies this checkout's `tools/*.py` and `src/`
  into the APK (`app/build.gradle.kts`, task `syncKaraeoke`).
- **Version**: `versionName` = `app.properties`'s `versionName` + the commit, e.g. `0.4 (a64fad1)`,
  or `0.4 (a64fad1-dirty)` when `tools/`, `src/` or `android/` have uncommitted or untracked changes.
  `--install` refuses a `-dirty` APK unless `--allow-dirty` is given. On a device:
  `adb shell dumpsys package com.rae.karaeoke | grep versionName`.
- **versionCode** = `versionCodeOffset` + the commits on `HEAD`. Android refuses to install a lower one
  over a higher one (a build from an older branch, or after a history rewrite drops commits).
  `--install` checks and explains; `--allow-downgrade` installs anyway and keeps the app's data.
  Raise `versionCodeOffset` once if a rewrite ever lowers the count for good.
- **Before every APK**, the build runs `test/test_android_contract.py` (also part of `npm test`).
  It reads what the app uses from its own source (the flags `karaeoke_boot.py` passes, the
  variables it sets, the `serve` names it touches, the routes and port `KaraeokeServer.kt` uses)
  and fails when `tools/` no longer provides one. It also checks stdlib-only imports and
  Python 3.11 syntax.
- **Needs** JDK 17 (`mise.toml`) and the Android SDK. `build.py` finds the SDK through `ANDROID_HOME`,
  `ANDROID_SDK_ROOT`, `local.properties` or `mise where android-sdk`, and writes `local.properties`
  (git-ignored) when it is missing. It runs the wrapper as `sh ./gradlew`, because this repo records
  no executable bits.
- Toolchain: Gradle 8.14.6 (wrapper), AGP 8.5.2, Kotlin 1.9.24, Chaquopy 17.2.0 with Python **3.11**.
  3.11 keeps the 32-bit build (`armeabi-v7a`, for the TV boxes) available; Chaquopy builds Python
  3.12+ for 64-bit only.

## Signing

The release APK is signed with this Mac's **debug key** (`~/.android/debug.keystore`; certificate
SHA-256 `841a14ba2e0021279208820cb36042c7c987ae48d0d9287c0baccff93a79b4f7`). A newer APK installs over
an older one only when both carry the same certificate. A build from another machine, or a future
release key, means one uninstall first, which resets the app's saved settings. Never commit a keystore.

## The device

- **The `karaeoke` folder**: the first one (any capitalisation) in Internal storage, then on each SD
  card. It holds what `data/` holds: `soundfont.sf2`, `song-catalog.json`, `song_packs/*.zip`, and
  optionally `songs/`, `songbooks.json`, `remote-admin.json` and backgrounds. The server writes
  `playcounts.json`, `unplayable.json` and `youtube-blocklist.json` into it; `adb pull` them to read them.
- **All files access** (Android 11+): the folder holds zip and json files, not media, and the server
  writes into it. A TV box without that settings screen:
  `adb shell appops set --uid com.rae.karaeoke MANAGE_EXTERNAL_STORAGE allow`.
- The **microphone** is asked for the first time the page turns it on. The camera is never offered.
- **Back** follows the page's own history (it closes panels); on the bare stage it sends the app to the
  background. **Exit** (⏻, the server's `--kiosk` button) and **Stop** in the notification both
  `POST /api/quit`: play counts are saved, then the app closes and its process ends, because Python
  starts once per process.

## How it works

| Piece | What it does |
|---|---|
| `app/build.gradle.kts` | Copies `../tools/*.py` + `../src/` into the APK's assets, stamps `BUILD_INFO.txt`, runs the contract test first |
| `AppFiles.kt` | Extracts them to the app's private storage on install or update (serve.py needs real files) |
| `DataFolder.kt` | Finds the `karaeoke` folder; checks storage access |
| `karaeoke_boot.py` | Sets `KARAEOKE_APP_DIR` / `KARAEOKE_DATA_DIR`, gives serve.py the phone's LAN address (`serve.set_lan_ip_provider`), runs `serve.main()` with `--host 0.0.0.0 --no-open --no-setup --kiosk`, keeps the last output lines for the error screen |
| `Net.kt` | The LAN address for the QR code: hotspot, then Wi-Fi, then Ethernet, never mobile data |
| `KaraeokeServer.kt` | Starts Python once, waits for the server, stops it with `POST /api/quit` |
| `KaraeokeService.kt` | Foreground service (media playback): a quick switch to another app does not drop the guests |
| `MainActivity.kt` | The setup screens, then the WebView (a secure page: synthesizer and microphone work) |
| `build.py` | `npm run android`: SDK, build, smoke test, install, song library |

## Tested

On the Android TV 14 emulator: first start and file access, a MIDI song played, search, D-pad, Back,
YouTube search and playback, Exit, the error screen, and the TV home-screen entry. On a Galaxy S26 Ultra:
Rae reported it working (2026-11-30). Not yet tried: allowing the microphone, the notification's Stop,
a guest phone joining, an SD card, and the 32-bit TV boxes with their 1 GB of RAM.
