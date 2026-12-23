#!/usr/bin/env python3
"""
PhoneBox Server Health Watcher & Visual Alerting Daemon (Local-Server Edition)
- Polls Linux system metrics, live local server AI credits (agy /usage), and local server projects (no GitHub).
- Pushes rolling time-series telemetry to PhoneBox (/api/push/pb_telemetry & /api/push/pb_alerts).
- Sends capped daily emails via Gmail SMTP (max 4 important + 1 summary/day) + real-time PhoneBox banners (/api/notify).
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
import hashlib
import html as html_lib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shlex
import shutil
import smtplib
import socket
import ssl
import subprocess
import sys
import threading
import time
from typing import Callable, Optional
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from accounts_vault import (
    PROVIDERS_ORDER,
    PROVIDER_NAMES,
    VAULT_ROOT,
    _load_vault_index,
    fetch_kimi_usage,
    list_vault_accounts,
    sync_active_to_vault,
    update_vault_account_quota,
)


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class WatcherConfig:
    phonebox_url: str = "http://127.0.0.1:8765"
    poll_interval_sec: int = 30
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_app_password: str = ""
    smtp_ca_file: str = ""
    alert_from_name: str = "ARGES Server Monitor"
    alert_to_email: str = ""
    alert_cooldown_sec: int = 3600
    daily_max_important_emails: int = 4
    daily_max_summary_emails: int = 1
    daily_summary_hour: int = 21
    alert_tz: str = "UTC"
    cpu_high_pct: float = 90.0
    cpu_sustained_sec: int = 300
    cpu_spike_pct: float = 88.0
    cpu_spike_delta_pct: float = 50.0
    process_spike_pct: float = 85.0
    ram_high_pct: float = 90.0
    temp_high_c: float = 85.0
    disk_high_pct: float = 85.0
    ai_quota_low_pct: float = 15.0
    require_phone_connected: bool = False
    phone_disconnect_grace_sec: int = 120
    calendar_soon_min: int = 15
    monitored_urls: list[tuple[str, str]] = field(default_factory=list)
    project_roots: list[str] = field(default_factory=lambda: [str(Path.home()), "/var/www"])
    agy_bin: str = field(default_factory=lambda: shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy"))
    log_file: str = field(default_factory=lambda: str(Path(__file__).resolve().parent / "logs" / "watcher.log"))
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5
    state_file: str = field(default_factory=lambda: str(Path(__file__).resolve().parent / "state" / "watcher_state.json"))
    history_points: int = 60


@dataclass
class AlertIssue:
    key: str
    title: str
    summary: str
    severity: str = "error"  # "error" | "warn"


@dataclass
class BurnRateForecast:
    pct_per_hour: float
    hours_to_exhaustion: Optional[float]
    exhausts_before_reset: bool


# ---------------------------------------------------------------------------
# Helpers: Env Loader, Burn-Rate, AGY Usage Parser & Local Project Scanner
# ---------------------------------------------------------------------------

def load_dotenv_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        values[k] = v
    return values


def parse_monitored_urls(raw: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        if "|" in item:
            name, url = item.split("|", 1)
            out.append((name.strip(), url.strip()))
        else:
            out.append((item, item))
    return out


def config_from_env(env_file: Optional[Path] = None) -> WatcherConfig:
    file_vars = load_dotenv_file(env_file) if env_file else {}

    def get(key: str, default: str = "") -> str:
        return os.environ.get(key, file_vars.get(key, default))

    def get_bool(key: str, default: bool = False) -> bool:
        val = get(key, "true" if default else "false").strip().lower()
        return val in ("1", "true", "yes", "on")

    base_dir = Path(__file__).resolve().parent
    default_roots = f"{Path.home()},/var/www"
    roots = [r.strip() for r in get("PROJECT_ROOTS", default_roots).split(",") if r.strip()]

    return WatcherConfig(
        phonebox_url=get("PHONEBOX_URL", "http://127.0.0.1:8765").rstrip("/"),
        poll_interval_sec=max(10, int(get("POLL_INTERVAL_SEC", "30"))),
        smtp_host=get("SMTP_HOST", "smtp.gmail.com"),
        smtp_port=int(get("SMTP_PORT", "587")),
        smtp_user=get("SMTP_USER", ""),
        smtp_app_password=get("SMTP_APP_PASSWORD", ""),
        smtp_ca_file=get("SMTP_CA_FILE", ""),
        alert_from_name=get("ALERT_FROM_NAME", "ARGES Server Monitor"),
        alert_to_email=get("ALERT_TO_EMAIL", ""),
        alert_cooldown_sec=int(get("ALERT_COOLDOWN_SEC", "3600")),
        daily_max_important_emails=max(0, int(get("DAILY_MAX_IMPORTANT_EMAILS", "4"))),
        daily_max_summary_emails=max(0, int(get("DAILY_MAX_SUMMARY_EMAILS", "1"))),
        daily_summary_hour=min(23, max(0, int(get("DAILY_SUMMARY_HOUR", "21")))),
        alert_tz=get("ALERT_TZ", "UTC").strip() or "UTC",
        cpu_high_pct=float(get("CPU_HIGH_PCT", "90.0")),
        cpu_sustained_sec=int(get("CPU_SUSTAINED_SEC", "300")),
        cpu_spike_pct=float(get("CPU_SPIKE_PCT", "88.0")),
        cpu_spike_delta_pct=float(get("CPU_SPIKE_DELTA_PCT", "50.0")),
        process_spike_pct=float(get("PROCESS_SPIKE_PCT", "85.0")),
        ram_high_pct=float(get("RAM_HIGH_PCT", "90.0")),
        temp_high_c=float(get("TEMP_HIGH_C", "85.0")),
        disk_high_pct=float(get("DISK_HIGH_PCT", "85.0")),
        ai_quota_low_pct=float(get("AI_QUOTA_LOW_PCT", "15.0")),
        require_phone_connected=get_bool("REQUIRE_PHONE_CONNECTED", False),
        phone_disconnect_grace_sec=int(get("PHONE_DISCONNECT_GRACE_SEC", "120")),
        calendar_soon_min=int(get("CALENDAR_SOON_MIN", "15")),
        monitored_urls=parse_monitored_urls(get("MONITORED_URLS", "")),
        project_roots=roots,
        agy_bin=get("AGY_BIN", shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")),
        log_file=get("LOG_FILE", str(base_dir / "logs" / "watcher.log")),
        log_max_bytes=int(get("LOG_MAX_BYTES", str(5 * 1024 * 1024))),
        log_backup_count=int(get("LOG_BACKUP_COUNT", "5")),
        state_file=get("STATE_FILE", str(base_dir / "state" / "watcher_state.json")),
    )


def compute_burn_rate(
    samples: list[tuple[float, float]],
    reset_in_hours: Optional[float] = None,
) -> BurnRateForecast:
    if len(samples) < 2:
        return BurnRateForecast(pct_per_hour=0.0, hours_to_exhaustion=None, exhausts_before_reset=False)

    t0, u0 = samples[0]
    t1, u1 = samples[-1]
    dt_hours = (t1 - t0) / 3600.0
    if dt_hours <= 0.001 or u1 <= u0:
        return BurnRateForecast(pct_per_hour=0.0, hours_to_exhaustion=None, exhausts_before_reset=False)

    rate = (u1 - u0) / dt_hours
    remaining = max(0.0, 100.0 - u1)
    hours_left = remaining / rate if rate > 0.01 else None
    before_reset = bool(
        hours_left is not None
        and reset_in_hours is not None
        and reset_in_hours > 0
        and hours_left < reset_in_hours
    )
    return BurnRateForecast(
        pct_per_hour=round(rate, 2),
        hours_to_exhaustion=round(hours_left, 2) if hours_left is not None else None,
        exhausts_before_reset=before_reset,
    )


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9/._-]+", "-", text.strip().lower()).strip("-") or "item"


def parse_agy_usage_json(raw_json: str, now: Optional[float] = None) -> list[dict]:
    """Parses `agy -p /usage --output-format json` output into live server credit buckets."""
    ts = float(now if now is not None else time.time())
    start_idx = raw_json.find("{")
    if start_idx < 0:
        return []
    doc = json.loads(raw_json[start_idx:])
    if doc.get("status") != "SUCCESS":
        return []
    cmd = doc.get("command") or {}
    groups = (cmd.get("data") or {}).get("groups") or []

    short_group = {
        "Gemini Models": "Gemini",
        "Claude and GPT models": "Claude & GPT",
    }
    out: list[dict] = []
    for g in groups:
        gname = str(g.get("name") or "Server AI")
        gshort = short_group.get(gname, gname)
        for b in g.get("buckets") or []:
            bid = str(b.get("id") or slugify(f"{gshort}-{b.get('window','quota')}"))
            rem_frac = float(b.get("remaining_fraction", 1.0))
            rem_pct = round(max(0.0, min(100.0, rem_frac * 100.0)), 1)
            used_pct = round(max(0.0, 100.0 - rem_pct), 1)
            win = str(b.get("window") or "").upper() or "LIMIT"
            rst_str = b.get("reset_time")
            reset_h: Optional[float] = None
            if rst_str:
                try:
                    rst_dt = datetime.fromisoformat(str(rst_str).replace("Z", "+00:00"))
                    reset_h = round(max(0.0, (rst_dt.timestamp() - ts) / 3600.0), 1)
                except Exception:
                    reset_h = None

            out.append(
                {
                    "id": bid,
                    "provider": f"{gshort} · {win}",
                    "group": gname,
                    "window": win,
                    "configured": True,
                    "remaining_pct": rem_pct,
                    "used_pct": used_pct,
                    "reset_in_hours": reset_h,
                    "reset_time": rst_str,
                }
            )
    return out


def _dir_stats_fast(path: Path, max_files: int = 4000) -> tuple[float, int, float]:
    """Fast bounded directory walk returning (size_mb, file_count, latest_mtime)."""
    total_bytes = 0
    count = 0
    latest_mtime = 0.0
    skip_dirs = {".git", "node_modules", "__pycache__", ".pytest_cache", ".cache", "dist", ".next"}
    stack = [path]
    while stack and count < max_files:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in skip_dirs:
                            stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        total_bytes += st.st_size
                        count += 1
                        if st.st_mtime > latest_mtime:
                            latest_mtime = st.st_mtime
        except Exception:
            continue
    # Fallback to `du -sk` for accurate disk footprint including heavy envs
    try:
        du_out = subprocess.check_output(["du", "-sk", str(path)], text=True, stderr=subprocess.DEVNULL, timeout=2).split()[0]
        size_mb = round(int(du_out) / 1024.0, 1)
    except Exception:
        size_mb = round(total_bytes / (1024 * 1024), 2)
    return size_mb, count, latest_mtime


def scan_local_projects(roots: list[Path | str], active_procs: Optional[list[dict]] = None) -> list[dict]:
    """Scans ONLY local directories and running processes on this server (zero GitHub calls)."""
    procs = active_procs or []
    candidates: list[Path] = []
    for r in roots:
        rp = Path(r)
        if not rp.is_dir():
            continue
        if rp == Path("/var/www"):
            # Include /var/www itself or any project subdirectories inside /var/www
            subdirs = [d for d in sorted(rp.iterdir()) if d.is_dir() and not d.name.startswith(".")]
            if subdirs:
                candidates.extend(subdirs)
            else:
                candidates.append(rp)
        else:
            for d in sorted(rp.iterdir()):
                if d.is_dir() and not d.name.startswith("."):
                    candidates.append(d)

    projects: list[dict] = []
    for proj_dir in candidates[:8]:
        size_mb, file_count, latest_mtime = _dir_stats_fast(proj_dir)
        p_str = str(proj_dir)

        # Match active processes running inside or referencing this local project
        matched = [
            p for p in procs
            if p_str in str(p.get("cmdline", "")) or proj_dir.name.lower() in str(p.get("cmdline", "")).lower()
        ]
        cpu_sum = round(sum(float(p.get("cpu_pct", 0.0)) for p in matched), 1)
        mem_sum = round(sum(float(p.get("mem_pct", 0.0)) for p in matched), 1)

        # Purely local git branch & modified files check (no network, no GitHub)
        branch = "local"
        modified_files = 0
        if (proj_dir / ".git").exists():
            try:
                branch = subprocess.check_output(
                    ["git", "-C", p_str, "rev-parse", "--abbrev-ref", "HEAD"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                ).strip() or "main"
                porcelain = subprocess.check_output(
                    ["git", "-C", p_str, "status", "--porcelain"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                ).splitlines()
                modified_files = len(porcelain)
            except Exception:
                pass

        # Detect sub-modules (e.g. backend, frontend, ai-env, skills)
        modules: list[dict] = []
        for sub in sorted(proj_dir.iterdir()):
            if sub.is_dir() and (not sub.name.startswith(".") or sub.name == ".agents"):
                try:
                    du_k = int(
                        subprocess.check_output(["du", "-sk", str(sub)], text=True, stderr=subprocess.DEVNULL, timeout=1.5).split()[0]
                    )
                    modules.append({"name": sub.name, "size_mb": round(du_k / 1024.0, 1)})
                except Exception:
                    continue
        modules.sort(key=lambda m: m["size_mb"], reverse=True)

        projects.append(
            {
                "name": proj_dir.name if proj_dir != Path("/var/www") else "/var/www (skills)",
                "path": p_str,
                "size_mb": size_mb,
                "file_count": file_count,
                "branch": branch,
                "modified_files": modified_files,
                "running_procs": len(matched),
                "cpu_pct": cpu_sum,
                "mem_pct": mem_sum,
                "status": "ACTIVE" if len(matched) > 0 else "READY",
                "modules": modules[:4],
                "updated_ts": latest_mtime,
            }
        )

    projects.sort(key=lambda p: (p["running_procs"] > 0, p["size_mb"]), reverse=True)
    return projects


# ---------------------------------------------------------------------------
# Metric Evaluator & Alert Manager
# ---------------------------------------------------------------------------

class MetricEvaluator:
    def __init__(self, cfg: WatcherConfig):
        self.cfg = cfg
        self._cpu_high_since: Optional[float] = None
        self._phone_disc_since: Optional[float] = None
        self._prev_cpu_pct: Optional[float] = None

    def evaluate(self, snap: dict) -> list[AlertIssue]:
        now = float(snap.get("ts", time.time()))
        issues: list[AlertIssue] = []

        # 1. Agent health & phone connection
        if not snap.get("agent_up", True):
            issues.append(
                AlertIssue(
                    key="agent_down",
                    title="PhoneBox Agent Unreachable",
                    summary=f"PhoneBox desktop agent at {self.cfg.phonebox_url} did not respond.",
                    severity="error",
                )
            )
        elif self.cfg.require_phone_connected:
            if not snap.get("phone_connected", False):
                if self._phone_disc_since is None:
                    self._phone_disc_since = now
                elif (now - self._phone_disc_since) >= self.cfg.phone_disconnect_grace_sec:
                    mins = int((now - self._phone_disc_since) // 60) or 1
                    issues.append(
                        AlertIssue(
                            key="phone_disconnected",
                            title="Desk Phone Disconnected",
                            summary=f"No connected phone panel detected for {mins}+ min.",
                            severity="warn",
                        )
                    )
            else:
                self._phone_disc_since = None

        # 2. Sustained CPU > 90% for 5 minutes + sudden spike
        cpu = snap.get("cpu_pct")
        if cpu is not None:
            cpu_f = float(cpu)
            if cpu_f > self.cfg.cpu_high_pct:
                if self._cpu_high_since is None:
                    self._cpu_high_since = now
                elif (now - self._cpu_high_since) >= self.cfg.cpu_sustained_sec:
                    mins = (now - self._cpu_high_since) / 60.0
                    issues.append(
                        AlertIssue(
                            key="cpu_sustained_high",
                            title="Sustained High CPU Load",
                            summary=f"CPU at {cpu_f:.1f}% (>{self.cfg.cpu_high_pct:.0f}%) for {mins:.1f} min.",
                            severity="error",
                        )
                    )
            else:
                self._cpu_high_since = None

            if (
                self._prev_cpu_pct is not None
                and cpu_f >= self.cfg.cpu_spike_pct
                and (cpu_f - self._prev_cpu_pct) >= self.cfg.cpu_spike_delta_pct
            ):
                issues.append(
                    AlertIssue(
                        key="cpu_sudden_spike",
                        title="Sudden CPU Spike Detected",
                        summary=f"CPU jumped from {self._prev_cpu_pct:.1f}% to {cpu_f:.1f}% in one cycle.",
                        severity="warn",
                    )
                )
            self._prev_cpu_pct = cpu_f

        # 3. Runaway process spike (ignore ps & <10s ephemeral commands)
        for proc in snap.get("top_processes", [])[:3]:
            p_cpu = float(proc.get("cpu_pct", 0.0))
            p_name = str(proc.get("name", "unknown"))
            max_age = proc.get("max_etimes")
            if p_name == "ps" or (max_age is not None and int(max_age) < 10):
                continue
            if p_cpu >= self.cfg.process_spike_pct:
                issues.append(
                    AlertIssue(
                        key=f"process_spike:{slugify(p_name)}",
                        title=f"High CPU Process: {p_name}",
                        summary=f"Process '{p_name}' is using {p_cpu:.1f}% CPU (mem {float(proc.get('mem_pct', 0.0)):.1f}%).",
                        severity="warn",
                    )
                )

        # 4. RAM > 90%
        ram = snap.get("ram_pct")
        if ram is not None and float(ram) > self.cfg.ram_high_pct:
            issues.append(
                AlertIssue(
                    key="ram_high",
                    title="High Memory Usage",
                    summary=f"RAM usage is at {float(ram):.1f}% (threshold {self.cfg.ram_high_pct:.0f}%).",
                    severity="error",
                )
            )

        # 5. GPU or CPU package temp > 85 C
        temps = [("GPU", snap.get("gpu_temp_c")), ("CPU Package", snap.get("cpu_temp_c"))]
        hot = [(label, float(val)) for label, val in temps if val is not None and float(val) > self.cfg.temp_high_c]
        if hot:
            label, val = max(hot, key=lambda item: item[1])
            issues.append(
                AlertIssue(
                    key="thermal_high",
                    title=f"High {label} Temperature",
                    summary=f"{label} temperature reached {val:.1f}°C (threshold {self.cfg.temp_high_c:.0f}°C).",
                    severity="error",
                )
            )

        # 6. Disks > 85% full
        for d in snap.get("disks", []):
            used_pct = float(d.get("used_pct", 0.0))
            mount = str(d.get("mount", "/"))
            free_gb = float(d.get("free_gb", 0.0))
            if used_pct > self.cfg.disk_high_pct:
                issues.append(
                    AlertIssue(
                        key=f"disk_high:{mount}",
                        title=f"Disk {mount} Low Space",
                        summary=f"Disk {mount} is {used_pct:.1f}% full ({free_gb:.1f} GB free).",
                        severity="error",
                    )
                )

        # 7. Server AI Quotas < 15% remaining
        for q in snap.get("quotas", []):
            provider = str(q.get("provider", "AI"))
            rem = q.get("remaining_pct")
            if rem is None and q.get("used_pct") is not None:
                rem = max(0.0, 100.0 - float(q["used_pct"]))
            if rem is not None and float(rem) < self.cfg.ai_quota_low_pct:
                issues.append(
                    AlertIssue(
                        key=f"ai_quota_low:{slugify(provider)}",
                        title=f"{provider} Credits Low",
                        summary=f"{provider} has {float(rem):.1f}% credits remaining (<{self.cfg.ai_quota_low_pct:.0f}%).",
                        severity="warn",
                    )
                )

        # 8. Monitored local/deployed endpoints down
        for site in snap.get("sites", []):
            if not site.get("up", True):
                name = str(site.get("name", site.get("url", "site")))
                reason = site.get("reason") or f"HTTP {site.get('status', 'ERR')}"
                issues.append(
                    AlertIssue(
                        key=f"site_down:{slugify(name)}",
                        title=f"Service Down: {name}",
                        summary=f"Endpoint '{name}' failed health check ({reason}).",
                        severity="error",
                    )
                )

        # 9. Optional CI & calendar hooks (kept backwards-compatible with test suite)
        for run in snap.get("ci_runs", []):
            conclusion = str(run.get("conclusion") or "").lower()
            if conclusion in ("failure", "timed_out", "action_required"):
                repo = str(run.get("repo", "repo"))
                branch = str(run.get("branch", "main"))
                issues.append(
                    AlertIssue(
                        key=f"ci_failed:{slugify(repo)}",
                        title=f"CI Failed: {repo}",
                        summary=f"Run on {repo} ({branch}) ended with '{conclusion}'.",
                        severity="error",
                    )
                )

        for evt in snap.get("calendar", []):
            mins = evt.get("starts_in_min")
            if mins is not None and 0.0 < float(mins) <= float(self.cfg.calendar_soon_min):
                eid = str(evt.get("id") or slugify(str(evt.get("title", "event"))))
                title = str(evt.get("title", "Event"))
                issues.append(
                    AlertIssue(
                        key=f"calendar_soon:{eid}",
                        title=f"Starting Soon: {title}",
                        summary=f"'{title}' starts in {int(round(float(mins)))} min.",
                        severity="warn",
                    )
                )

        return issues


class DailyEmailBudget:
    """Enforces a strict daily email cap (default: 4 important emails + 1 daily summary = 5/day)."""

    def __init__(
        self,
        max_important: int = 4,
        max_summary: int = 1,
        summary_hour: int = 21,
        tz_name: str = "UTC",
        initial_state: Optional[dict] = None,
    ):
        self.max_important = max(0, int(max_important))
        self.max_summary = max(0, int(max_summary))
        self.summary_hour = min(23, max(0, int(summary_hour)))
        self.tz_name = str(tz_name or "UTC").strip() or "UTC"
        try:
            self._tz = ZoneInfo(self.tz_name)
        except Exception:
            self.tz_name = "UTC"
            self._tz = timezone.utc

        st = initial_state or {}
        self.day_key: str = str(st.get("day_key") or "")
        self.important_sent: int = int(st.get("important_sent") or 0)
        self.summary_sent_count: int = int(st.get("summary_sent_count") or (1 if st.get("summary_sent") else 0))
        self.suppressed_count: int = int(st.get("suppressed_count") or 0)
        self.sent_keys: list[str] = list(st.get("sent_keys") or [])
        self.events: list[dict] = list(st.get("events") or [])[-100:]

    @property
    def summary_sent(self) -> bool:
        return self.summary_sent_count >= max(1, self.max_summary) if self.max_summary > 0 else True

    def _day_for(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, tz=self._tz)

    def _rollover(self, ts: float) -> datetime:
        dt = self._day_for(ts)
        dk = dt.strftime("%Y-%m-%d")
        if dk != self.day_key:
            self.day_key = dk
            self.important_sent = 0
            self.summary_sent_count = 0
            self.suppressed_count = 0
            self.sent_keys = []
            self.events = []
        return dt

    def export_state(self) -> dict:
        return {
            "day_key": self.day_key,
            "important_sent": self.important_sent,
            "summary_sent": self.summary_sent_count > 0,
            "summary_sent_count": self.summary_sent_count,
            "suppressed_count": self.suppressed_count,
            "sent_keys": self.sent_keys[-50:],
            "events": self.events[-100:],
        }

    def record_event(
        self,
        kind: str,
        title: str,
        summary: str,
        severity: str = "info",
        now: Optional[float] = None,
        emailed: bool = False,
        suppressed: bool = False,
    ) -> None:
        ts = float(now if now is not None else time.time())
        self._rollover(ts)
        if suppressed:
            self.suppressed_count += 1
        self.events.append(
            {
                "ts": ts,
                "kind": kind,
                "title": title,
                "summary": summary,
                "severity": severity,
                "emailed": emailed,
                "suppressed": suppressed,
            }
        )
        if len(self.events) > 100:
            self.events = self.events[-100:]

    def try_claim_important(
        self,
        event_key: str,
        title: str,
        summary: str,
        severity: str = "warn",
        now: Optional[float] = None,
    ) -> bool:
        ts = float(now if now is not None else time.time())
        self._rollover(ts)
        if event_key in self.sent_keys:
            self.record_event("ALERT", title, summary, severity, now=ts, emailed=False, suppressed=True)
            return False
        if self.important_sent >= self.max_important:
            self.record_event("ALERT", title, summary, severity, now=ts, emailed=False, suppressed=True)
            return False
        self.sent_keys.append(event_key)
        self.important_sent += 1
        self.record_event("ALERT", title, summary, severity, now=ts, emailed=True, suppressed=False)
        return True

    def _build_digest_html(self, active_alerts: dict[str, dict], ts: float) -> str:
        alerts_total = sum(1 for e in self.events if e.get("kind") == "ALERT")
        resolved_total = sum(1 for e in self.events if e.get("kind") == "RESOLVED")
        resets_total = sum(1 for e in self.events if e.get("kind") == "RESET")
        total_cap = self.max_important + self.max_summary
        planned_total = self.important_sent + min(self.max_summary, self.summary_sent_count + 1)

        kpi_html = f"""
              <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:18px;border-collapse:separate;border-spacing:8px 0;">
                <tr>
                  <td align="center" style="background:rgba(56,189,248,0.10);border:1px solid rgba(56,189,248,0.30);border-radius:14px;padding:12px 6px;">
                    <div style="font-size:18px;font-weight:800;color:#38BDF8;">{planned_total}/{total_cap}</div>
                    <div style="font-size:10px;color:#94A3B8;letter-spacing:1px;text-transform:uppercase;margin-top:2px;">Emails Today</div>
                  </td>
                  <td align="center" style="background:rgba(245,158,11,0.10);border:1px solid rgba(245,158,11,0.30);border-radius:14px;padding:12px 6px;">
                    <div style="font-size:18px;font-weight:800;color:#FBBF24;">{alerts_total}</div>
                    <div style="font-size:10px;color:#94A3B8;letter-spacing:1px;text-transform:uppercase;margin-top:2px;">Alerts</div>
                  </td>
                  <td align="center" style="background:rgba(16,185,129,0.10);border:1px solid rgba(16,185,129,0.30);border-radius:14px;padding:12px 6px;">
                    <div style="font-size:18px;font-weight:800;color:#34D399;">{resolved_total} / {resets_total}</div>
                    <div style="font-size:10px;color:#94A3B8;letter-spacing:1px;text-transform:uppercase;margin-top:2px;">Resolved / Reset</div>
                  </td>
                  <td align="center" style="background:rgba(148,163,184,0.10);border:1px solid rgba(148,163,184,0.28);border-radius:14px;padding:12px 6px;">
                    <div style="font-size:18px;font-weight:800;color:#E2E8F0;">{self.suppressed_count}</div>
                    <div style="font-size:10px;color:#94A3B8;letter-spacing:1px;text-transform:uppercase;margin-top:2px;">Spam Blocked</div>
                  </td>
                </tr>
              </table>"""

        if active_alerts:
            active_rows = "".join(
                f"""<tr><td style="padding:8px 12px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:12px;color:#FDE68A;"><b>{html_lib.escape(str(v.get('title') or k))}</b><br><span style="color:#94A3B8;">{html_lib.escape(str(v.get('summary') or ''))}</span></td></tr>"""
                for k, v in list(active_alerts.items())[:8]
            )
        else:
            active_rows = '<tr><td style="padding:10px 12px;font-size:12px;color:#6EE7B7;">No active issues right now — all systems nominal.</td></tr>'

        event_rows_list = []
        for ev in self.events[-12:]:
            ev_dt = datetime.fromtimestamp(float(ev.get("ts") or ts), tz=self._tz).strftime("%I:%M %p").lstrip("0")
            kind = str(ev.get("kind") or "EVENT")
            badge_col = "#EF4444" if ev.get("severity") == "error" else ("#F59E0B" if ev.get("severity") == "warn" else "#10B981")
            delivery = "MAILED" if ev.get("emailed") else ("DIGESTED" if ev.get("suppressed") else "LOGGED")
            event_rows_list.append(
                f"""<tr>
                  <td style="padding:7px 12px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:11px;color:#94A3B8;white-space:nowrap;">{ev_dt}</td>
                  <td style="padding:7px 8px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:11px;color:{badge_col};font-weight:700;">{html_lib.escape(kind)}</td>
                  <td style="padding:7px 10px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:12px;color:#E2E8F0;">{html_lib.escape(str(ev.get('title') or ''))}</td>
                  <td align="right" style="padding:7px 12px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:10px;color:#64748B;">{delivery}</td>
                </tr>"""
            )
        if not event_rows_list:
            event_rows_list.append('<tr><td style="padding:10px 12px;font-size:12px;color:#94A3B8;">Quiet day — no alerts, recoveries, or resets recorded.</td></tr>')

        return f"""
              {kpi_html}
              <div style="font-size:11px;font-weight:700;letter-spacing:2px;color:#94A3B8;text-transform:uppercase;margin-bottom:8px;">Active Issues</div>
              <table width="100%" cellpadding="0" cellspacing="0" style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.10);border-radius:14px;overflow:hidden;margin-bottom:18px;">
                {active_rows}
              </table>
              <div style="font-size:11px;font-weight:700;letter-spacing:2px;color:#94A3B8;text-transform:uppercase;margin-bottom:8px;">Today's Event Log (Latest 12)</div>
              <table width="100%" cellpadding="0" cellspacing="0" style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.10);border-radius:14px;overflow:hidden;margin-bottom:20px;">
                {''.join(event_rows_list)}
              </table>"""

    def maybe_send_summary(
        self,
        send_email_fn: Callable[..., object],
        snap: Optional[dict],
        active_alerts: dict[str, dict],
        now: Optional[float] = None,
        host: Optional[str] = None,
        force: bool = False,
    ) -> bool:
        ts = float(now if now is not None else time.time())
        dt = self._rollover(ts)
        if not force:
            if self.max_summary <= 0 or self.summary_sent_count >= self.max_summary:
                return False
            if dt.hour < self.summary_hour:
                return False
        h = host or socket.gethostname()
        subj = f"[DAILY SUMMARY] {self.day_key} ({self.important_sent}/{self.max_important} alerts, {self.suppressed_count} blocked) — {h}"
        summary = (
            f"Daily digest for {self.day_key} ({self.tz_name}): "
            f"{self.important_sent}/{self.max_important} important alerts emailed, "
            f"{self.suppressed_count} duplicate/extra alerts blocked, "
            f"{len(active_alerts)} currently active."
        )
        meta = {
            "tag": "DAILY SUMMARY",
            "title": f"Daily Server Summary · {self.day_key}",
            "summary": summary,
            "ts": ts,
            "snap": snap,
            "extra_html": self._build_digest_html(active_alerts, ts),
        }
        try:
            res = send_email_fn(subj, summary, "info", meta)
        except TypeError:
            res = send_email_fn(subj, summary, "info")
        if res is False:
            return False
        self.summary_sent_count += 1
        return True


class AlertManager:
    def __init__(
        self,
        cooldown_sec: int,
        send_email_fn: Callable[..., object],
        push_phone_fn: Callable[[str, str, str], None],
        initial_state: Optional[dict] = None,
        email_budget: Optional[DailyEmailBudget] = None,
    ):
        self.cooldown_sec = cooldown_sec
        self.send_email_fn = send_email_fn
        self.push_phone_fn = push_phone_fn
        self.email_budget = email_budget
        self.active: dict[str, dict] = dict((initial_state or {}).get("active", {}))

    def export_state(self) -> dict:
        return {"active": self.active}

    def _call_email(self, subj: str, body: str, level: str, meta: Optional[dict] = None) -> None:
        try:
            self.send_email_fn(subj, body, level, meta)
        except TypeError:
            self.send_email_fn(subj, body, level)

    def process(self, issues: list[AlertIssue], now: Optional[float] = None, snap: Optional[dict] = None) -> None:
        ts = float(now if now is not None else time.time())
        current_map = {i.key: i for i in issues}

        # 1. Recoveries
        recovered_keys = [k for k in list(self.active.keys()) if k not in current_map]
        for key in recovered_keys:
            prev = self.active.pop(key)
            if key.startswith("calendar_soon:"):
                continue
            dur_min = max(1, int(round((ts - float(prev.get("first_seen", ts))) / 60.0)))
            subj = f"[RESOLVED] {prev['title']} — {socket.gethostname()}"
            summary = f"Recovered after ~{dur_min} min (was: {prev['summary']})"
            if self.email_budget is not None:
                # Fold recoveries into the Daily Summary email instead of burning an important slot
                self.email_budget.record_event("RESOLVED", prev["title"], summary, "ok", now=ts, emailed=False, suppressed=False)
            else:
                self._call_email(
                    subj,
                    summary,
                    "ok",
                    {"tag": "RESOLVED", "title": prev["title"], "summary": summary, "ts": ts, "snap": snap},
                )
            self.push_phone_fn(f"RESOLVED: {prev['title']}", f"Recovered after {dur_min}m", "ok")

        # 2. Active / new alerts
        for key, issue in current_map.items():
            entry = self.active.get(key)
            if entry is None:
                self.active[key] = {
                    "title": issue.title,
                    "summary": issue.summary,
                    "severity": issue.severity,
                    "first_seen": ts,
                    "last_sent": ts,
                }
                self._dispatch_alert(issue, ts, is_reminder=False, snap=snap)
            else:
                entry["summary"] = issue.summary
                entry["severity"] = issue.severity
                if (ts - float(entry.get("last_sent", 0.0))) >= self.cooldown_sec:
                    entry["last_sent"] = ts
                    if self.email_budget is None:
                        self._dispatch_alert(issue, ts, is_reminder=True, snap=snap)

    def _dispatch_alert(self, issue: AlertIssue, ts: float, is_reminder: bool, snap: Optional[dict]) -> None:
        tag = "REMINDER" if is_reminder else "ALERT"
        subj = f"[{tag}] {issue.title} — {socket.gethostname()}"
        should_email = True
        if self.email_budget is not None:
            should_email = self.email_budget.try_claim_important(
                event_key=issue.key,
                title=issue.title,
                summary=issue.summary,
                severity=issue.severity,
                now=ts,
            )
        if should_email:
            self._call_email(
                subj,
                issue.summary,
                issue.severity,
                {"tag": tag, "title": issue.title, "summary": issue.summary, "ts": ts, "snap": snap},
            )
        self.push_phone_fn(issue.title, issue.summary, issue.severity)


# ---------------------------------------------------------------------------
# Visual Liquid-Glass HTML Email Builder & Gmail SMTP Sender
# ---------------------------------------------------------------------------

def _bar_color(pct: float, warn: float = 75.0, crit: float = 90.0) -> str:
    if pct >= crit:
        return "#EF4444"
    if pct >= warn:
        return "#F59E0B"
    return "#22D3EE"


def _metric_row_html(label: str, value_text: str, pct: float, color: str) -> str:
    clamped = max(3, min(100, int(round(pct))))
    return f"""
      <tr>
        <td style="padding:12px 16px;border-bottom:1px solid rgba(255,255,255,0.07);">
          <table width="100%" cellpadding="0" cellspacing="0">
            <tr>
              <td style="color:#94A3B8;font-size:12px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;">{html_lib.escape(label)}</td>
              <td align="right" style="color:#F8FAFC;font-size:15px;font-weight:800;font-variant-numeric:tabular-nums;">{html_lib.escape(value_text)}</td>
            </tr>
            <tr>
              <td colspan="2" style="padding-top:8px;">
                <div style="width:100%;height:9px;background:rgba(255,255,255,0.08);border-radius:99px;overflow:hidden;">
                  <div style="width:{clamped}%;height:9px;background:{color};border-radius:99px;"></div>
                </div>
              </td>
            </tr>
          </table>
        </td>
      </tr>"""


def build_visual_email_html(
    brand_name: str,
    host: str,
    tag: str,
    title: str,
    summary: str,
    level: str,
    snap: Optional[dict],
    ts: float,
    extra_html: str = "",
    max_important: int = 4,
    max_summary: int = 1,
) -> str:
    if level == "error":
        accent = "#EF4444"
        glow = "rgba(239,68,68,0.18)"
        badge_bg = "rgba(239,68,68,0.18)"
        badge_txt = "CRITICAL ALERT"
    elif level == "warn":
        accent = "#F59E0B"
        glow = "rgba(245,158,11,0.18)"
        badge_bg = "rgba(245,158,11,0.18)"
        badge_txt = "WARNING"
    elif tag == "DAILY SUMMARY":
        accent = "#38BDF8"
        glow = "rgba(56,189,248,0.18)"
        badge_bg = "rgba(56,189,248,0.16)"
        badge_txt = "DAILY SUMMARY"
    else:
        accent = "#10B981"
        glow = "rgba(16,185,129,0.18)"
        badge_bg = "rgba(16,185,129,0.18)"
        badge_txt = "SYSTEM NOMINAL" if tag == "TEST" else "RESOLVED"

    s = snap or {}
    cpu = float(s.get("cpu_pct") or 0.0)
    ram = float(s.get("ram_pct") or 0.0)
    temp = float(s.get("cpu_temp_c") or 30.0)
    disks = s.get("disks") or [{"mount": "/", "used_pct": 0.0, "free_gb": 0.0}]
    d0 = disks[0]
    d_pct = float(d0.get("used_pct") or 0.0)
    d_free = float(d0.get("free_gb") or 0.0)

    rows = [
        _metric_row_html("CPU Load", f"{cpu:.1f}%", cpu, _bar_color(cpu, 75, 90)),
        _metric_row_html("Memory (RAM)", f"{ram:.1f}%", ram, _bar_color(ram, 75, 90)),
        _metric_row_html("CPU Thermal", f"{temp:.0f}°C / 85°C", min(100.0, 100.0 * temp / 100.0), _bar_color(temp, 72, 85)),
        _metric_row_html(f"Storage ({d0.get('mount','/')})", f"{d_pct:.1f}% · {d_free:.0f} GB Free", d_pct, _bar_color(d_pct, 75, 85)),
    ]

    for q in (s.get("quotas") or [])[:4]:
        rem = float(q.get("remaining_pct", 100.0))
        q_col = "#EF4444" if rem < 15 else ("#F59E0B" if rem < 35 else "#38BDF8")
        rows.append(_metric_row_html(f"AI Credits · {q.get('provider','Server AI')}", f"{rem:.1f}% Left", rem, q_col))

    time_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y · %H:%M:%S UTC")

    return f"""<!doctype html>
<html>
<body style="margin:0;padding:32px 16px;background:#050510;font-family:'Segoe UI',Inter,Roboto,Helvetica,Arial,sans-serif;color:#F8FAFC;">
  <table width="100%" cellpadding="0" cellspacing="0">
    <tr>
      <td align="center">
        <table width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:linear-gradient(180deg,{glow} 0%,rgba(15,23,42,0) 65%);border-radius:30px;padding:3px;">
          <tr>
            <td style="background:#0B1120;border:1px solid rgba(255,255,255,0.14);border-radius:27px;padding:32px 28px;">
              <!-- Header -->
              <table width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td>
                    <div style="font-size:11px;font-weight:800;letter-spacing:3px;color:#38BDF8;text-transform:uppercase;">{html_lib.escape(brand_name)}</div>
                    <div style="margin-top:4px;font-size:12px;color:#64748B;">Host: <b style="color:#CBD5E1;">{html_lib.escape(host)}</b> &middot; {time_str}</div>
                  </td>
                  <td align="right" valign="top">
                    <span style="display:inline-block;padding:6px 12px;border-radius:99px;background:{badge_bg};border:1px solid {accent};color:{accent};font-size:11px;font-weight:800;letter-spacing:1.2px;">&#9679; {badge_txt}</span>
                  </td>
                </tr>
              </table>

              <div style="margin:20px 0;height:2px;background:linear-gradient(90deg,transparent,{accent},transparent);border-radius:2px;"></div>

              <!-- Alert Summary Hero Card -->
              <div style="background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.10);border-left:4px solid {accent};border-radius:16px;padding:18px 20px;margin-bottom:22px;">
                <div style="font-size:20px;font-weight:800;color:#FFFFFF;margin-bottom:6px;">{html_lib.escape(title)}</div>
                <div style="font-size:14px;color:#CBD5E1;line-height:1.55;">{html_lib.escape(summary)}</div>
              </div>

              {extra_html}

              <!-- Visual Telemetry Bars -->
              <div style="font-size:11px;font-weight:700;letter-spacing:2px;color:#94A3B8;text-transform:uppercase;margin-bottom:10px;">Live Server Telemetry Snapshot</div>
              <table width="100%" cellpadding="0" cellspacing="0" style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.10);border-radius:18px;overflow:hidden;">
                {''.join(rows)}
              </table>

              <!-- Footer -->
              <div style="margin-top:24px;padding-top:16px;border-top:1px solid rgba(255,255,255,0.07);text-align:center;font-size:11px;color:#64748B;line-height:1.7;">
                Sent directly by <b style="color:#E2E8F0;">{html_lib.escape(brand_name)}</b> on <b style="color:#E2E8F0;">{html_lib.escape(host)}</b><br>
                Daily cap: max {max_important} important + {max_summary} summary ({max_important + max_summary}/day) &middot; Phone banners stay live
              </div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_gmail_smtp(
    cfg: WatcherConfig,
    subject: str,
    body: str,
    level: str,
    logger: logging.Logger,
    meta: Optional[dict] = None,
) -> bool:
    if not (cfg.smtp_user and cfg.smtp_app_password and cfg.alert_to_email):
        logger.warning("SMTP credentials missing in .env; skipping email '%s'", subject)
        return False

    clean_pw = cfg.smtp_app_password.replace(" ", "").strip()
    m = meta or {}
    ts = float(m.get("ts") or time.time())
    title = str(m.get("title") or subject)
    summary = str(m.get("summary") or body)
    tag = str(m.get("tag") or "ALERT")
    snap = m.get("snap")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{cfg.alert_from_name} <{cfg.smtp_user}>"
    msg["Reply-To"] = cfg.smtp_user
    msg["To"] = cfg.alert_to_email
    msg.set_content(f"{cfg.alert_from_name} ({socket.gethostname()})\n{title}\n{summary}\n")

    html = build_visual_email_html(
        brand_name=cfg.alert_from_name,
        host=socket.gethostname(),
        tag=tag,
        title=title,
        summary=summary,
        level=level,
        snap=snap,
        ts=ts,
        extra_html=str(m.get("extra_html") or ""),
        max_important=cfg.daily_max_important_emails,
        max_summary=cfg.daily_max_summary_emails,
    )
    msg.add_alternative(html, subtype="html")

    try:
        ctx = ssl.create_default_context()
        if cfg.smtp_ca_file and Path(cfg.smtp_ca_file).is_file():
            ctx.load_verify_locations(cafile=cfg.smtp_ca_file)
            if hasattr(ssl, "VERIFY_X509_STRICT"):
                ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
            server.login(cfg.smtp_user, clean_pw)
            server.send_message(msg)
        logger.info("Sent visual email -> %s | %s", cfg.alert_to_email, subject)
        return True
    except Exception as exc:
        logger.error("SMTP send failed for '%s': %s", subject, exc)
        return False


def http_json(url: str, method: str = "GET", payload: Optional[dict] = None, timeout: float = 4.0) -> Optional[dict]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def push_phone_notification(cfg: WatcherConfig, title: str, text: str, level: str, logger: logging.Logger) -> bool:
    payload = {
        "title": title,
        "text": text,
        "level": "error" if level == "error" else ("warn" if level == "warn" else "ok"),
        "vibrate": level in ("error", "warn"),
        "sound": level == "error",
        "wake": True,
        "seconds": 12 if level != "ok" else 6,
    }
    try:
        http_json(f"{cfg.phonebox_url}/api/notify", method="POST", payload=payload, timeout=3.0)
        logger.info("Pushed phone banner [%s] %s: %s", level, title, text)
        return True
    except Exception as exc:
        logger.warning("Could not push /api/notify to PhoneBox: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Local Server Collector
# ---------------------------------------------------------------------------

class SystemCollector:
    def __init__(self, cfg: WatcherConfig, logger: logging.Logger, saved_accounts: Optional[dict] = None):
        self.cfg = cfg
        self.logger = logger
        self._prev_cpu_totals: Optional[list[tuple[int, int]]] = None
        self._prev_net: Optional[tuple[float, int, int]] = None
        self._cached_agy_buckets: list[dict] = []
        self._last_agy_poll: float = 0.0
        self._last_agy_account_id: Optional[str] = None
        self._cached_kimi_buckets: dict[str, list[dict]] = {}
        self.accounts: dict[str, dict] = dict(saved_accounts or {})
        self.history: dict[str, list] = {
            "labels": [],
            "cpu": [],
            "ram": [],
            "temp": [],
            "gpu_clock": [],
            "net_rx_kbps": [],
            "net_tx_kbps": [],
        }
        self.quota_samples: dict[str, list[tuple[float, float]]] = {}
        self.site_latencies: dict[str, list[int]] = {}
        self._dl_prev: dict[str, tuple[float, int]] = {}

    def _read_proc_stat(self) -> list[tuple[int, int]]:
        rows: list[tuple[int, int]] = []
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("cpu"):
                parts = line.split()
                nums = [int(x) for x in parts[1:9]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                rows.append((idle, sum(nums)))
        return rows

    def sample_cpu(self) -> tuple[float, list[float]]:
        s1 = self._read_proc_stat()
        if self._prev_cpu_totals is None or len(self._prev_cpu_totals) != len(s1):
            time.sleep(0.25)
            s2 = self._read_proc_stat()
        else:
            s2 = s1
            s1 = self._prev_cpu_totals
        self._prev_cpu_totals = s2

        pcts: list[float] = []
        for (i0, t0), (i1, t1) in zip(s1, s2):
            dt = t1 - t0
            pct = max(0.0, min(100.0, 100.0 * (dt - (i1 - i0)) / dt)) if dt > 0 else 0.0
            pcts.append(round(pct, 1))
        return (pcts[0] if pcts else 0.0), (pcts[1:] if len(pcts) > 1 else pcts)

    def sample_memory(self) -> dict:
        info: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, rest = line.split(":", 1)
                num = rest.strip().split()[0]
                if num.isdigit():
                    info[k] = int(num) * 1024
        total = info.get("MemTotal", 1)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        used = max(0, total - avail)
        swap_total = info.get("SwapTotal", 0)
        swap_used = max(0, swap_total - info.get("SwapFree", 0))
        gb = 1024 ** 3
        return {
            "ram_pct": round(100.0 * used / total, 1),
            "ram_used_gb": round(used / gb, 2),
            "ram_total_gb": round(total / gb, 2),
            "swap_pct": round(100.0 * swap_used / swap_total, 1) if swap_total > 0 else 0.0,
            "swap_used_gb": round(swap_used / gb, 2),
            "swap_total_gb": round(swap_total / gb, 2),
        }

    def sample_thermals_and_gpu(self) -> dict:
        cpu_temp: Optional[float] = None
        zones: list[dict] = []
        for zdir in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
            try:
                ztype = (zdir / "type").read_text().strip()
                ztemp = int((zdir / "temp").read_text().strip()) / 1000.0
                if 0.0 < ztemp < 130.0:
                    zones.append({"name": ztype, "temp_c": round(ztemp, 1)})
                    if "pkg" in ztype or "core" in ztype or "cpu" in ztype or cpu_temp is None:
                        cpu_temp = round(ztemp, 1)
            except Exception:
                continue

        gpu = {
            "name": "Intel HD Graphics 530",
            "integrated": True,
            "util_pct": None,
            "temp_c": cpu_temp,
            "clock_mhz": 350,
            "max_clock_mhz": 1150,
        }
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
            cur_f = card / "gt_cur_freq_mhz"
            max_f = card / "gt_max_freq_mhz"
            if cur_f.is_file():
                try:
                    cur_v = int(cur_f.read_text().strip())
                    max_v = int(max_f.read_text().strip()) if max_f.is_file() else 1150
                    gpu["clock_mhz"] = cur_v
                    gpu["max_clock_mhz"] = max(1, max_v)
                    gpu["util_pct"] = round(min(100.0, 100.0 * cur_v / max(1, max_v)), 1)
                except Exception:
                    pass
                break
        return {"cpu_temp_c": cpu_temp, "zones": zones, "gpu": gpu}

    def sample_disks(self) -> list[dict]:
        mounts = ["/"]
        if Path("/var/www").is_dir():
            mounts.append("/var/www")
        seen_devs: set[int] = set()
        disks: list[dict] = []
        gb = 1024 ** 3
        for m in mounts:
            try:
                dev = os.stat(m).st_dev
                if dev in seen_devs and m != "/":
                    continue
                seen_devs.add(dev)
                du = shutil.disk_usage(m)
                disks.append(
                    {
                        "mount": m,
                        "used_pct": round(100.0 * du.used / du.total, 1) if du.total else 0.0,
                        "used_gb": round(du.used / gb, 1),
                        "free_gb": round(du.free / gb, 1),
                        "total_gb": round(du.total / gb, 1),
                    }
                )
            except Exception:
                continue
        return disks

    def sample_network(self, now: float) -> dict:
        rx_total = 0
        tx_total = 0
        for line in Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]:
            if ":" not in line:
                continue
            iface, rest = line.split(":", 1)
            if iface.strip() == "lo":
                continue
            cols = rest.split()
            rx_total += int(cols[0])
            tx_total += int(cols[8])

        rx_kbps = 0.0
        tx_kbps = 0.0
        if self._prev_net is not None:
            t0, r0, x0 = self._prev_net
            dt = max(0.5, now - t0)
            rx_kbps = round(max(0.0, (rx_total - r0) / 1024.0 / dt), 1)
            tx_kbps = round(max(0.0, (tx_total - x0) / 1024.0 / dt), 1)
        self._prev_net = (now, rx_total, tx_total)
        return {"rx_kbps": rx_kbps, "tx_kbps": tx_kbps}

    def sample_processes(self) -> tuple[list[dict], list[dict], list[dict]]:
        top: list[dict] = []
        ai_sessions: list[dict] = []
        all_detailed: list[dict] = []
        try:
            out = subprocess.check_output(
                ["ps", "-eo", "pid,comm,pcpu,pmem,etimes,args", "--sort=-pcpu"],
                text=True,
                timeout=3,
            )
            agg: dict[str, dict] = {}
            for line in out.splitlines()[1:]:
                parts = line.split(None, 5)
                if len(parts) < 6:
                    continue
                pid, comm, pcpu, pmem, etimes, cmdline = parts
                if comm == "ps":
                    continue
                cpu_v = float(pcpu)
                mem_v = float(pmem)
                age_v = int(etimes)
                all_detailed.append({"pid": int(pid), "name": comm, "cpu_pct": cpu_v, "mem_pct": mem_v, "cmdline": cmdline})

                if comm not in agg:
                    agg[comm] = {"name": comm, "cpu_pct": 0.0, "mem_pct": 0.0, "count": 0, "max_etimes": 0}
                agg[comm]["cpu_pct"] = round(agg[comm]["cpu_pct"] + cpu_v, 1)
                agg[comm]["mem_pct"] = round(agg[comm]["mem_pct"] + mem_v, 1)
                agg[comm]["count"] += 1
                agg[comm]["max_etimes"] = max(agg[comm]["max_etimes"], age_v)

                if comm.lower() in ("agy", "claude", "codex", "kimi", "opencode", "ollama"):
                    ai_sessions.append(
                        {
                            "tool": comm,
                            "pid": int(pid),
                            "cpu_pct": round(cpu_v, 1),
                            "mem_pct": round(mem_v, 1),
                            "uptime_min": round(age_v / 60.0, 1),
                        }
                    )
            top = sorted(agg.values(), key=lambda x: (x["cpu_pct"], x["mem_pct"]), reverse=True)[:6]
        except Exception as exc:
            self.logger.warning("ps check failed: %s", exc)
        return top, ai_sessions, all_detailed

    def _update_account(
        self,
        key: str,
        display_name: str,
        connected: bool,
        account_label: str,
        plan: str,
        quotas: list[dict],
        now: float,
        logged_accounts: Optional[list[dict]] = None,
    ) -> dict:
        prev = self.accounts.get(key) or {}
        was_connected = bool(prev.get("connected"))
        first_at = prev.get("first_connected_at") if (connected and prev.get("first_connected_at")) else (now if connected else None)
        if connected and not was_connected:
            self.logger.info("AI account logged in & recorded: %s (%s)", display_name, account_label)
        elif not connected and was_connected:
            self.logger.info("AI account disconnected: %s", display_name)

        primary = quotas[0] if quotas else {}
        acct_list = list(logged_accounts or [])
        entry = {
            "id": key,
            "name": display_name,
            "connected": connected,
            "status": "CONNECTED" if connected else "NOT CONNECTED",
            "account_label": account_label if connected else "Not logged in",
            "plan": plan if connected else "",
            "remaining_pct": primary.get("remaining_pct") if connected else None,
            "reset_in_hours": primary.get("reset_in_hours") if connected else None,
            "reset_time": primary.get("reset_time") if connected else None,
            "logged_accounts": acct_list,
            "account_count": len(acct_list),
            "first_connected_at": first_at,
            "last_seen_at": now if connected else prev.get("last_seen_at"),
            "last_checked": now,
        }
        self.accounts[key] = entry
        return entry

    def _read_codex_auth_info(self) -> tuple[bool, str, str]:
        auth_path = Path.home() / ".codex" / "auth.json"
        if not auth_path.is_file():
            return False, "", ""
        try:
            doc = json.loads(auth_path.read_text(encoding="utf-8"))
            tokens = doc.get("tokens") or {}
            has_creds = bool(tokens.get("access_token") or tokens.get("id_token") or doc.get("OPENAI_API_KEY"))
            if not has_creds:
                return False, "", ""
            email = ""
            plan = str(doc.get("auth_mode") or "")
            idt = str(tokens.get("id_token") or "")
            if idt.count(".") == 2:
                seg = idt.split(".")[1]
                seg += "=" * (-len(seg) % 4)
                claims = json.loads(base64.urlsafe_b64decode(seg))
                email = str(claims.get("email") or "")
                auth_meta = claims.get("https://api.openai.com/auth") or {}
                if auth_meta.get("chatgpt_plan_type"):
                    plan = str(auth_meta["chatgpt_plan_type"]).title()
            return True, email or "Codex Account", plan
        except Exception:
            return False, "", ""

    def _read_codex_rollout_quota(self, now: float) -> list[dict]:
        codex_root = Path.home() / ".codex" / "sessions"
        if not codex_root.is_dir():
            return []
        files = sorted(codex_root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:3]:
            last_rl = None
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if '"rate_limits"' not in line:
                        continue
                    d = json.loads(line)
                    rl = (d.get("payload") or {}).get("rate_limits")
                    if rl and rl.get("primary"):
                        last_rl = rl
            except Exception:
                continue
            if last_rl:
                prim = last_rl["primary"]
                used_pct = round(max(0.0, min(100.0, float(prim.get("used_percent") or 0.0))), 1)
                rem_pct = round(max(0.0, 100.0 - used_pct), 1)
                win_min = int(prim.get("window_minutes") or 0)
                win_lbl = "30D" if win_min >= 40000 else ("WEEKLY" if win_min >= 9000 else f"{max(1, win_min // 60)}H")
                resets_at = prim.get("resets_at")
                reset_h = round(max(0.0, (float(resets_at) - now) / 3600.0), 1) if resets_at else None
                rst_iso = (
                    datetime.fromtimestamp(float(resets_at), tz=timezone.utc).isoformat()
                    if resets_at
                    else None
                )
                return [
                    {
                        "id": f"codex-{win_lbl.lower()}",
                        "provider": f"Codex · {win_lbl}",
                        "group": "Codex",
                        "window": win_lbl,
                        "configured": True,
                        "remaining_pct": rem_pct,
                        "used_pct": used_pct,
                        "reset_in_hours": reset_h,
                        "reset_time": rst_iso,
                    }
                ]
        return []

    def sample_local_ai_credits(self, now: float) -> tuple[list[dict], dict]:
        """Watches AI accounts (Antigravity, Codex, Claude, Kimi), records multi-account logins & live quotas."""
        raw_buckets: list[dict] = []

        # Sync all active CLI credentials into the multi-account vault
        vault_indexes: dict[str, dict] = {}
        for prov in PROVIDERS_ORDER:
            idx, is_new = sync_active_to_vault(prov, now)
            vault_indexes[prov] = idx
            if is_new:
                active_id = idx.get("active_id")
                self.logger.info("Recorded new %s login into account vault: %s", prov, active_id)

        # Query PhoneBoxAgent /api/quotas (covers Codex, Claude when logged in)
        pb_providers: dict[str, dict] = {}
        try:
            qdoc = http_json(f"{self.cfg.phonebox_url}/api/quotas", timeout=2.5)
            for p in (qdoc or {}).get("providers") or []:
                pid = str(p.get("id") or "").lower()
                if pid:
                    pb_providers[pid] = p
        except Exception:
            pass

        # 1. Antigravity / Gemini account check
        agy_idx = vault_indexes["antigravity"]
        agy_active_id = agy_idx.get("active_id")
        agy_active_meta = next((a for a in agy_idx["accounts"] if a.get("account_id") == agy_active_id), None)
        agy_token = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        agy_has_token = agy_token.is_file() and agy_token.stat().st_size > 0
        agy_path = Path(self.cfg.agy_bin)
        if not agy_path.is_file():
            found = shutil.which("agy")
            if found:
                agy_path = Path(found)

        agy_buckets: list[dict] = []
        agy_acct_changed = bool(agy_active_id and agy_active_id != self._last_agy_account_id)
        if agy_has_token or agy_path.is_file():
            if agy_path.is_file() and (agy_acct_changed or not self._cached_agy_buckets or (now - self._last_agy_poll) >= 180.0):
                try:
                    env = dict(os.environ)
                    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
                    env["BROWSER"] = "false"
                    raw = subprocess.check_output(
                        [str(agy_path), "-p", "/usage", "--output-format", "json", "--print-timeout", "15s"],
                        stdin=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        env=env,
                        timeout=18,
                    )
                    parsed = parse_agy_usage_json(raw, now=now)
                    if parsed:
                        self._cached_agy_buckets = parsed
                        self._last_agy_poll = now
                        self._last_agy_account_id = agy_active_id
                    elif not agy_has_token:
                        self._cached_agy_buckets = []
                except Exception as exc:
                    self.logger.warning("Local agy /usage poll failed: %s", exc)
            if agy_has_token or self._cached_agy_buckets:
                agy_buckets = list(self._cached_agy_buckets)
        else:
            self._cached_agy_buckets = []

        agy_connected = agy_has_token or bool(agy_buckets)
        if agy_connected and agy_active_id and agy_buckets:
            update_vault_account_quota(
                "antigravity",
                agy_active_id,
                agy_buckets[0].get("remaining_pct"),
                agy_buckets[0].get("reset_in_hours"),
                agy_buckets[0].get("reset_time"),
            )
        self._update_account(
            "antigravity",
            PROVIDER_NAMES["antigravity"],
            agy_connected,
            (agy_active_meta or {}).get("label") or ("OAuth Connected" if agy_connected else "Not logged in"),
            (agy_active_meta or {}).get("plan") or "Antigravity",
            agy_buckets,
            now,
            logged_accounts=list_vault_accounts("antigravity"),
        )
        if agy_connected:
            raw_buckets.extend(agy_buckets)

        # 2. Codex account check
        codex_idx = vault_indexes["codex"]
        codex_active_id = codex_idx.get("active_id")
        codex_file_ok, codex_email, codex_plan = self._read_codex_auth_info()
        pb_codex = pb_providers.get("codex")
        codex_connected = codex_file_ok or (pb_codex is not None and not pb_codex.get("error"))
        codex_buckets: list[dict] = []
        if codex_connected:
            if pb_codex and pb_codex.get("plan"):
                codex_plan = str(pb_codex["plan"])
            for lim in (pb_codex or {}).get("limits") or []:
                used_pct = round(max(0.0, min(100.0, float(lim.get("percent") or 0.0))), 1)
                rem_pct = round(max(0.0, 100.0 - used_pct), 1)
                lbl = str(lim.get("label") or "LIMIT").upper()
                resets_ms = lim.get("resetsAt")
                reset_h = round(max(0.0, (float(resets_ms) / 1000.0 - now) / 3600.0), 1) if resets_ms else None
                rst_iso = (
                    datetime.fromtimestamp(float(resets_ms) / 1000.0, tz=timezone.utc).isoformat()
                    if resets_ms
                    else None
                )
                codex_buckets.append(
                    {
                        "id": f"codex-{slugify(lbl)}",
                        "provider": f"Codex · {lbl}",
                        "group": "Codex",
                        "window": lbl,
                        "configured": True,
                        "remaining_pct": rem_pct,
                        "used_pct": used_pct,
                        "reset_in_hours": reset_h,
                        "reset_time": rst_iso,
                    }
                )
            if not codex_buckets:
                codex_buckets = self._read_codex_rollout_quota(now)
            if codex_active_id and codex_buckets:
                update_vault_account_quota(
                    "codex",
                    codex_active_id,
                    codex_buckets[0].get("remaining_pct"),
                    codex_buckets[0].get("reset_in_hours"),
                    codex_buckets[0].get("reset_time"),
                    plan=codex_plan,
                )
            raw_buckets.extend(codex_buckets)
        self._update_account(
            "codex",
            PROVIDER_NAMES["codex"],
            codex_connected,
            codex_email or "Codex Connected",
            codex_plan or "Codex",
            codex_buckets,
            now,
            logged_accounts=list_vault_accounts("codex"),
        )

        # 3. Claude account check
        claude_idx = vault_indexes["claude"]
        claude_active_id = claude_idx.get("active_id")
        claude_active_meta = next((a for a in claude_idx["accounts"] if a.get("account_id") == claude_active_id), None)
        claude_creds = [
            Path.home() / ".claude" / ".credentials.json",
            Path.home() / ".claude" / "credentials.json",
        ]
        claude_file_ok = any(p.is_file() and p.stat().st_size > 2 for p in claude_creds)
        pb_claude = pb_providers.get("claude")
        claude_connected = claude_file_ok or (pb_claude is not None and not pb_claude.get("error"))
        claude_buckets: list[dict] = []
        if claude_connected and pb_claude:
            for lim in pb_claude.get("limits") or []:
                used_pct = round(max(0.0, min(100.0, float(lim.get("percent") or 0.0))), 1)
                rem_pct = round(max(0.0, 100.0 - used_pct), 1)
                lbl = str(lim.get("label") or "LIMIT").upper()
                resets_ms = lim.get("resetsAt")
                reset_h = round(max(0.0, (float(resets_ms) / 1000.0 - now) / 3600.0), 1) if resets_ms else None
                rst_iso = (
                    datetime.fromtimestamp(float(resets_ms) / 1000.0, tz=timezone.utc).isoformat()
                    if resets_ms
                    else None
                )
                claude_buckets.append(
                    {
                        "id": f"claude-{slugify(lbl)}",
                        "provider": f"Claude · {lbl}",
                        "group": "Claude",
                        "window": lbl,
                        "configured": True,
                        "remaining_pct": rem_pct,
                        "used_pct": used_pct,
                        "reset_in_hours": reset_h,
                        "reset_time": rst_iso,
                    }
                )
            if claude_active_id and claude_buckets:
                update_vault_account_quota(
                    "claude",
                    claude_active_id,
                    claude_buckets[0].get("remaining_pct"),
                    claude_buckets[0].get("reset_in_hours"),
                    claude_buckets[0].get("reset_time"),
                    plan=str((pb_claude or {}).get("plan") or ""),
                )
            raw_buckets.extend(claude_buckets)
        self._update_account(
            "claude",
            PROVIDER_NAMES["claude"],
            claude_connected,
            (claude_active_meta or {}).get("label") or ("Claude Connected" if claude_connected else "Not logged in"),
            str((pb_claude or {}).get("plan") or (claude_active_meta or {}).get("plan") or ""),
            claude_buckets,
            now,
            logged_accounts=list_vault_accounts("claude"),
        )

        # 4. Kimi account check (supports refreshing live usage for EVERY saved Kimi account in vault!)
        kimi_idx = vault_indexes["kimi"]
        kimi_active_id = kimi_idx.get("active_id")
        kimi_active_meta = next((a for a in kimi_idx["accounts"] if a.get("account_id") == kimi_active_id), None)
        kimi_connected = bool(kimi_active_id)
        kimi_buckets: list[dict] = []
        for acc in kimi_idx["accounts"]:
            aid = str(acc.get("account_id") or "")
            cred_rel = str(acc.get("cred_rel") or "")
            cred_file = VAULT_ROOT / "kimi" / cred_rel
            if not cred_file.is_file():
                continue
            try:
                tok = str(json.loads(cred_file.read_text(encoding="utf-8")).get("access_token") or "")
            except Exception:
                tok = ""
            b_list = fetch_kimi_usage(tok, now=now)
            if b_list:
                self._cached_kimi_buckets[aid] = b_list
                update_vault_account_quota(
                    "kimi",
                    aid,
                    b_list[0].get("remaining_pct"),
                    b_list[0].get("reset_in_hours"),
                    b_list[0].get("reset_time"),
                    buckets=b_list,
                )
            else:
                b_list = list(self._cached_kimi_buckets.get(aid) or acc.get("buckets") or [])
                if not b_list and acc.get("remaining_pct") is not None:
                    rem_v = float(acc["remaining_pct"])
                    b_list = [
                        {
                            "id": "kimi-5h",
                            "provider": "Kimi · 5H",
                            "group": "Kimi",
                            "window": "5H",
                            "configured": True,
                            "remaining_pct": rem_v,
                            "used_pct": round(max(0.0, 100.0 - rem_v), 1),
                            "reset_in_hours": acc.get("reset_in_hours"),
                            "reset_time": acc.get("reset_time"),
                        }
                    ]
            if aid == kimi_active_id and b_list:
                kimi_buckets = b_list
        if kimi_connected and kimi_buckets:
            raw_buckets.extend(kimi_buckets)
        self._update_account(
            "kimi",
            PROVIDER_NAMES["kimi"],
            kimi_connected,
            (kimi_active_meta or {}).get("label") or ("Kimi Connected" if kimi_connected else "Not logged in"),
            (kimi_active_meta or {}).get("plan") or "kimi-code",
            kimi_buckets,
            now,
            logged_accounts=list_vault_accounts("kimi"),
        )

        quotas_out: list[dict] = []
        for b in raw_buckets:
            key = b["id"]
            used = float(b["used_pct"])
            hist = self.quota_samples.setdefault(key, [])
            hist.append((now, used))
            if len(hist) > 120:
                del hist[:-120]
            fc = compute_burn_rate(hist, reset_in_hours=b.get("reset_in_hours"))
            quotas_out.append(
                {
                    **b,
                    "burn_pct_per_hr": fc.pct_per_hour,
                    "hours_to_empty": fc.hours_to_exhaustion,
                    "exhausts_before_reset": fc.exhausts_before_reset,
                    "series": [round(u, 1) for _, u in hist[-24:]],
                }
            )

        # Count local conversations & active skills on this server
        conv_dir = Path.home() / ".gemini" / "antigravity-cli" / "conversations"
        skills_dir = Path.home() / ".gemini" / "config" / "skills"
        local_stats = {
            "conversations_count": len(list(conv_dir.glob("*"))) if conv_dir.is_dir() else 0,
            "installed_skills": len([d for d in skills_dir.iterdir() if d.is_dir()]) if skills_dir.is_dir() else 0,
        }
        return quotas_out, local_stats

    def sample_local_endpoints(self) -> list[dict]:
        results: list[dict] = []
        for name, url in self.cfg.monitored_urls:
            # Keep strictly local/server endpoints (skip githubstatus)
            if "githubstatus.com" in url:
                continue
            t0 = time.perf_counter()
            up = False
            code = 0
            reason = None
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ARGES-Server-Monitor/2.0"})
                with urllib.request.urlopen(req, timeout=6.0) as resp:
                    code = resp.status
                    up = 200 <= code < 400
            except urllib.error.HTTPError as he:
                code = he.code
                reason = f"HTTP {code}"
            except Exception as exc:
                reason = str(exc)[:60]
            ms = int(round((time.perf_counter() - t0) * 1000))
            hist = self.site_latencies.setdefault(name, [])
            hist.append(ms if up else 0)
            if len(hist) > 30:
                del hist[:-30]
            results.append(
                {
                    "name": name,
                    "url": url,
                    "up": up,
                    "status": code,
                    "latency_ms": ms if up else 0,
                    "reason": reason,
                    "history_ms": list(hist),
                }
            )
        return results

    def sample_phone_battery(self) -> Optional[dict]:
        """Reads attached Android phone battery level and charging source via ADB."""
        adb_bin = shutil.which("adb")
        if not adb_bin:
            return None
        try:
            out = subprocess.check_output(
                [adb_bin, "shell", "dumpsys", "battery"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            vals: dict[str, str] = {}
            for line in out.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    vals[k.strip().lower()] = v.strip()
            if "level" not in vals:
                return None
            level = int(vals["level"])
            ac = vals.get("ac powered") == "true"
            usb = vals.get("usb powered") == "true"
            wl = vals.get("wireless powered") == "true"
            charging = ac or usb or wl or vals.get("status") == "2"
            source = "AC" if ac else ("USB" if usb else ("WIRELESS" if wl else "BATTERY"))
            temp_c = round(int(vals["temperature"]) / 10.0, 1) if vals.get("temperature", "").isdigit() else None
            return {"level": level, "charging": charging, "source": source, "temp_c": temp_c}
        except Exception:
            return None

    def _calc_dl_speed(self, key: str, size_bytes: int, now: float) -> float:
        prev = self._dl_prev.get(key)
        self._dl_prev[key] = (now, size_bytes)
        if prev is None:
            return 0.0
        dt = max(0.5, now - prev[0])
        delta = max(0, size_bytes - prev[1])
        return round(delta / (1024 * 1024) / dt, 2)

    def _resolve_proc_dest(self, pid: int, cmd: str, default_dir: str = "") -> str:
        """Determines where a download process is writing its file on disk."""
        try:
            args = shlex.split(cmd)
        except Exception:
            args = cmd.split()

        for i, tok in enumerate(args):
            if tok in ("-o", "-O", "--output", "-P", "--directory-prefix", "--dest", "-d") and i + 1 < len(args):
                val = args[i + 1].strip()
                if val and val != "-":
                    return val
            for pref in ("--output=", "--directory-prefix=", "--dest="):
                if tok.startswith(pref):
                    return tok[len(pref) :]

        # Inspect open non-dev write/append FDs if readable
        fd_dir = Path(f"/proc/{pid}/fd")
        if fd_dir.is_dir():
            try:
                for fd in sorted(fd_dir.iterdir()):
                    if fd.name in ("0", "1", "2"):
                        continue
                    target = os.readlink(fd)
                    if target.startswith("/") and not target.startswith(("/dev/", "/proc/", "/sys/", "/usr/lib/", "/lib/")):
                        return target
            except Exception:
                pass

        cwd_link = Path(f"/proc/{pid}/cwd")
        if cwd_link.exists():
            try:
                return os.readlink(cwd_link)
            except Exception:
                pass

        return default_dir or "/tmp"

    def sample_active_downloads(
        self,
        now: float,
        all_procs: Optional[list[dict]] = None,
        home: Optional[Path] = None,
    ) -> list[dict]:
        """Detects active file/model/package downloads on the server with destination path and live speed."""
        h = home or Path.home()
        items: list[dict] = []
        seen_keys: set[str] = set()

        # Check if an ollama pull cmdline is running so partial blobs get the exact model name
        ollama_pull_target = ""
        for proc in all_procs or []:
            if str(proc.get("name") or "").lower() == "ollama" and " pull " in str(proc.get("cmdline") or "").lower():
                parts = str(proc.get("cmdline") or "").split()
                ollama_pull_target = parts[-1] if parts else ""
                break

        # 1. HuggingFace incomplete blobs
        hf_hub = h / ".cache" / "huggingface" / "hub"
        if hf_hub.is_dir():
            for p in hf_hub.rglob("*.incomplete"):
                if not p.is_file():
                    continue
                try:
                    sz = p.stat().st_size
                except Exception:
                    continue
                model_dir = next((par.name for par in p.parents if par.name.startswith("models--")), "HuggingFace")
                clean_name = model_dir.replace("models--", "").replace("--", "/")
                key = f"hf:{p}"
                seen_keys.add(key)
                items.append(
                    {
                        "id": key,
                        "kind": "HF Model",
                        "name": clean_name,
                        "dest": str(p.parent.parent),
                        "size_mb": round(sz / (1024 * 1024), 1),
                        "speed_mbps": self._calc_dl_speed(key, sz, now),
                        "status": "DOWNLOADING",
                    }
                )

        # 2. Ollama partial blobs (~/.ollama/models/blobs & /usr/share/ollama/.ollama/models/blobs)
        oll_dirs = [h / ".ollama" / "models" / "blobs", Path("/usr/share/ollama/.ollama/models/blobs")]
        for od in oll_dirs:
            if not od.is_dir():
                continue
            for p in od.glob("*-partial*"):
                if not p.is_file():
                    continue
                try:
                    sz = p.stat().st_size
                except Exception:
                    continue
                key = f"ollama:{p}"
                seen_keys.add(key)
                lbl = f"Ollama: {ollama_pull_target}" if ollama_pull_target else f"Ollama · {p.name[:24]}"
                items.append(
                    {
                        "id": key,
                        "kind": "Ollama",
                        "name": lbl,
                        "dest": str(p),
                        "size_mb": round(sz / (1024 * 1024), 1),
                        "speed_mbps": self._calc_dl_speed(key, sz, now),
                        "status": "PULLING",
                    }
                )

        # 3. Partial download files modified recently in Downloads / /tmp
        for droot in (h / "Downloads", Path("/tmp")):
            if not droot.is_dir():
                continue
            for pat in ("*.part", "*.crdownload", "*.download"):
                for p in droot.glob(pat):
                    if not p.is_file():
                        continue
                    try:
                        st = p.stat()
                        if now - st.st_mtime > 120.0:
                            continue
                        sz = st.st_size
                    except Exception:
                        continue
                    key = f"file:{p}"
                    seen_keys.add(key)
                    items.append(
                        {
                            "id": key,
                            "kind": "File",
                            "name": p.name,
                            "dest": str(p),
                            "size_mb": round(sz / (1024 * 1024), 1),
                            "speed_mbps": self._calc_dl_speed(key, sz, now),
                            "status": "DOWNLOADING",
                        }
                    )

        # 4. Active download CLI processes (excluding short watcher/Kimi probes)
        dl_tools = {"wget", "curl", "aria2c", "axel", "yt-dlp", "pip", "pip3", "uv", "npm", "pnpm", "yarn", "apt", "apt-get", "hf", "huggingface-cli"}
        for proc in all_procs or []:
            comm = str(proc.get("name") or "").lower()
            cmd = str(proc.get("cmdline") or "")
            cmd_l = cmd.lower()
            if "api.kimi.ai" in cmd_l or "127.0.0.1:8765" in cmd_l or "127.0.0.1:11434" in cmd_l:
                continue
            is_dl = False
            kind = "Download"
            if comm in dl_tools:
                if comm in ("pip", "pip3", "uv", "npm", "pnpm", "yarn", "apt", "apt-get"):
                    is_dl = any(w in cmd_l for w in (" install", " download", " sync", " upgrade"))
                    kind = "Package"
                else:
                    is_dl = True
                    kind = comm.upper()
            elif comm == "ollama" and " pull " in cmd_l:
                if any(it.get("kind") == "Ollama" for it in items):
                    continue
                is_dl = True
                kind = "Ollama"
            elif comm == "git" and any(w in cmd_l for w in (" clone", " fetch", " pull")):
                is_dl = True
                kind = "Git"
            elif comm == "docker" and " pull " in cmd_l:
                is_dl = True
                kind = "Docker"

            if not is_dl:
                continue
            pid = int(proc.get("pid") or 0)
            key = f"proc:{pid}:{comm}"
            seen_keys.add(key)

            # Extract readable target (last URL/package token)
            tokens = [t for t in cmd.split() if not t.startswith("-") and t != comm]
            target_lbl = tokens[-1] if tokens else comm
            if "/" in target_lbl and "://" in target_lbl:
                target_lbl = target_lbl.rstrip("/").split("/")[-1] or target_lbl
            target_lbl = target_lbl[:42]
            dest_path = self._resolve_proc_dest(pid, cmd, default_dir=str(h))

            io_bytes = 0
            io_path = Path(f"/proc/{pid}/io")
            if io_path.is_file():
                try:
                    for line in io_path.read_text().splitlines():
                        if line.startswith("write_bytes:"):
                            io_bytes = int(line.split(":", 1)[1].strip())
                            break
                except Exception:
                    io_bytes = 0

            items.append(
                {
                    "id": key,
                    "kind": kind,
                    "name": f"{kind}: {target_lbl}",
                    "dest": dest_path,
                    "size_mb": round(io_bytes / (1024 * 1024), 1),
                    "speed_mbps": self._calc_dl_speed(key, io_bytes, now) if io_bytes else 0.0,
                    "status": "ACTIVE",
                }
            )

        # Prune stale speed trackers
        for stale in [k for k in self._dl_prev if k not in seen_keys]:
            del self._dl_prev[stale]

        return items[:6]

    def sample_local_models(self) -> dict:
        """Checks downloaded local LLM (Ollama) and image-gen (HuggingFace LCM) status."""
        ollama_up = False
        ollama_models: list[dict] = []
        ollama_running: list[str] = []
        try:
            tags = http_json("http://127.0.0.1:11434/api/tags", timeout=1.5)
            ollama_up = True
            seen_digests: set[str] = set()
            for m in tags.get("models") or []:
                dig = str(m.get("digest") or m.get("name") or "")
                if dig in seen_digests:
                    continue
                seen_digests.add(dig)
                size_gb = round(float(m.get("size") or 0) / (1024 ** 3), 2)
                ollama_models.append({"name": m.get("name"), "size_gb": size_gb})
            ps = http_json("http://127.0.0.1:11434/api/ps", timeout=1.5)
            ollama_running = [str(m.get("name")) for m in (ps.get("models") or []) if m.get("name")]
        except Exception:
            pass

        hf_hub = Path.home() / ".cache" / "huggingface" / "hub"
        lcm_dir = hf_hub / "models--SimianLuo--LCM_Dreamshaper_v7"
        lcm_ready = False
        lcm_size_gb = 0.0
        incomplete_count = 0
        if lcm_dir.is_dir():
            snaps = list((lcm_dir / "snapshots").glob("*"))
            if snaps:
                snap0 = snaps[0]
                has_unet = (snap0 / "unet" / "diffusion_pytorch_model.safetensors").exists()
                has_vae = (snap0 / "vae" / "diffusion_pytorch_model.safetensors").exists()
                has_txt = (snap0 / "text_encoder" / "model.safetensors").exists()
                lcm_ready = has_unet and has_vae and has_txt
            blobs = hf_hub / "blobs"
            if blobs.is_dir():
                total_b = 0
                for p in blobs.rglob("*"):
                    if p.is_file():
                        if p.name.endswith(".incomplete"):
                            incomplete_count += 1
                        else:
                            total_b += p.stat().st_size
                lcm_size_gb = round(total_b / (1024 ** 3), 2)

        outputs_dir = Path.home() / "local-ai" / "outputs"
        img_count = len(list(outputs_dir.glob("*.png"))) if outputs_dir.is_dir() else 0

        return {
            "ollama_up": ollama_up,
            "ollama_models": ollama_models,
            "ollama_running": ollama_running,
            "image_model": {
                "name": "LCM DreamShaper v7",
                "ready": lcm_ready and incomplete_count == 0,
                "downloading": incomplete_count > 0,
                "size_gb": lcm_size_gb,
                "outputs_count": img_count,
            },
        }

    def collect_fast(self, slow_cache: Optional[dict] = None) -> dict:
        """Sub-20ms 1-second real-time system, process, and download sampler."""
        now = time.time()
        cpu_pct, cpu_cores = self.sample_cpu()
        mem = self.sample_memory()
        therm = self.sample_thermals_and_gpu()
        disks = self.sample_disks()
        net = self.sample_network(now)
        top_procs, ai_procs, all_procs = self.sample_processes()
        active_downloads = self.sample_active_downloads(now, all_procs=all_procs)

        ts_label = datetime.fromtimestamp(now).strftime("%H:%M:%S")
        self._push_hist("labels", ts_label)
        self._push_hist("cpu", cpu_pct)
        self._push_hist("ram", mem["ram_pct"])
        self._push_hist("temp", therm["cpu_temp_c"] or 0.0)
        self._push_hist("gpu_clock", therm["gpu"]["clock_mhz"] or 0)
        self._push_hist("net_rx_kbps", net["rx_kbps"])
        self._push_hist("net_tx_kbps", net["tx_kbps"])

        uptime_sec = float(Path("/proc/uptime").read_text().split()[0])
        sc = slow_cache or {}

        return {
            "ts": now,
            "host": socket.gethostname(),
            "uptime_sec": int(uptime_sec),
            "uptime_hours": round(uptime_sec / 3600.0, 1),
            "agent_up": sc.get("agent_up", True),
            "phone_connected": sc.get("phone_connected", True),
            "phone_via": sc.get("phone_via", "USB"),
            "phone_battery": sc.get("phone_battery"),
            "cpu_pct": cpu_pct,
            "cpu_cores": cpu_cores,
            **mem,
            "cpu_temp_c": therm["cpu_temp_c"],
            "thermal_zones": therm["zones"],
            "gpu_temp_c": None,
            "gpu": therm["gpu"],
            "disks": disks,
            "network": net,
            "top_processes": top_procs,
            "ai_processes": ai_procs,
            "ai_local_stats": sc.get("ai_local_stats", {"conversations_count": 0, "installed_skills": 48}),
            "local_models": sc.get("local_models", {}),
            "active_downloads": active_downloads,
            "accounts": sc.get("accounts") or [self.accounts[k] for k in PROVIDERS_ORDER if k in self.accounts],
            "quotas": sc.get("quotas", []),
            "local_projects": sc.get("local_projects", []),
            "sites": sc.get("sites", []),
            "history": self.history,
        }

    def collect(self) -> dict:
        now = time.time()
        cpu_pct, cpu_cores = self.sample_cpu()
        mem = self.sample_memory()
        therm = self.sample_thermals_and_gpu()
        disks = self.sample_disks()
        net = self.sample_network(now)
        top_procs, ai_procs, all_procs = self.sample_processes()

        info = None
        agent_up = False
        try:
            info = http_json(f"{self.cfg.phonebox_url}/api/info", timeout=3.0)
            agent_up = info is not None
        except Exception:
            agent_up = False

        quotas, ai_local_stats = self.sample_local_ai_credits(now)
        local_models = self.sample_local_models()
        active_downloads = self.sample_active_downloads(now, all_procs=all_procs)
        phone_battery = self.sample_phone_battery()
        local_projects = scan_local_projects(self.cfg.project_roots, active_procs=all_procs)
        sites = self.sample_local_endpoints()

        ts_label = datetime.fromtimestamp(now).strftime("%H:%M:%S")
        self._push_hist("labels", ts_label)
        self._push_hist("cpu", cpu_pct)
        self._push_hist("ram", mem["ram_pct"])
        self._push_hist("temp", therm["cpu_temp_c"] or 0.0)
        self._push_hist("gpu_clock", therm["gpu"]["clock_mhz"] or 0)
        self._push_hist("net_rx_kbps", net["rx_kbps"])
        self._push_hist("net_tx_kbps", net["tx_kbps"])

        uptime_sec = float(Path("/proc/uptime").read_text().split()[0])

        return {
            "ts": now,
            "host": socket.gethostname(),
            "uptime_sec": int(uptime_sec),
            "uptime_hours": round(uptime_sec / 3600.0, 1),
            "agent_up": agent_up,
            "phone_connected": bool((info or {}).get("connected")),
            "phone_via": (info or {}).get("via"),
            "phone_battery": phone_battery,
            "cpu_pct": cpu_pct,
            "cpu_cores": cpu_cores,
            **mem,
            "cpu_temp_c": therm["cpu_temp_c"],
            "thermal_zones": therm["zones"],
            "gpu_temp_c": None,
            "gpu": therm["gpu"],
            "disks": disks,
            "network": net,
            "top_processes": top_procs,
            "ai_processes": ai_procs,
            "ai_local_stats": ai_local_stats,
            "local_models": local_models,
            "active_downloads": active_downloads,
            "accounts": [self.accounts[k] for k in PROVIDERS_ORDER if k in self.accounts],
            "quotas": quotas,
            "local_projects": local_projects,
            "sites": sites,
            "history": self.history,
        }

    def _push_hist(self, key: str, value) -> None:
        arr = self.history[key]
        arr.append(value)
        if len(arr) > self.cfg.history_points:
            del arr[: -self.cfg.history_points]


# ---------------------------------------------------------------------------
# Simulations & Daemon Loop
# ---------------------------------------------------------------------------

def apply_simulation(snap: dict, mode: str, evaluator: MetricEvaluator) -> dict:
    mode = mode.lower().strip()
    if mode == "cpu":
        snap["cpu_pct"] = 96.4
        snap["cpu_cores"] = [98.0, 95.5, 97.2, 94.1, 96.8, 95.0, 97.5, 97.1]
        snap["top_processes"] = [{"name": "stress-ng-sim", "cpu_pct": 94.2, "mem_pct": 4.0, "count": 8, "max_etimes": 320}] + snap.get("top_processes", [])
        evaluator._cpu_high_since = float(snap["ts"]) - (evaluator.cfg.cpu_sustained_sec + 15)
    elif mode == "disk":
        snap["disks"] = [{"mount": "/", "used_pct": 92.4, "used_gb": 215.3, "free_gb": 17.7, "total_gb": 233.0}]
    elif mode == "site":
        snap["sites"] = [
            {"name": "Local-Server-API", "url": "http://127.0.0.1:59999/health", "up": False, "status": 0, "latency_ms": 0, "reason": "Connection refused", "history_ms": [4, 3, 4, 0, 0]}
        ] + snap.get("sites", [])
    elif mode == "recover":
        evaluator._cpu_high_since = None
    return snap


def setup_logger(cfg: WatcherConfig) -> logging.Logger:
    log_path = Path(cfg.log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("phonebox_watcher")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = RotatingFileHandler(log_path, maxBytes=cfg.log_max_bytes, backupCount=cfg.log_backup_count, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def load_saved_state(path: Path) -> dict:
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


def _strip_wrapper_tags(text: str) -> str:
    txt = text.strip()
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", txt, re.DOTALL)
    if m:
        txt = m.group(1).strip()
    txt = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", txt, flags=re.DOTALL).strip()
    return txt


def _chunk_messages_for_push(sid: str, msgs: list[dict], max_chunk_bytes: int = 44000) -> dict[str, dict]:
    """Splits a full conversation into <=44 KB chunks so PhoneBox's 64 KB /api/push cap never truncates chats."""
    short = hashlib.sha1(sid.encode("utf-8")).hexdigest()[:10]
    expanded: list[dict] = []
    for m in msgs:
        txt = str(m.get("text") or "")
        if len(txt.encode("utf-8")) <= 36000:
            expanded.append(m)
        else:
            # Split an unusually huge single message across consecutive bubbles
            step = 24000
            for i in range(0, len(txt), step):
                part = txt[i : i + step]
                expanded.append({"role": m.get("role", "assistant"), "model": m.get("model", "AI"), "text": part})

    chunks: dict[str, dict] = {}
    cur: list[dict] = []
    cur_bytes = 64
    idx = 0
    for m in expanded:
        mb = len(json.dumps(m, ensure_ascii=False).encode("utf-8")) + 2
        if cur and cur_bytes + mb > max_chunk_bytes:
            key = f"pb_c_{short}_{idx}"
            chunks[key] = {"id": sid, "part": idx, "messages": cur}
            idx += 1
            cur = [m]
            cur_bytes = 64 + mb
        else:
            cur.append(m)
            cur_bytes += mb
    if cur:
        key = f"pb_c_{short}_{idx}"
        chunks[key] = {"id": sid, "part": idx, "messages": cur}
    return chunks


def collect_local_chats(max_sessions: int = 8) -> dict:
    """Reads FULL Codex and Antigravity transcripts and chunks them for PhoneBox push storage."""
    sessions: list[dict] = []
    chunk_payloads: dict[str, dict] = {}

    # 1. Codex sessions (~/.codex/sessions/**/rollout-*.jsonl)
    codex_root = Path.home() / ".codex" / "sessions"
    if codex_root.is_dir():
        codex_files = sorted(codex_root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in codex_files[:max_sessions]:
            sid = f"codex:{p.name}"
            msgs: list[dict] = []
            cwd_name = "codex"
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if not line.strip():
                        continue
                    d = json.loads(line)
                    t = d.get("type")
                    pl = d.get("payload") or {}
                    if t == "session_meta" and pl.get("cwd"):
                        cwd_name = Path(str(pl["cwd"])).name or "codex"
                    elif t == "response_item" and pl.get("type") == "message":
                        role = pl.get("role")
                        if role not in ("user", "assistant"):
                            continue
                        parts = [c.get("text", "") for c in (pl.get("content") or []) if isinstance(c, dict)]
                        txt = "".join(parts).strip()
                        if not txt or "<permissions instructions>" in txt or "<environment_context>" in txt or "<turn_aborted>" in txt:
                            continue
                        msgs.append({"role": role, "model": "Codex", "text": txt})
            except Exception:
                continue
            if msgs:
                first_user = next((m["text"] for m in msgs if m["role"] == "user"), cwd_name)
                title = first_user.splitlines()[0][:64]
                ch = _chunk_messages_for_push(sid, msgs)
                chunk_payloads.update(ch)
                sessions.append(
                    {
                        "id": sid,
                        "tool": "codex",
                        "name": cwd_name,
                        "title": title,
                        "status": "ready",
                        "msg_count": len(msgs),
                        "chunk_keys": list(ch.keys()),
                        "mtime": p.stat().st_mtime,
                    }
                )

    # 2. Antigravity sessions (~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl)
    agy_root = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    if agy_root.is_dir():
        agy_files = sorted(
            agy_root.glob("*/.system_generated/logs/transcript.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in agy_files[:max_sessions]:
            brain_id = p.parents[2].name
            sid = f"antigravity:{brain_id}"
            msgs = []
            last_model = "Antigravity"
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if not line.strip():
                        continue
                    d = json.loads(line)
                    dt = d.get("type")
                    if dt == "USER_INPUT":
                        txt = _strip_wrapper_tags(str(d.get("content") or ""))
                        if txt:
                            msgs.append({"role": "user", "model": "You", "text": txt})
                    elif dt == "PLANNER_RESPONSE":
                        txt = str(d.get("content") or "").strip()
                        if d.get("model"):
                            last_model = str(d["model"])
                        if txt:
                            msgs.append({"role": "assistant", "model": last_model, "text": txt})
            except Exception:
                continue
            if msgs:
                first_user = next((m["text"] for m in msgs if m["role"] == "user"), brain_id[:8])
                title = first_user.splitlines()[0][:64]
                ch = _chunk_messages_for_push(sid, msgs)
                chunk_payloads.update(ch)
                sessions.append(
                    {
                        "id": sid,
                        "tool": "antigravity",
                        "name": f"agy-{brain_id[:6]}",
                        "title": title,
                        "status": "ready",
                        "msg_count": len(msgs),
                        "chunk_keys": list(ch.keys()),
                        "mtime": p.stat().st_mtime,
                    }
                )

    sessions.sort(key=lambda s: s.get("mtime", 0), reverse=True)
    return {"sessions": sessions[:max_sessions], "chunks": chunk_payloads, "at": int(time.time() * 1000)}


def push_dashboard_telemetry(cfg: WatcherConfig, snap: dict, active_alerts: dict, logger: logging.Logger) -> None:
    if not snap.get("agent_up"):
        return
    alerts_list = [
        {"key": k, "title": v["title"], "summary": v["summary"], "severity": v["severity"]}
        for k, v in active_alerts.items()
    ]
    banner_payload = {
        "value": f"{len(alerts_list)} ACTIVE ALERT(S)" if alerts_list else "ALL SYSTEMS NOMINAL",
        "level": "error" if any(a["severity"] == "error" for a in alerts_list) else ("warn" if alerts_list else "ok"),
        "count": len(alerts_list),
        "alerts": alerts_list,
        "at": int(snap["ts"] * 1000),
    }
    try:
        http_json(f"{cfg.phonebox_url}/api/push/pb_alerts", method="POST", payload=banner_payload, timeout=3.0)
        http_json(f"{cfg.phonebox_url}/api/push/pb_telemetry", method="POST", payload=snap, timeout=4.0)
        chats_bundle = collect_local_chats()
        for chunk_key, chunk_data in (chats_bundle.get("chunks") or {}).items():
            http_json(f"{cfg.phonebox_url}/api/push/{chunk_key}", method="POST", payload=chunk_data, timeout=4.0)
        index_payload = {"sessions": chats_bundle.get("sessions", []), "at": chats_bundle.get("at")}
        http_json(f"{cfg.phonebox_url}/api/push/pb_chats", method="POST", payload=index_payload, timeout=4.0)
    except Exception as exc:
        logger.warning("Telemetry push to PhoneBox failed: %s", exc)


class QuotaResetNotifier:
    """Sends a Gmail SMTP + phone banner notification whenever an AI credit limit resets to usable."""

    def __init__(
        self,
        send_email_fn: Callable[..., object],
        push_phone_fn: Callable[[str, str, str], None],
        initial_state: Optional[dict] = None,
        email_budget: Optional[DailyEmailBudget] = None,
    ):
        self.send_email_fn = send_email_fn
        self.push_phone_fn = push_phone_fn
        self.email_budget = email_budget
        self.seen: dict[str, dict] = dict(initial_state or {})

    def process(self, snap: dict, now: Optional[float] = None) -> list[str]:
        ts = float(now if now is not None else snap.get("ts") or time.time())
        notified: list[str] = []
        for q in snap.get("quotas") or []:
            bid = str(q.get("id") or slugify(str(q.get("provider") or "ai")))
            provider = str(q.get("provider") or bid)
            rem = q.get("remaining_pct")
            if rem is None:
                continue
            rem_f = float(rem)
            rst = str(q.get("reset_time") or "")
            prev = self.seen.get(bid)
            if prev is not None:
                prev_rem = float(prev.get("remaining_pct", rem_f))
                prev_rst = str(prev.get("reset_time") or "")
                last_notified = float(prev.get("notified_at") or 0.0)
                jumped_up = (rem_f - prev_rem) >= 15.0 and rem_f >= 80.0
                recovered_low = prev_rem < 25.0 and rem_f >= 80.0
                window_rolled = bool(rst and prev_rst and rst != prev_rst and prev_rem < 95.0 and rem_f >= 90.0)
                if (jumped_up or recovered_low or window_rolled) and (ts - last_notified) >= 300.0:
                    subj = f"[AI LIMIT RESET] {provider} Ready ({rem_f:.1f}% left) — {socket.gethostname()}"
                    summary = f"{provider} credits reset from {prev_rem:.1f}% to {rem_f:.1f}% and are ready to use."
                    should_email = True
                    if self.email_budget is not None:
                        should_email = self.email_budget.try_claim_important(
                            event_key=f"reset:{bid}",
                            title=f"{provider} Credits Reset & Ready",
                            summary=summary,
                            severity="ok",
                            now=ts,
                        )
                    if should_email:
                        try:
                            self.send_email_fn(
                                subj,
                                summary,
                                "ok",
                                {
                                    "tag": "RESET READY",
                                    "title": f"{provider} Credits Reset & Ready",
                                    "summary": summary,
                                    "ts": ts,
                                    "snap": snap,
                                },
                            )
                        except TypeError:
                            self.send_email_fn(subj, summary, "ok")
                    self.push_phone_fn(f"{provider} Credits Reset", f"Ready to use ({rem_f:.1f}% left)", "ok")
                    prev["notified_at"] = ts
                    notified.append(bid)
            self.seen[bid] = {
                "remaining_pct": rem_f,
                "reset_time": rst,
                "notified_at": float((prev or {}).get("notified_at") or 0.0),
            }
        return notified


def main() -> int:
    parser = argparse.ArgumentParser(description="ARGES Server Health Watcher & Visual Email Alerter")
    parser.add_argument("--env", default=str(Path(__file__).resolve().parent / ".env"), help="Path to .env file")
    parser.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    parser.add_argument(
        "--simulate",
        choices=["cpu", "disk", "site", "recover", "test-email", "daily-summary"],
        help="Simulate a failure or send a visual test/summary email",
    )
    args = parser.parse_args()

    cfg = config_from_env(Path(args.env))
    logger = setup_logger(cfg)
    state_path = Path(cfg.state_file)
    saved = load_saved_state(state_path)

    collector = SystemCollector(cfg, logger, saved_accounts=saved.get("accounts"))
    if isinstance(saved.get("history"), dict):
        for k in collector.history:
            if isinstance(saved["history"].get(k), list):
                collector.history[k] = saved["history"][k][-cfg.history_points :]

    evaluator = MetricEvaluator(cfg)
    email_budget = DailyEmailBudget(
        max_important=cfg.daily_max_important_emails,
        max_summary=cfg.daily_max_summary_emails,
        summary_hour=cfg.daily_summary_hour,
        tz_name=cfg.alert_tz,
        initial_state=saved.get("email_budget"),
    )
    email_fn = lambda subj, body, lvl, meta=None: send_gmail_smtp(cfg, subj, body, lvl, logger, meta)
    manager = AlertManager(
        cooldown_sec=cfg.alert_cooldown_sec,
        send_email_fn=email_fn,
        push_phone_fn=lambda title, txt, lvl: push_phone_notification(cfg, title, txt, lvl, logger),
        initial_state=saved.get("alerts"),
        email_budget=email_budget,
    )
    reset_notifier = QuotaResetNotifier(
        send_email_fn=email_fn,
        push_phone_fn=lambda title, txt, lvl: push_phone_notification(cfg, title, txt, lvl, logger),
        initial_state=saved.get("quota_resets"),
        email_budget=email_budget,
    )

    if args.simulate == "daily-summary":
        snap = collector.collect()
        ok_mail = email_budget.maybe_send_summary(
            send_email_fn=email_fn,
            snap=snap,
            active_alerts=manager.active,
            now=snap["ts"],
            host=socket.gethostname(),
            force=True,
        )
        return 0 if ok_mail else 1

    if args.simulate == "test-email":
        snap = collector.collect()
        ok_mail = send_gmail_smtp(
            cfg,
            f"[LIVE TELEMETRY] {cfg.alert_from_name} — {socket.gethostname()}",
            "Visual HTML telemetry report & Liquid Glass desk monitor active.",
            "ok",
            logger,
            {
                "tag": "TEST",
                "title": "Liquid Glass Desk Monitor & Visual Alerts Online",
                "summary": "All 4 sections (System Usage, Server AI Credits, Local Server Projects, Digital Clock) are streaming live.",
                "ts": snap["ts"],
                "snap": snap,
            },
        )
        ok_phone = push_phone_notification(cfg, "Liquid Glass UI Live", "Visual Email + 4 Sections Active", "ok", logger)
        return 0 if (ok_mail and ok_phone) else 1

    logger.info("Watcher started (fast=1s, slow=%ds, target=%s)", cfg.poll_interval_sec, cfg.phonebox_url)

    if args.once or args.simulate:
        snap = collector.collect()
        if args.simulate:
            logger.info("Applying simulation mode: %s", args.simulate)
            snap = apply_simulation(snap, args.simulate, evaluator)
        issues = evaluator.evaluate(snap)
        manager.process(issues, now=snap["ts"], snap=snap)
        reset_notifier.process(snap, now=snap["ts"])
        email_budget.maybe_send_summary(
            send_email_fn=email_fn,
            snap=snap,
            active_alerts=manager.active,
            now=snap["ts"],
            host=socket.gethostname(),
        )
        push_dashboard_telemetry(cfg, snap, manager.active, logger)
        save_state(
            state_path,
            {
                "alerts": manager.export_state(),
                "email_budget": email_budget.export_state(),
                "history": collector.history,
                "accounts": collector.accounts,
                "quota_resets": reset_notifier.seen,
                "updated_at": snap["ts"],
            },
        )
        return 0

    # Dual-tier real-time telemetry:
    # - Slow background thread (30s, or instant wake on .resync_ai): AI quotas, projects, endpoints, chats, alerts
    # - Fast main loop (1.0s): CPU, per-core, RAM, Temp, iGPU, Network KB/s, Top Processes, Live Downloads
    resync_marker = state_path.parent / ".resync_ai"
    slow_lock = threading.Lock()
    slow_wake = threading.Event()
    slow_cache: dict = {}

    def _run_slow_cycle() -> None:
        nonlocal slow_cache
        try:
            snap = collector.collect()
            issues = evaluator.evaluate(snap)
            manager.process(issues, now=snap["ts"], snap=snap)
            reset_notifier.process(snap, now=snap["ts"])
            email_budget.maybe_send_summary(
                send_email_fn=email_fn,
                snap=snap,
                active_alerts=manager.active,
                now=snap["ts"],
                host=socket.gethostname(),
            )

            with slow_lock:
                slow_cache = {
                    "agent_up": snap.get("agent_up"),
                    "phone_connected": snap.get("phone_connected"),
                    "phone_via": snap.get("phone_via"),
                    "phone_battery": snap.get("phone_battery"),
                    "ai_local_stats": snap.get("ai_local_stats"),
                    "local_models": snap.get("local_models"),
                    "accounts": snap.get("accounts"),
                    "quotas": snap.get("quotas"),
                    "local_projects": snap.get("local_projects"),
                    "sites": snap.get("sites"),
                }

            push_dashboard_telemetry(cfg, snap, manager.active, logger)
            save_state(
                state_path,
                {
                    "alerts": manager.export_state(),
                    "email_budget": email_budget.export_state(),
                    "history": collector.history,
                    "accounts": collector.accounts,
                    "quota_resets": reset_notifier.seen,
                    "updated_at": snap["ts"],
                },
            )
            logger.info(
                "Cycle ok: CPU=%.1f%% RAM=%.1f%% Temp=%s°C Disk=%.1f%% Quotas=%d Downloads=%d ActiveAlerts=%d Mail=%d/%d",
                snap["cpu_pct"],
                snap["ram_pct"],
                snap["cpu_temp_c"],
                snap["disks"][0]["used_pct"] if snap["disks"] else 0.0,
                len(snap["quotas"]),
                len(snap["active_downloads"]),
                len(manager.active),
                email_budget.important_sent + email_budget.summary_sent_count,
                email_budget.max_important + email_budget.max_summary,
            )
        except Exception as exc:
            logger.exception("Watcher slow cycle error: %s", exc)

    def _slow_worker() -> None:
        while True:
            _run_slow_cycle()
            slow_wake.wait(timeout=cfg.poll_interval_sec)
            slow_wake.clear()

    # Run first slow cycle synchronously so initial cache & accounts are populated immediately
    _run_slow_cycle()
    threading.Thread(target=_slow_worker, daemon=True).start()

    last_marker_mtime = resync_marker.stat().st_mtime if resync_marker.is_file() else 0.0
    last_chat_push = time.time()
    while True:
        tick_start = time.time()
        try:
            # Wake slow AI worker immediately if switch_account.py / agy-switch ran
            if resync_marker.is_file():
                mt = resync_marker.stat().st_mtime
                if mt > last_marker_mtime:
                    last_marker_mtime = mt
                    slow_wake.set()

            with slow_lock:
                sc_copy = dict(slow_cache)
            # Refresh vault active flags immediately in <1ms so UI stays synced
            if sc_copy.get("accounts"):
                refreshed_accts = []
                for a in sc_copy["accounts"]:
                    pid = str(a.get("id") or "")
                    vlist = list_vault_accounts(pid) if pid else []
                    act = next((v for v in vlist if v.get("active")), None)
                    if act:
                        refreshed_accts.append(
                            {
                                **a,
                                "account_label": act.get("label") or a.get("account_label"),
                                "plan": act.get("plan") or a.get("plan"),
                                "remaining_pct": act.get("remaining_pct") if act.get("remaining_pct") is not None else a.get("remaining_pct"),
                                "reset_in_hours": act.get("reset_in_hours") if act.get("reset_in_hours") is not None else a.get("reset_in_hours"),
                                "reset_time": act.get("reset_time") or a.get("reset_time"),
                                "logged_accounts": vlist,
                                "account_count": len(vlist),
                            }
                        )
                    else:
                        refreshed_accts.append(a)
                sc_copy["accounts"] = refreshed_accts

            fast_snap = collector.collect_fast(sc_copy)
            if fast_snap.get("agent_up"):
                http_json(f"{cfg.phonebox_url}/api/push/pb_telemetry", method="POST", payload=fast_snap, timeout=2.0)

            # Keep phone battery crisp every 5s in fast loop too if slow worker is resting
            if tick_start - last_chat_push >= 10.0:
                last_chat_push = tick_start
                pb = collector.sample_phone_battery()
                if pb is not None:
                    with slow_lock:
                        slow_cache["phone_battery"] = pb
        except Exception as exc:
            logger.debug("Fast telemetry tick error: %s", exc)

        elapsed = time.time() - tick_start
        time.sleep(max(0.2, 1.0 - elapsed))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
