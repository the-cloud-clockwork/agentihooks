"""The seat crons tick step fires a swarm's seat crons from its swarm keyed scheduler document, with no host runner,
while the swarm runs or is paused, each due slot once, and none while the swarm stops."""

from importlib import import_module
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import seat_crons
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import registry

SLUG = "sw"
SEAT = "master@sw"
OWNER = "master@323133-1602"
EVERY_TEN = "*/10 * * * *"
T0 = 1_800_000_000.0


def _step() -> Any:
    import_module("scripts.tick.steps.masters")
    return {step.name: step for step in registry.steps()}["seat crons"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_seat_crons() -> None:
    """The seat crons step registers in group masters on the tick lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "masters",
        "tick",
        "seat-crons-swarm-document",
        frozenset({"coordination", "inbox"}),
    )


@pytest.mark.feature("seat-crons-swarm-document")
def test_seat_crons_fire_from_the_swarm_document_while_paused_with_no_host_runner() -> None:
    """A seat cron written to the swarm document is delivered by the tick step alone, once per due slot, while the
    swarm is paused, and not at all once the swarm is stopping."""
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 2, 1))
    store.update(SLUG, state="paused")
    made = commands.add_cron(
        seat_crons.document(store, SLUG), OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0
    )
    state: dict[str, Any] = {"config": store.config(SLUG), "store": store, "slug": SLUG, "box": {}}
    call = _step().call

    def texts() -> list[str]:
        return [item.text for item in InboxStore(redis).inbox(SEAT)]

    state["now_ms"] = int(made["due"] * 1000)
    assert call(None, state.__getitem__) == [f"fired 1 seat crons of {SLUG}"]
    assert call(None, state.__getitem__) == []
    assert texts() == ["doc check"]
    assert [item.sender for item in InboxStore(redis).inbox(SEAT)] == [OWNER]
    state["now_ms"] += 600_000
    assert call(None, state.__getitem__) == [f"fired 1 seat crons of {SLUG}"]
    assert texts() == ["doc check", "doc check"]
    state["config"] = store.update(SLUG, state="stopping")
    state["now_ms"] += 600_000
    assert call(None, state.__getitem__) == []
    assert texts() == ["doc check", "doc check"]
