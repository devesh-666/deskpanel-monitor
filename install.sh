#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APK_PATH="$REPO_DIR/aod-build/phonebox-liquid-aod.apk"
SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
LOCAL_BIN="$HOME/.local/bin"

echo "=== PhoneBox Monitor · Local Open-Source Installer ==="
echo "Repo: $REPO_DIR"

mkdir -p "$REPO_DIR/logs" "$REPO_DIR/state" "$REPO_DIR/accounts" "$SYSTEMD_DIR" "$LOCAL_BIN"

if [ ! -f "$REPO_DIR/.env" ]; then
  cp "$REPO_DIR/.env.example" "$REPO_DIR/.env"
  chmod 600 "$REPO_DIR/.env"
  echo "[+] Created $REPO_DIR/.env from .env.example (edit it only if you want optional email alerts)."
else
  echo "[=] Keeping existing $REPO_DIR/.env"
fi

cat > "$LOCAL_BIN/agy-switch" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$REPO_DIR/agy_switch.py" "\$@"
EOF
chmod +x "$LOCAL_BIN/agy-switch"
echo "[+] Installed $LOCAL_BIN/agy-switch"

cat > "$SYSTEMD_DIR/phonebox-watcher.service" <<EOF
[Unit]
Description=PhoneBox Local System, AI Quota & Download Watcher
After=network.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/python3 $REPO_DIR/watcher.py --env $REPO_DIR/.env
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF

cat > "$SYSTEMD_DIR/phonebox-power-guard.service" <<EOF
[Unit]
Description=PhoneBox Mobile Battery & Schedule Guard (30%->95%, 9AM-7PM)
After=default.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/python3 $REPO_DIR/phone_power_guard.py --interval 300 --tz Asia/Kolkata
Restart=always
RestartSec=15

[Install]
WantedBy=default.target
EOF

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now phonebox-watcher.service phonebox-power-guard.service
  echo "[+] Enabled and started phonebox-watcher.service & phonebox-power-guard.service"
fi

if curl -fsS "http://127.0.0.1:8765/api/info" >/dev/null 2>&1; then
  /usr/bin/python3 "$REPO_DIR/build_pages.py"
  echo "[+] Applied Liquid Glass dashboard pages to local PhoneBoxAgent (127.0.0.1:8765)"
else
  echo "[!] PhoneBoxAgent not detected on 127.0.0.1:8765 yet."
  echo "    Start PhoneBoxAgent on your machine, then run: python3 $REPO_DIR/build_pages.py"
fi

if command -v adb >/dev/null 2>&1 && adb devices | awk 'NR>1 && $2=="device" {found=1} END {exit !found}'; then
  echo "[+] Authorized Android device found on USB — installing local APK..."
  adb install -r "$APK_PATH"
  adb shell monkey -p net.oxog.phonebox.deskpanel -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 || true
  echo "[+] Installed & launched PhoneBox DeskPanel from $APK_PATH"
else
  echo "[i] No USB ADB device detected."
  echo "    To download & install the APK directly from your own system over Wi-Fi/LAN:"
  echo "      $REPO_DIR/serve-apk.sh"
fi

echo "=== Done! Everything runs 100% locally on your machine. ==="
