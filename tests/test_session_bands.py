import pytest

from scripts import claude_quota_balancer as balancer
from scripts import session_bands
from scripts.claude_quota_balancer import ProbeResult, QuotaWindow
from scripts.session_bands import Seat

NOW = 1_800_000_000


OPEN = session_bands.OPEN


def _result(five_left: float | None, week_left: float | None, week_resets_at: int | None = None) -> ProbeResult:
    five = None if five_left is None else 100 - five_left
    week = None if week_left is None else 100 - week_left
    return ProbeResult("a", "allowed", "NORMAL", None, QuotaWindow(five), QuotaWindow(week, week_resets_at))


def _cap(five_left: float | None, week_left: float | None) -> int:
    cap = balancer.account_cap(_result(five_left, week_left), NOW)
    assert cap is not None
    return cap


@pytest.mark.feature("no-account-session-cap")
@pytest.mark.parametrize(("five_left", "seats"), [(100, OPEN), (60, OPEN), (50, OPEN), (9.9, OPEN), (5, OPEN)])
def test_an_account_with_five_hour_room_has_no_session_cap(five_left: float, seats: int) -> None:
    assert _cap(five_left, 50) == seats
    assert _cap(five_left, 4.9) == 0


@pytest.mark.feature("no-account-session-cap")
@pytest.mark.parametrize("five_left", [4.9, 0])
def test_an_account_under_the_five_hour_floor_takes_no_new_session(five_left: float) -> None:
    assert _cap(five_left, 4.9) == 0
    assert _cap(five_left, 50) == OPEN


@pytest.mark.feature("no-account-session-cap")
@pytest.mark.parametrize(("week_left", "seats"), [(5, OPEN), (4.9, 0), (0, 0)])
def test_a_week_under_five_percent_takes_no_new_session(week_left: float, seats: int) -> None:
    assert session_bands.week_cap(week_left) == seats


def test_a_missing_week_reading_has_no_cap() -> None:
    assert session_bands.week_cap(None) is None
    assert balancer.account_cap(_result(50, None), NOW) is None


def test_a_missing_five_hour_window_caps_from_the_week_alone() -> None:
    assert _cap(None, 50) == OPEN
    assert _cap(None, 4.9) == 0


@pytest.mark.feature("no-account-session-cap")
def test_an_account_at_half_its_five_hour_window_with_ten_sessions_takes_another() -> None:
    seat = Seat("claude", "busy", _cap(50, 80), 10)
    assert seat.free > 0
    assert session_bands.pick([seat]) == seat


@pytest.mark.feature("no-account-session-cap")
def test_an_exhausted_account_takes_no_session_whatever_its_sessions() -> None:
    for five_left, week_left in ((80, 4.9), (0, 0)):
        seat = Seat("claude", "spent", _cap(five_left, week_left), 0)
        assert seat.free == 0
        assert session_bands.pick([seat]) is None


@pytest.mark.feature("no-account-session-cap")
def test_the_fewest_sessions_still_wins_among_uncapped_accounts() -> None:
    seats = [Seat("claude", "a", _cap(90, 90), 12), Seat("claude", "b", _cap(2, 30), 7)]
    assert session_bands.pick(seats) == seats[1]


def test_todays_claude_accounts_and_codex() -> None:
    today = {"ncgma": 93, "nchotma": 8, "ncsmgma": 4, "nctcc": 12, "tccgma": 19}
    assert {name: session_bands.week_cap(week) for name, week in today.items()} == {
        "ncgma": OPEN,
        "nchotma": OPEN,
        "ncsmgma": 0,
        "nctcc": OPEN,
        "tccgma": OPEN,
    }
    assert session_bands.week_cap(26) == OPEN


def test_a_passed_reset_reads_as_a_full_window():
    assert session_bands.left(96, NOW, NOW) == 100.0
    assert session_bands.left(96, NOW + 1, NOW) == 4.0
    assert session_bands.left(96, None, NOW) == 4.0
    assert session_bands.left(None, None, NOW) is None
    assert session_bands.left(None, NOW - 1, NOW) == 100.0
    assert session_bands.left(120, None, NOW) == 0.0


def test_a_reading_older_than_fifteen_minutes_is_stale():
    assert session_bands.fresh(NOW - 900, NOW)
    assert not session_bands.fresh(NOW - 901, NOW)
    assert not session_bands.fresh(None, NOW)


def test_the_next_session_goes_to_the_eligible_account_with_the_fewest_sessions():
    seats = [
        Seat("claude", "ncgma", 6, 4),
        Seat("claude", "nchotma", 6, 2),
        Seat("claude", "ncsmgma", 0, 0),
        Seat("claude", "tccgma", 6, 3),
        Seat("codex", "default", 6, 2),
    ]
    assert session_bands.pick(seats) == seats[1]
    seats[1] = Seat("claude", "nchotma", 2, 2)
    assert session_bands.pick(seats) == seats[4]
    assert session_bands.pick([Seat("claude", "a", 2, 2), Seat("claude", "b", 0, 0)]) is None


def test_ties_rotate_in_a_fixed_order_as_sessions_land():
    seats = {name: Seat("claude", name, 3, 0) for name in ("b", "a")}
    order = []
    for _ in range(4):
        chosen = session_bands.pick(seats.values())
        order.append(chosen.account)
        seats[chosen.account] = Seat("claude", chosen.account, 3, chosen.sessions + 1)
    assert order == ["a", "b", "a", "b"]


def test_a_seat_counts_its_free_places():
    assert Seat("claude", "a", 6, 4).free == 2
    assert Seat("claude", "a", 2, 3).free == 0


def test_among_equal_sessions_the_soonest_week_reset_wins():
    seats = [
        Seat("claude", "a", 6, 1, NOW + 5 * 86400),
        Seat("claude", "b", 6, 1, NOW + 3600),
        Seat("codex", "c", 6, 1),
        Seat("claude", "d", 6, 0, NOW + 6 * 86400),
    ]
    assert session_bands.pick(seats) == seats[3]
    seats[3] = Seat("claude", "d", 6, 1, NOW + 6 * 86400)
    assert session_bands.pick(seats) == seats[1]
    seats[1] = Seat("claude", "b", 1, 1, NOW + 3600)
    assert session_bands.pick(seats) == seats[0]
    seats[0] = Seat("claude", "a", 1, 1, NOW)
    assert session_bands.pick(seats) == seats[3]
    assert session_bands.pick([Seat("claude", "z", 6, 1), Seat("codex", "y", 6, 1, NOW)]).account == "y"
    assert session_bands.pick([Seat("codex", "c", 6, 1), Seat("claude", "z", 6, 1)]).account == "z"


@pytest.mark.parametrize(("five_left", "spend_by"), [(5.1, NOW), (None, NOW), (5, None), (0, None)])
def test_only_an_account_above_the_five_hour_handoff_margin_spends_its_week_first(
    five_left: float | None, spend_by: int | None
) -> None:
    assert balancer._spend_by(_result(five_left, 50, spend_by), NOW - 1) == spend_by
    assert balancer._spend_by(_result(five_left, 50, NOW + 60), NOW) == NOW + 60


def test_only_a_reset_still_ahead_counts_as_upcoming():
    assert session_bands.upcoming(NOW + 1, NOW) == NOW + 1
    assert session_bands.upcoming(NOW, NOW) is None
    assert session_bands.upcoming(None, NOW) is None


@pytest.mark.parametrize(
    ("environ", "ceiling"),
    [
        ({}, 12),
        ({"AGENTIHOOKS_HIVE_SESSION_CEILING": ""}, 12),
        ({"AGENTIHOOKS_HIVE_SESSION_CEILING": "20"}, 20),
        ({"AGENTIHOOKS_HIVE_SESSION_CEILING": "many"}, 12),
        ({"AGENTIHOOKS_HIVE_SESSION_CEILING": "-3"}, 0),
    ],
)
def test_the_hive_ceiling_comes_from_the_environment(environ, ceiling):
    assert session_bands.hive_ceiling(environ) == ceiling


@pytest.mark.feature("worker-cap-exhaustion")
def test_a_worker_with_quota_left_takes_the_full_ceiling_not_a_band() -> None:
    assert session_bands.worker_cap(98, {}) == 12
    assert session_bands.worker_cap(None, {}) is None
    assert session_bands.worker_cap(98, {"AGENTIHOOKS_HIVE_SESSION_CEILING": "20"}) == 20


@pytest.mark.feature("worker-cap-exhaustion")
def test_an_exhausted_worker_account_still_refuses() -> None:
    assert session_bands.worker_cap(4.9, {}) == 0


@pytest.mark.feature("worker-cap-exhaustion")
def test_a_worker_exactly_at_a_floor_still_runs() -> None:
    assert session_bands.worker_cap(session_bands.WEEK_FLOOR, {}) == 12
