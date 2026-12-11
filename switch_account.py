#!/usr/bin/env python3
"""
CLI & PhoneBox shortcut target to list or switch active AI accounts in the vault.
Immediately patches PhoneBox's live pb_telemetry so the phone UI reflects the
switched account in milliseconds, and signals the watcher daemon to re-poll usage.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time
import urllib.request

from accounts_vault import PROVIDERS_ORDER, list_vault_accounts, switch_to_slot

PHONEBOX_URL = "http://127.0.0.1:8765"
RESYNC_MARKER = Path(__file__).resolve().parent / "state" / ".resync_ai"


def notify_phone(title: str, text: str, level: str = "ok") -> None:
    try:
        payload = json.dumps(
            {
                "title": title,
                "text": text,
                "level": level,
                "vibrate": True,
                "sound": False,
                "wake": True,
                "seconds": 6,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{PHONEBOX_URL}/api/notify",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass


def patch_telemetry_accounts(tele: dict, provider: str, vault_accounts: list[dict]) -> dict:
    """Updates pb_telemetry accounts & primary quota entry in-place for instant UI reflection."""
    out = dict(tele or {})
    active = next((a for a in vault_accounts if a.get("active")), None)
    accts = []
    for a in out.get("accounts") or []:
        if a.get("id") == provider and active is not None:
            accts.append(
                {
                    **a,
                    "connected": True,
                    "status": "CONNECTED",
                    "account_label": active.get("label") or a.get("account_label"),
                    "plan": active.get("plan") or a.get("plan"),
                    "remaining_pct": active.get("remaining_pct"),
                    "reset_in_hours": active.get("reset_in_hours"),
                    "reset_time": active.get("reset_time"),
                    "logged_accounts": vault_accounts,
                    "account_count": len(vault_accounts),
                }
            )
        else:
            accts.append(a)
    out["accounts"] = accts

    if active is not None and active.get("remaining_pct") is not None:
        rem = float(active["remaining_pct"])
        used = round(max(0.0, 100.0 - rem), 1)
        group_key = "gemini" if provider == "antigravity" else provider
        quotas = []
        for q in out.get("quotas") or []:
            if group_key in str(q.get("group") or q.get("provider") or "").lower():
                quotas.append(
                    {
                        **q,
                        "remaining_pct": rem,
                        "used_pct": used,
                        "reset_in_hours": active.get("reset_in_hours", q.get("reset_in_hours")),
                        "reset_time": active.get("reset_time", q.get("reset_time")),
                    }
                )
            else:
                quotas.append(q)
        out["quotas"] = quotas
    return out


def push_instant_switch(provider: str) -> None:
    """Immediately updates PhoneBox pb_telemetry and signals watcher to re-poll live usage."""
    try:
        RESYNC_MARKER.parent.mkdir(parents=True, exist_ok=True)
        RESYNC_MARKER.write_text(f"{provider}:{time.time()}\n", encoding="utf-8")
    except Exception:
        pass
    try:
        with urllib.request.urlopen(f"{PHONEBOX_URL}/api/push", timeout=2.5) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        raw = (doc.get("items") or {}).get("pb_telemetry") or {}
        tele = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        if isinstance(tele, dict) and tele:
            updated = patch_telemetry_accounts(tele, provider, list_vault_accounts(provider))
            req = urllib.request.Request(
                f"{PHONEBOX_URL}/api/push/pb_telemetry",
                data=json.dumps(updated).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=2.5).read()
    except Exception:
        pass


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] == "list":
        for p in PROVIDERS_ORDER:
            print(f"[{p}]")
            for a in list_vault_accounts(p):
                mark = "*" if a["active"] else " "
                rem = f"{a['remaining_pct']}%" if a["remaining_pct"] is not None else "--"
                print(f"  {mark} slot {a['slot']}: {a['label']} ({a['plan']}) | left={rem}")
        return 0

    if len(sys.argv) < 3:
        print("Usage: switch_account.py <provider> <slot>", file=sys.stderr)
        return 2

    provider = sys.argv[1].strip().lower()
    slot = int(float(sys.argv[2]))
    ok, msg = switch_to_slot(provider, slot)
    print(msg)
    if ok:
        push_instant_switch(provider)
    notify_phone("AI Account Switched" if ok else "Account Switch Failed", msg, "ok" if ok else "error")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
