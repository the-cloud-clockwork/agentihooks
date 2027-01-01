import time
from typing import Any

import pytest

from scripts.events import nats
from scripts.events.bus import CALLS_UNTIL, calls_within
from scripts.feature_checks import hub_skips_unreadable_swarm
from scripts.hub import reconciler
from scripts.swarm import fresh_proof

CHECK = "hub-skips-unreadable-swarm"
pytestmark = pytest.mark.unit


@pytest.mark.parametrize("busy_s", [0, 0.3])
@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_registered_check_sees_isolation_recovery_and_outages(
    busy_s: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = nats.NatsBus._open_view

    def late(self: Any, swarm: str, view: Any) -> None:
        if swarm == "served":
            time.sleep(busy_s)
        opened(self, swarm, view)

    monkeypatch.setattr(nats.NatsBus, "_open_view", late)
    assert fresh_proof.CHECKS[CHECK] is hub_skips_unreadable_swarm.serves_the_others
    assert hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_one_bad_swarm_stopping_healthy_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    def stopped(self: Any, kind: str) -> list[Any]:
        raise RuntimeError("one swarm stopped every read")

    monkeypatch.setattr(nats.NatsBus, "_logs", stopped)
    assert not hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_a_listing_held_to_the_limit_of_an_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    logs = nats.NatsBus._logs

    def hurried(self: Any, kind: str) -> list[Any]:
        with calls_within(nats.SWARM_OPEN_S):
            return logs(self, kind)

    monkeypatch.setattr(nats.NatsBus, "_logs", hurried)
    assert not hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_a_choice_of_swarms_held_to_the_limit_of_an_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    selected = nats.NatsBus._selected

    def hurried(self: Any, swarms: list[str]) -> list[str]:
        with calls_within(nats.SWARM_OPEN_S):
            return selected(self, swarms)

    monkeypatch.setattr(nats.NatsBus, "_selected", hurried)
    assert not hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_a_choice_of_swarms_without_a_limit_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    selected = nats.NatsBus._selected

    def unlimited(self: Any, swarms: list[str]) -> list[str]:
        token = CALLS_UNTIL.set(float("inf"))
        try:
            return selected(self, swarms)
        finally:
            CALLS_UNTIL.reset(token)

    monkeypatch.setattr(nats.NatsBus, "_selected", unlimited)
    assert not hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_total_store_failure_hidden_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    read = reconciler.event_slugs

    def hiding(store: Any, skipped: dict[str, str] | None = None) -> list[str]:
        try:
            return read(store, skipped)
        except Exception:
            return []

    monkeypatch.setattr(reconciler, "event_slugs", hiding)
    assert not hub_skips_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_check_refuses_reopening_a_failed_swarm_every_round(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats, "SWARM_RETRY_S", 0)
    assert not hub_skips_unreadable_swarm.serves_the_others()
