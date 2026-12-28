"""The fresh session check of the front door handoff passes on the installed code and fails once any of the four rules
it shows is taken away."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scripts.feature_checks import front_door_handoff
from scripts.handoff import transfers
from scripts.swarm import execution, fresh_proof, seat_spawn
from scripts.swarm.store import AgentRecord
from scripts.swarm_v2 import finished_seats

pytestmark = pytest.mark.unit

CHECK = "front-door-handoff"
Fault = Callable[[pytest.MonkeyPatch], None]


def _finished_written_back(patched: pytest.MonkeyPatch) -> None:
    """A finished record takes the state of any older copy, as before the repair of the master handoff."""
    rule: Any = execution._resolve  # pyright: ignore[reportPrivateUsage]

    def resolve(current: AgentRecord, agent: AgentRecord, *, revive: bool = False, taken_back: bool = False) -> Any:
        return rule(current, agent, revive=revive, taken_back=True)

    patched.setattr(execution, "_resolve", resolve)


def _handoff_not_taken(patched: pytest.MonkeyPatch) -> None:
    patched.setattr(transfers, "attach", lambda *_given, **_named: None)


def _started_in_another_seat(patched: pytest.MonkeyPatch) -> None:
    patched.setattr(seat_spawn, "seat_address", lambda slug, seat: f"{seat}-2@{slug}")


def _confirmed_by_anybody(patched: pytest.MonkeyPatch) -> None:
    rule = transfers.confirm

    def confirm(store: Any, slug: str, transfer: str, agent: AgentRecord, next_action: str, at: int) -> dict[str, Any]:
        holder: str = transfers.get(store, slug, transfer)["successor"]
        return rule(store, slug, transfer, replace(agent, name=holder), next_action, at)

    patched.setattr(transfers, "confirm", confirm)


def _confirmation_not_kept(patched: pytest.MonkeyPatch) -> None:
    rule = transfers.confirm

    def confirm(store: Any, slug: str, transfer: str, *given: Any) -> dict[str, Any]:
        before = transfers.get(store, slug, transfer)
        found = rule(store, slug, transfer, *given)
        store.redis.hset(store.key(slug, "transfers"), transfer, json.dumps(before))
        return found

    patched.setattr(transfers, "confirm", confirm)


def _started_beside_the_old_session(patched: pytest.MonkeyPatch) -> None:
    patched.setattr(finished_seats, "end", lambda *_given: set[str]())


@pytest.mark.feature("front-door-handoff-check")
def test_the_fresh_check_of_the_front_door_handoff_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is front_door_handoff.brings_up
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("front-door-handoff-check")
@pytest.mark.parametrize(
    ("fault", "point"),
    [
        (_finished_written_back, front_door_handoff.STAYS_FINISHED),
        (_handoff_not_taken, front_door_handoff.SUCCEEDS),
        (_started_in_another_seat, front_door_handoff.SUCCEEDS),
        (_confirmed_by_anybody, front_door_handoff.CONFIRMED),
        (_confirmation_not_kept, front_door_handoff.CONFIRMED),
        (_started_beside_the_old_session, front_door_handoff.ALONE),
    ],
)
def test_the_fresh_check_of_the_front_door_handoff_sees_each_rule_taken_away(
    fault: Fault, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fault(monkeypatch)
    assert front_door_handoff.missing() == point
    assert fresh_proof.CHECKS[CHECK]() is False
