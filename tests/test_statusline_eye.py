"""Eye time split per AW day in the Claude Code status line."""

import importlib.util
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "home/.claude/scripts/statusline.py"
spec = importlib.util.spec_from_file_location("statusline", SCRIPT)
statusline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(statusline)


@pytest.fixture(autouse=True)
def stockholm_tz(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Stockholm")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def local(*ymdhm):
    return time.mktime((*ymdhm, 0, 0, 0, -1))


def test_periods_split_at_the_aw_day_start_not_midnight():
    periods = statusline.day_periods(local(2026, 12, 7, 22, 0), local(2026, 12, 8, 10, 0), 4.0)
    assert [(d, a, b) for d, a, b in periods] == [
        ("2026-12-07", local(2026, 12, 7, 22, 0), local(2026, 12, 8, 4, 0)),
        ("2026-12-08", local(2026, 12, 8, 4, 0), local(2026, 12, 8, 10, 0)),
    ]


def test_one_hour_past_midnight_still_belongs_to_the_previous_day():
    periods = statusline.day_periods(local(2026, 12, 7, 23, 0), local(2026, 12, 8, 1, 0), 4.0)
    assert [d for d, _, _ in periods] == ["2026-12-07"]


def test_single_day_has_no_suffix():
    assert statusline.eye_days_suffix([["2026-12-08", 900]], "2026-12-08") == ""


def test_days_under_a_minute_are_ignored():
    assert statusline.eye_days_suffix([["2026-12-07", 30], ["2026-12-08", 900]], "2026-12-08") == ""


def test_two_days_name_yesterday_and_today():
    assert statusline.eye_days_suffix([["2026-12-07", 3600], ["2026-12-08", 900]], "2026-12-08") == " (1h00m yesterday, 15m today)"


def test_today_comes_from_now_not_the_last_queried_period():
    days = [["2026-12-07", 3600], ["2026-12-08", 900], ["2026-12-09", 0]]
    assert statusline.eye_days_suffix(days, "2026-12-08") == " (1h00m yesterday, 15m today)"


def test_idle_today_still_names_yesterday():
    days = [["2026-12-06", 600], ["2026-12-07", 900], ["2026-12-08", 0]]
    assert statusline.eye_days_suffix(days, "2026-12-08") == " (10m Sun, 15m yesterday)"


def test_boundary_is_wall_clock_on_dst_nights():
    spring = statusline.day_periods(local(2026, 3, 28, 22, 0), local(2026, 3, 29, 6, 0), 4.0)
    assert spring[0][2] == local(2026, 3, 29, 4, 0)
    assert time.localtime(spring[0][2]).tm_hour == 4
    autumn = statusline.day_periods(local(2026, 10, 24, 22, 0), local(2026, 10, 25, 6, 0), 4.0)
    assert time.localtime(autumn[0][2]).tm_hour == 4
    assert [d for d, _, _ in autumn] == ["2026-10-24", "2026-10-25"]


def test_more_than_three_days_keeps_the_last_three():
    days = [["2026-12-01", 600], ["2026-12-03", 120], ["2026-12-07", 3600], ["2026-12-08", 900]]
    assert statusline.eye_days_suffix(days, "2026-12-08") == " (…, 2m Thu, 1h00m yesterday, 15m today)"
