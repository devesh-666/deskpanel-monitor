import json
import logging
from pathlib import Path

from watcher import SystemCollector, WatcherConfig


def test_sample_active_downloads_detects_hf_incomplete_and_ollama_partial(tmp_path):
    hf_dir = tmp_path / ".cache" / "huggingface" / "hub" / "models--TestOrg--CoolModel" / "blobs"
    hf_dir.mkdir(parents=True)
    inc = hf_dir / "abc123.incomplete"
    inc.write_bytes(b"x" * (2 * 1024 * 1024))

    oll_dir = tmp_path / ".ollama" / "models" / "blobs"
    oll_dir.mkdir(parents=True)
    part = oll_dir / "sha256-deadbeef-partial"
    part.write_bytes(b"y" * (4 * 1024 * 1024))

    col = SystemCollector(WatcherConfig(), logging.getLogger("test"))
    # First sample at t=1000
    d1 = col.sample_active_downloads(now=1000.0, all_procs=[], home=tmp_path)
    names = {x["name"] for x in d1}
    assert any("CoolModel" in n for n in names)
    assert any("Ollama" in n for n in names)

    # Grow HF file by 5 MB over 2 seconds -> ~2.5 MB/s
    inc.write_bytes(b"x" * (7 * 1024 * 1024))
    d2 = col.sample_active_downloads(now=1002.0, all_procs=[], home=tmp_path)
    hf_item = next(x for x in d2 if "CoolModel" in x["name"])
    assert hf_item["size_mb"] >= 7.0
    assert hf_item["speed_mbps"] >= 2.0
    assert "models--TestOrg--CoolModel" in hf_item["dest"]


def test_sample_active_downloads_detects_download_processes_and_destination(tmp_path):
    col = SystemCollector(WatcherConfig(), logging.getLogger("test"))
    procs = [
        {
            "pid": 1234,
            "name": "wget",
            "cpu_pct": 5.0,
            "mem_pct": 0.5,
            "cmdline": "wget -P /tmp/Downloads https://example.com/model.gguf",
        },
        {
            "pid": 1236,
            "name": "curl",
            "cpu_pct": 4.0,
            "mem_pct": 0.4,
            "cmdline": "curl -L -o /tmp/weights.bin https://example.com/weights.bin",
        },
        {"pid": 1235, "name": "curl", "cpu_pct": 0.1, "mem_pct": 0.1, "cmdline": "curl -sS https://api.kimi.ai/coding/v1/usages"},
    ]
    d = col.sample_active_downloads(now=1000.0, all_procs=procs, home=tmp_path)
    assert len(d) == 2
    by_name = {x["name"]: x for x in d}
    w_item = next(v for k, v in by_name.items() if "model.gguf" in k)
    c_item = next(v for k, v in by_name.items() if "weights.bin" in k)
    assert "/Downloads" in w_item["dest"]
    assert "/tmp/weights.bin" in c_item["dest"]


def test_switch_account_patches_telemetry_immediately():
    from switch_account import patch_telemetry_accounts

    tele = {
        "accounts": [
            {
                "id": "antigravity",
                "account_label": "old@gmail.com",
                "remaining_pct": 0.0,
                "logged_accounts": [
                    {"slot": 1, "label": "old@gmail.com", "active": True, "remaining_pct": 0.0, "reset_in_hours": 100.0, "reset_time": "2026-12-17T00:00:00Z"},
                    {"slot": 2, "label": "fresh@gmail.com", "active": False, "remaining_pct": 88.0, "reset_in_hours": 160.0, "reset_time": "2026-12-18T00:00:00Z"},
                ],
            }
        ],
        "quotas": [{"id": "gemini-weekly", "group": "Gemini", "provider": "Gemini · WEEKLY", "remaining_pct": 0.0, "used_pct": 100.0}],
    }
    vault_accts = [
        {"slot": 1, "label": "old@gmail.com", "plan": "CONSUMER", "active": False, "remaining_pct": 0.0, "reset_in_hours": 100.0, "reset_time": "2026-12-17T00:00:00Z"},
        {"slot": 2, "label": "fresh@gmail.com", "plan": "CONSUMER", "active": True, "remaining_pct": 88.0, "reset_in_hours": 160.0, "reset_time": "2026-12-18T00:00:00Z"},
    ]
    updated = patch_telemetry_accounts(tele, "antigravity", vault_accts)
    agy = updated["accounts"][0]
    assert agy["account_label"] == "fresh@gmail.com"
    assert agy["remaining_pct"] == 88.0
    assert agy["logged_accounts"][1]["active"] is True
    assert updated["quotas"][0]["remaining_pct"] == 88.0


def test_agy_switch_cli_lists_and_switches_accounts(tmp_path):
    from accounts_vault import sync_active_to_vault
    import agy_switch

    home = tmp_path / "home"
    vault = tmp_path / "vault"
    agy_dir = home / ".gemini" / "antigravity-cli"
    agy_dir.mkdir(parents=True)

    (agy_dir / "antigravity-oauth-token").write_text(
        json.dumps({"token": "tok1", "auth_method": "CONSUMER", "id_token_email": "first@gmail.com"})
    )
    sync_active_to_vault("antigravity", 100.0, home=home, vault_root=vault)

    (agy_dir / "antigravity-oauth-token").write_text(
        json.dumps({"token": "tok2", "auth_method": "CONSUMER", "id_token_email": "second@gmail.com"})
    )
    sync_active_to_vault("antigravity", 200.0, home=home, vault_root=vault)

    rc = agy_switch.run(["1"], home=home, vault_root=vault, refresh_live=False)
    assert rc == 0
    active_doc = json.loads((agy_dir / "antigravity-oauth-token").read_text())
    assert active_doc["id_token_email"] == "first@gmail.com"

    rc2 = agy_switch.run(["second@"], home=home, vault_root=vault, refresh_live=False)
    assert rc2 == 0
    active_doc2 = json.loads((agy_dir / "antigravity-oauth-token").read_text())
    assert active_doc2["id_token_email"] == "second@gmail.com"
