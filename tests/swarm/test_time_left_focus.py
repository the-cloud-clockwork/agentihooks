"""The estimate of the swarm page keeps the Doctor phase and the watched focus between two full time left writes."""

import time
from collections.abc import Callable
from typing import Any

import pytest

from scripts.doctor import loop, priming
from scripts.feature_checks import page_keeps_focus
from scripts.swarm import freeze, ledger_probe, ledger_watchdog, time_left
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

WATCHED = ["the focus on phase p1 in the watched swarm"]
KEPT = {"fix_phase": loop.FIX_PHASE, "watched": WATCHED}
RUNTIME = object()


class Estimates:
    """The real client and the ledger's own time left op over one ledger record held in memory, counting the writes."""

    def __init__(self) -> None:
        self.meta: dict[str, Any] = {"rev": 0, "stamps": {}, "events": [], "members": {}}
        self.client = page_keeps_focus.client(self.meta)
        self.writes = 0

    def time_left(self, *args: Any, **named: Any) -> None:
        self.writes += 1
        self.client.time_left(*args, **named)

    def metadata(self, slug: str) -> dict[str, Any]:
        return {}

    def focus(self) -> dict[str, Any]:
        inputs = self.meta["time_left"]["inputs"]
        return {key: inputs.get(key) for key in KEPT}


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, template=priming.TEMPLATE))
    return found


def probe(ledger: Estimates, store: RedisStore) -> None:
    ledger_probe.measure(ledger, "sw", time_left.inputs_of(store, "sw", RUNTIME))


def watchdog(ledger: Estimates, store: RedisStore) -> None:
    ledger_watchdog.writes(ledger, "sw", time_left.inputs_of(store, "sw", RUNTIME), time.monotonic)


@pytest.mark.feature("swarm-page-keeps-focus-between-estimates")
@pytest.mark.parametrize(("partial", "writes"), [(probe, 1), (watchdog, ledger_watchdog.WRITES)])
def test_a_write_without_the_focus_keeps_the_one_of_the_last_full_write(
    partial: Callable[[Estimates, RedisStore], None], writes: int, store: RedisStore
) -> None:
    ledger = Estimates()
    time_left.refresh("sw", store, ledger, RUNTIME, {freeze.WATCHED: WATCHED})
    assert ledger.focus() == KEPT
    partial(ledger, store)
    assert ledger.focus() == KEPT
    assert ledger.writes == 1 + writes


@pytest.mark.feature("swarm-page-keeps-focus-between-estimates")
def test_a_full_write_clears_a_lifted_focus_and_the_next_probe_leaves_it_cleared(store: RedisStore) -> None:
    ledger = Estimates()
    time_left.refresh("sw", store, ledger, RUNTIME, {freeze.WATCHED: WATCHED})
    time_left.refresh("sw", store, ledger, RUNTIME, {})
    assert ledger.focus() == {**KEPT, "watched": []}
    probe(ledger, store)
    assert ledger.focus() == {**KEPT, "watched": []}
