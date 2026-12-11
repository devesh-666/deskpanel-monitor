# PhoneBox Desk Server Monitor & Alerting Guide

## 1. Condensed Setup & Pairing Commands (Copy-Paste Ready)

PhoneBox `0.10.20` and `phonebox-watcher` are already installed, enabled at boot (`loginctl enable-linger rday2618`), and running as user `systemd` services.

```bash
# Check live status of both services
systemctl --user status phonebox.service phonebox-watcher.service --no-pager

# Pair your USB-connected Motorola moto g(40) fusion
# Option A (Recommended — USB Cable + ADB):
#   1. On phone: Settings -> About phone -> tap "Build number" 7 times
#   2. Settings -> System -> Developer options -> enable "USB debugging" & "Stay awake"
#   3. Tap "Allow" on the USB debugging popup on the phone, then run:
~/phonebox-monitor/pair-phone.sh

# Option B (Over USB-Tether / LAN / Tailscale TLS :8766 without ADB):
#   1. Restart PhoneBox once if switching to Wi-Fi/LAN pairing:
systemctl --user restart phonebox.service
#   2. Install PhoneBox APK on phone from https://github.com/ersinkoc/phonebox/releases/latest
#   3. Generate a 6-digit pairing code and connect to 10.183.31.66:8766 (or 100.123.172.32:8766):
~/phonebox-monitor/pair-phone.sh

# Once your phone is paired and staying on your desk, enable phone-disconnect email alerts:
sed -i 's/^REQUIRE_PHONE_CONNECTED=false/REQUIRE_PHONE_CONNECTED=true/' ~/phonebox-monitor/.env
systemctl --user restart phonebox-watcher.service
```

### Add Your Deployed Project URLs, GitHub Repos, or Calendar Feeds
Edit `.env` (`0600` permissions) and restart the watcher:
```bash
nano ~/phonebox-monitor/.env
# Update MONITORED_URLS="Arges Prod|https://your-domain.com,API|https://api.your-domain.com/health"
# Update GITHUB_REPOS="devesh-666/arges-platform,devesh-666/24Julex"
systemctl --user restart phonebox-watcher.service
```
To add Google / Outlook / iCloud calendars natively in PhoneBox, open `http://127.0.0.1:8765` (via SSH tunnel `ssh -L 8765:127.0.0.1:8765 rday2618@<server-ip>`) -> **Settings › General › Calendars**, or edit `~/phonebox-monitor/state/calendar_events.json`.

---

## 2. Dashboard Pages (12×6 Landscape, Dark, 100% Visual Graph UI)

All 4 pages are active in PhoneBox (`~/.config/PhoneBox/config.json`) and exported in `~/phonebox-monitor/phonebox-pages.json` (auto-rotating every 18s in landscape kiosk mode with 4px pixel-shift burn-in protection):

1. **`System` (`12×6`)**: Radial gauges + 60-point SVG gradient area graphs for CPU% (+ 8 per-core vertical bars), RAM% (+ Swap bar), Intel HD 530 iGPU clock & CPU thermal curve (with `85°C` dashed threshold), Storage capacity ring + `FREE GB`, dual Rx/Tx network graph, and Top Processes horizontal CPU bars.
2. **`AI Credits` (`12×6`)**: 4 radial remaining-quota rings (`Claude`, `Codex`, `Grok`, `Antigravity`) with reset countdowns + full-width multi-series **Burn-Rate Forecast SVG Chart** projecting usage trajectories to reset against the `<15% left` danger zone.
3. **`Projects` (`12×6`)**: Live AI coding session CPU/uptime bars, GitHub CI workflow run history bar charts + open PRs (`@devesh-666`), and per-site HTTP response latency sparklines (`ms`).
4. **`Calendar` (`12×6`)**: Next-event radial countdown ring, upcoming agenda duration bars, and a 24-hour (`00:00–24:00`) visual Gantt timeline with a live glowing `NOW` playhead.

Every page also includes a top pulsing crimson **Alert Banner** synchronized with `/api/push/pb_alerts` and `/api/notify`.

---

## 3. Hardening Summary

- **Network Exposure**: PhoneBox Settings & Webhooks listen strictly on `127.0.0.1:8765`. Optional phone sync port `:8766` uses certificate-pinned TLS + paired device keys only.
- **Secrets**: Stored exclusively in `.env` (`chmod 600`), excluded via `.gitignore`.
- **Systemd Sandboxing**: `NoNewPrivileges=true`, `PrivateTmp=true`, `UMask=0077`.
- **Log Rotation**: Built-in `RotatingFileHandler` (5 MB × 5 backups) + `/etc/logrotate.d/phonebox-watcher` (daily, 7 compressed rotations).

---

## 4. End-to-End Alert Simulation Test Plan

Run these commands anytime to simulate failures and verify **both** the optional email alert and the red banner on the phone:

```bash
# Temporarily pause the background loop during manual simulation so cycles don't overlap
systemctl --user stop phonebox-watcher.service

# 1. Simulate sustained High CPU (>90% for >5 minutes) + runaway process
python3 ~/phonebox-monitor/watcher.py --simulate cpu
curl -s http://127.0.0.1:8765/api/push/pb_alerts | python3 -m json.tool

# 2. Re-run immediately to verify 1-hour rate-limit/deduplication (sends 0 duplicate emails)
python3 ~/phonebox-monitor/watcher.py --simulate cpu

# 3. Simulate Full Disk (>85% used on /)
python3 ~/phonebox-monitor/watcher.py --simulate disk

# 4. Simulate Monitored Website Down
python3 ~/phonebox-monitor/watcher.py --simulate site

# 5. Simulate Recovery (sends [RESOLVED] email + clears red banner back to ALL SYSTEMS NOMINAL)
python3 ~/phonebox-monitor/watcher.py --simulate recover
curl -s http://127.0.0.1:8765/api/push/pb_alerts | python3 -m json.tool

# Resume continuous 30-second background monitoring
systemctl --user start phonebox-watcher.service
```
