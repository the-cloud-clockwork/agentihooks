"""The estimate of the swarm page keeps the Doctor phase and the watched focus between two full time left writes."""

import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.doctor import loop, priming
from scripts.feature_checks import op_context_typed
from scripts.swarm import freeze, ledger_probe, ledger_watchdog, time_left
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

DOCTOR = SimpleNamespace(template=priming.TEMPLATE)
WATCHED = ["the focus on phase p1 in the watched swarm"]
KEPT = {"fix_phase": loop.FIX_PHASE, "watched": WATCHED}
RUNTIME = object()


class Estimates(LedgerClient):
    """The real client over the ledger's own time left op, applied to one ledger record held in memory."""

    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, Any] = {"rev": 0, "stamps": {}, "events": [], "members": {}}
        self.writes = 0

    def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        op_context_typed.importable()
        from scripts.swarm_ledger import ledger_core, ledger_time_left

        for op in ops or []:
            self.writes += 1
            ledger_time_left.check(op)
            doc: dict[str, Any] = {"phases": [], "followups": [], "tasks": []}
            ledger_time_left.apply(doc, op, ledger_core.Context(self.meta, self.writes))
        return {}

    def metadata(self, slug: str) -> dict[str, Any]:
        return {}

    def focus(self) -> dict[str, Any]:
        inputs = self.meta["time_left"]["inputs"]
        return {key: inputs.get(key) for key in KEPT}


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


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
    time_left.refresh("sw", store, ledger, RUNTIME, DOCTOR, {freeze.WATCHED: WATCHED})
    assert ledger.focus() == KEPT
    partial(ledger, store)
    assert ledger.focus() == KEPT
    assert ledger.writes == 1 + writes


@pytest.mark.feature("swarm-page-keeps-focus-between-estimates")
def test_a_full_write_clears_a_lifted_focus_and_the_next_probe_leaves_it_cleared(store: RedisStore) -> None:
    ledger = Estimates()
    time_left.refresh("sw", store, ledger, RUNTIME, DOCTOR, {freeze.WATCHED: WATCHED})
    time_left.refresh("sw", store, ledger, RUNTIME, SimpleNamespace(template=""), {})
    assert ledger.focus() == {"fix_phase": "", "watched": []}
    probe(ledger, store)
    assert ledger.focus() == {"fix_phase": "", "watched": []}
