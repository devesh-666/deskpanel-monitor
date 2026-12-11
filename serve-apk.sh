#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${1:-8787}"
LOCAL_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
LOCAL_IP="${LOCAL_IP:-127.0.0.1}"

echo "Serving local PhoneBox APK directly from this machine (no external servers):"
echo "  Open on your phone browser: http://${LOCAL_IP}:${PORT}/phonebox-liquid-aod.apk"
echo "  Press Ctrl+C to stop."

cd "$REPO_DIR/aod-build"
exec /usr/bin/python3 -m http.server "$PORT" --bind 0.0.0.0
