# DowFlow — Android APK

`DowFlow-Android.apk` is the Android app for DowFlow. It is a small WebView
shell that shows the DowFlow server running on the same phone (Termux).

## Install the APK

1. Copy `DowFlow-Android.apk` to the phone (or download it from this folder).
2. Open the file and allow "Install unknown apps" for your browser or file
   manager when Android asks.
3. Open **DowFlow**. The first screen explains the next step when the server
   is not running.

Android 8.0 (API 26) or newer is required.

## Start the server on the phone (Termux)

The downloads and the queue run in the Python server of this `android`
branch.

1. Install **Termux** from F-Droid or GitHub.
2. Put the DowFlow project folder on the phone:

   ```sh
   pkg install git
   git clone https://github.com/diego1505-Art/DowFlow.git
   cd DowFlow
   git checkout android
   ```

3. In Termux, from the DowFlow folder, run:

   ```sh
   bash start_android.sh
   ```

   The script installs `python`, `ffmpeg` and `git` with `pkg` when they are
   missing, then starts the server on `http://127.0.0.1:8765`.
4. Keep Termux open and return to the **DowFlow** app. Tap **Retry** if the
   offline page is still shown.

The default download folder on Android is the shared `Download` folder once
`termux-setup-storage` has been allowed. You can type another folder path in
**Settings → Download folder**; the native folder picker is not available on
Android.

## What works on Android

- Menu, Video download page, download queue, local player, Stats and Settings.
- Downloads through `yt-dlp` and FFmpeg from Termux.
- The APK opens external links in the phone browser.

The Windows edition (Electron, Music, Movies / Series, installer) stays on the
`main` branch.

## Rebuild the APK

The APK is built from `android/` without Gradle:

```sh
JAVA_HOME=/path/to/jdk-17 \
ANDROID_BUILD_TOOLS=/path/to/build-tools/34.0.0 \
ANDROID_JAR=/path/to/platforms/android-35/android.jar \
bash android/build_apk.sh
```
