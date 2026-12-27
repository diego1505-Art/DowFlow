#!/usr/bin/env bash
# Build the DowFlow Android APK (embedded Python, FFmpeg and QuickJS).
#
# Needs:
#   - JDK 17
#   - Android SDK with platform android-35 and build-tools 34.0.0
#     (set ANDROID_HOME or ANDROID_SDK_ROOT)
#   - Gradle 8.9 (set GRADLE, or put gradle in PATH)
#   - Internet on the first build (Gradle, Chaquopy and pip downloads)
#
# Optional:
#   - DOWFLOW_BUILD_PYTHON: Python 3.12 used by Chaquopy (default: python3)
#   - DOWFLOW_KEYSTORE: signing keystore (default: android/dowflow.keystore,
#     created on the first build)
#
# The signed APK is written to dist/DowFlow-Android.apk.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$ROOT/dist/DowFlow-Android.apk"

GRADLE="${GRADLE:-gradle}"
command -v "$GRADLE" >/dev/null 2>&1 || {
    echo "Missing tool: $GRADLE (Gradle 8.9). Set GRADLE to its path." >&2
    exit 1
}

if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    export PATH="$JAVA_HOME/bin:$PATH"
fi
command -v java >/dev/null 2>&1 || { echo "Missing tool: java (JDK 17)" >&2; exit 1; }

if [ -z "${ANDROID_HOME:-}" ]; then
    export ANDROID_HOME="${ANDROID_SDK_ROOT:-${ANDROID_SDK:-}}"
fi
[ -n "${ANDROID_HOME:-}" ] || {
    echo "Set ANDROID_HOME to the Android SDK (platform android-35, build-tools 34.0.0)." >&2
    exit 1
}

KEYSTORE="${DOWFLOW_KEYSTORE:-$HERE/dowflow.keystore}"
if [ ! -f "$KEYSTORE" ]; then
    keytool -genkeypair -keystore "$KEYSTORE" -alias dowflow -storepass dowflow \
        -keypass dowflow -keyalg RSA -keysize 2048 -validity 10000 \
        -dname "CN=DowFlow, O=DowFlow, C=FR" >/dev/null 2>&1
fi

"$GRADLE" -p "$HERE" --no-daemon clean assembleRelease
mkdir -p "$ROOT/dist"
cp "$HERE/app/build/outputs/apk/release/app-release.apk" "$OUT"
rm -f "$OUT.idsig"

echo "APK ready: $OUT"
