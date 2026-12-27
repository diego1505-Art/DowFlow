# DowFlow — Android APK

`DowFlow-Android.apk` is the whole Android edition of DowFlow. The APK embeds
Python, Flask, yt-dlp, FFmpeg and QuickJS: open the app and everything runs on
the phone. No Termux, no server to start.

## Install

1. Copy `DowFlow-Android.apk` to the phone (or download it from this folder).
2. Open the file and allow "Install unknown apps" for your browser or file
   manager when Android asks.
3. If an older DowFlow build is installed, uninstall it first (the signing key
   changed).
4. Open **DowFlow**. The first launch takes a few seconds: the app starts its
   local server, then shows the menu.

Android 7.0 (API 24) or newer and an ARM64 phone are required.

## Storage

On Android 11 and newer, the first launch asks for **All files access** so
downloads go to the shared folder `Download/dowflow-download`. Without it (or
on Android 10), the app still works and downloads go to its own Download
folder (`Android/data/com.dowflow.android/files/Download/dowflow-download`).

## What works on Android

- Menu, Video download page, download queue, local player, Stats and Settings.
- Video and audio downloads through yt-dlp, FFmpeg and QuickJS.
- App data (database, logs, settings, queue) stays in the app's private folder.

Keep the app open while a download runs: closing the app stops the server.

The Windows edition (Electron, Music, Movies / Series, installer) stays on the
`main` branch.

## Rebuild the APK

See the "Rebuild the APK" section of the main README.
