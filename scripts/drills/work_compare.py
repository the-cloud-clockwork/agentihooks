from collections import defaultdict
from typing import Any

from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name

Record = dict[str, Any]
TERMINAL = {"done", "settled", "dead", "cancelled", "blocked", "handed_off", "completed", "failed"}


def validate_sources(snapshot: Record, swarm: str) -> None:
    buckets = snapshot["buckets"].get(swarm)
    if not isinstance(snapshot["registry"].get(swarm), list):
        raise ValueError(f"missing execution registry source for swarm: {swarm}")
    if not isinstance(buckets, dict) or not isinstance(snapshot["reclaims"].get(swarm), dict):
        raise ValueError(f"missing snapshot source for swarm: {swarm}")
    for name in SCOPED_STATE_BUCKETS:
        if not isinstance(snapshot["buckets"][swarm].get(name), dict):
            raise ValueError(f"missing snapshot source: {name}")
    for resource in ("EVENTS", "DEAD", *(f"STATE_{name}" for name in SCOPED_STATE_BUCKETS)):
        names = (stream_name(swarm, resource), legacy_stream_name(swarm, resource))
        stream = next((name for name in names if name in snapshot["streams"]), None)
        if stream is None or (resource == "DEAD" and stream not in snapshot["dead"]):
            raise ValueError(f"missing snapshot source: {resource}")
        for field in ("messages", "first_seq", "last_seq"):
            if not isinstance(snapshot["streams"][stream].get(field), int):
                raise ValueError(f"missing snapshot source counter: {field}")


def validate(snapshot: Record) -> None:
    if snapshot.get("version") != 1:
        raise ValueError("unsupported snapshot version")
    for key, kind in (
        ("work", list),
        ("starts", list),
        ("events", list),
        ("dead", dict),
        ("streams", dict),
        ("swarms", list),
        ("buckets", dict),
        ("reclaims", dict),
        ("registry", dict),
        ("captured_ms", int),
    ):
        if not isinstance(snapshot.get(key), kind):
            raise ValueError(f"missing snapshot source: {key}")
    if not snapshot["swarms"]:
        raise ValueError("snapshot scope is empty")
    for swarm in snapshot["swarms"]:
        validate_sources(snapshot, swarm)
    ids = [row["id"] for row in snapshot["work"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate work identities in snapshot")


def duplicates(snapshot: Record) -> list[Record]:
    starts: dict[tuple[str, str, int], set[tuple[str, str]]] = defaultdict(set)
    for event in snapshot["starts"]:
        data = event["data"]
        starts[(event["swarm"], data["name"], event["version"])].add((event["key"], data.get("hive", event["author"])))
    return [
        {
            "swarm": swarm,
            "name": name,
            "generation": generation,
            "executions": [list(value) for value in sorted(executions)],
        }
        for (swarm, name, generation), executions in sorted(starts.items())
        if len(executions) > 1
    ]


def reclaimed_execution(old: Record, after: Record) -> bool:
    if old.get("task_generation") is None:
        return False
    for row in after["work"]:
        if row["swarm"] != old["swarm"] or row["kind"] != "task" or row["key"] != old.get("task"):
            continue
        if row.get("generation", 0) <= old["task_generation"] or row.get("owner") == old.get("name"):
            continue
        reclaim = after["reclaims"][old["swarm"]].get(row.get("owner"), {})
        if reclaim.get("continue_from", "").startswith("origin/"):
            return True
    return False


def offered_execution(old: Record, after: Record) -> str | None:
    if old["kind"] != "spoke-pending":
        return None
    for event in after["starts"]:
        if (
            event["swarm"] == old["swarm"]
            and event.get("cause") == old.get("event")
            and event["data"].get("task") == old.get("task")
            and event["data"].get("task_generation") == old.get("task_generation", old.get("generation"))
        ):
            execution = {**old, "kind": "execution", "execution": event["key"], "generation": event["version"]}
            return remaining_evidence(execution, after)
    return None


def remaining_evidence(old: Record, after: Record) -> str:
    if offered := offered_execution(old, after):
        return offered
    if reclaimed_execution(old, after):
        return "reclaimed"
    for row in after["work"]:
        if (
            row["swarm"] == old["swarm"]
            and row["kind"] == "task"
            and row["key"] == old.get("task")
            and row.get("state") in TERMINAL
            and old.get("task_generation") is not None
            and row.get("generation") == old["task_generation"]
            and old.get("name")
            and row.get("owner") == old["name"]
        ):
            return "settled"
    identity = (old["swarm"], old.get("execution"), old.get("generation"))
    for event in after.get("events", []):
        if (event["swarm"], event["key"], event["version"]) == identity and event["type"] == "execution.exited":
            return "settled"
    for event in after["starts"]:
        if old["kind"] != "live-execution" and (event["swarm"], event["key"], event["version"]) == identity:
            return "present"
    return "lost"


def classification(old: Record, current: Record | None, after: Record) -> str:
    if old["kind"] == "inbox" and old.get("source") == "redis" and (not current or current.get("source") != "redis"):
        return "lost"
    if (
        current
        and current.get("state") in TERMINAL
        and (not old.get("execution") or current.get("execution") == old["execution"])
    ):
        if old["kind"] == "spoke-pending" and current.get("revision", 0) <= old.get("revision", 0):
            return remaining_evidence(old, after)
        return "settled"
    if (
        current is None
        or (old["kind"] == "spoke-pending" and old.get("event") != current.get("event"))
        or (old.get("execution") and old["execution"] != current.get("execution"))
    ):
        return remaining_evidence(old, after)
    if old.get("generation") and current.get("generation", 0) > old["generation"]:
        return "reclaimed"
    if (
        old.get("owner")
        and current.get("owner") != old["owner"]
        and current.get("revision", 0) > old.get("revision", 0)
    ):
        return "reclaimed"
    return "present"


def observation_cutoff(before: Record, after: Record) -> int | None:
    if "observations" not in before and "observations" not in after:
        return None
    starts = []
    for snapshot in (before, after):
        observations = snapshot.get("observations")
        required = {"records", "bus", *(f"ledger:{swarm}" for swarm in snapshot["swarms"])}
        if not isinstance(observations, dict) or not required <= observations.keys():
            raise ValueError("mixed snapshot observation times are missing")
        for interval in observations.values():
            if not isinstance(interval, dict):
                raise ValueError("invalid observation time interval")
            start, end = interval.get("started_ms"), interval.get("ended_ms")
            if type(start) is not int or type(end) is not int or start <= 0 or end < start:
                raise ValueError("invalid observation time interval")
            starts.append(start)
    return min(starts)


def unproven_reason(rows: list[Record], cutoff: int | None) -> str:
    if cutoff is None:
        return ""
    changes = [row.get("changed_ms") for row in rows]
    if not changes or any(type(value) is not int or value <= 0 for value in changes):
        return "source keeps no valid last change time"
    if max(changes) >= cutoff:
        return "last change is between source readings"
    return ""


def _compare_starts(before: Record, after: Record, result: Record, cutoff: int | None) -> None:
    starts = before["starts"] + after["starts"]
    for group in duplicates({"starts": starts}):
        evidence = [
            event
            for event in starts
            if event["swarm"] == group["swarm"]
            and event["data"]["name"] == group["name"]
            and event["version"] == group["generation"]
        ]
        if reason := unproven_reason(evidence, cutoff):
            result["unproven"].append({**group, "kind": "duplicate", "reason": reason})
        else:
            result["duplicates"].append(group)


def _compare_dead(before: Record, after: Record, result: Record, cutoff: int | None) -> None:
    for stream in sorted(before["dead"].keys() | after["dead"].keys()):
        old = before["dead"].get(stream, {"count": 0, "ids": []})
        current = after["dead"].get(stream)
        if current is None:
            raise ValueError(f"dead letter source missing: {stream}")
        added = sorted(set(current["ids"]) - set(old["ids"]))
        if current["count"] > old["count"] or added:
            report = {"stream": stream, "before": old["count"], "after": current["count"], "new": added}
            evidence = [{"changed_ms": current.get("changed_ms", {}).get(key)} for key in added]
            if reason := unproven_reason(evidence, cutoff):
                result["unproven"].append({**report, "kind": "dead-letter", "reason": reason})
            else:
                result["dead_grew"].append(report)


def _work_evidence(row: Record, current: Record | None, after: Record) -> list[Record]:
    evidence = [row, *([current] if current else [])]
    if row.get("execution"):
        evidence.extend(
            event
            for event in after["events"] + after["starts"]
            if event["swarm"] == row["swarm"] and event["key"] == row["execution"]
        )
    if current is None and row.get("task"):
        tasks = [
            task
            for task in after["work"]
            if task["swarm"] == row["swarm"] and task["kind"] == "task" and task["key"] == row["task"]
        ]
        evidence.extend(tasks)
        for task in tasks:
            reclaim = after["reclaims"][row["swarm"]].get(task.get("owner"))
            if reclaim:
                evidence.append(reclaim)
    return evidence


def compare_snapshots(before: Record, after: Record) -> Record:
    validate(before)
    validate(after)
    if before["swarms"] != after["swarms"]:
        raise ValueError("snapshot swarm scopes differ")
    cutoff = observation_cutoff(before, after)
    result: Record = {name: [] for name in ("present", "settled", "reclaimed", "lost", "duplicates", "dead_grew")}
    if cutoff is not None:
        result["unproven"] = []
    indexed = {row["id"]: row for row in after["work"]}
    for row in before["work"]:
        if row.get("state") in TERMINAL:
            continue
        current = indexed.get(row["id"])
        if reason := unproven_reason(_work_evidence(row, current, after), cutoff):
            result["unproven"].append({**row, "reason": reason})
        else:
            result[classification(row, current, after)].append(row)
    _compare_starts(before, after, result, cutoff)
    _compare_dead(before, after, result, cutoff)
    return result
