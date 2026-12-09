from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.routing import place, reservation
from scripts.routing.settings import FileSettings
from scripts.swarm import capacity

NOW = 1_800_000_000
RESET = NOW + 86_400


@pytest.fixture
def world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[list[capacity.Account], dict[str, str], FileSettings]:
    settings = FileSettings(tmp_path / "routing-settings.json")
    settings.set("master-account-claude", "main", "operator", NOW)
    rows: list[capacity.Account] = []
    monkeypatch.setattr(place, "_client", lambda env: None)
    monkeypatch.setattr(
        capacity, "_claude", lambda env, now, refresh=True, worker=False: [r for r in rows if r.harness == "claude"]
    )
    monkeypatch.setattr(capacity, "_codex", lambda env, now, refresh: [r for r in rows if r.harness == "codex"])
    monkeypatch.setattr(reservation, "interactive_sessions", Mock(side_effect=AssertionError("master census")))
    monkeypatch.setattr(
        reservation,
        "live_master_accounts",
        lambda harness, environ: frozenset(
            reservation.account_key(a.slug)
            for a in reservation.master_account.load_logins(environ)
            if a.harness == harness
        ),
    )
    return rows, {"AGENTIHOOKS_HOME": str(tmp_path)}, settings


def _row(
    name: str = "main",
    week_left: float | None = 70.0,
    harness: str = "claude",
    kind: str = capacity.SUBSCRIPTION,
    reset: int | None = RESET,
) -> capacity.Account:
    return capacity.Account(harness, name, "OPEN", 1, 90.0, week_left, 6, reset, kind=kind)


@pytest.mark.feature("master-login-reservation-latch")
@pytest.mark.parametrize("reader", [capacity.accounts, capacity.worker_accounts])
@pytest.mark.parametrize(("week_left", "closed"), [(71.0, False), (70.0, True), (0.0, True), (None, False)])
def test_capacity_uses_week_left_without_persistent_closure(
    world: tuple[list[capacity.Account], dict[str, str], FileSettings],
    reader: Callable[..., list[capacity.Account]],
    week_left: float | None,
    closed: bool,
) -> None:
    rows, environ, _ = world
    rows.extend([_row("before"), _row(week_left=week_left), _row("after")])
    result = reader(environ, NOW, refresh=False)
    assert [row.name for row in result] == ["before", "main", "after"]
    assert result[0] == rows[0] and result[2] == rows[2]
    assert result[1].cap == (0 if closed else 6)
    assert result[1].reserved == (reservation.WORKER_REASON if closed else "")
    assert result[1].unreserved_cap == (6 if closed else None)
    restored = capacity.unreserved(result)
    assert restored[0] == rows[0] and restored[2] == rows[2]
    assert restored[1].cap == 6
    assert restored[1].reserved == ""
    assert restored[1].unreserved_cap == (6 if closed else None)
    assert restored[1].state == ("DRAIN" if week_left == 0 else "OPEN")


@pytest.mark.feature("master-login-reservation-latch")
def test_a_reset_reading_reopens_capacity_without_a_latch(
    world: tuple[list[capacity.Account], dict[str, str], FileSettings],
) -> None:
    rows, environ, _ = world
    rows.append(_row())
    assert capacity.accounts(environ, NOW, refresh=False)[0].cap == 0
    rows[:] = [_row(week_left=100.0, reset=RESET + 604800)]
    assert capacity.accounts(environ, NOW + 60, refresh=False) == rows


@pytest.mark.feature("master-login-reservation-latch")
def test_redeclaring_slots_releases_the_old_account(
    world: tuple[list[capacity.Account], dict[str, str], FileSettings],
) -> None:
    rows, environ, settings = world
    rows.extend([_row(), _row("next")])
    assert [row.cap for row in capacity.accounts(environ, NOW, refresh=False)] == [0, 6]
    settings.set("master-account-claude", "next", "operator", NOW + 1)
    assert [row.cap for row in capacity.accounts(environ, NOW, refresh=False)] == [6, 0]


@pytest.mark.feature("master-login-reservation-latch")
def test_slot_capacity_never_closes_another_harness_or_an_api_row(
    world: tuple[list[capacity.Account], dict[str, str], FileSettings],
) -> None:
    rows, environ, _ = world
    rows.extend([_row(kind=capacity.API), _row(harness="codex")])
    assert capacity.accounts(environ, NOW, refresh=False) == rows


@pytest.mark.feature("master-login-reservation-latch")
def test_missing_week_reset_does_not_change_the_slot_gate(
    world: tuple[list[capacity.Account], dict[str, str], FileSettings],
) -> None:
    rows, environ, _ = world
    rows.append(_row(reset=None))
    first = capacity.accounts(environ, NOW, refresh=False)
    second = capacity.accounts(environ, NOW + 60, refresh=False)
    assert first == second
    assert first[0].cap == 0
