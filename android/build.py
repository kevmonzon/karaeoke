#!/usr/bin/env python3
"""Build the Android app from this checkout — `npm run android` — and optionally put it on a device.

The APK carries this checkout's tools/*.py and src/ (see app/build.gradle.kts). Its versionName says
which commit it was built from, with "-dirty" when tools/, src/ or android/ had uncommitted or untracked
changes; versionCode = versionCodeOffset (app.properties) + commits on HEAD.

usage:
  npm run android                                   # build debug + release APKs
  npm run android -- --smoke                        # + install on the emulator and check the server starts
  npm run android -- --install [SERIAL]             # + install the release APK on the connected phone/TV box
  npm run android -- --sync-data [SERIAL]           # + copy the song library to the device's karaeoke folder
  npm run android -- --no-build --install           # install the APK already built

Needs JDK 17 (android/mise.toml) and the Android SDK (found via ANDROID_HOME, ANDROID_SDK_ROOT,
android/local.properties or `mise where android-sdk`; local.properties is written when missing).
Stdlib only; Python 3.8+.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parent          # android/
REPO = APP.parent                              # the Ka-Rae-oke checkout
RELEASE_APK = APP / "app/build/outputs/apk/release/app-release.apk"
DEBUG_APK = APP / "app/build/outputs/apk/debug/app-debug.apk"
RELEASE_META = APP / "app/build/outputs/apk/release/output-metadata.json"
SMOKE_DIR = APP / "build" / "smoke"
PACKAGE = "com.rae.karaeoke"
AVD = "Karaeoke_TV_34"


def run(cmd, cwd=None, check=True, capture=True):
    r = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=capture, text=True)
    if check and r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip() if capture else ""
        raise SystemExit("✗ %s failed (%d)\n%s" % (" ".join(map(str, cmd)), r.returncode, detail))
    return r


def section(title):
    print("\n── " + title, flush=True)


def read_props(path):
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


# ---- the SDK ---------------------------------------------------------------------------------

def sdk_dir():
    """The Android SDK: ANDROID_HOME, ANDROID_SDK_ROOT, android/local.properties, then mise's android-sdk."""
    for candidate in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                      read_props(APP / "local.properties").get("sdk.dir")):
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    if shutil.which("mise"):
        where = run(["mise", "where", "android-sdk"], check=False).stdout.strip()
        if where and Path(where).is_dir():
            return Path(where)
    return None


def prepare():
    """local.properties (git-ignored, per machine) and mise's trust of android/mise.toml."""
    sdk = sdk_dir()
    if sdk is None:
        raise SystemExit("✗ Android SDK not found: set ANDROID_HOME, or `mise use -g android-sdk`")
    local = APP / "local.properties"
    if read_props(local).get("sdk.dir") != str(sdk):
        local.write_text("# Written by android/build.py — machine-local, git-ignored.\nsdk.dir=%s\n" % sdk, encoding="utf-8")
    if shutil.which("mise"):
        run(["mise", "trust", "--quiet", str(APP / "mise.toml")], check=False)
    return sdk


def adb_path():
    sdk = sdk_dir()
    if sdk and (sdk / "platform-tools" / "adb").exists():
        return str(sdk / "platform-tools" / "adb")
    found = shutil.which("adb")
    if found:
        return found
    raise SystemExit("✗ adb not found (no Android SDK, and none on PATH)")


# ---- what was built --------------------------------------------------------------------------

def build_info(apk):
    text = zipfile.ZipFile(str(apk)).read("assets/karaeoke/BUILD_INFO.txt").decode("utf-8")
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def release_version():
    """(versionCode, versionName) of the release APK, from Gradle's output metadata."""
    meta = json.loads(RELEASE_META.read_text(encoding="utf-8"))
    element = meta["elements"][0]
    return int(element["versionCode"]), element["versionName"]


# ---- devices ---------------------------------------------------------------------------------

def devices(adb):
    lines = run([adb, "devices"]).stdout.splitlines()[1:]
    return [l.split()[0] for l in lines if l.strip().endswith("device")]


def pick_device(adb, wanted, want_emulator):
    found = devices(adb)
    if wanted:
        if wanted not in found:
            raise SystemExit("✗ device %s is not connected (connected: %s)" % (wanted, ", ".join(found) or "none"))
        return wanted
    pool = [d for d in found if d.startswith("emulator-") == want_emulator]
    if len(pool) == 1:
        return pool[0]
    kind = "emulator" if want_emulator else "phone/TV box"
    raise SystemExit("✗ need exactly one %s; connected: %s (name one by its serial)" % (kind, ", ".join(found) or "none"))


def installed_version_code(adb, serial):
    out = run([adb, "-s", serial, "shell", "dumpsys", "package", PACKAGE], check=False).stdout
    m = re.search(r"versionCode=(\d+)", out)
    return int(m.group(1)) if m else None


def install(adb, serial, allow_dirty, allow_downgrade):
    info = build_info(RELEASE_APK)
    code, name = release_version()
    if info.get("dirty") == "true" and not allow_dirty:
        raise SystemExit("✗ %s was built with uncommitted or untracked changes in tools/, src/ or android/.\n"
                         "  Commit first, or pass --allow-dirty to install it anyway." % name)
    current = installed_version_code(adb, serial)
    if current is not None and current > code and not allow_downgrade:
        raise SystemExit("✗ the device has versionCode %d; this APK is %d (%s). Android refuses a downgrade.\n"
                         "  This happens with a build from a branch or after a history rewrite. Either\n"
                         "  --allow-downgrade (adb install -d, keeps the app's data), or raise versionCodeOffset\n"
                         "  in android/app.properties above %d and rebuild." % (current, code, name, current - code))
    cmd = [adb, "-s", serial, "install", "-r"] + (["-d"] if allow_downgrade else []) + [RELEASE_APK]
    run(cmd, capture=False)
    print("✓ installed %s (versionCode %d) on %s%s" % (name, code, serial,
                                                      "" if current is None else " (was %d)" % current))


def main_checkout():
    """The repo's main working tree (data/ lives there; a worktree has none)."""
    out = run(["git", "-C", REPO, "worktree", "list", "--porcelain"], check=False).stdout
    m = re.search(r"^worktree (.+)$", out, re.M)
    return Path(m.group(1)) if m else REPO


def sync_data(adb, serial, with_audio):
    data = Path(os.environ.get("KARAEOKE_DATA_DIR") or main_checkout() / "data")
    if not (data / "song_packs").is_dir():
        raise SystemExit("✗ no song library at %s (set KARAEOKE_DATA_DIR)" % data)
    print("  from %s" % data)
    run([adb, "-s", serial, "shell", "mkdir", "-p", "/sdcard/karaeoke/song_packs"])
    small = [data / n for n in ("soundfont.sf2", "song-catalog.json", "songbooks.json", "remote-admin.json")]
    packs = sorted(p for p in (data / "song_packs").glob("*.zip") if with_audio or "audio" not in p.name.lower())
    for f in [p for p in small if p.is_file()]:
        print("  push %s" % f.name, flush=True)
        run([adb, "-s", serial, "push", "--sync", f, "/sdcard/karaeoke/"], capture=False)
    for f in packs:
        print("  push song_packs/%s (skipped when the device already has it)" % f.name, flush=True)
        run([adb, "-s", serial, "push", "--sync", f, "/sdcard/karaeoke/song_packs/"], capture=False)


def smoke(adb, commit):
    """Install the release APK on the emulator and check the server starts and serves the page."""
    started = False
    emus = [d for d in devices(adb) if d.startswith("emulator-")]
    if not emus:
        sdk = sdk_dir()
        emulator = sdk / "emulator" / "emulator" if sdk else None
        if emulator is None or not emulator.exists():
            raise SystemExit("✗ no emulator running and none in the SDK — start one, or drop --smoke")
        print("  starting the %s emulator (no window, no sound)…" % AVD, flush=True)
        SMOKE_DIR.mkdir(parents=True, exist_ok=True)
        log = open(str(SMOKE_DIR / "emulator.log"), "w")
        subprocess.Popen([str(emulator), "-avd", AVD, "-no-window", "-no-audio", "-no-snapshot-save", "-no-boot-anim"],
                         env=dict(os.environ, ANDROID_SDK_ROOT=str(sdk)), stdout=log, stderr=log)
        started = True
        for _ in range(120):
            time.sleep(2)
            emus = [d for d in devices(adb) if d.startswith("emulator-")]
            if emus and run([adb, "-s", emus[0], "shell", "getprop", "sys.boot_completed"], check=False).stdout.strip() == "1":
                break
        else:
            raise SystemExit("✗ the emulator did not boot in 4 minutes")
    serial = emus[0]

    def sh(*a, **kw):
        return run([adb, "-s", serial, "shell"] + list(a), **kw).stdout

    try:
        if not re.search(r"(?im)^karaeoke$", sh("ls", "/sdcard")):
            print("  ! no karaeoke folder on the emulator — smoke test skipped (see android/README.md)")
            return None
        run([adb, "-s", serial, "install", "-r", "-d", RELEASE_APK])
        sh("appops", "set", "--uid", PACKAGE, "MANAGE_EXTERNAL_STORAGE", "allow")
        sh("am", "force-stop", PACKAGE)
        run([adb, "-s", serial, "logcat", "-c"])
        sh("am", "start", "-n", PACKAGE + "/.MainActivity")
        state, logs = "timeout", ""
        for _ in range(60):
            time.sleep(1.5)
            logs = run([adb, "-s", serial, "logcat", "-d", "-s", "KaraeokeServer:*", "python.stdout:*",
                        "python.stderr:*", "AndroidRuntime:E"]).stdout
            if any(m in logs for m in ("Traceback", "Could not bind", "FATAL EXCEPTION", "serve.py failed", "serve.py returned")):
                state = "failed"
                break
            if "Ka-Rae-oke is running" in logs and re.search(r'"GET / HTTP/1\.1" (200|304)', logs):
                time.sleep(4)  # let the page load its scripts and the song list
                logs = run([adb, "-s", serial, "logcat", "-d", "-s", "python.stderr:*", "KaraeokeWeb:*"]).stdout + logs
                state = "failed" if "Traceback" in logs else "ok"
                break
        SMOKE_DIR.mkdir(parents=True, exist_ok=True)
        shot = SMOKE_DIR / ("%s.png" % commit[:7])
        shot.write_bytes(subprocess.run([adb, "-s", serial, "exec-out", "screencap", "-p"], capture_output=True).stdout)
        shot.with_suffix(".log").write_text(logs, encoding="utf-8")
        if state == "ok" and commit not in logs:
            state = "failed"
            print("  ! the running app does not report commit %s" % commit[:7])
        print("  smoke %s: screenshot %s, log %s" % (state, shot, shot.with_suffix(".log")))
        sh("am", "force-stop", PACKAGE, check=False)
        return state == "ok"
    finally:
        if started:
            run([adb, "-s", serial, "emu", "kill"], check=False)


# ---- main ------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-build", action="store_true", help="use the APKs already built")
    ap.add_argument("--smoke", action="store_true", help="install on the emulator and check the server starts")
    ap.add_argument("--install", nargs="?", const="", metavar="SERIAL", help="adb install the release APK on a device")
    ap.add_argument("--allow-dirty", action="store_true", help="with --install: allow a -dirty build")
    ap.add_argument("--allow-downgrade", action="store_true", help="with --install: allow a lower versionCode (adb -d)")
    ap.add_argument("--sync-data", nargs="?", const="", metavar="SERIAL",
                    help="copy soundfont, song list, songbooks, admin file and the non-audio packs to the device")
    ap.add_argument("--with-audio", action="store_true", help="with --sync-data: the audio packs too (~6.8 GB)")
    args = ap.parse_args()

    if not args.no_build:
        section("build")
        prepare()
        # `sh ./gradlew`, not `./gradlew`: this repo records no executable bits (core.fileMode=false),
        # so a fresh clone's gradlew is not executable.
        gradle = ["/bin/sh", "./gradlew", ":app:assembleDebug", ":app:assembleRelease", "-q"]
        run((["mise", "exec", "--"] if shutil.which("mise") else []) + gradle, cwd=APP, capture=False)
    for apk in (DEBUG_APK, RELEASE_APK):
        if not apk.exists():
            raise SystemExit("✗ %s is missing — build first" % apk)
    info = build_info(RELEASE_APK)
    code, name = release_version()
    print("✓ %s  (versionCode %d%s)" % (name, code, ", NOT for a phone: uncommitted changes" if info.get("dirty") == "true" else ""))
    print("  release: %s (%.1f MB)" % (RELEASE_APK, RELEASE_APK.stat().st_size / 1e6))
    print("  debug:   %s" % DEBUG_APK)

    if args.smoke:
        section("smoke test (emulator)")
        if smoke(adb_path(), info.get("commit", "")) is False:
            raise SystemExit("✗ smoke test failed")
    if args.install is not None:
        section("install")
        adb = adb_path()
        install(adb, pick_device(adb, args.install, want_emulator=False), args.allow_dirty, args.allow_downgrade)
    if args.sync_data is not None:
        section("song library")
        adb = adb_path()
        sync_data(adb, pick_device(adb, args.sync_data, want_emulator=False), args.with_audio)
    return 0


if __name__ == "__main__":
    sys.exit(main())
