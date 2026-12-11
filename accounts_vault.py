#!/usr/bin/env python3
"""
Multi-Account Credential Vault & Switcher for AI Providers:
  - antigravity (Gemini · Antigravity)
  - codex (Codex · OpenAI)
  - claude (Claude · Anthropic)
  - kimi (Kimi · Moonshot)

Automatically snapshots each logged-in account into a 0700/0600 vault so
multiple accounts per provider stay recorded and can be switched when one
hits its credit limit.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Optional

VAULT_ROOT = Path(__file__).resolve().parent / "accounts"

PROVIDERS_ORDER = ("antigravity", "codex", "claude", "kimi")

PROVIDER_NAMES = {
    "antigravity": "Gemini · Antigravity",
    "codex": "Codex · OpenAI",
    "claude": "Claude · Anthropic",
    "kimi": "Kimi · Moonshot",
}


def _decode_jwt_claims(token: str) -> dict:
    if not token or token.count(".") != 2:
        return {}
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg))
    except Exception:
        return {}


def _ensure_secure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _atomic_write_secret(path: Path, text: str) -> None:
    _ensure_secure_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write_secret(path, json.dumps(data, indent=2))


def _active_cred_path(provider: str, home: Optional[Path] = None) -> Optional[Path]:
    h = home or Path.home()
    if provider == "antigravity":
        return h / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    if provider == "codex":
        return h / ".codex" / "auth.json"
    if provider == "claude":
        p1 = h / ".claude" / ".credentials.json"
        if p1.is_file():
            return p1
        p2 = h / ".claude" / "credentials.json"
        return p2 if p2.is_file() else p1
    if provider == "kimi":
        cred_dir = h / ".kimi-code" / "credentials"
        if cred_dir.is_dir():
            files = sorted(cred_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if files:
                return files[0]
        return cred_dir / "kimi-code-env.json"
    return None


def inspect_active_credential(provider: str, home: Optional[Path] = None) -> Optional[dict]:
    """Reads the currently signed-in CLI credential metadata (never returns raw secrets)."""
    path = _active_cred_path(provider, home=home)
    if path is None or not path.is_file() or path.stat().st_size <= 2:
        return None
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw:
            return None
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    except Exception:
        return None

    if provider == "antigravity":
        try:
            doc = json.loads(raw)
            email = str(doc.get("id_token_email") or "").strip()
            method = str(doc.get("auth_method") or "OAuth").strip()
            if not doc.get("token"):
                return None
            acct_id = email or f"agy-{digest[:10]}"
            return {
                "account_id": acct_id,
                "label": email or "Antigravity OAuth",
                "plan": method.upper() if method else "OAuth",
                "cred_path": str(path),
                "cred_filename": path.name,
                "raw": raw,
            }
        except Exception:
            return None

    if provider == "codex":
        try:
            doc = json.loads(raw)
            tokens = doc.get("tokens") or {}
            if not (tokens.get("access_token") or tokens.get("id_token") or doc.get("OPENAI_API_KEY")):
                return None
            claims = _decode_jwt_claims(str(tokens.get("id_token") or ""))
            email = str(claims.get("email") or "").strip()
            auth_meta = claims.get("https://api.openai.com/auth") or {}
            plan = str(auth_meta.get("chatgpt_plan_type") or doc.get("auth_mode") or "Codex").title()
            acct_id = email or str(tokens.get("account_id") or f"codex-{digest[:10]}")
            return {
                "account_id": acct_id,
                "label": email or f"Codex ({plan})",
                "plan": plan,
                "cred_path": str(path),
                "cred_filename": path.name,
                "raw": raw,
            }
        except Exception:
            return None

    if provider == "claude":
        try:
            doc = json.loads(raw)
            oauth = doc.get("claudeAiOauth") or doc
            if not (oauth.get("accessToken") or doc.get("access_token") or doc.get("apiKey")):
                return None
            email = str(doc.get("email") or oauth.get("email") or "").strip()
            plan = str(oauth.get("subscriptionType") or doc.get("plan") or "Claude").title()
            acct_id = email or str(doc.get("accountUuid") or f"claude-{digest[:10]}")
            return {
                "account_id": acct_id,
                "label": email or f"Claude ({plan})",
                "plan": plan,
                "cred_path": str(path),
                "cred_filename": path.name,
                "raw": raw,
            }
        except Exception:
            return None

    if provider == "kimi":
        try:
            doc = json.loads(raw)
            tok = str(doc.get("access_token") or "")
            if not tok:
                return None
            claims = _decode_jwt_claims(tok)
            sub = str(claims.get("sub") or "").strip()
            email = str(claims.get("email") or claims.get("name") or "").strip()
            scope = str(doc.get("scope") or claims.get("scope") or "kimi-code")
            acct_id = email or sub or f"kimi-{digest[:10]}"
            label = email or (f"Kimi · {sub[:8]}" if sub else "Kimi Account")
            return {
                "account_id": acct_id,
                "label": label,
                "plan": scope,
                "cred_path": str(path),
                "cred_filename": path.name,
                "raw": raw,
            }
        except Exception:
            return None

    return None


def _vault_index_path(provider: str, vault_root: Path = VAULT_ROOT) -> Path:
    return vault_root / provider / "index.json"


def _load_vault_index(provider: str, vault_root: Path = VAULT_ROOT) -> dict:
    idx_path = _vault_index_path(provider, vault_root)
    if not idx_path.is_file():
        return {"active_id": None, "accounts": []}
    try:
        doc = json.loads(idx_path.read_text(encoding="utf-8"))
        if not isinstance(doc.get("accounts"), list):
            doc["accounts"] = []
        return doc
    except Exception:
        return {"active_id": None, "accounts": []}


def sync_active_to_vault(
    provider: str,
    now: float,
    home: Optional[Path] = None,
    vault_root: Path = VAULT_ROOT,
) -> tuple[dict, bool]:
    """
    Records the currently active CLI credential into the multi-account vault.
    Returns (vault_index, is_new_login).
    """
    _ensure_secure_dir(vault_root)
    idx = _load_vault_index(provider, vault_root)
    active_info = inspect_active_credential(provider, home=home)
    is_new_login = False

    if active_info is None:
        idx["active_id"] = None
        _atomic_write_json(_vault_index_path(provider, vault_root), idx)
        return idx, False

    acct_id = active_info["account_id"]
    accounts: list[dict] = idx["accounts"]
    existing = next((a for a in accounts if a.get("account_id") == acct_id), None)

    safe_dir = hashlib.sha256(acct_id.encode("utf-8")).hexdigest()[:12]
    cred_store = vault_root / provider / safe_dir / active_info["cred_filename"]
    _atomic_write_secret(cred_store, active_info["raw"])

    if existing is None:
        next_slot = max((int(a.get("slot") or 0) for a in accounts), default=0) + 1
        existing = {
            "slot": next_slot,
            "account_id": acct_id,
            "label": active_info["label"],
            "plan": active_info["plan"],
            "cred_rel": f"{safe_dir}/{active_info['cred_filename']}",
            "cred_filename": active_info["cred_filename"],
            "connected_at": now,
            "last_seen_at": now,
            "remaining_pct": None,
            "reset_in_hours": None,
            "reset_time": None,
        }
        accounts.append(existing)
        is_new_login = True
    else:
        existing["label"] = active_info["label"] or existing.get("label")
        existing["plan"] = active_info["plan"] or existing.get("plan")
        existing["cred_rel"] = f"{safe_dir}/{active_info['cred_filename']}"
        existing["cred_filename"] = active_info["cred_filename"]
        existing["last_seen_at"] = now

    idx["active_id"] = acct_id
    _atomic_write_json(_vault_index_path(provider, vault_root), idx)
    return idx, is_new_login


def update_vault_account_quota(
    provider: str,
    account_id: str,
    remaining_pct: Optional[float],
    reset_in_hours: Optional[float],
    reset_time: Optional[str] = None,
    plan: Optional[str] = None,
    buckets: Optional[list[dict]] = None,
    vault_root: Path = VAULT_ROOT,
) -> None:
    idx = _load_vault_index(provider, vault_root)
    for a in idx["accounts"]:
        if a.get("account_id") == account_id:
            if remaining_pct is not None:
                a["remaining_pct"] = round(float(remaining_pct), 1)
            if reset_in_hours is not None:
                a["reset_in_hours"] = round(float(reset_in_hours), 1)
            if reset_time is not None:
                a["reset_time"] = reset_time
            if plan:
                a["plan"] = plan
            if buckets is not None:
                a["buckets"] = buckets
            break
    _atomic_write_json(_vault_index_path(provider, vault_root), idx)


def list_vault_accounts(provider: str, vault_root: Path = VAULT_ROOT) -> list[dict]:
    idx = _load_vault_index(provider, vault_root)
    active_id = idx.get("active_id")
    out: list[dict] = []
    for a in sorted(idx["accounts"], key=lambda x: int(x.get("slot") or 0)):
        out.append(
            {
                "slot": int(a.get("slot") or 1),
                "account_id": a.get("account_id"),
                "label": a.get("label"),
                "plan": a.get("plan") or "",
                "active": a.get("account_id") == active_id,
                "remaining_pct": a.get("remaining_pct"),
                "reset_in_hours": a.get("reset_in_hours"),
                "reset_time": a.get("reset_time"),
                "connected_at": a.get("connected_at"),
                "last_seen_at": a.get("last_seen_at"),
            }
        )
    return out


def switch_to_slot(
    provider: str,
    slot: int,
    home: Optional[Path] = None,
    vault_root: Path = VAULT_ROOT,
) -> tuple[bool, str]:
    """Switches the server's active CLI credential for `provider` to `slot`."""
    idx = _load_vault_index(provider, vault_root)
    target = next((a for a in idx["accounts"] if int(a.get("slot") or 0) == int(slot)), None)
    if target is None:
        return False, f"Slot {slot} not found for {provider}"

    cred_src = vault_root / provider / str(target.get("cred_rel") or "")
    if not cred_src.is_file():
        return False, f"Saved credential missing for {target.get('label')}"

    h = home or Path.home()
    if provider == "antigravity":
        dest = h / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    elif provider == "codex":
        dest = h / ".codex" / "auth.json"
    elif provider == "claude":
        dest = h / ".claude" / ".credentials.json"
    elif provider == "kimi":
        fname = str(target.get("cred_filename") or "kimi-code-env.json")
        cred_dir = h / ".kimi-code" / "credentials"
        _ensure_secure_dir(cred_dir)
        # Keep only the selected kimi credential active in ~/.kimi-code/credentials
        for old in cred_dir.glob("*.json"):
            if old.name != fname:
                try:
                    old.unlink()
                except Exception:
                    pass
        dest = cred_dir / fname
    else:
        return False, f"Unsupported provider {provider}"

    _atomic_write_secret(dest, cred_src.read_text(encoding="utf-8"))
    idx["active_id"] = target.get("account_id")
    target["last_seen_at"] = time.time()
    _atomic_write_json(_vault_index_path(provider, vault_root), idx)
    return True, f"Switched {PROVIDER_NAMES.get(provider, provider)} to {target.get('label')}"


def fetch_kimi_usage(access_token: str, now: Optional[float] = None) -> list[dict]:
    """Queries live Kimi Code quota using the account's access token."""
    if not access_token:
        return []
    ts = float(now if now is not None else time.time())
    try:
        out = subprocess.check_output(
            [
                "curl",
                "-sS",
                "-m",
                "6",
                "-H",
                f"Authorization: Bearer {access_token}",
                "-H",
                "User-Agent: kimi-cli/2.9.1",
                "https://api.kimi.ai/coding/v1/usages",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=8,
        )
        doc = json.loads(out)
    except Exception:
        return []

    usages = doc.get("usages") or {}
    buckets: list[dict] = []

    def _parse_reset(iso_str: Optional[str]) -> Optional[float]:
        if not iso_str:
            return None
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
            return round(max(0.0, (dt.timestamp() - ts) / 3600.0), 1)
        except Exception:
            return None

    for key, win in (("limit_5h", "5H"), ("limit_month_code", "MONTH")):
        item = usages.get(key)
        if not isinstance(item, dict) or item.get("used_ratio") is None:
            continue
        used_pct = round(max(0.0, min(100.0, float(item["used_ratio"]) * 100.0)), 1)
        rem_pct = round(max(0.0, 100.0 - used_pct), 1)
        rst_str = item.get("reset_time")
        buckets.append(
            {
                "id": f"kimi-{win.lower()}",
                "provider": f"Kimi · {win}",
                "group": "Kimi",
                "window": win,
                "configured": True,
                "remaining_pct": rem_pct,
                "used_pct": used_pct,
                "reset_in_hours": _parse_reset(rst_str),
                "reset_time": rst_str,
            }
        )
    return buckets
