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


# ── the gate itself: cached readings and the Codex usage-limit pause ──

import time  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from sellbird.brain import Brain  # noqa: E402
from sellbird.state import StateManager  # noqa: E402


def _at(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


class CachedQuota:
    """Hands back the same reading every time, like a cache that hasn't expired."""

    def __init__(self, windows):
        self.windows = windows
        self.reads = 0

    async def get_utilization(self):
        self.reads += 1
        return self.windows

    def status(self):
        return {"source": "live", "problem": "", "age_minutes": 0}


@pytest_asyncio.fixture
async def state(tmp_path):
    s = StateManager(str(tmp_path / "wake.db"))
    await s.init_db()
    return s


@pytest.mark.asyncio
async def test_reset_while_over_limit_reading_is_cached(state):
    quota = CachedQuota({"five_hour": {"utilization": 100.0, "resets_at": _at(10)},
                         "seven_day": {"utilization": 30.0, "resets_at": _at(60 * 24)}})
    brain = Brain(state)
    brain.quota = quota
    assert await brain.is_within_budget(200, max_percent=80) is False
    assert brain.budget_resets_at

    # The window resets; the cache still holds the over-limit reading.
    quota.windows["five_hour"]["resets_at"] = _at(-1)
    assert await brain.is_within_budget(200, max_percent=80) is True
    assert brain.budget_resets_at == ""


@pytest.mark.asyncio
async def test_codex_usage_pause_ends_at_the_quota_reset(state):
    quota = CachedQuota({"primary": {"utilization": 100.0, "resets_at": _at(10)}})
    brain = Brain(state)
    brain.quota = quota
    await brain._start_usage_pause(3600)

    assert await brain.is_within_budget(200, max_percent=80) is False
    # Wakes when the window resets, not an hour later.
    assert 9 * 60 < usage_limit_sleep_seconds(brain.budget_resets_at) <= 11 * 60
    assert brain._usage_limited_until - time.monotonic() < 11 * 60


@pytest.mark.asyncio
async def test_codex_usage_pause_keeps_the_hour_without_reset_data(state):
    quota = CachedQuota(None)
    brain = Brain(state)
    brain.quota = quota
    await brain._start_usage_pause(3600)

    assert await brain.is_within_budget(200, max_percent=80) is False
    assert usage_limit_sleep_seconds(brain.budget_resets_at) >= 59 * 60
