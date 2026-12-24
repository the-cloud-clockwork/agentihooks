import copy
import importlib.util
import os
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from scripts.routing.master_account import MasterAccount
from scripts.swarm import capacity, master_pin, preempt, quota_notice, quota_samples, tick
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import cpu_worker, quota_compute, quota_path
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict
from tests.swarm.test_quota_notice import agent, messages
from tests.swarm.test_quota_notice import store as quota_store
from tests.swarm.test_tick import FakeLedger

store = quota_store


@pytest.fixture
def base_capacity(tmp_path: Path) -> ModuleType:
    root = Path(__file__).resolve().parents[2]
    base = "origin/dev"
    source = subprocess.run(
        ["git", "show", f"{base}:scripts/swarm/capacity.py"], cwd=root, check=True, capture_output=True, text=True
    ).stdout
    target = tmp_path / "base_capacity.py"
    target.write_text(source)
    spec = importlib.util.spec_from_file_location("scripts.swarm._quota_base", target)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("declared", ["open", "warned"])
@pytest.mark.parametrize("warning", [False, True])
def test_quota_child_matches_independent_base_with_declared_master_and_warning(
    base_capacity: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: str, warning: bool
) -> None:
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=4,
        max_ci=1,
        max_plan=0,
        lanes={"master": {"agent": "claude"}, "eng": {"agent": "claude"}},
    )
    monkeypatch.setattr(capacity.master_account, "load", lambda env: {"claude": MasterAccount("claude", declared)})
    config = master_pin.with_declared(config, {})
    rows = [
        capacity.Account("claude", "open", "OPEN", 0, 90, 90, 3),
        capacity.Account("claude", "warned", "OPEN", 1, 5, 90, 3),
        capacity.Account("codex", "other", "OPEN", 0, None, 90, 3),
    ]
    warned = {("claude", "warned"): "five hour"} if warning else {}
    demand = {"eng": 4, "ci": 1, "plan": 0, "review": 0}
    expected = base_capacity.calculate(config, rows, [], demand, warned=warned)
    payload = quota_compute.snapshot(config, rows, [], demand, None, None, warned)
    worker = cpu_worker.Worker(jobs=frozenset({quota_compute.JOB}))
    try:
        reply = worker.run(quota_compute.JOB, payload, Deadline.after(60))
    finally:
        worker.close()
    assert reply.pid != os.getpid()
    assert reply.value == expected
    if warning:
        assert reply.value["placeable"]["claude"] == 3
        assert reply.value["reason"].endswith("claude warned is at its five hour quota warning")
        assert all(slot["account"] != "warned" for slots in reply.value["placements"].values() for slot in slots)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("master_harness", [None, "claude", "codex"])
def test_runtime_snapshot_preserves_absent_and_explicit_master_reservations(
    base_capacity: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, master_harness: str | None
) -> None:
    lanes: dict[str, dict[str, str]] = {} if master_harness is None else {"master": {"agent": master_harness}}
    config = SwarmConfig(
        "quota", str(tmp_path), max_eng=3, max_ci=0, max_plan=0, max_review=0, scaling="manual", lanes=lanes
    )
    rows = [capacity.Account("claude", "pool", "OPEN", 0, 90, 90, 3)]
    runtime = HerdrRuntime(home=tmp_path)
    runtime.quota_accounts = lambda *args, **kwargs: list(rows)
    monkeypatch.setattr(runtime, "host", lambda: None)
    monkeypatch.setattr(runtime, "_quota_warned", lambda: {})
    monkeypatch.setattr(master_pin, "declared", lambda environ: "")
    demand = {"eng": 3}
    expected = base_capacity.calculate(replace(config, lanes={"master": {}, **config.lanes}), rows, [], demand)

    numeric, _ = runtime.quota_snapshot(config, [], 5.0, demand)

    assert quota_compute.compute(numeric) == expected
    assert ("master" in config.lanes) is (master_harness is not None)


@pytest.fixture
def real_parent(store: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    row = agent(store)
    store.update("sw", lanes={"master": {"agent": "claude"}})
    ledger = FakeLedger([{"id": "t1", "state": "claimed", "claimed_by": row.name, "difficulty": "M"}])
    runtime = HerdrRuntime(home=tmp_path)
    readings = [capacity.Account("claude", "a", "OPEN", 1, 15, 90, 3)]
    declared = {"name": "absent"}
    runtime.quota_accounts = lambda *args, **kwargs: list(readings)
    monkeypatch.setattr(runtime, "host", lambda: None)
    monkeypatch.setattr(runtime, "_quota_warned", lambda: {})
    monkeypatch.setattr(
        capacity.master_account, "load", lambda env: {"claude": MasterAccount("claude", declared["name"])}
    )
    return SimpleNamespace(store=store, row=row, ledger=ledger, runtime=runtime, readings=readings, declared=declared)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_worker_refresh_keeps_parent_notice_dedupe_and_escalation(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = real_parent

    def no_inline(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("precomputed capacity must be applied without recomputation")

    monkeypatch.setattr(parent.runtime, "quota_capacity", no_inline)
    config = parent.store.config("sw")
    try:
        first = quota_notice.refresh(
            "sw", config, parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(60)
        )
        second = quota_notice.refresh(
            "sw", config, parent.store, parent.ledger, parent.runtime, 2000, Deadline.after(60)
        )
        parent.readings[0] = replace(parent.readings[0], five_left=90, week_left=2)
        third = quota_notice.refresh(
            "sw", config, parent.store, parent.ledger, parent.runtime, 3000, Deadline.after(60)
        )
        fourth = quota_notice.refresh(
            "sw", config, parent.store, parent.ledger, parent.runtime, 4000, Deadline.after(60)
        )
    finally:
        cpu_worker.WORKER.close()
    assert f"sent {parent.row.name} the quota hurry" in first
    assert not any("quota hurry" in text for text in second)
    assert f"early quota handoff warning sent to {parent.row.name}" in third
    assert not any("quota handoff" in text for text in fourth)
    assert len(messages(parent.store, parent.row)) == 2
    assert capacity.read(parent.store, "sw")["accounts"][0]["week_left"] == 2


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("changed", ["quota", "declared master", "reservation"])
def test_real_parent_snapshot_protects_accounts_and_master_but_retries_reservations(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    parent = real_parent
    config = parent.store.config("sw")
    calls = 0

    def run(job: str, payload: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        decision = quota_compute.compute(payload)
        if changed == "quota":
            parent.readings[0] = replace(parent.readings[0], week_left=1, state="CLOSED", cap=0)
        elif changed == "declared master":
            parent.declared["name"] = "other"
        else:
            parent.store.redis.sadd(parent.store.key("sw", preempt.WAITING), "waiting")
            parent.store.redis.set(parent.store.key("sw", preempt.EPISODE, "waiting"), 1000)
            parent.store.redis.set(parent.store.key("sw", preempt.LANE, "waiting"), "eng")
        return SimpleNamespace(value=decision, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    if changed == "reservation":
        quota_notice.refresh("sw", config, parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(60))
        assert calls == 2
        assert parent.store.redis.exists(parent.store.key("sw", "quota-capacity"))
    else:
        with pytest.raises(RevisionConflict):
            quota_notice.refresh("sw", config, parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(60))
        assert calls == 1
        assert not parent.store.redis.exists(parent.store.key("sw", "quota-capacity"))
        assert messages(parent.store, parent.row) == []


class Delegating:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def inline(job: str, payload: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
    return SimpleNamespace(value=quota_compute.compute(payload), pid=1, cpu_s=0.1)


@pytest.mark.feature("quota-first-read-outside-placing")
def test_the_first_quota_read_leaves_placing_free_and_the_shared_runtime_untouched(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = real_parent
    shared = parent.runtime
    lock = threading.Lock()
    monkeypatch.setattr(tick, "PLACING", lock)
    spawned: dict[str, Any] = {
        "_quota_accounts": [replace(parent.readings[0], sessions=2)],
        "_quota_previous": {"spawned": True},
        "_host_spent": lambda since_ms: 1,
        "_quota_ready_ids": {"eng": ["spawned"]},
        "_quota_handoffs": {},
        "_quota_preferred": {},
        "_quota_held": {"spawned": "held"},
        "_quota_spawn_owned": True,
    }
    placed: list[bool] = []
    reader = shared.quota_accounts

    def place() -> None:
        acquired = lock.acquire(timeout=2.0)
        placed.append(acquired)
        if acquired:
            vars(shared).update(spawned)
            lock.release()

    def read(*args: Any, **kwargs: Any) -> list[capacity.Account]:
        if not placed:
            seat = threading.Thread(target=place)
            seat.start()
            seat.join()
        return reader(*args, **kwargs)

    shared.quota_accounts = read
    before = {name: (id(value), copy.deepcopy(value)) for name, value in vars(shared).items() if name != "_reserving"}
    seen: dict[str, Any] = {}

    def run(job: str, payload: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        seen.update(vars(shared))
        return inline(job, payload, deadline)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    config = parent.store.config("sw")
    quota_path.refresh(
        "sw", config, parent.store, parent.ledger, Delegating(Delegating(shared)), 1000, Deadline.after(60)
    )

    assert placed == [True]
    assert set(seen) == set(before) | set(spawned) | {"_reserving"}
    for name, (identity, value) in before.items():
        if name not in spawned:
            assert id(seen[name]) == identity, name
            assert seen[name] == value, name
    for name, value in spawned.items():
        assert seen[name] is value, name
    assert parent.store.redis.exists(parent.store.key("sw", "quota-capacity"))


@pytest.mark.feature("quota-first-read-outside-placing")
def test_a_spawn_between_the_quota_sections_recomputes_before_quota_apply(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = real_parent
    shared = parent.runtime
    vars(shared)["_quota_accounts"] = list(parent.readings)
    applied: list[Any] = []
    calls: list[dict[str, Any]] = []

    def apply(*args: Any) -> list[str]:
        applied.append(args)
        return []

    def run(job: str, payload: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        calls.append(payload)
        if len(calls) == 1:
            getattr(shared, "_reserve_account")(parent.readings[0], "eng", "claude")
            parent.readings[0] = replace(parent.readings[0], sessions=parent.readings[0].sessions + 1)
        return inline(job, payload, deadline)

    monkeypatch.setattr(capacity, "apply", apply)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    config = parent.store.config("sw")
    quota_path.refresh(
        "sw", config, parent.store, parent.ledger, Delegating(Delegating(shared)), 1000, Deadline.after(60)
    )

    assert len(calls) == 2
    assert calls[1]["observations"][0]["sessions"] == parent.readings[0].sessions
    assert len(applied) == 1
    assert applied[0][6]["decision"]["accounts"][0]["sessions"] == parent.readings[0].sessions


@pytest.mark.feature("quota-first-read-outside-placing")
def test_unchanged_quota_inputs_apply_once_after_the_isolated_first_read(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = real_parent
    wrapper = Delegating(Delegating(parent.runtime))
    gathered: list[tuple[Any, dict[str, Any]]] = []
    applied: list[Any] = []
    gather, apply = quota_path.gather, capacity.apply

    def gathering(*args: Any) -> dict[str, Any]:
        found = gather(*args)
        gathered.append((args[4], found))
        return found

    def applying(*args: Any) -> list[str]:
        applied.append(args[6])
        return apply(*args)

    monkeypatch.setattr(quota_path, "gather", gathering)
    monkeypatch.setattr(capacity, "apply", applying)
    monkeypatch.setattr(cpu_worker.WORKER, "run", inline)
    config = parent.store.config("sw")
    quota_path.refresh("sw", config, parent.store, parent.ledger, wrapper, 1000, Deadline.after(60))

    (first_runtime, first), (second_runtime, second) = gathered
    assert isinstance(first_runtime, HerdrRuntime)
    assert first_runtime is not parent.runtime
    assert second_runtime is wrapper
    assert quota_path.snapshot_authority(first) == quota_path.snapshot_authority(second)
    assert len(applied) == 1
    assert applied[0] is second["prepared"]
    assert parent.store.redis.exists(parent.store.key("sw", "quota-capacity"))


@pytest.mark.feature("swarm-quota-scaling-mode")
@pytest.mark.parametrize("path", ["inline", "worker"])
@pytest.mark.parametrize(("scaling", "target"), [("auto", 6), ("quota", 3)])
def test_the_tick_paces_a_quota_swarm_by_its_stored_samples(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, path: str, scaling: str, target: int
) -> None:
    parent, now = real_parent, 1_000_000
    reset = now + 17 * 3600
    parent.readings[0] = replace(parent.readings[0], cap=6, week_left=56, week_resets_at=reset)
    for observed, left in ((now - 7200, 60.0), (now, 56.0)):
        reading = quota_samples.Sample(observed, left, reset, 2)
        parent.store.redis.rpush(quota_samples.key("claude", "a"), quota_samples.encode(reading))
    parent.store.update("sw", scaling=scaling)
    config = parent.store.config("sw")
    monkeypatch.setattr(cpu_worker.WORKER, "run", inline)
    args = ("sw", config, parent.store, parent.ledger, parent.runtime, now * 1000)
    if path == "inline":
        capacity.apply(*args)
    else:
        quota_path.refresh(*args, Deadline.after(60))

    scaled = capacity.read(parent.store, "sw")["autoscale"]
    assert f" of {target}" in scaled["reason"]
    assert scaled.get("pace") == (
        {
            "claude": {"budget": 3, "burn": 1.0, "hours": 17.0},
            "codex": {"budget": 0, "burn": None, "hours": None},
        }
        if scaling == "quota"
        else None
    )


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_a_moved_pace_reading_is_not_a_changed_quota_input() -> None:
    def found(hours: float, eng: int) -> dict[str, Any]:
        autoscale = {"ceilings": {"eng": eng}, "pace": {"claude": {"budget": 3, "burn": 1.0, "hours": hours}}}
        return {"numeric": {}, "heads": None, "reservations": [], "details": {"autoscale": autoscale}}

    assert quota_path.snapshot_authority(found(17.0, 3)) == quota_path.snapshot_authority(found(16.9, 3))
    assert quota_path.snapshot_authority(found(17.0, 3)) != quota_path.snapshot_authority(found(17.0, 2))
