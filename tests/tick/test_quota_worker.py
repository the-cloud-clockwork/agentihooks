import importlib
import os
import pickle
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("restricted", [False, True])
@pytest.mark.parametrize("states", [("OPEN", "OPEN"), ("WARNING", "CLOSED")])
@pytest.mark.parametrize("eng_demand", [0, 2])
def test_worker_capacity_matches_the_current_numeric_decision(
    tmp_path: Path, restricted: bool, states: tuple[str, str], eng_demand: int
) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")

    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=3,
        max_ci=1,
        max_plan=0,
        max_review=0,
        lanes={"master": {"agent": "codex"}},
    )
    observations = [
        capacity.Account("claude", "pool", states[0], 1, 90, 90, 3),
        capacity.Account("codex", "other", states[1], 0, None, 90, 2),
        capacity.Account("claude", "warned", "OPEN", 0, 5, 90, 3),
    ]
    agents = [AgentRecord("busy", "eng", "busy", harness="claude", account="pool")]
    demand = {"eng": eng_demand, "ci": 1, "plan": 0, "review": 0}
    requirements = {"eng": [("claude", "codex"), ("claude",)], "ci": [("codex",)]}
    allowed = {"eng": {0: {("codex", "other")}}} if restricted else None
    warned = {("claude", "warned"): "five hour"}
    expected = capacity.calculate(config, observations, agents, demand, requirements, allowed, warned)
    snapshot = quota_compute.snapshot(config, observations, agents, demand, requirements, allowed, warned)
    worker = cpu_worker.Worker(jobs=frozenset({quota_compute.JOB}))
    try:
        reply = worker.run(quota_compute.JOB, snapshot, Deadline.after(60))
    finally:
        worker.close()

    payload_bytes = len(pickle.dumps(snapshot))
    reply_bytes = len(pickle.dumps(reply.value))
    assert payload_bytes < cpu_worker.PAYLOAD_LIMIT
    assert reply_bytes < cpu_worker.REPLY_LIMIT
    print(f"quota payload {payload_bytes} bytes; reply {reply_bytes} bytes; child CPU {reply.cpu_s:.6f}s")
    assert reply.pid != os.getpid()
    assert reply.value == expected
    assert snapshot == quota_compute.snapshot(config, observations, agents, demand, requirements, allowed, warned)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_transport_rejects_an_environment_dictionary() -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")

    with pytest.raises(ValueError) as error:
        quota_compute.compute({"environment": {"HOME": "/unused"}})

    assert str(error.value) == "quota snapshot fields"


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_snapshot_contains_only_declared_plain_fields(tmp_path: Path) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")

    config = SwarmConfig("quota", str(tmp_path), max_eng=2, max_ci=1, lanes={"master": {"agent": "codex"}})
    snapshot = quota_compute.snapshot(config, [], [], None, None, None, {})

    def plain(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                assert type(key) in {str, int}
                plain(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                plain(item)
        else:
            assert type(value) in {str, int, float, bool, type(None)}

    plain(snapshot)
    assert set(snapshot) == {
        "configured",
        "busy",
        "shared",
        "observations",
        "seats",
        "harnesses",
        "demand",
        "urgent",
        "requirements",
        "accounts",
        "warned",
    }


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("field", ["configured", "observations", "seats", "requirements", "accounts"])
def test_nested_quota_transport_rejects_undeclared_policy(tmp_path: Path, field: str) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")
    config = SwarmConfig("quota", str(tmp_path), max_eng=2, max_ci=1, lanes={"master": {"agent": "codex"}})
    payload = quota_compute.snapshot(config, [], [], None, None, None, {})
    injected = {"UNDECLARED": "value"}
    if field in {"observations", "seats"}:
        payload[field] = [{"name": injected}]
    elif field == "configured":
        payload[field]["eng"] = injected
    else:
        payload[field] = {"eng": {0: injected}}

    with pytest.raises(ValueError, match="quota snapshot"):
        quota_compute.compute(payload)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize(
    ("field", "invalid", "message"),
    [
        ("configured", [], "quota snapshot mapping"),
        ("configured", {("invalid",): 1}, "quota snapshot keys"),
        ("warned", {}, "quota snapshot list"),
        ("observations", [{"name": []}], "quota snapshot record"),
        ("harnesses", {"eng": [1]}, "quota snapshot policy"),
        ("warned", [["claude", "pool"]], "quota snapshot warning"),
        ("warned", [[object()]], "quota snapshot values"),
        ("busy", {"eng": True}, "quota snapshot counts"),
        ("accounts", {"eng": []}, "quota snapshot indices"),
        ("accounts", {"eng": {"0": []}}, "quota snapshot indices"),
        ("accounts", {"eng": {0: [["claude"]]}}, "quota snapshot account"),
    ],
)
def test_quota_transport_reports_the_invalid_declared_field(
    tmp_path: Path, field: str, invalid: Any, message: str
) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")
    config = SwarmConfig("quota", str(tmp_path), max_eng=2, max_ci=1, lanes={"master": {"agent": "codex"}})
    payload = quota_compute.snapshot(config, [], [], None, None, None, {})
    payload[field] = invalid

    with pytest.raises(ValueError) as error:
        quota_compute.compute(payload)

    assert str(error.value) == message


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_snapshot_forwards_urgent_demand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")

    demand = {"eng": 2}
    urgent = {"eng": 1, "ci": 0, "plan": 0, "review": 0}
    read = Mock(return_value=urgent)
    monkeypatch.setattr(capacity.autoscale, "urgent_counts", read)
    config = SwarmConfig("quota", str(tmp_path), max_eng=2, max_ci=1, lanes={"master": {"agent": "codex"}})

    payload = quota_compute.snapshot(config, [], [], demand, None, None, {})

    assert payload["urgent"] == urgent
    assert payload["demand"] == {"eng": 2, "ci": 0, "plan": 0, "review": 0}
    read.assert_called_once_with(demand)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_numeric_capacity_preserves_sparse_demand_and_reason(tmp_path: Path) -> None:
    quota_compute = importlib.import_module("scripts.tick.quota_compute")
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=3,
        max_ci=1,
        max_plan=0,
        max_review=0,
        lanes={"master": {"agent": "codex"}},
    )
    observations = [
        capacity.Account("claude", "warning", "WARNING", 0, 90, 90, 3),
        capacity.Account("codex", "closed", "CLOSED", 0, 90, 90, 2),
        capacity.Account("claude", "api-one", "OPEN", 0, None, None, kind=capacity.API, weight=10),
        capacity.Account("codex", "api-two", "OPEN", 0, None, None, kind=capacity.API, weight=20),
    ]
    warned = {("claude", "warning"): "five hour", ("codex", "closed"): "week"}
    payload = quota_compute.snapshot(config, observations, [], {}, None, None, warned)
    payload["demand"] = {}

    decision = quota_compute.compute(payload)

    assert decision["effective"] == {"eng": 0, "ci": 0, "plan": 0, "review": 0}
    assert decision["reason"].startswith("eng and ci have no more ready tasks; accounts are closed, warning; ")
    assert decision["reason"].endswith("; Claude api is open at weight 10; Codex api is open at weight 20")
    assert (
        ", claude warning is at its five hour quota warning, codex closed is at its week quota warning; "
        in decision["reason"]
    )
    assert decision == capacity.calculate(config, observations, [], {}, warned=warned)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("master_account", [None, "declared"])
def test_runtime_snapshot_retains_the_declared_master_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, master_account: str | None
) -> None:
    from scripts.swarm.runtime import HerdrRuntime

    monkeypatch.setattr(capacity.master_pin, "with_declared", lambda config, environ: config)
    runtime = HerdrRuntime(home=tmp_path)
    monkeypatch.setattr(runtime, "quota_accounts", lambda environ, now, refresh: [])
    monkeypatch.setattr(runtime, "host", lambda: None)
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=2,
        max_ci=1,
        scaling="manual",
        lanes={"master": {"agent": "codex", **({"account": master_account} if master_account else {})}},
    )

    numeric, details = runtime.quota_snapshot(config, [], 1.0)

    assert details["master_account"] == (master_account or "")
    assert numeric["configured"]["eng"] == config.max_eng


@pytest.mark.feature("quota-rows-beside-prepare")
def test_a_quota_snapshot_uses_the_account_rows_it_is_given_and_reads_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.runtime import HerdrRuntime

    given = [capacity.Account("codex", "pool", "OPEN", 0, 80.0, 60.0, cap=3)]
    runtime = HerdrRuntime(home=tmp_path)
    asked: list[float] = []

    def read(environ: dict[str, str], now: float, refresh: bool) -> list[capacity.Account]:
        asked.append(now)
        return given

    monkeypatch.setattr(runtime, "quota_accounts", read)
    monkeypatch.setattr(runtime, "host", lambda: None)
    config = SwarmConfig("quota", str(tmp_path), max_eng=1, max_ci=0, scaling="manual")

    given_numeric, _ = runtime.quota_snapshot(config, [], 1.0, rows=given)
    assert asked == []
    assert runtime.quota_rows(1.0) == given
    read_numeric, _ = runtime.quota_snapshot(config, [], 1.0)
    assert asked == [1.0, 1.0]
    assert given_numeric == read_numeric
