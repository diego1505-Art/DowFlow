#!/usr/bin/env bash
# Build the DowFlow Android WebView APK without Gradle.
#
# Needs:
#   - JDK 17 (java, javac, keytool in PATH or JAVA_HOME/bin)
#   - Android build-tools 34.0.0 and platform android-35 (android.jar)
#
# Example:
#   JAVA_HOME=/opt/jdk-17 \
#   ANDROID_BUILD_TOOLS=/opt/android/build-tools/34.0.0 \
#   ANDROID_JAR=/opt/android/platforms/android-35/android.jar \
#   bash android/build_apk.sh
#
# The signed APK is written to dist/DowFlow-Android.apk.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$ROOT/dist/DowFlow-Android.apk"

JAVA_HOME="${JAVA_HOME:-}"
if [ -n "$JAVA_HOME" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    export PATH="$JAVA_HOME/bin:$PATH"
fi
for tool in java javac keytool zip; do
    command -v "$tool" >/dev/null 2>&1 || { echo "Missing tool: $tool" >&2; exit 1; }
done

BUILD_TOOLS="${ANDROID_BUILD_TOOLS:-${ANDROID_HOME:-$HOME/Android/Sdk}/build-tools/34.0.0}"
ANDROID_JAR="${ANDROID_JAR:-${ANDROID_HOME:-$HOME/Android/Sdk}/platforms/android-35/android.jar}"
AAPT2="$BUILD_TOOLS/aapt2"
D8="$BUILD_TOOLS/d8"
APKSIGNER="$BUILD_TOOLS/apksigner"
ZIPALIGN="$BUILD_TOOLS/zipalign"
for tool in "$AAPT2" "$D8" "$APKSIGNER" "$ZIPALIGN" "$ANDROID_JAR"; do
    [ -e "$tool" ] || { echo "Missing Android SDK file: $tool" >&2; exit 1; }
done

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/gen" "$WORK/classes" "$WORK/dex" "$ROOT/dist"

echo "[1/6] Compiling resources"
"$AAPT2" compile --dir "$HERE/res" -o "$WORK/res.zip"

echo "[2/6] Linking manifest and resources"
"$AAPT2" link \
    -o "$WORK/app-unsigned.apk" \
    -I "$ANDROID_JAR" \
    --manifest "$HERE/AndroidManifest.xml" \
    -A "$HERE/assets" \
    --java "$WORK/gen" \
    --min-sdk-version 26 \
    --target-sdk-version 34 \
    --auto-add-overlay \
    "$WORK/res.zip"

echo "[3/6] Compiling Java"
find "$HERE/src" "$WORK/gen" -name '*.java' > "$WORK/sources.txt"
# Compile against android.jar on the classpath: lambdas need the JDK's
# LambdaMetafactory, which d8 then desugars for Android.
javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options \
    -classpath "$ANDROID_JAR" \
    -d "$WORK/classes" @"$WORK/sources.txt"

echo "[4/6] Building classes.dex"
find "$WORK/classes" -name '*.class' > "$WORK/classes.txt"
"$D8" --release --lib "$ANDROID_JAR" --min-api 26 --output "$WORK/dex" @"$WORK/classes.txt"
(cd "$WORK/dex" && zip -q "$WORK/app-unsigned.apk" classes.dex)

echo "[5/6] Aligning"
"$ZIPALIGN" -f 4 "$WORK/app-unsigned.apk" "$WORK/app-aligned.apk"

echo "[6/6] Signing"
KEYSTORE="${DOWFLOW_KEYSTORE:-$WORK/debug.keystore}"
if [ ! -f "$KEYSTORE" ]; then
    keytool -genkeypair -keystore "$KEYSTORE" -alias dowflow -storepass dowflow \
        -keypass dowflow -keyalg RSA -keysize 2048 -validity 10000 \
        -dname "CN=DowFlow, O=DowFlow, C=FR" >/dev/null 2>&1
fi
"$APKSIGNER" sign --ks "$KEYSTORE" --ks-key-alias dowflow \
    --ks-pass pass:dowflow --key-pass pass:dowflow \
    --out "$OUT" "$WORK/app-aligned.apk"
"$APKSIGNER" verify "$OUT"

echo "APK ready: $OUT"
