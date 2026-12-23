# PhoneBox Monitor (100% Local & Open Source)

Turn any Android phone on your desk into a real-time **Liquid Glass** system monitor, AI quota & account switcher, and live download tracker — running **100% locally** on your own machine with **zero cloud dependencies**.

## Features
- **Real-Time (~1s) System Telemetry**: Live CPU (overall + per-core), RAM & swap, CPU/iGPU temperature & clock, storage, network RX/TX sparklines, and top processes.
- **Live Resource Downloads ("What" + "Where")**: Tracks active HuggingFace models, Ollama pulls, `.part`/`.crdownload` files, and CLI downloads (`wget`, `curl`, `aria2c`, `pip`, `uv`, `npm`, `apt`, `hf`), showing **what** is downloading, **where** on your system it is saving, size, and `MB/s` speed.
- **Multi-Provider AI Usage & Instant Account Switching**: Monitors Antigravity (`agy`), Codex, Claude, and Kimi quotas with 5H / Weekly / Monthly graphs, exact 12h reset times, and **0ms UI + CLI account switching** (`agy-switch` or tap any account in the popup).
- **Anti-Spam Daily Email Budget (5/day max)**: Optional Gmail SMTP alerting strictly capped at **4 important emails + 1 daily summary email** per day (default `21:00`), while keeping phone banners real-time.
- **Local Android App + AOD**: Includes `aod-build/phonebox-liquid-aod.apk` with iOS-style Always-On Display, tap-to-wake dashboard, mobile battery % + charging animation, and `phone_power_guard.py` (`<30% -> >95%` & `9AM-7PM` schedule guard).
- **Downloaded & Served Only From Your System**: Install directly over USB (`adb`) or download the APK from your own PC over LAN using `./serve-apk.sh` — no external app stores or third-party servers.

## Quick Start

```bash
git clone https://github.com/devesh-666/deskpanel-monitor.git
cd deskpanel-monitor
./install.sh
```

What `./install.sh` does:
1. Creates `.env` from `.env.example` (100% local defaults; email alerts are disabled unless you configure SMTP).
2. Installs `~/.local/bin/agy-switch` for instant CLI account switching.
3. Registers & starts user `systemd` services (`phonebox-watcher.service` and `phonebox-power-guard.service`).
4. Applies the 4 Liquid Glass dashboard pages to your local `PhoneBoxAgent` (`http://127.0.0.1:8765`).
5. Installs `aod-build/phonebox-liquid-aod.apk` onto your connected Android phone via USB ADB (or tells you to run `./serve-apk.sh` to download from your own PC over Wi-Fi).

## Local APK Download (Without USB ADB)
If you want to download the Android app over Wi-Fi directly from your own system:
```bash
./serve-apk.sh
```
Then open the printed `http://<your-local-ip>:8787/phonebox-liquid-aod.apk` URL in your phone's browser.

## Account Switching CLI (`agy-switch`)
```bash
agy-switch list          # Show all saved accounts and remaining credits
agy-switch add           # Log in a new account and save to local vault
agy-switch <slot|email>  # Switch active agy credentials & update UI immediately
```

## Running Tests
```bash
PYTHONPATH=. pytest -q
```

## License
MIT License — see [LICENSE](LICENSE).
