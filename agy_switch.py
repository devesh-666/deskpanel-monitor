#!/usr/bin/env python3
"""
CLI switcher for Antigravity (`agy`) multi-account vault.
Usage:
  agy-switch                # List recorded accounts & prompt to switch
  agy-switch <slot|email>   # Switch directly to slot number or matching email
  agy-switch add            # Run `agy login` and record new account in vault
  agy-switch list           # List recorded accounts
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Optional

from accounts_vault import VAULT_ROOT, list_vault_accounts, switch_to_slot, sync_active_to_vault
from switch_account import notify_phone, push_instant_switch


def _fmt_accounts(accounts: list[dict]) -> str:
    if not accounts:
        return "No Antigravity accounts recorded yet. Run `agy-switch add` or `agy login`."
    lines = ["Antigravity (agy) accounts:"]
    for a in accounts:
        mark = "*" if a.get("active") else " "
        rem = f"{a['remaining_pct']:.1f}%" if a.get("remaining_pct") is not None else "--"
        plan = f" ({a['plan']})" if a.get("plan") else ""
        lines.append(f"  {mark} [{a['slot']}] {a['label']}{plan}  |  left={rem}")
    return "\n".join(lines)


def _refresh_phonebox_async() -> None:
    push_instant_switch("antigravity")


def run(
    argv: Optional[list[str]] = None,
    home: Optional[Path] = None,
    vault_root: Path = VAULT_ROOT,
    refresh_live: bool = True,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    sync_active_to_vault("antigravity", time.time(), home=home, vault_root=vault_root)
    accounts = list_vault_accounts("antigravity", vault_root=vault_root)

    if args and args[0] in ("list", "-l", "--list"):
        print(_fmt_accounts(accounts))
        return 0

    if args and args[0] == "add":
        agy_bin = shutil.which("agy") or str((home or Path.home()) / ".local" / "bin" / "agy")
        rc = subprocess.call([agy_bin, "login"])
        sync_active_to_vault("antigravity", time.time(), home=home, vault_root=vault_root)
        if refresh_live:
            _refresh_phonebox_async()
        return rc

    target_arg = args[0].strip() if args else ""
    if not target_arg:
        print(_fmt_accounts(accounts))
        if not accounts:
            return 1
        try:
            target_arg = input("Enter slot # or email to switch (blank to cancel): ").strip()
        except EOFError:
            return 0
        if not target_arg:
            return 0

    chosen_slot: Optional[int] = None
    if target_arg.isdigit():
        chosen_slot = int(target_arg)
    else:
        q = target_arg.lower()
        matches = [a for a in accounts if q in str(a.get("label") or "").lower() or q in str(a.get("account_id") or "").lower()]
        if len(matches) == 1:
            chosen_slot = int(matches[0]["slot"])
        elif len(matches) > 1:
            exact = [a for a in matches if str(a.get("label") or "").lower() == q]
            if exact:
                chosen_slot = int(exact[0]["slot"])
            else:
                print(f"Ambiguous match '{target_arg}': {[a['label'] for a in matches]}", file=sys.stderr)
                return 2

    if chosen_slot is None:
        print(f"No matching Antigravity account for '{target_arg}'.", file=sys.stderr)
        return 1

    ok, msg = switch_to_slot("antigravity", chosen_slot, home=home, vault_root=vault_root)
    print(msg)
    if ok and refresh_live:
        _refresh_phonebox_async()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(run())
