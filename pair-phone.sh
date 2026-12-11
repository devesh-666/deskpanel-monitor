#!/usr/bin/env bash
# Helper to install the local PhoneBox APK over USB (ADB) or serve it locally over LAN
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APK_PATH="$REPO_DIR/aod-build/phonebox-liquid-aod.apk"

echo "=== 1. Checking USB (ADB) devices ==="
adb devices -l

if adb devices | awk 'NR>1 && $2=="device" {found=1} END {exit !found}'; then
  echo "Authorized Android phone detected on USB! Installing local APK..."
  adb install -r "$APK_PATH"
  adb shell monkey -p net.oxog.phonebox.deskpanel -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 || true
  echo "Done! PhoneBox DeskPanel is open on your phone."
else
  echo "No authorized ADB device yet."
  echo "Option A (USB cable): Enable USB debugging on your Android phone, tap Allow, then re-run:"
  echo "  $REPO_DIR/pair-phone.sh"
  echo ""
  echo "Option B (Download directly from your own system over Wi-Fi/LAN, no external servers):"
  echo "  $REPO_DIR/serve-apk.sh"
fi
