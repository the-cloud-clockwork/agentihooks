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


def compare_snapshots(before: Record, after: Record) -> Record:
    validate(before)
    validate(after)
    if before["swarms"] != after["swarms"]:
        raise ValueError("snapshot swarm scopes differ")
    result: Record = {name: [] for name in ("present", "settled", "reclaimed", "lost", "duplicates", "dead_grew")}
    indexed = {row["id"]: row for row in after["work"]}
    for row in before["work"]:
        if row.get("state") not in TERMINAL:
            result[classification(row, indexed.get(row["id"]), after)].append(row)
    result["duplicates"] = duplicates({"starts": before["starts"] + after["starts"]})
    for stream in sorted(before["dead"].keys() | after["dead"].keys()):
        old = before["dead"].get(stream, {"count": 0, "ids": []})
        current = after["dead"].get(stream)
        if current is None:
            raise ValueError(f"dead letter source missing: {stream}")
        added = sorted(set(current["ids"]) - set(old["ids"]))
        if current["count"] > old["count"] or added:
            result["dead_grew"].append(
                {"stream": stream, "before": old["count"], "after": current["count"], "new": added}
            )
    return result
