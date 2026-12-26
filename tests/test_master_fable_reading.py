"""What a listing says of the Fable week of a master login: the newest reading, its reset in UTC, its age and when it is
old."""

import time
from collections.abc import Iterator
from typing import Any

import pytest

from hooks.context import quota_usage
from scripts import claude_quota_balancer as quota
from scripts import master_logins

NOW = 1_798_000_000.0
RESET = int(NOW) + 3600
WHEN = "2026-12-23 05:26 UTC"

Reading = tuple[float, float | None, int | None]


@pytest.fixture(autouse=True)
def another_time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _said(monkeypatch: pytest.MonkeyPatch, cached: Reading | None, snapshot: Reading | None) -> str:
    """The text for login one, with a reading in the router cache, one in its own snapshot, or both."""

    def result(account: str, used: float | None, reset: int | None) -> quota.ProbeResult:
        empty = quota.QuotaWindow()
        return quota.ProbeResult(account, "allowed", "NORMAL", 80, empty, empty, quota.QuotaWindow(used, reset))

    def observations(*, include_fable: bool = False) -> list[tuple[float, quota.ProbeResult]]:
        assert include_fable is True
        own = [(cached[0], result("one", *cached[1:]))] if cached else []
        return [*own, (NOW, result("other", 1.0, RESET))]

    def latest(account: str) -> tuple[float, dict[str, Any]] | None:
        if account != "one" or snapshot is None:
            return None
        window = {"used_percentage": snapshot[1], "resets_at": snapshot[2]}
        return snapshot[0], {"seven_day_overage_included": window}

    monkeypatch.setattr(quota, "cached_observations", observations)
    monkeypatch.setattr(quota_usage, "latest_snapshot", latest)
    return master_logins.fable_usage("one", NOW)


@pytest.mark.parametrize(
    ("cached", "snapshot", "said"),
    [
        ((NOW - 500, 90.0, RESET), (NOW - 60, 25.0, RESET), f"Fable 75% left, reset {WHEN}, age 60s"),
        ((NOW - 60, 25.0, RESET), (NOW - 500, 90.0, RESET), f"Fable 75% left, reset {WHEN}, age 60s"),
        ((NOW, 10.0, RESET), (NOW, 40.0, RESET), f"Fable 90% left, reset {WHEN}, age 0s"),
        ((NOW - 60, 25.0, RESET), (NOW, None, RESET), f"Fable 75% left, reset {WHEN}, age 60s"),
        (None, None, "Fable unknown, reset unknown, age unknown"),
    ],
)
def test_the_newest_reading_of_the_login_is_told(
    monkeypatch: pytest.MonkeyPatch, cached: Reading | None, snapshot: Reading | None, said: str
) -> None:
    assert _said(monkeypatch, cached, snapshot) == said


@pytest.mark.parametrize(
    ("reading", "said"),
    [
        ((NOW - 60, 80.0, int(NOW) - 1), "Fable 100% left, reset 2026-12-23 04:26 UTC, age 60s"),
        ((NOW - 60, 30.0, None), "Fable 70% left, reset unknown, age 60s"),
        ((NOW - 900, 30.0, RESET), f"Fable 70% left, reset {WHEN}, age 900s"),
        ((NOW - 901, 30.0, RESET), f"Fable unknown, reset {WHEN}, age 901s stale"),
        ((NOW - 901, 100.0, RESET), f"Fable 0% left, reset {WHEN}, age 901s stale"),
    ],
)
def test_a_reset_that_passed_and_an_old_reading_are_told(
    monkeypatch: pytest.MonkeyPatch, reading: Reading, said: str
) -> None:
    assert _said(monkeypatch, None, reading) == said
    assert _said(monkeypatch, reading, None) == said


def test_a_snapshot_without_a_fable_week_tells_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "cached_observations", lambda **_: [])
    monkeypatch.setattr(quota_usage, "latest_snapshot", lambda _: (NOW, {"seven_day": {"used_percentage": 5}}))
    assert master_logins.fable_usage("one", NOW) == "Fable unknown, reset unknown, age unknown"
