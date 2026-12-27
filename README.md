# DowFlow — Android Edition

DowFlow is a video and audio downloader. This branch (`android`) contains
**only** the Android edition: a Flask server started in Termux, plus a small
WebView APK that shows its pages.

The Windows edition stays on `main`. This branch has no Electron, no Music
app, no Stremio/Comet stack, no pywebview window and no Windows installer.

## Install and start

1. Install the APK `dist/DowFlow-Android.apk` on the phone (Android 8.0 or
   newer). See [dist/README.md](dist/README.md).
2. Install **Termux** from F-Droid or GitHub.
3. Clone the repository on the phone and check out this branch:

   ```sh
   pkg install git
   git clone https://github.com/diego1505-Art/DowFlow.git
   cd DowFlow
   git checkout android
   ```

4. Start the server:

   ```sh
   bash start_android.sh
   ```

   The script installs `python`, `ffmpeg` and `git` when they are missing,
   creates a local virtual environment, installs `requirements.txt`, starts
   the server on `http://127.0.0.1:8765` and opens the browser. Keep Termux
   open while DowFlow runs.
5. Open the **DowFlow** app on the phone. It shows the menu served by the
   Termux server. If the server is off, the app shows a help page with a
   **Retry** button.

## What it does

- **Menu** (`/`): Video card, Anime card marked "Coming soon", links to Stats
  and Settings.
- **Video** (`/video`): download video or audio from a URL, with a persistent
  download queue.
- **Download engine**: `download_core.py` uses `yt-dlp` with `aria2c`
  multi-connection transfers, VTT subtitles, retries, parallel files, pause,
  resume, cancel and a resumable queue stored in SQLite.
- **Local player**: play downloaded files from the Video page.
- **Stats** (`/stats`): download history.
- **Settings** (`/settings`): type the download folder path and check FFmpeg.

Downloads go to the shared `Download` folder of the phone by default
(`dowflow-download` inside it) when Termux storage access is allowed
(`termux-setup-storage`). Type another folder path in **Settings** to change
it.

## Requirements

- Python 3 with `Flask`, `yt-dlp`, `requests` and `waitress`
  (`requirements.txt`).
- `ffmpeg` for merging video and audio and for audio conversion.
- Optional: `aria2c` for faster multi-connection downloads.

Use DowFlow only for personal purposes and with content you have the right to
download, play and keep.

## Files

| Path | Role |
|---|---|
| `app.py` | Flask routes, API and server entry point (Waitress on `127.0.0.1:8765`) |
| `download_core.py` | Persistent download queue and workers |
| `playlist.py` | Download logic for one URL (yt-dlp, subtitles, audio) |
| `platform_support.py` | Android path detection, browser opening |
| `launcher.py` | Termux launcher: virtual environment, dependencies, server |
| `start_android.sh` | Termux entry script |
| `android/` | WebView APK sources and build script (no Gradle) |
| `dist/DowFlow-Android.apk` | Signed APK ready to install |
| `test/` | Tests for the download engine, Android support and UI |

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

```sh
JAVA_HOME=/path/to/jdk-17 \
ANDROID_BUILD_TOOLS=/path/to/build-tools/34.0.0 \
ANDROID_JAR=/path/to/platforms/android-35/android.jar \
bash android/build_apk.sh
```
