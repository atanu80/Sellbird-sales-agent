"""After the usage limit stops a cycle, Sellbird wakes when the window resets."""
from datetime import datetime, timedelta, timezone

from sellbird.brain import _earliest_reset
from sellbird.main import USAGE_LIMIT_MAX_SLEEP, usage_limit_sleep_seconds

NOW = datetime(2026, 1, 5, 4, 30, tzinfo=timezone.utc)


def test_wakes_a_minute_after_the_reset():
    resets = (NOW + timedelta(minutes=20)).isoformat()
    assert usage_limit_sleep_seconds(resets, NOW) == 21 * 60


def test_never_waits_more_than_an_hour():
    resets = (NOW + timedelta(days=3)).isoformat()
    assert usage_limit_sleep_seconds(resets, NOW) == USAGE_LIMIT_MAX_SLEEP


def test_reset_already_passed_waits_a_minute():
    resets = (NOW - timedelta(minutes=5)).isoformat()
    assert usage_limit_sleep_seconds(resets, NOW) == 60


def test_unknown_reset_keeps_the_hour():
    assert usage_limit_sleep_seconds("", NOW) == USAGE_LIMIT_MAX_SLEEP
    assert usage_limit_sleep_seconds("not a time", NOW) == USAGE_LIMIT_MAX_SLEEP


def test_naive_and_z_times_read_as_utc():
    assert usage_limit_sleep_seconds("2026-01-05T04:40:00", NOW) == 11 * 60
    assert usage_limit_sleep_seconds("2026-01-05T04:40:00Z", NOW) == 11 * 60


def test_earliest_reset_only_counts_windows_over_the_limit():
    windows = {
        "five_hour": {"utilization": 100.0, "resets_at": "2026-01-05T05:30:00+00:00"},
        "seven_day": {"utilization": 40.0, "resets_at": "2026-01-05T04:45:00+00:00"},
    }
    assert _earliest_reset(windows, 90) == "2026-01-05T05:30:00+00:00"


def test_earliest_reset_picks_the_soonest_over_limit_window():
    windows = {
        "five_hour": {"utilization": 95.0, "resets_at": "2026-01-05T06:00:00Z"},
        "seven_day": {"utilization": 92.0, "resets_at": "2026-01-09T06:00:00Z"},
    }
    assert _earliest_reset(windows, 90) == "2026-01-05T06:00:00+00:00"


def test_earliest_reset_empty_without_times():
    assert _earliest_reset({"five_hour": {"utilization": 99.0, "resets_at": ""}}, 90) == ""
