"""The orphans step frees the claim of a gone agent in a pass whose reap was cut or dropped, never a live claim."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import replace
from threading import Event
from typing import Any

import pytest

from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick import engine, pool
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain
from scripts.tick.steps import CallStep, agents
from tests.helpers.seat import seat_agent
from tests.swarm.test_tick import FakeLedger, FakeRuntime, store  # noqa: F401

pytestmark = pytest.mark.unit

GONE = "engineer@a1b2c3-0009"
HELD = "engineer@a1b2c3-0010"


class _View:
    """A pass view answering the pass state."""

    def __init__(self, state: dict[str, Any]) -> None:
        """Keep the pass state."""
        self.state = state

    def read(self, domain: Domain, key: str) -> object | None:
        """Return the pass value under ``key``."""
        return self.state.get(key)


@pytest.fixture
def blocking() -> Iterator[Callable[..., list[str]]]:
    """Return a step call that runs until the test ends."""
    release = Event()

    def block(*args: Any) -> list[str]:
        """Wait for the end of the test."""
        release.wait(10.0)
        return []

    yield block
    release.set()


@pytest.mark.feature("orphan-sweep-runs-after-a-cut-reap")
@pytest.mark.parametrize("lost", ["cut", "skipped"])
def test_a_pass_whose_reap_was_lost_still_frees_only_the_claim_of_a_gone_agent(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    blocking: Callable[..., list[str]],
    lost: str,
) -> None:
    ledger = FakeLedger([{"id": "gone"}, {"id": "recorded"}, {"id": "held"}])
    recorded = store.next_name("sw", "eng")
    store.start_execution("sw", AgentRecord(recorded, "eng", "recorded", seat="eng-1@sw", started_at=1_000))
    assert store.claim("sw", "held", HELD, 600_000)
    for task, holder in (("gone", GONE), ("recorded", recorded), ("held", HELD)):
        ledger.rows[task].update(state="claimed", claimed_by=holder, claim_generation=3)
    monkeypatch.setattr(agents, "_reap", blocking)
    steps = [step for step in agents.STEPS if step.name in ("reap", "orphans")]
    if lost == "skipped":
        steps.insert(0, CallStep("ledger state", "observe", blocking))
    rows = deepcopy(ledger.rows)
    state = {"slug": "sw", "store": store, "ledger": ledger, "runtime": FakeRuntime(), "rows": rows, "now_ms": 1_000}

    with pool.running(critical_s=1.0, slow_s=2.0):
        found = engine.run_graph(steps, Context(_View(state), Deadline.after(10.0), fake_tools()))

    records = {record.name: record for record in found}
    assert getattr(records["reap"], lost)
    assert records["orphans"].outcome == engine.OK
    assert {task: (row["state"], row["claimed_by"]) for task, row in ledger.rows.items()} == {
        "gone": ("open", ""),
        "recorded": ("claimed", recorded),
        "held": ("claimed", HELD),
    }


@pytest.mark.feature("orphan-sweep-runs-after-a-cut-reap")
def test_a_retired_agents_late_reopen_keeps_the_claim_a_new_holder_took(store: RedisStore) -> None:  # noqa: F811
    ledger, runtime = FakeLedger([{"id": "t1"}]), FakeRuntime()
    agent = replace(seat_agent(store, ledger, "sw", "t1"), state="finished")
    store.put_agent("sw", agent)
    store.put_handoff("sw", "t1", "continue here", seat=agent.seat, envelope={"reason": "context"})
    rows = deepcopy(ledger.rows)
    generation = rows["t1"].get("claim_generation", 0)
    ledger.rows["t1"].update(claimed_by=HELD, claim_generation=generation + 1)

    assert agents._retire_ended("sw", store, ledger, runtime, rows, agent, 2_000) == [f"retired {agent.name}"]

    assert (ledger.rows["t1"]["state"], ledger.rows["t1"]["claimed_by"]) == ("claimed", HELD)
