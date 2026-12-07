from copy import deepcopy
from typing import Any

import pytest

from scripts.drills.work_compare import (
    classification,
    compare_snapshots,
    duplicates,
    offered_execution,
    reclaimed_execution,
    remaining_evidence,
    validate,
)
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name


def saved(swarm: str = "drill") -> dict[str, Any]:
    resources = ("EVENTS", "DEAD", *(f"STATE_{name}" for name in SCOPED_STATE_BUCKETS))
    return {
        "version": 1,
        "captured_ms": 1000,
        "swarms": [swarm],
        "work": [],
        "starts": [],
        "events": [],
        "streams": {stream_name(swarm, name): {"messages": 0, "first_seq": 0, "last_seq": 0} for name in resources},
        "buckets": {swarm: {name: {} for name in SCOPED_STATE_BUCKETS}},
        "reclaims": {swarm: {}},
        "registry": {swarm: []},
        "dead": {stream_name(swarm, "DEAD"): {"count": 0, "ids": []}},
    }


def work_row(changes: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": "work-one",
        "kind": "spoke-work",
        "swarm": "drill",
        "key": "work-one",
        "state": "working",
        "execution": "execution-one",
        "generation": 2,
        "name": "engineer-one",
        "owner": "engineer-one",
        "task": "task-one",
        "task_generation": 4,
        "revision": 10,
        "event": "offer-one",
        "source": "redis",
        **(changes or {}),
    }


def started(execution: str = "execution-one", swarm: str = "drill", generation: int = 2) -> dict[str, Any]:
    return {
        "type": "execution.started",
        "swarm": swarm,
        "key": execution,
        "version": generation,
        "author": "hive-fallback",
        "cause": "offer-one",
        "data": {"name": "engineer-one", "hive": "hive-one", "task": "task-one", "task_generation": 4},
    }


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    "state", ["done", "settled", "dead", "cancelled", "blocked", "handed_off", "completed", "failed"]
)
def test_terminal_work_requires_matching_execution(state: str) -> None:
    old = work_row()
    after = saved()
    assert classification(old, {**old, "state": state}, after) == "settled"
    assert classification(old, {**old, "state": state, "execution": "another-execution"}, after) == "lost"
    before = saved()
    before["work"] = [{**old, "state": state}]
    assert compare_snapshots(before, after) == {
        "present": [],
        "settled": [],
        "reclaimed": [],
        "lost": [],
        "duplicates": [],
        "dead_grew": [],
    }


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    ("old_changes", "current_changes", "expected"),
    [
        ({}, {}, "present"),
        ({}, {"generation": 3}, "reclaimed"),
        ({}, {"generation": 1}, "present"),
        ({}, {"owner": "successor", "revision": 11}, "reclaimed"),
        ({}, {"owner": "successor", "revision": 10}, "present"),
        ({}, {"owner": "successor", "revision": 9}, "present"),
        ({}, {"revision": 11}, "present"),
        ({"owner": None}, {"owner": "successor", "revision": 11}, "present"),
        ({}, {"execution": "different"}, "lost"),
        ({"kind": "spoke-pending"}, {"event": "another-offer"}, "lost"),
        ({"kind": "spoke-pending"}, {"state": "settled", "revision": 11}, "settled"),
        ({"kind": "spoke-pending"}, {"state": "settled", "revision": 10}, "lost"),
        ({"kind": "spoke-pending"}, {"state": "settled", "revision": 9}, "lost"),
        ({"kind": "inbox"}, {"source": "nats", "state": "settled"}, "lost"),
        ({"kind": "inbox", "source": "nats"}, {"source": "redis"}, "present"),
    ],
)
def test_classification_fences_generation_owner_offer_and_receipt(
    old_changes: dict[str, Any], current_changes: dict[str, Any], expected: str
) -> None:
    old = work_row(old_changes)
    current = {**old, **current_changes}
    assert classification(old, current, saved()) == expected
    before, after = saved(), saved()
    before["work"], after["work"] = [old], [current]
    report = compare_snapshots(before, after)
    assert report == {
        key: [old] if key == expected else []
        for key in ("present", "settled", "reclaimed", "lost", "duplicates", "dead_grew")
    }


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    "change",
    [
        {"swarm": "other"},
        {"kind": "spoke-work"},
        {"key": "other"},
        {"generation": 3},
        {"owner": "other"},
        {"state": "working"},
    ],
)
def test_missing_execution_requires_exact_terminal_task_evidence(change: dict[str, Any]) -> None:
    old = work_row()
    terminal = {
        "swarm": "drill",
        "kind": "task",
        "key": "task-one",
        "generation": 4,
        "owner": "engineer-one",
        "state": "done",
    }
    after = saved()
    after["work"] = [terminal]
    assert remaining_evidence(old, after) == "settled"
    after["work"] = [{**terminal, **change}]
    assert remaining_evidence(old, after) == "lost"
    after["work"] = [terminal]
    assert remaining_evidence({**old, "task_generation": None}, after) == "lost"
    assert remaining_evidence({**old, "name": None}, after) == "lost"


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    "change", [{"swarm": "other"}, {"key": "other"}, {"version": 3}, {"type": "execution.started"}]
)
def test_missing_execution_exit_and_start_evidence_is_fenced(change: dict[str, Any]) -> None:
    old = work_row()
    event = {**started(), "type": "execution.exited"}
    after = saved()
    after["events"] = [event]
    assert remaining_evidence(old, after) == "settled"
    after["events"] = [{**event, **change}]
    assert remaining_evidence(old, after) == "lost"
    after["events"], after["starts"] = [], [started()]
    assert remaining_evidence(old, after) == "present"
    assert remaining_evidence({**old, "kind": "live-execution"}, after) == "lost"


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    ("change", "branch", "expected"),
    [
        ({}, "origin/preserved", True),
        ({}, "fresh", False),
        ({}, "originX/preserved", False),
        ({"swarm": "other"}, "origin/preserved", False),
        ({"kind": "spoke-work"}, "origin/preserved", False),
        ({"key": "other"}, "origin/preserved", False),
        ({"generation": 4}, "origin/preserved", False),
        ({"owner": "engineer-one"}, "origin/preserved", False),
    ],
)
def test_reclaim_requires_new_matching_claim_and_preserved_branch(
    change: dict[str, Any], branch: str, expected: bool
) -> None:
    old = work_row()
    task = {"swarm": "drill", "kind": "task", "key": "task-one", "generation": 5, "owner": "successor"}
    after = saved()
    after["work"] = [{**task, **change}]
    after["reclaims"]["drill"] = {"successor": {"continue_from": branch}}
    assert reclaimed_execution(old, after) is expected
    assert remaining_evidence(old, after) == ("reclaimed" if expected else "lost")
    assert reclaimed_execution({**old, "task_generation": None}, after) is False


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("field", ["swarm", "cause", "task", "task_generation"])
def test_reused_offer_requires_cause_task_and_generation(field: str) -> None:
    old = work_row({"kind": "spoke-pending", "generation": 4})
    event = started()
    after = saved()
    after["starts"] = [event]
    assert offered_execution(old, after) == "present"
    old.pop("task_generation")
    assert offered_execution(old, after) == "present"
    wrong = deepcopy(event)
    if field in {"task", "task_generation"}:
        wrong["data"][field] = "other"
    else:
        wrong[field] = "other"
    after["starts"] = [wrong]
    assert offered_execution(old, after) is None
    after["starts"] = [event]
    after["events"] = [{**event, "type": "execution.exited"}]
    assert offered_execution(old, after) == "settled"


@pytest.mark.feature("drill-work-ledger")
def test_duplicate_report_preserves_complete_group_identity() -> None:
    first, second = started("execution-a"), started("execution-b")
    second["data"].pop("hive")
    expected = [
        {
            "swarm": "drill",
            "name": "engineer-one",
            "generation": 2,
            "executions": [["execution-a", "hive-one"], ["execution-b", "hive-fallback"]],
        }
    ]
    unrelated = [started("other", "other"), started("new-generation", generation=3)]
    assert duplicates({"starts": [first, first, second, *unrelated]}) == expected
    before, after = saved(), saved()
    before["starts"], after["starts"] = [first], [second, *unrelated]
    assert compare_snapshots(before, after)["duplicates"] == expected


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    ("old_count", "old_ids", "new_count", "new_ids", "grew"),
    [
        (1, ["a"], 2, ["a", "b"], True),
        (1, ["a"], 1, ["b"], True),
        (2, ["a", "b"], 1, ["a"], False),
        (1, ["a"], 1, ["a"], False),
    ],
)
def test_dead_letter_report_preserves_counts_and_new_identities(
    old_count: int, old_ids: list[str], new_count: int, new_ids: list[str], grew: bool
) -> None:
    before, after = saved(), saved()
    stream = stream_name("drill", "DEAD")
    before["dead"][stream] = {"count": old_count, "ids": old_ids}
    after["dead"][stream] = {"count": new_count, "ids": new_ids}
    expected = [{"stream": stream, "before": old_count, "after": new_count, "new": sorted(set(new_ids) - set(old_ids))}]
    assert compare_snapshots(before, after)["dead_grew"] == (expected if grew else [])


@pytest.mark.feature("drill-work-ledger")
def test_new_and_missing_dead_letter_sources_are_visible() -> None:
    before, after = saved(), saved()
    stream = legacy_stream_name("drill", "DEAD")
    after["streams"][stream] = {"messages": 1, "first_seq": 1, "last_seq": 1}
    after["dead"][stream] = {"count": 1, "ids": ["new"]}
    assert compare_snapshots(before, after)["dead_grew"] == [
        {"stream": stream, "before": 0, "after": 1, "new": ["new"]}
    ]
    with pytest.raises(ValueError, match=f"^dead letter source missing: {stream}$"):
        compare_snapshots(after, before)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    "field", ["work", "starts", "events", "dead", "streams", "swarms", "buckets", "reclaims", "registry", "captured_ms"]
)
@pytest.mark.parametrize("missing", [True, False])
def test_snapshot_schema_refuses_missing_or_wrong_source_types(field: str, missing: bool) -> None:
    snapshot = saved()
    if missing:
        snapshot.pop(field)
    else:
        snapshot[field] = None
    with pytest.raises(ValueError, match=f"^missing snapshot source: {field}$"):
        validate(snapshot)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("section", ["registry", "buckets", "reclaims"])
def test_snapshot_requires_each_swarm_source(section: str) -> None:
    snapshot = saved()
    snapshot[section].pop("drill")
    expected = (
        "missing execution registry source for swarm: drill"
        if section == "registry"
        else "missing snapshot source for swarm: drill"
    )
    with pytest.raises(ValueError, match=f"^{expected}$"):
        validate(snapshot)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("bucket", SCOPED_STATE_BUCKETS)
def test_snapshot_requires_each_state_bucket(bucket: str) -> None:
    snapshot = saved()
    snapshot["buckets"]["drill"].pop(bucket)
    with pytest.raises(ValueError, match=f"^missing snapshot source: {bucket}$"):
        validate(snapshot)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("resource", ["EVENTS", "DEAD", *(f"STATE_{name}" for name in SCOPED_STATE_BUCKETS)])
@pytest.mark.parametrize("field", [None, "messages", "first_seq", "last_seq"])
def test_snapshot_requires_each_stream_and_integer_counter(resource: str, field: str | None) -> None:
    snapshot = saved()
    stream = stream_name("drill", resource)
    if field is None:
        snapshot["streams"].pop(stream)
        message = f"missing snapshot source: {resource}"
    else:
        snapshot["streams"][stream][field] = "0"
        message = f"missing snapshot source counter: {field}"
    with pytest.raises(ValueError, match=f"^{message}$"):
        validate(snapshot)


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_validation_accepts_legacy_sources_and_refuses_ambiguous_evidence() -> None:
    snapshot = saved()
    resources = ("EVENTS", "DEAD", *(f"STATE_{name}" for name in SCOPED_STATE_BUCKETS))
    for resource in resources:
        snapshot["streams"][legacy_stream_name("drill", resource)] = snapshot["streams"].pop(
            stream_name("drill", resource)
        )
    snapshot["dead"][legacy_stream_name("drill", "DEAD")] = snapshot["dead"].pop(stream_name("drill", "DEAD"))
    validate(snapshot)
    snapshot["work"] = [work_row(), work_row()]
    with pytest.raises(ValueError, match="^duplicate work identities in snapshot$"):
        validate(snapshot)
    with pytest.raises(ValueError, match="^snapshot swarm scopes differ$"):
        compare_snapshots(saved(), saved("other"))
    snapshot = saved()
    snapshot["version"] = 2
    with pytest.raises(ValueError, match="^unsupported snapshot version$"):
        validate(snapshot)
    snapshot = saved()
    snapshot["dead"].clear()
    with pytest.raises(ValueError, match="^missing snapshot source: DEAD$"):
        validate(snapshot)
