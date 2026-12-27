# DowFlow — Android Edition

DowFlow is a video and audio downloader. This branch (`android`) contains
**only** the Android edition: one APK that embeds everything (Python, Flask,
yt-dlp, FFmpeg, QuickJS). Open the app and it works, like the Windows `.exe`:
nothing else to install, no Termux.

The Windows edition stays on `main`. This branch has no Electron, no Music
app, no Stremio/Comet stack, no pywebview window and no Windows installer.

## Install and use

1. Install the APK `dist/DowFlow-Android.apk` on the phone (Android 7.0 or
   newer, ARM64 phone). See [dist/README.md](dist/README.md).
2. On Android 11 and newer, the first launch asks for **All files access** so
   downloads go to the shared `Download/dowflow-download` folder. If you
   refuse (or on Android 10), the app still works and stores files in its own
   Download folder.
3. Open **DowFlow**. The app starts its local server and shows the menu after
   a few seconds. Keep the app open while a download runs.
4. If an older DowFlow APK is installed, uninstall it first (the signing key
   changed).

## What it does

- Menu, Video page, persistent download queue, local player, Stats and
  Settings.
- Downloads through yt-dlp and FFmpeg, with QuickJS for the YouTube player.
- App data (database, logs, settings, queue) stays in the app's private
  folder.
- Downloads go to `Download/dowflow-download` on the phone by default. Type
  another folder path in Settings to change it.

## What is inside the APK

| Part | Role |
|---|---|
| Python 3.12 (Chaquopy) | runs the DowFlow server inside the app |
| Flask + Waitress | serves the pages on `127.0.0.1:8765` |
| yt-dlp + requests | download engine |
| FFmpeg + FFprobe | merge video and audio, convert audio |
| QuickJS | JavaScript runtime for yt-dlp |
| `libffmpeg.so`, `libffprobe.so`, `libquickjs.so` | native tools in `jniLibs` |

## Files

| Path | Role |
|---|---|
| `app.py` | Flask routes and embedded server entry point |
| `android_entry.py` | entry point called by the Android app |
| `download_core.py` | persistent download queue and workers |
| `playlist.py` | download logic for one URL (yt-dlp, subtitles, audio) |
| `config.py`, `platform_support.py` | paths and Android helpers |
| `android/` | Android app sources (Gradle + Chaquopy) |
| `android/app/src/main/jniLibs/arm64-v8a/` | FFmpeg, FFprobe and QuickJS for Android ARM64 |
| `dist/DowFlow-Android.apk` | signed APK ready to install |
| `test/` | tests for the engine, Android support and UI |

## Run the tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m ruff check .
```

The UI browser tests need a Chromium browser installed by Playwright
(`python -m playwright install chromium`), which only works on a desktop
system.

## Rebuild the APK

Needs JDK 17, Android SDK (platform android-35, build-tools 34.0.0),
Gradle 8.9 and Python 3.12.

```sh
export ANDROID_HOME=/path/to/android-sdk
export GRADLE=/path/to/gradle-8.9/bin/gradle
export DOWFLOW_BUILD_PYTHON=/path/to/python3.12
bash android/build_apk.sh
```

FFmpeg, FFprobe and QuickJS are built from source for Android ARM64 with the
NDK (API 24) and committed in `android/app/src/main/jniLibs/arm64-v8a/`:

- FFmpeg 7.1.1 with `--enable-gpl --enable-libmp3lame --enable-libvorbis --enable-libopus`
- LAME 3.100, libogg 1.3.5, libvorbis 1.3.7, libopus 1.5.2
- QuickJS-ng (`qjs`)
