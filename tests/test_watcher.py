import time
import pytest

from watcher import (
    AlertIssue,
    AlertManager,
    BurnRateForecast,
    MetricEvaluator,
    WatcherConfig,
    apply_simulation,
    compute_burn_rate,
    load_dotenv_file,
)


def base_config(**overrides) -> WatcherConfig:
    defaults = dict(
        phonebox_url="http://127.0.0.1:8765",
        poll_interval_sec=30,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sender@example.com",
        smtp_app_password="abcd efgh ijkl mnop",
        alert_to_email="ops@example.com",
        alert_cooldown_sec=3600,
        cpu_high_pct=90.0,
        cpu_sustained_sec=300,
        cpu_spike_pct=88.0,
        process_spike_pct=85.0,
        ram_high_pct=90.0,
        temp_high_c=85.0,
        disk_high_pct=85.0,
        ai_quota_low_pct=15.0,
        require_phone_connected=True,
        phone_disconnect_grace_sec=120,
        calendar_soon_min=15,
    )
    defaults.update(overrides)
    return WatcherConfig(**defaults)


def healthy_snapshot(now: float = 1000.0) -> dict:
    return {
        "ts": now,
        "agent_up": True,
        "phone_connected": True,
        "cpu_pct": 22.0,
        "ram_pct": 45.0,
        "cpu_temp_c": 42.0,
        "gpu_temp_c": None,
        "disks": [{"mount": "/", "used_pct": 12.0, "free_gb": 200.0, "total_gb": 233.0}],
        "top_processes": [{"name": "python3", "cpu_pct": 8.0, "mem_pct": 2.1}],
        "quotas": [
            {"provider": "Claude", "used_pct": 40.0, "remaining_pct": 60.0, "reset_in_hours": 12.0},
            {"provider": "Codex", "used_pct": 25.0, "remaining_pct": 75.0, "reset_in_hours": 24.0},
        ],
        "sites": [{"name": "App", "url": "https://example.com", "up": True, "status": 200, "latency_ms": 45}],
        "ci_runs": [{"repo": "org/app", "status": "completed", "conclusion": "success", "branch": "main"}],
        "calendar": [{"id": "evt-1", "title": "Infra Sync", "starts_in_min": 90.0}],
    }


def test_sustained_cpu_requires_five_minutes():
    cfg = base_config(cpu_high_pct=90.0, cpu_sustained_sec=300, process_spike_pct=99.0)
    ev = MetricEvaluator(cfg)

    # At t=1000, CPU jumps to 95% -> timer starts, should NOT alert yet
    s1 = healthy_snapshot(1000.0)
    s1["cpu_pct"] = 95.0
    issues1 = {i.key: i for i in ev.evaluate(s1)}
    assert "cpu_sustained_high" not in issues1

    # At t=1290 (4m50s), still < 300s -> still no sustained CPU alert
    s2 = healthy_snapshot(1290.0)
    s2["cpu_pct"] = 94.0
    issues2 = {i.key: i for i in ev.evaluate(s2)}
    assert "cpu_sustained_high" not in issues2

    # At t=1305 (5m05s), >= 300s -> MUST alert!
    s3 = healthy_snapshot(1305.0)
    s3["cpu_pct"] = 96.0
    issues3 = {i.key: i for i in ev.evaluate(s3)}
    assert "cpu_sustained_high" in issues3
    assert "96.0%" in issues3["cpu_sustained_high"].summary

    # Recovery resets the 5-min window
    s4 = healthy_snapshot(1335.0)
    s4["cpu_pct"] = 30.0
    assert "cpu_sustained_high" not in {i.key for i in ev.evaluate(s4)}

    s5 = healthy_snapshot(1365.0)
    s5["cpu_pct"] = 95.0
    assert "cpu_sustained_high" not in {i.key for i in ev.evaluate(s5)}


def test_ram_temp_disk_quota_site_ci_phone_and_calendar_triggers():
    cfg = base_config()
    ev = MetricEvaluator(cfg)

    snap = healthy_snapshot(2000.0)
    snap["ram_pct"] = 93.5
    snap["cpu_temp_c"] = 88.0
    snap["disks"] = [{"mount": "/", "used_pct": 89.2, "free_gb": 24.0, "total_gb": 233.0}]
    snap["quotas"] = [{"provider": "Claude", "used_pct": 88.0, "remaining_pct": 12.0, "reset_in_hours": 5.0}]
    snap["sites"] = [{"name": "Arges", "url": "https://arges.local", "up": False, "status": 502, "latency_ms": 0}]
    snap["ci_runs"] = [{"repo": "rday/arges", "status": "completed", "conclusion": "failure", "branch": "main"}]
    snap["phone_connected"] = False
    snap["top_processes"] = [{"name": "rogue-miner", "cpu_pct": 92.0, "mem_pct": 10.0}]
    snap["calendar"] = [{"id": "standup-9", "title": "Team Standup", "starts_in_min": 10.0}]

    # First disconnect starts grace period; advance past grace period
    ev.evaluate(snap)
    snap2 = dict(snap, ts=2000.0 + 130.0)
    keys = {i.key for i in ev.evaluate(snap2)}

    assert "ram_high" in keys
    assert "thermal_high" in keys
    assert "disk_high:/" in keys
    assert "ai_quota_low:claude" in keys
    assert "site_down:arges" in keys
    assert "ci_failed:rday/arges" in keys
    assert "phone_disconnected" in keys
    assert "process_spike:rogue-miner" in keys
    assert "calendar_soon:standup-9" in keys


def test_rate_limit_dedupe_and_recovery_notifications():
    sent_emails = []
    phone_banners = []

    mgr = AlertManager(
        cooldown_sec=3600,
        send_email_fn=lambda subj, body, level: sent_emails.append((subj, body, level)),
        push_phone_fn=lambda title, text, level: phone_banners.append((title, text, level)),
    )

    issue = AlertIssue(
        key="disk_high:/",
        title="Disk / critically full",
        summary="Disk / is at 91.0% (20.1 GB free)",
        severity="error",
    )

    # t=0: initial alert fires BOTH email and phone red banner
    mgr.process([issue], now=1000.0)
    assert len(sent_emails) == 1
    assert len(phone_banners) == 1
    assert "ALERT" in sent_emails[0][0]
    assert phone_banners[0][2] == "error"

    # t=60s and t=1800s (30 min): deduped! No extra email within 1 hour
    mgr.process([issue], now=1060.0)
    mgr.process([issue], now=2800.0)
    assert len(sent_emails) == 1

    # t=4601s (> 1 hour later): still broken -> allowed to send 1 reminder email
    mgr.process([issue], now=4605.0)
    assert len(sent_emails) == 2

    # t=4660s: issue clears -> sends RESOLVED recovery email + ok phone notification
    mgr.process([], now=4660.0)
    assert len(sent_emails) == 3
    assert "RESOLVED" in sent_emails[2][0]
    assert phone_banners[-1][2] == "ok"

    # t=4700s: stays healthy -> no more RESOLVED spam
    mgr.process([], now=4700.0)
    assert len(sent_emails) == 3


def test_burn_rate_forecast_calculation():
    samples = [
        (1000.0, 20.0),   # 20% used
        (2800.0, 30.0),   # +10% in 0.5h => 20% / hour burn rate
        (4600.0, 40.0),   # +10% in 0.5h => 20% / hour burn rate, 60% remaining => 3.0h left
    ]
    forecast: BurnRateForecast = compute_burn_rate(samples, reset_in_hours=5.0)
    assert forecast.pct_per_hour == pytest.approx(20.0, rel=0.05)
    assert forecast.hours_to_exhaustion == pytest.approx(3.0, rel=0.05)
    assert forecast.exhausts_before_reset is True


def test_agent_down_and_sudden_cpu_spike():
    cfg = base_config(cpu_spike_pct=88.0, cpu_spike_delta_pct=50.0)
    ev = MetricEvaluator(cfg)

    s1 = healthy_snapshot(1000.0)
    s1["cpu_pct"] = 20.0
    assert ev.evaluate(s1) == []

    # Sudden jump from 20% -> 91% triggers cpu_sudden_spike even before 5-min sustained timer!
    s2 = healthy_snapshot(1030.0)
    s2["cpu_pct"] = 91.0
    s2["agent_up"] = False
    keys = {i.key for i in ev.evaluate(s2)}
    assert "cpu_sudden_spike" in keys
    assert "agent_down" in keys


def test_dotenv_parsing_and_simulations(tmp_path):
    env_p = tmp_path / ".env"
    env_p.write_text('SMTP_APP_PASSWORD="test-app-pass-word"\nALERT_TO_EMAIL=alerts@example.com\n', encoding="utf-8")
    parsed = load_dotenv_file(env_p)
    assert parsed["SMTP_APP_PASSWORD"] == "test-app-pass-word"
    assert parsed["ALERT_TO_EMAIL"] == "alerts@example.com"

    cfg = base_config()
    ev = MetricEvaluator(cfg)
    sim_cpu = apply_simulation(healthy_snapshot(5000.0), "cpu", ev)
    assert "cpu_sustained_high" in {i.key for i in ev.evaluate(sim_cpu)}
    sim_disk = apply_simulation(healthy_snapshot(5030.0), "disk", ev)
    assert "disk_high:/" in {i.key for i in ev.evaluate(sim_disk)}
    sim_site = apply_simulation(healthy_snapshot(5060.0), "site", ev)
    assert any(i.key.startswith("site_down:") for i in ev.evaluate(sim_site))


def test_short_lived_ps_excluded_from_process_spikes():
    cfg = base_config(process_spike_pct=85.0)
    ev = MetricEvaluator(cfg)
    snap = healthy_snapshot(6000.0)
    snap["top_processes"] = [
        {"name": "ps", "cpu_pct": 250.0, "mem_pct": 0.1, "max_etimes": 1},
        {"name": "short-cmd", "cpu_pct": 95.0, "mem_pct": 0.2, "max_etimes": 3},
        {"name": "real-runaway", "cpu_pct": 91.0, "mem_pct": 5.0, "max_etimes": 45},
    ]
    keys = {i.key for i in ev.evaluate(snap)}
    assert "process_spike:ps" not in keys
    assert "process_spike:short-cmd" not in keys
    assert "process_spike:real-runaway" in keys


def test_parse_local_agy_usage_json():
    from watcher import parse_agy_usage_json

    sample_json = """{
      "status": "SUCCESS",
      "command": {
        "name": "usage",
        "data": {
          "groups": [
            {
              "name": "Gemini Models",
              "buckets": [
                {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.0949, "reset_time": "2026-12-13T06:19:04Z"},
                {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.8284, "reset_time": "2026-12-10T09:59:12Z"}
              ]
            },
            {
              "name": "Claude and GPT models",
              "buckets": [
                {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 1.0}
              ]
            }
          ]
        }
      }
    }"""
    now_ts = 1796880600.0  # 2026-12-10T05:30:00Z
    buckets = parse_agy_usage_json(sample_json, now=now_ts)
    assert len(buckets) == 3
    by_id = {b["id"]: b for b in buckets}
    assert by_id["gemini-weekly"]["remaining_pct"] == pytest.approx(9.5, abs=0.1)
    assert by_id["gemini-weekly"]["used_pct"] == pytest.approx(90.5, abs=0.1)
    assert by_id["gemini-5h"]["remaining_pct"] == pytest.approx(82.8, abs=0.1)
    assert by_id["gemini-5h"]["reset_in_hours"] == pytest.approx(4.5, abs=0.2)


def test_scan_local_server_projects_without_github(tmp_path):
    from watcher import scan_local_projects

    p1 = tmp_path / "arges-platform"
    (p1 / "backend").mkdir(parents=True)
    (p1 / "frontend").mkdir(parents=True)
    (p1 / "backend" / "server.ts").write_text("console.log('ok')\n" * 200, encoding="utf-8")
    (p1 / "package.json").write_text('{"name":"arges-vision-api"}', encoding="utf-8")

    projects = scan_local_projects([tmp_path], active_procs=[{"name": "node", "cmdline": str(p1), "cpu_pct": 4.5, "mem_pct": 1.2}])
    assert len(projects) == 1
    assert projects[0]["name"] == "arges-platform"
    assert projects[0]["size_mb"] >= 0.0
    assert projects[0]["file_count"] >= 2
    assert "github" not in projects[0]


def test_build_visual_alert_email_html_has_gauges_and_no_sona_or_pre():
    from watcher import build_visual_email_html

    snap = healthy_snapshot(7000.0)
    snap["cpu_pct"] = 94.2
    snap["ram_pct"] = 61.5
    snap["cpu_temp_c"] = 68.0
    snap["disks"] = [{"mount": "/", "used_pct": 42.0, "free_gb": 135.0, "total_gb": 233.0}]
    snap["quotas"] = [{"provider": "Gemini · 5h", "remaining_pct": 82.8, "used_pct": 17.2}]

    html = build_visual_email_html(
        brand_name="ARGES Server Monitor",
        host="rday2618",
        tag="ALERT",
        title="Sustained High CPU Load",
        summary="CPU at 94.2% (>90%) for 5.2 min.",
        level="error",
        snap=snap,
        ts=7000.0,
    )
    assert "<pre" not in html.lower()
    assert "sona" not in html.lower()
    assert "ARGES" in html
    assert "94.2%" in html
    assert "82.8%" in html
    assert "width:94" in html.replace(" ", "")


def test_strip_wrapper_tags_and_collect_local_chats():
    from watcher import _chunk_messages_for_push, _strip_wrapper_tags, collect_local_chats

    raw = "<USER_REQUEST>\nhello world\n</USER_REQUEST>\n<ADDITIONAL_METADATA>meta</ADDITIONAL_METADATA>"
    assert _strip_wrapper_tags(raw) == "hello world"
    chats = collect_local_chats(max_sessions=2)
    assert "sessions" in chats and "chunks" in chats
    big_msgs = [{"role": "assistant", "model": "Codex", "text": "a" * 30000} for _ in range(3)]
    chunks = _chunk_messages_for_push("codex:test", big_msgs, max_chunk_bytes=44000)
    assert len(chunks) >= 3
    assert sum(len(v["messages"]) for v in chunks.values()) == 3


def test_account_login_and_disconnect_recording():
    import logging
    from watcher import SystemCollector

    col = SystemCollector(base_config(), logging.getLogger("test"))
    acc_off = col._update_account("claude", "Claude · Anthropic", False, "", "", [], 1000.0)
    assert acc_off["connected"] is False
    assert acc_off["status"] == "NOT CONNECTED"
    assert acc_off["first_connected_at"] is None

    acc_on = col._update_account(
        "claude", "Claude · Anthropic", True, "user@example.com", "Pro", [{"remaining_pct": 88.0, "reset_in_hours": 5.0}], 1030.0
    )
    assert acc_on["connected"] is True
    assert acc_on["status"] == "CONNECTED"
    assert acc_on["first_connected_at"] == 1030.0
    assert acc_on["remaining_pct"] == 88.0


def test_vault_records_multiple_accounts_and_switches(tmp_path):
    import base64
    import json
    from accounts_vault import list_vault_accounts, switch_to_slot, sync_active_to_vault

    home = tmp_path / "home"
    vault = tmp_path / "vault"
    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True)

    def _make_jwt(email: str) -> str:
        hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        pay = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
        return f"{hdr}.{pay}.sig"

    (codex_dir / "auth.json").write_text(json.dumps({"tokens": {"access_token": "tok1", "id_token": _make_jwt("one@test.com")}}))
    idx1, new1 = sync_active_to_vault("codex", 100.0, home=home, vault_root=vault)
    assert new1 is True and len(idx1["accounts"]) == 1

    (codex_dir / "auth.json").write_text(json.dumps({"tokens": {"access_token": "tok2", "id_token": _make_jwt("two@test.com")}}))
    idx2, new2 = sync_active_to_vault("codex", 200.0, home=home, vault_root=vault)
    assert new2 is True and len(idx2["accounts"]) == 2

    accts = list_vault_accounts("codex", vault_root=vault)
    assert [a["label"] for a in accts] == ["one@test.com", "two@test.com"]
    assert accts[1]["active"] is True

    ok, msg = switch_to_slot("codex", 1, home=home, vault_root=vault)
    assert ok is True and "one@test.com" in msg
    restored = json.loads((codex_dir / "auth.json").read_text())
    assert restored["tokens"]["access_token"] == "tok1"


def test_quota_reset_notifier_sends_mail_once_on_reset():
    from watcher import QuotaResetNotifier

    emails = []
    banners = []
    rn = QuotaResetNotifier(
        send_email_fn=lambda s, b, l, m=None: emails.append((s, b, l)),
        push_phone_fn=lambda t, txt, l: banners.append((t, txt, l)),
    )

    # Initial depleted reading
    s1 = {"ts": 1000.0, "quotas": [{"id": "kimi-5h", "provider": "Kimi · 5H", "remaining_pct": 8.0, "reset_time": "2026-12-10T11:00:00Z"}]}
    assert rn.process(s1, now=1000.0) == []
    assert len(emails) == 0

    # Limit resets to 100% -> triggers reset email + phone banner
    s2 = {"ts": 2000.0, "quotas": [{"id": "kimi-5h", "provider": "Kimi · 5H", "remaining_pct": 100.0, "reset_time": "2026-12-10T16:00:00Z"}]}
    assert rn.process(s2, now=2000.0) == ["kimi-5h"]
    assert len(emails) == 1 and "AI LIMIT RESET" in emails[0][0]
    assert len(banners) == 1

    # Consecutive steady cycle should not duplicate email
    s3 = {"ts": 2030.0, "quotas": [{"id": "kimi-5h", "provider": "Kimi · 5H", "remaining_pct": 100.0, "reset_time": "2026-12-10T16:00:00Z"}]}
    assert rn.process(s3, now=2030.0) == []
    assert len(emails) == 1
