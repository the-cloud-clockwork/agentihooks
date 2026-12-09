"""The pure health computation over a plain snapshot finds what the inline health calculator and row attachment
found on the same inputs, in the same order, and finds it again in a spawned process from the pickled snapshot."""

import os
import pickle
from collections.abc import Iterator
from dataclasses import replace
from multiprocessing import get_context
from typing import Any

import pytest

from scripts.swarm.health import compute as health_compute
from scripts.swarm.health import findings as health
from scripts.swarm.health import rows as finding_rows
from scripts.swarm.health.findings import Finding, Limits
from scripts.tick import cpu_worker

pytestmark = pytest.mark.unit

MASTER = "master@a1b2c3-0001"
WORKERS = [f"engineer@a1b2c3-{n:04d}" for n in range(2, 6)]


class _SortedSet(frozenset[str]):
    def __iter__(self) -> Iterator[str]:
        return iter(sorted(frozenset.__iter__(self)))


class _ReversedSet(_SortedSet):
    def __iter__(self) -> Iterator[str]:
        return iter(reversed(tuple(super().__iter__())))


def _tasks(count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": f"t{n}",
            "title": f"task {n}",
            "phase": "p1",
            "state": ("claimed", "pr", "done", "open")[n % 4],
            "claimed_by": WORKERS[n % len(WORKERS)],
            "pr_url": f"https://example.test/pull/{n}",
        }
        for n in range(1, count + 1)
    ]


def _events(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kinds = ("task claimed", "comment added", "task pr", "task done", "claimed", "task blocked")
    return [
        {
            "kind": kinds[n % len(kinds)],
            "target": f"tasks/{task['id']}",
            "by": task["claimed_by"],
            "at": 1_000 + n * 7_919 % 100_000,
            "text": f"row {n}",
        }
        for n, task in enumerate(tasks * 3)
    ]


def _rows() -> list[dict[str, Any]]:
    return [
        {"name": MASTER, "lane": "master", "task": "", "seat": "master@sw", "idle_ticks": 0, "quiet_minutes": None},
        *(
            {
                "name": name,
                "lane": "eng",
                "task": f"t{n}",
                "seat": f"eng-{n}@sw",
                "idle_ticks": 4 * n,
                "quiet_minutes": 40 * n,
                "tool_quiet_minutes": 12 * n,
                "last_nudge_minutes": None,
                "pane_state": "idle",
            }
            for n, name in enumerate(WORKERS, start=1)
        ),
    ]


def _snapshot(count: int = 24) -> health_compute.Snapshot:
    tasks = _tasks(count)
    detected = [
        Finding("drain watch", WORKERS[0], "draining", ("left 3",), "10 minutes", 3),
        Finding("merge stall", "t2", "stalled", ("queued",), "20 minutes", 25),
        Finding("restore wait", "eng-2@sw", "waiting", ("seat",), "5 minutes", 6),
    ]
    return health_compute.Snapshot(
        {
            "tasks": tasks,
            "_meta": {"events": _events(tasks)},
            "review_rounds": {task["id"]: {"standards": n % 5} for n, task in enumerate(tasks)},
        },
        _rows(),
        {name: {"since": 40 * n, "watch": 30 * n, "act": n} for n, name in enumerate(WORKERS, start=1)},
        Limits(),
        frozenset(task["id"] for task in tasks[::5]),
        frozenset(task["id"] for task in tasks[1::4]),
        {name: 30 * n for n, name in enumerate(WORKERS)},
        detected,
    )


def _inline(snapshot: health_compute.Snapshot) -> list[Finding]:
    ledger = snapshot.ledger
    calculated: list[Finding] = health.findings(  # pyright: ignore[reportUnknownMemberType]
        ledger,
        snapshot.rows,
        snapshot.activity,
        snapshot.limits,
        snapshot.waiting,
        snapshot.green,
        snapshot.talk,
    )
    found = calculated + snapshot.detected
    return finding_rows.attach(
        found, ledger["_meta"]["events"], {task["id"]: task for task in ledger["tasks"]}, snapshot.rows
    )


def _plain(found: list[Finding]) -> list[tuple[Any, ...]]:
    return [(f.as_dict(), f.rows, f.rows_total, f.last_outcome, f.measure, f.metrics) for f in found]


@pytest.mark.feature("swarm-health-compute-snapshot")
def test_the_snapshot_compute_finds_what_the_inline_calculator_and_rows_find_in_order() -> None:
    snapshot = _snapshot()
    found = health_compute.compute(snapshot)
    assert _plain(found) == _plain(_inline(snapshot))
    assert [f.kind for f in found][-3:] == ["drain watch", "merge stall", "restore wait"]


@pytest.mark.feature("swarm-health-compute-snapshot")
def test_the_snapshot_compute_is_independent_of_waiting_and_green_iteration_order() -> None:
    snapshot = _snapshot()
    forward = replace(snapshot, waiting=_SortedSet(snapshot.waiting), green=_SortedSet(snapshot.green))
    backward = replace(snapshot, waiting=_ReversedSet(snapshot.waiting), green=_ReversedSet(snapshot.green))
    assert tuple(forward.green) == tuple(reversed(tuple(backward.green)))
    assert _plain(health_compute.compute(backward)) == _plain(health_compute.compute(forward))


def _spawned(raw: bytes) -> tuple[int, bytes]:
    return os.getpid(), pickle.dumps(health_compute.compute(pickle.loads(raw)))


@pytest.mark.feature("swarm-health-compute-snapshot")
def test_a_spawned_process_finds_the_same_ordered_findings_from_the_pickled_snapshot() -> None:
    snapshot = _snapshot()
    with get_context("spawn").Pool(1) as pool:
        pid, raw = pool.apply(_spawned, (pickle.dumps(snapshot),))
    assert pid != os.getpid()
    assert _plain(pickle.loads(raw)) == _plain(health_compute.compute(snapshot))


@pytest.mark.feature("swarm-health-compute-snapshot")
def test_a_nine_hundred_task_snapshot_and_its_findings_fit_the_worker_byte_limits() -> None:
    snapshot = _snapshot(900)
    assert len(pickle.dumps(snapshot)) < cpu_worker.PAYLOAD_LIMIT
    assert len(pickle.dumps(health_compute.compute(snapshot))) < cpu_worker.REPLY_LIMIT


@pytest.mark.feature("swarm-health-compute-snapshot")
def test_a_nine_thousand_task_ledger_with_long_fields_fits_the_health_payload() -> None:
    snapshot = _snapshot(9000)
    for task in snapshot.ledger["tasks"]:
        task["description"] = f"{task['id']} " + "details " * 1200
        task["plan"] = f"{task['id']} " + "plan " * 200
        task["proof"] = {"output": f"{task['id']} " + "evidence " * 200}
    assert len(pickle.dumps(snapshot)) > cpu_worker.PAYLOAD_LIMIT
    compact = health_compute.compact(snapshot)
    assert len(pickle.dumps(compact)) < cpu_worker.PAYLOAD_LIMIT
    assert len(compact.ledger["tasks"]) == 9000
    assert all("description" not in task and "proof" not in task for task in compact.ledger["tasks"])


@pytest.mark.feature("swarm-health-compute-snapshot")
@pytest.mark.parametrize("with_reviews", [True, False])
def test_compact_health_inputs_keep_identical_ordered_findings_and_rows(with_reviews: bool) -> None:
    snapshot = _snapshot()
    if not with_reviews:
        snapshot.ledger.pop("review_rounds")
    for number, task in enumerate(snapshot.ledger["tasks"]):
        task["description"] = "unused task details"
        task["proof"] = {"command": "measure", "output": "observed" if number % 3 else ""}
        if task["state"] == "done":
            task.pop("pr_url")
            task["kind"] = "ops"
    for event in snapshot.ledger["_meta"]["events"]:
        event["unused"] = "unused event details"
    for row in snapshot.rows:
        row["profile_decision"] = {"unused": "large classification history"}
        row["runtime_target"] = {"unused": "large routing history"}
    snapshot.rows[0].update(
        state="running",
        started_at=1,
        input_ticks=6,
        input_prompt="continue?",
        desired_route_kind="interactive",
        route_kind="pool",
        remote_control_failure={"at": 2, "message": "control failed", "unused": "details"},
        profile_decision={"master_placement": {"headless": True, "hive": "hive-one", "unused": "details"}},
    )
    snapshot.rows[1].update(
        input_ticks=6, input_prompt="approve?", pane_state="working", tool_quiet_minutes=120, last_nudge_minutes=9
    )
    snapshot.rows.extend(
        [
            {
                "name": "master@old-control",
                "lane": "master",
                "state": "running",
                "started_at": 3,
                "remote_control_failure": {"at": 2, "message": "old failure"},
            },
            {
                "name": "master@finished",
                "lane": "master",
                "state": "finished",
                "desired_route_kind": "interactive",
                "route_kind": "subscription",
                "profile_decision": {"master_placement": {"headless": True, "hive": "old-hive"}},
            },
        ]
    )
    for number, task in enumerate(snapshot.ledger["tasks"][:5]):
        task["gain"] = 5 - number
        snapshot.ledger["_meta"]["events"].append(
            {"kind": "added", "by": WORKERS[0], "target": f"tasks/{task['id']}", "at": 200000 + number}
        )
    snapshot.ledger["_meta"]["events"].extend(
        {
            "kind": "task started",
            "by": WORKERS[0],
            "target": "tasks/t1",
            "at": 300000 + number,
            "head": "base" if number < 3 else "new",
            "after": "dependency" if number == 1 else None,
        }
        for number in range(5)
    )
    snapshot.ledger["_meta"]["events"].extend(
        {
            "kind": "launch failed",
            "by": WORKERS[0],
            "target": "tasks/t1",
            "at": 400000 + number,
            "error": f"failure {number}",
        }
        for number in range(2)
    )
    snapshot.ledger["_meta"]["events"].append(
        {"kind": "comment added", "by": WORKERS[0], "target": "phases/p1", "at": 500000, "text": "phase update"}
    )
    compact = health_compute.compact(snapshot)
    original = _inline(snapshot)
    assert _plain(health_compute.compute(compact)) == _plain(original)
    assert {
        "master-rc",
        "master-headless",
        "master-fallback-auth",
        "master blocked on prompt",
        "waiting on input",
        "stalled",
    } <= {finding.kind for finding in original}
    assert [health.has_outcome(task) for task in compact.ledger["tasks"]] == [
        health.has_outcome(task) for task in snapshot.ledger["tasks"]
    ]
    assert all("unused" not in event for event in compact.ledger["_meta"]["events"])
    assert all("runtime_target" not in row for row in compact.rows)
    assert compact.rows[0]["remote_control_failure"] == {"at": 2, "message": "control failed"}
    assert compact.rows[0]["profile_decision"] == {"master_placement": {"headless": True, "hive": "hive-one"}}
    assert compact.detected == snapshot.detected


@pytest.mark.feature("swarm-health-compute-snapshot")
@pytest.mark.parametrize("value", [None, {}])
def test_compact_health_inputs_preserve_empty_detector_metadata(value: Any) -> None:
    snapshot = _snapshot()
    snapshot.rows[0].update(remote_control_failure=value, profile_decision=value)
    compact = health_compute.compact(snapshot)
    assert compact.rows[0]["remote_control_failure"] == value
    assert compact.rows[0]["profile_decision"] == value
    if value is None:
        with pytest.raises(AttributeError):
            _inline(snapshot)
        with pytest.raises(AttributeError):
            health_compute.compute(compact)
    else:
        assert _plain(health_compute.compute(compact)) == _plain(_inline(snapshot))
