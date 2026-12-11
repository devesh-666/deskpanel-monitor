from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from phone_power_guard import GuardConfig, PhoneController, evaluate_guard


IST = ZoneInfo("Asia/Kolkata")


class FakeController(PhoneController):
    def __init__(self, battery: int | None = 80, running: bool = True):
        self.battery = battery
        self.running = running
        self.actions: list[str] = []

    def read_battery_pct(self) -> int | None:
        return self.battery

    def is_app_running(self) -> bool:
        return self.running

    def close_app(self) -> bool:
        self.running = False
        self.actions.append("close")
        return True

    def start_app(self) -> bool:
        self.running = True
        self.actions.append("start")
        return True


def _ts(hour: int, minute: int = 0, day: int = 10) -> float:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).timestamp()


def test_closes_app_when_battery_below_30():
    cfg = GuardConfig()
    ctrl = FakeController(battery=29, running=True)
    state = {"mode": "active"}

    new_state = evaluate_guard(state, ctrl, cfg, now=_ts(10, 0))

    assert "close" in ctrl.actions
    assert new_state["mode"] == "low_batt_charging"
    assert new_state["closed_at"] == _ts(10, 0)
    assert new_state["next_check_at"] == _ts(14, 0)


def test_stays_closed_until_above_95_and_reopens_within_4h():
    cfg = GuardConfig()
    ctrl = FakeController(battery=95, running=False)
    state = {"mode": "low_batt_charging", "closed_at": _ts(10, 0), "next_check_at": _ts(14, 0)}

    # Exactly 95% is NOT above 95% -> stays closed
    state = evaluate_guard(state, ctrl, cfg, now=_ts(12, 30))
    assert "start" not in ctrl.actions
    assert state["mode"] == "low_batt_charging"

    # At 4h mark (14:00) with 96% (> 95%) -> reopens app
    ctrl.battery = 96
    state = evaluate_guard(state, ctrl, cfg, now=_ts(14, 0))
    assert "start" in ctrl.actions
    assert state["mode"] == "active"


def test_keeps_waiting_past_4h_if_still_not_above_95():
    cfg = GuardConfig()
    ctrl = FakeController(battery=82, running=False)
    state = {"mode": "low_batt_charging", "closed_at": _ts(10, 0), "next_check_at": _ts(14, 0)}

    state = evaluate_guard(state, ctrl, cfg, now=_ts(14, 15))
    assert "start" not in ctrl.actions
    assert state["mode"] == "low_batt_charging"

    ctrl.battery = 97
    state = evaluate_guard(state, ctrl, cfg, now=_ts(14, 45))
    assert "start" in ctrl.actions
    assert state["mode"] == "active"


def test_closes_at_7pm_and_stays_closed_overnight():
    cfg = GuardConfig()
    ctrl = FakeController(battery=85, running=True)
    state = {"mode": "active"}

    state = evaluate_guard(state, ctrl, cfg, now=_ts(19, 0))
    assert "close" in ctrl.actions
    assert state["mode"] == "night_closed"

    # Overnight at 23:30 and 06:00 next day, even at 100%, stays closed
    ctrl.battery = 100
    ctrl.actions.clear()
    state = evaluate_guard(state, ctrl, cfg, now=_ts(23, 30))
    state = evaluate_guard(state, ctrl, cfg, now=_ts(6, 0, day=11))
    assert "start" not in ctrl.actions
    assert state["mode"] == "night_closed"


def test_starts_at_9am_if_battery_ok_and_blocks_if_below_30():
    cfg = GuardConfig()
    ctrl = FakeController(battery=78, running=False)
    state = {"mode": "night_closed"}

    state = evaluate_guard(state, ctrl, cfg, now=_ts(9, 0, day=11))
    assert "start" in ctrl.actions
    assert state["mode"] == "active"

    # If battery at 9 AM is < 30%, enter low_batt_charging instead of starting
    ctrl2 = FakeController(battery=24, running=False)
    state2 = evaluate_guard({"mode": "night_closed"}, ctrl2, cfg, now=_ts(9, 0, day=11))
    assert "start" not in ctrl2.actions
    assert state2["mode"] == "low_batt_charging"


def test_handles_missing_battery_gracefully_and_closes_at_7pm():
    cfg = GuardConfig()
    ctrl = FakeController(battery=None, running=True)
    state = evaluate_guard({"mode": "active"}, ctrl, cfg, now=_ts(15, 0))
    assert state["mode"] == "active"

    state = evaluate_guard(state, ctrl, cfg, now=_ts(19, 5))
    assert "close" in ctrl.actions
    assert state["mode"] == "night_closed"
