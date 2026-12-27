#!/data/data/com.termux/files/usr/bin/bash
# DowFlow on Android (Termux).
#
# Installs the phone packages once, then starts the same local server as the
# Windows launcher, without a desktop window.  Open the DowFlow Android app
# (dist/DowFlow-Android.apk) or the printed http://127.0.0.1:8765 address.
set -e
cd "$(dirname "$0")"

echo "[DowFlow] Android / Termux setup"

if command -v pkg >/dev/null 2>&1; then
    for tool in python ffmpeg git; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            echo "[SETUP] Installing $tool ..."
            pkg install -y "$tool"
        fi
    done
fi

if [ ! -d "$HOME/storage/downloads" ] && [ ! -d "$HOME/storage/shared" ]; then
    echo "[SETUP] Allow storage access so downloads are saved in Download/."
    command -v termux-setup-storage >/dev/null 2>&1 && termux-setup-storage || true
fi

export DOWFLOW_ANDROID=1
exec python launcher.py --android "$@"
