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
from scripts.swarm import capacity, master_pin, quota_notice, quota_samples, tick
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import cpu_worker, quota_compute, quota_path
from scripts.tick.deadline import Deadline
from tests.swarm.test_quota_notice import agent, messages
from tests.swarm.test_quota_notice import store as quota_store
from tests.swarm.test_tick import FakeLedger

store = quota_store


def _git(root: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True).stdout


def _base_source(root: Path) -> str:
    """The capacity module at the commit where HEAD left dev, or at HEAD's parent in a shallow checkout that holds no
    common commit, so the base is never newer than HEAD."""
    base = _git(root, "merge-base", "HEAD", "origin/dev", check=False).strip() or "HEAD^"
    return _git(root, "show", f"{base}:scripts/swarm/capacity.py")


@pytest.fixture
def base_capacity(tmp_path: Path) -> ModuleType:
    target = tmp_path / "base_capacity.py"
    target.write_text(_base_source(Path(__file__).resolve().parents[2]))
    spec = importlib.util.spec_from_file_location("scripts.swarm._quota_base", target)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("shared", [True, False], ids=["common base", "no common commit"])
def test_the_base_stays_the_heads_own_when_dev_moves_on_after_it(tmp_path: Path, shared: bool) -> None:
    def commit(source: str) -> None:
        module.write_text(source)
        _git(tmp_path, "add", ".")
        _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "c")

    module = tmp_path / "scripts/swarm/capacity.py"
    module.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "head")
    commit("base")
    _git(tmp_path, "checkout", "-q", *(["-b", "dev"] if shared else ["--orphan", "dev"]))
    commit("moved on")
    _git(tmp_path, "update-ref", "refs/remotes/origin/dev", "dev")
    _git(tmp_path, "checkout", "-q", "head")
    commit("head")
    assert _base_source(tmp_path) == "base"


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


class Delegating:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def inline(job: str, payload: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
    return SimpleNamespace(value=quota_compute.compute(payload), pid=1, cpu_s=0.1)


@pytest.mark.feature("quota-single-bounded-reading")
def test_one_quota_reading_reaches_the_runtime_behind_its_wrappers_and_stores_a_decision(
    real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = real_parent
    shared = parent.runtime
    lock = threading.Lock()
    held: list[bool] = []
    reader = shared.quota_accounts

    def read(*args: Any, **kwargs: Any) -> list[capacity.Account]:
        held.append(lock.locked())
        return reader(*args, **kwargs)

    shared.quota_accounts = read
    monkeypatch.setattr(tick, "PLACING", lock)
    monkeypatch.setattr(cpu_worker.WORKER, "run", inline)
    config = parent.store.config("sw")
    quota_path.refresh(
        "sw", config, parent.store, parent.ledger, Delegating(Delegating(shared)), 1000, Deadline.after(60)
    )

    assert held == [True]
    assert vars(shared)["_quota_accounts"] == parent.readings
    stored = capacity.read(parent.store, "sw")
    assert vars(shared)["_quota_allocations"] == stored["allocation"]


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
