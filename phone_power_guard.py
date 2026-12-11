#!/usr/bin/env python3
"""
PhoneBox Mobile Battery & Day/Night Power Guard
- Closes PhoneBox on the phone when battery drops below 30%, waits while charging
  (re-checking up to max 4 hours), and reopens it once battery is above 95%.
- Enforces active schedule in local phone time (Asia/Kolkata):
  closes PhoneBox at 7:00 PM (19:00) and starts it again at 9:00 AM (09:00).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Optional
from zoneinfo import ZoneInfo

PKG_NAME = "net.oxog.phonebox.deskpanel"
ACTIVITY_NAME = f"{PKG_NAME}/.MainActivity"
DEFAULT_STATE_FILE = Path(__file__).resolve().parent / "state" / "phone_power_guard.json"
DEFAULT_LOG_FILE = Path(__file__).resolve().parent / "logs" / "power_guard.log"


@dataclass
class GuardConfig:
    tz_name: str = "Asia/Kolkata"
    start_hour: int = 9
    close_hour: int = 19
    low_battery_pct: int = 30
    reopen_battery_pct: int = 95
    max_charge_wait_sec: int = 4 * 3600
    poll_interval_sec: int = 300


class PhoneController:
    """Interface for querying and controlling the attached Android phone."""

    def read_battery_pct(self) -> Optional[int]:
        raise NotImplementedError

    def is_app_running(self) -> bool:
        raise NotImplementedError

    def close_app(self) -> bool:
        raise NotImplementedError

    def start_app(self) -> bool:
        raise NotImplementedError


class AdbPhoneController(PhoneController):
    """Controls the USB/ADB-connected Android device running PhoneBox."""

    def __init__(self, serial: Optional[str] = None, logger: Optional[logging.Logger] = None):
        self.serial = serial
        self.logger = logger
        self.adb = shutil.which("adb") or "/usr/bin/adb"

    def _cmd(self, *args: str, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
        base = [self.adb]
        if self.serial:
            base.extend(["-s", self.serial])
        base.extend(args)
        return subprocess.run(base, capture_output=True, text=True, timeout=timeout, check=False)

    def read_battery_pct(self) -> Optional[int]:
        try:
            res = self._cmd("shell", "dumpsys", "battery", timeout=4.0)
            if res.returncode != 0:
                return None
            for line in res.stdout.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip().lower() == "level" and v.strip().isdigit():
                        return int(v.strip())
        except Exception as exc:
            if self.logger:
                self.logger.warning("Failed to read phone battery: %s", exc)
        return None

    def is_app_running(self) -> bool:
        try:
            res = self._cmd("shell", "pidof", PKG_NAME, timeout=3.0)
            return res.returncode == 0 and bool(res.stdout.strip())
        except Exception:
            return False

    def close_app(self) -> bool:
        try:
            self._cmd("shell", "am", "force-stop", PKG_NAME, timeout=5.0)
            self._cmd("shell", "input", "keyevent", "KEYCODE_SLEEP", timeout=4.0)
            return True
        except Exception as exc:
            if self.logger:
                self.logger.warning("Failed to close PhoneBox on phone: %s", exc)
            return False

    def start_app(self) -> bool:
        try:
            self._cmd("shell", "input", "keyevent", "KEYCODE_WAKEUP", timeout=4.0)
            res = self._cmd("shell", "am", "start", "-n", ACTIVITY_NAME, timeout=6.0)
            return res.returncode == 0
        except Exception as exc:
            if self.logger:
                self.logger.warning("Failed to start PhoneBox on phone: %s", exc)
            return False


def _is_daytime(now: float, cfg: GuardConfig) -> bool:
    dt = datetime.fromtimestamp(now, tz=ZoneInfo(cfg.tz_name))
    return cfg.start_hour <= dt.hour < cfg.close_hour


def evaluate_guard(
    state: Optional[dict],
    ctrl: PhoneController,
    cfg: GuardConfig,
    now: Optional[float] = None,
    logger: Optional[logging.Logger] = None,
) -> dict:
    """Evaluates battery & 9AM-7PM schedule, returning the updated persisted state."""
    ts = float(now if now is not None else time.time())
    cur = dict(state or {})
    mode = str(cur.get("mode") or "active")
    batt = ctrl.read_battery_pct()
    running = ctrl.is_app_running()
    daytime = _is_daytime(ts, cfg)

    if not daytime:
        if mode != "night_closed" or running:
            if logger:
                logger.info("Night window (>=%02d:00 or <%02d:00): closing PhoneBox (battery=%s%%)", cfg.close_hour, cfg.start_hour, batt)
            ctrl.close_app()
        return {
            **cur,
            "mode": "night_closed",
            "last_battery": batt,
            "last_checked": ts,
            "last_reason": "night_schedule",
        }

    # Daytime window (09:00 <= local time < 19:00)
    if mode == "low_batt_charging":
        closed_at = float(cur.get("closed_at") or ts)
        next_check_at = float(cur.get("next_check_at") or (closed_at + cfg.max_charge_wait_sec))
        if batt is not None and batt > cfg.reopen_battery_pct:
            if logger:
                logger.info("Battery charged to %d%% (>%d%%): reopening PhoneBox", batt, cfg.reopen_battery_pct)
            ctrl.start_app()
            return {
                "mode": "active",
                "last_battery": batt,
                "last_checked": ts,
                "reopened_at": ts,
                "last_reason": "charged_above_95",
            }
        if running:
            ctrl.close_app()
        return {
            **cur,
            "mode": "low_batt_charging",
            "closed_at": closed_at,
            "next_check_at": next_check_at,
            "last_battery": batt,
            "last_checked": ts,
            "last_reason": "waiting_for_95_pct",
        }

    if batt is not None and batt < cfg.low_battery_pct:
        if logger:
            logger.info("Battery low (%d%% < %d%%): closing PhoneBox for up to 4h charging", batt, cfg.low_battery_pct)
        ctrl.close_app()
        return {
            "mode": "low_batt_charging",
            "closed_at": ts,
            "next_check_at": ts + cfg.max_charge_wait_sec,
            "last_battery": batt,
            "last_checked": ts,
            "last_reason": "battery_below_30",
        }

    if mode != "active" or not running:
        if logger:
            logger.info("Daytime active window (battery=%s%%): starting PhoneBox", batt)
        ctrl.start_app()

    return {
        "mode": "active",
        "last_battery": batt,
        "last_checked": ts,
        "last_reason": "daytime_active",
    }


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def setup_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("phone_power_guard")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def main() -> int:
    parser = argparse.ArgumentParser(description="PhoneBox Mobile Battery (<30%->95%) & 9AM-7PM Power Guard")
    parser.add_argument("--once", action="store_true", help="Run one guard check and exit")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between checks (default: 300)")
    parser.add_argument("--tz", default=os.environ.get("PHONE_TZ", "Asia/Kolkata"), help="Local timezone (default: Asia/Kolkata)")
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL") or None, help="Optional ADB device serial")
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_FILE), help="Path to JSON state file")
    args = parser.parse_args()

    cfg = GuardConfig(tz_name=args.tz, poll_interval_sec=max(30, args.interval))
    logger = setup_logger(DEFAULT_LOG_FILE)
    state_path = Path(args.state_file)
    ctrl = AdbPhoneController(serial=args.serial, logger=logger)

    logger.info(
        "Power guard started (tz=%s, active=%02d:00-%02d:00, close<%d%%, reopen>%d%%, max_wait=4h, interval=%ds)",
        cfg.tz_name, cfg.start_hour, cfg.close_hour, cfg.low_battery_pct, cfg.reopen_battery_pct, cfg.poll_interval_sec,
    )

    while True:
        state = load_state(state_path)
        new_state = evaluate_guard(state, ctrl, cfg, logger=logger)
        save_state(state_path, new_state)
        logger.info(
            "Guard check: mode=%s battery=%s%% reason=%s",
            new_state.get("mode"), new_state.get("last_battery"), new_state.get("last_reason"),
        )
        if args.once:
            break
        time.sleep(cfg.poll_interval_sec)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
