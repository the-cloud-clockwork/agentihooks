from collections import defaultdict
from typing import Any, cast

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


def observation_cutoff(before: Record, after: Record) -> tuple[int, int] | None:
    if "observations" not in before and "observations" not in after:
        return None
    cutoffs = list[int]()
    for snapshot in (before, after):
        raw = snapshot.get("observations")
        required = {"records", "bus", *(f"ledger:{swarm}" for swarm in snapshot["swarms"])}
        if not isinstance(raw, dict) or not required <= raw.keys():
            raise ValueError("mixed snapshot observation times are missing")
        observations = cast(dict[str, Any], raw)
        for value in observations.values():
            if not isinstance(value, dict):
                raise ValueError("invalid observation time interval")
            interval = cast(Record, value)
            start, end = interval.get("started_ms"), interval.get("ended_ms")
            if type(start) is not int or type(end) is not int or start <= 0 or end < start:
                raise ValueError("invalid observation time interval")
        record = observations["records"]
        cut = record.get("cut_ms", record["ended_ms"])
        if type(cut) is not int or not record["started_ms"] <= cut <= record["ended_ms"]:
            raise ValueError("invalid records source cut time")
        cutoffs.append(min(cut, observations["bus"]["started_ms"]))
    return cutoffs[0], cutoffs[1]


def unproven_reason(rows: list[Record], cutoff: int | None) -> str:
    if cutoff is None or not rows:
        return ""
    changes = [row.get("changed_ms") for row in rows]
    if any(type(value) is not int or value <= 0 for value in changes):
        return "source keeps no valid last change time"
    if max(cast(list[int], changes)) >= cutoff:
        return "last change is between source readings"
    return ""


def _compare_starts(before: Record, after: Record, result: Record, cutoffs: tuple[int, int] | None) -> None:
    chosen = dict[tuple[str, str, int, str], tuple[Record, int | None]]()
    bounds = cutoffs if cutoffs is not None else (None, None)
    for snapshot, cutoff in zip((before, after), bounds, strict=True):
        for event in snapshot["starts"]:
            identity = (event["swarm"], event["key"], event["version"], event["data"].get("hive", event["author"]))
            chosen[identity] = event, cutoff
    for group in duplicates({"starts": before["starts"] + after["starts"]}):
        matching = [
            (event, cutoff)
            for event, cutoff in chosen.values()
            if event["swarm"] == group["swarm"]
            and event["data"]["name"] == group["name"]
            and event["version"] == group["generation"]
        ]
        reason = next((why for event, cutoff in matching if (why := unproven_reason([event], cutoff))), "")
        if reason:
            result["unproven"].append({**group, "kind": "duplicate", "reason": reason})
        else:
            result["duplicates"].append(group)


def _compare_dead(before: Record, after: Record, result: Record, cutoffs: tuple[int, int] | None) -> None:
    cutoff = cutoffs[1] if cutoffs is not None else None
    for stream in sorted(before["dead"].keys() | after["dead"].keys()):
        old = before["dead"].get(stream, {"count": 0, "ids": []})
        current = after["dead"].get(stream)
        if current is None:
            raise ValueError(f"dead letter source missing: {stream}")
        added = sorted(set(current["ids"]) - set(old["ids"]))
        if current["count"] > old["count"] or added:
            report = {"stream": stream, "before": old["count"], "after": current["count"], "new": added}
            evidence = [{"changed_ms": current.get("changed_ms", {}).get(key)} for key in added]
            reason = (
                "growth has no timed identity"
                if cutoff is not None and not evidence
                else unproven_reason(evidence, cutoff)
            )
            if reason:
                result["unproven"].append({**report, "kind": "dead-letter", "reason": reason})
            else:
                result["dead_grew"].append(report)


def _work_evidence(row: Record, current: Record | None, after: Record) -> list[Record]:
    evidence = list[Record]()
    if current is not None:
        evidence.append(current)
    for event in after["events"] + after["starts"]:
        if event["swarm"] != row["swarm"]:
            continue
        execution = row.get("execution") and event["key"] == row["execution"]
        offered = (
            row.get("event")
            and event.get("cause") == row["event"]
            and event["data"].get("task") == row.get("task")
            and event["data"].get("task_generation") == row.get("task_generation", row.get("generation"))
        )
        if execution or offered:
            evidence.append(event)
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
    cutoffs = observation_cutoff(before, after)
    before_cut, after_cut = cutoffs if cutoffs is not None else (None, None)
    result: Record = {name: [] for name in ("present", "settled", "reclaimed", "lost", "duplicates", "dead_grew")}
    if cutoffs is not None:
        result["unproven"] = list[Record]()
    indexed = {row["id"]: row for row in after["work"]}
    for row in before["work"]:
        reason = unproven_reason([row], before_cut)
        if row.get("state") in TERMINAL and not row.get("prior_state"):
            continue
        current = indexed.get(row["id"])
        reason = reason or unproven_reason(_work_evidence(row, current, after), after_cut)
        if reason:
            result["unproven"].append({**row, "reason": reason})
        elif row.get("state") not in TERMINAL:
            result[classification(row, current, after)].append(row)
    _compare_starts(before, after, result, cutoffs)
    _compare_dead(before, after, result, cutoffs)
    return result
