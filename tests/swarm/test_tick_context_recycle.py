from dataclasses import replace

import pytest

from hooks.context import context_recycle
from scripts.swarm import commands
from scripts.swarm import tick as tick_module
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.helpers.seat import seat_agent
from tests.swarm.test_tick import FakeLedger, FakeRuntime


def seated(store: RedisStore, ledger: FakeLedger, runtime: FakeRuntime) -> None:
    """Seats a working engineer on t1 through hub admission on the tick's own hive at 1000, on pane ``w1:p1`` where
    the removed tick spawn put it, and lists it live in ``runtime``."""
    agent = seat_agent(store, ledger, "sw", "t1", hive=commands.hive_id(), clock=lambda: 1000)
    runtime.live.add(agent.name)


@pytest.fixture
def store():
    import fakeredis

    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    result.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return result


@pytest.fixture(autouse=True)
def isolated_recycling(tmp_path, monkeypatch):
    monkeypatch.setattr(context_recycle, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: None)
    monkeypatch.setattr(context_recycle, "codex_context", lambda session_id: None)


@pytest.mark.parametrize("pane", ["w1:p1", "w1:m1"])
def test_tick_bound_session_gets_handoff_without_identity_in_any_hook(store, monkeypatch, pane):
    runtime = FakeRuntime()
    runtime.conversation_ids = {pane: "bound", "unowned:pane": "unbound", f"{pane}/child": "nested"}
    ledger = FakeLedger([{"id": "t1", "lane": "eng"}])
    seated(store, ledger, runtime)
    tick_module.tick("sw", store, ledger, runtime, 1000)
    assert "bound" in {agent.conversation_id for agent in store.agents("sw")}
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 600_000)
    assert "HANDOFF PREPARATION" in context_recycle.directive("bound", {})
    assert context_recycle.gate("Bash", {"command": "git commit"}, "bound", {}) is None
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 650_000)
    assert "agentihooks swarm sw handoff" in context_recycle.directive("bound", {})
    assert "BLOCKED" in context_recycle.gate("Bash", {"command": "git commit"}, "bound", {})
    for session in ("unbound", "nested", ""):
        assert context_recycle.directive(session, {}) is None
        assert context_recycle.gate("Bash", {"command": "git commit"}, session, {}) is None


def test_tick_pins_an_already_known_conversation_without_a_prior_hook(store, monkeypatch):
    runtime = FakeRuntime()
    ledger = FakeLedger([{"id": "t1", "lane": "eng"}])
    seated(store, ledger, runtime)
    tick_module.tick("sw", store, ledger, runtime, 1000)
    agent = next(agent for agent in store.agents("sw") if agent.lane == "eng")
    store.put_agent("sw", replace(agent, conversation_id="known"))
    runtime.conversation_ids = {agent.pane_id: "known"}
    tick_module.tick("sw", store, ledger, runtime, 2000)
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 650_000)
    assert "agentihooks swarm sw handoff" in context_recycle.directive("known", {})


@pytest.mark.parametrize("compact_limit", [0, 700])
def test_the_tick_pin_follows_the_limit_of_the_swarm_while_the_session_runs(store, monkeypatch, compact_limit):
    monkeypatch.setattr("scripts.tick.engine.resting", lambda ordered, cadence: frozenset())
    runtime = FakeRuntime()
    ledger = FakeLedger([{"id": "t1", "lane": "eng"}])
    store.update("sw", compact_limit=compact_limit)
    runtime.conversation_ids = {"w1:p1": "bound"}
    seated(store, ledger, runtime)
    tick_module.tick("sw", store, ledger, runtime, 1000)
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 660_000)
    blocked = "BLOCKED" in (context_recycle.gate("Bash", {"command": "git commit"}, "bound", {}) or "")
    assert blocked is (compact_limit == 0)
    assert context_recycle.unmarked_overrun("bound", 600) == (None if compact_limit else 660_000)
    store.update("sw", compact_limit=500)
    tick_module.tick("sw", store, ledger, runtime, 2000)
    assert "550k limit" in (context_recycle.gate("Bash", {"command": "git commit"}, "bound", {}) or "")
    store.update("sw", compact_limit=900)
    tick_module.tick("sw", store, ledger, runtime, 3000)
    assert context_recycle.gate("Bash", {"command": "git commit"}, "bound", {}) is None
