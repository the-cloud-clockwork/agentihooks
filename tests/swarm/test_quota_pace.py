from dataclasses import dataclass

import pytest

from scripts.swarm import quota_pace
from scripts.swarm.capacity import Account


@dataclass(frozen=True)
class Sample:
    observed_at: float
    week_left: float
    week_resets_at: int | None
    sessions: int


@pytest.mark.feature("quota-pace-budget")
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], None),
        ([(0, 80, 100000, 2)], None),
        ([(0, 80, 100000, 2), (7199, 72, 100000, 2)], None),
        ([(0, 80, 100000, 2), (7200, 72, 100000, 2)], 2.0),
        ([(0, 80, 100000, 1), (3600, 78, 100000, 3), (7200, 72, 100000, 5)], 2.0),
        ([(0, 80, 100000, 0), (7200, 72, 100000, 0)], None),
        ([(0, 80, 100000, 2), (7200, 80, 100000, 2)], None),
        ([(0, 80, 100000, 2), (7200, 82, 100000, 2)], None),
        ([(0, 80, None, 2), (7200, 72, None, 2)], None),
        ([(0, 80, 3600, 2), (3600, 100, 100000, 2), (7200, 96, 100000, 2)], None),
        ([(0, 80, 3600, 2), (3600, 100, 100000, 2), (10800, 92, 100000, 2)], 2.0),
        ([(7200, 72, 100000, 2), (0, 80, 100000, 2)], 2.0),
        ([(0, 80, 100000, 2), (0, 80, 100000, 2), (7200, 72, 100000, 2)], None),
        ([(0, 80, 100000, 2), (3600, 82, 100000, 2), (7200, 72, 100000, 2)], None),
        ([(0, 80, 7200, 2), (7200, 72, 7200, 2)], None),
        ([(0, 80, 100000, 1), (3600, 78, 100000, 0), (7200, 78, 100000, 9)], 2.0),
        ([(0, 80, 100000, 2), (0.5, 80, 100000, 2), (7200, 72, 100000, 2)], 2.0),
        ([(0, 80, 100000, 1), (7200, 79, 100000, 1)], 0.5),
    ],
)
def test_estimate_uses_one_reset_window_and_session_hours(
    rows: list[tuple[float, float, int | None, int]], expected: float | None
) -> None:
    result = quota_pace.estimate([Sample(*row) for row in rows])
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


@pytest.mark.feature("quota-pace-budget")
@pytest.mark.parametrize(
    ("week", "hours", "burn", "cap", "kind", "expected"),
    [
        (65, 10, 2, 8, "subscription", 3),
        (25, 10, 2, 8, "subscription", 1),
        (95, 10, 2, 8, "subscription", 4),
        (95, 1, 2, 8, "subscription", 8),
        (44.9, 10, 2, 8, "subscription", 1),
        (5, 10, 2, 8, "subscription", 0),
        (4, 10, 2, 8, "subscription", 0),
        (65, 10, 2, 0, "subscription", 0),
        (65, 10, None, 8, "subscription", 8),
        (65, None, 2, 8, "subscription", 8),
        (65, 0, 2, 8, "subscription", 8),
        (65, -1, 2, 8, "subscription", 8),
        (None, 10, 2, 8, "subscription", 8),
        (65, 10, 0, 8, "subscription", 8),
        (65, 10, -2, 8, "subscription", 8),
        (65, 10, 2, None, "subscription", None),
        (25, 10, 0.5, 8, "subscription", 4),
        (6, 0.5, 2, 8, "subscription", 1),
        (64.99, 10, 2, 8, "subscription", 2),
        (6, 10, 2, 7, "api", 7),
        (None, None, None, 7, "api", 7),
    ],
)
def test_paced_cap_spreads_available_week_quota_until_reset(
    week: float | None,
    hours: float | None,
    burn: float | None,
    cap: int | None,
    kind: str,
    expected: int | None,
) -> None:
    now = 1000000.0
    account = Account(
        "claude",
        "one",
        "OPEN",
        2,
        80,
        week,
        cap,
        None if hours is None else int(now + hours * 3600),
        kind=kind,
    )
    assert quota_pace.paced_cap(account, burn, now) == expected
