from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import metrics_swarm
from scripts.swarm.host_budget import HostSample
from scripts.swarm.metrics_outbox import Outbox, Settings
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SLUG = "scratch"
NOW = 1_800_000_000_000
LATER = NOW + 600_000


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    def host() -> HostSample:
        return HostSample(2.0, 2, 512, 1)

    def gates(*_: object) -> list[dict[str, Any]]:
        return []

    def batch(*_: object) -> metrics_swarm.LogBatch:
        return metrics_swarm.LogBatch("", 0, [])

    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", host)
    monkeypatch.setattr(metrics_swarm.gate_log, "since", gates)
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", batch)
    monkeypatch.setattr(metrics_swarm, "read_review_events", batch)
    found = RedisStore(StoreDouble())
    found.create(SwarmConfig(SLUG, ".", 0, 0))
    return found


@pytest.fixture
def box(tmp_path: Path) -> Iterator[Outbox]:
    opened = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    yield opened
    opened.close()


def spawn(store: RedisStore, name: str, lane: str, harness: str, account: str) -> None:
    store.put_agent(SLUG, AgentRecord(name, lane, "t", harness=harness, account=account, started_at=NOW))


def sample(box: Outbox, store: RedisStore, at: int) -> list[dict[str, Any]]:
    metrics_swarm.record_pass(box, SLUG, at, store, {"tasks": []}, [], {})
    return [row for row in box.recent("agent_samples", at) if row["ts_ms"] == at]


def counts(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], int]:
    return {(row["lane"], row["harness"], row["account"]): row["live"] for row in rows}


@pytest.mark.feature("metrics-live-agent-samples")
def test_the_sample_holds_one_row_per_group_and_its_totals_equal_the_registry(box: Outbox, store: RedisStore) -> None:
    spawn(store, "one", "eng", "claude", "a")
    spawn(store, "two", "eng", "claude", "a")
    spawn(store, "three", "eng", "claude", "b")
    spawn(store, "four", "eng", "codex", "c")
    spawn(store, "five", "ci", "claude", "a")
    rows = sample(box, store, NOW)
    assert len(rows) == 4
    assert counts(rows) == {
        ("eng", "claude", "a"): 2,
        ("eng", "claude", "b"): 1,
        ("eng", "codex", "c"): 1,
        ("ci", "claude", "a"): 1,
    }
    totals: Counter[tuple[str, str]] = Counter()
    for row in rows:
        totals[row["lane"], row["harness"]] += row["live"]
    assert totals == Counter((agent.lane, agent.harness) for agent in store.agents(SLUG))


@pytest.mark.feature("metrics-live-agent-samples")
def test_an_agent_that_left_the_registry_without_a_retire_event_is_not_sampled(box: Outbox, store: RedisStore) -> None:
    spawn(store, "ghost", "eng", "claude", "a")
    spawn(store, "worker", "ci", "codex", "b")
    sample(box, store, NOW)
    store.redis.hdel(store.key(SLUG, "agents"), "ghost")
    rows = sample(box, store, LATER)
    events = [row["kind"] for row in box.recent("agent_events", LATER) if row["agent"] == "ghost"]
    assert events == ["spawn"]
    assert counts(rows) == {("ci", "codex", "b"): 1}


@pytest.mark.feature("metrics-live-agent-samples")
def test_the_same_pass_repeated_adds_no_row_and_the_next_pass_adds_its_own(box: Outbox, store: RedisStore) -> None:
    spawn(store, "one", "eng", "claude", "a")
    spawn(store, "two", "ci", "claude", "a")
    first = sample(box, store, NOW)
    assert len(first) == 2
    assert sample(box, store, NOW) == first
    assert len(sample(box, store, LATER)) == 2
    assert len(box.recent("agent_samples", LATER)) == 4


@pytest.mark.feature("metrics-live-agent-samples")
def test_an_empty_registry_writes_a_single_zero_row(box: Outbox, store: RedisStore) -> None:
    sample(box, store, NOW)
    assert counts(sample(box, store, NOW)) == {("", "", ""): 0}
    assert len(box.recent("agent_samples", NOW)) == 1
