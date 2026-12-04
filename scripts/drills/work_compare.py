from collections import defaultdict
from typing import Any

Record = dict[str, Any]
TERMINAL = {"done", "settled", "dead", "cancelled", "blocked", "handed_off", "completed", "failed"}


def validate(snapshot: Record) -> None:
    if snapshot.get("version") != 1:
        raise ValueError("unsupported snapshot version")
    for key, kind in (("work", list), ("starts", list), ("dead", dict), ("streams", dict), ("swarms", list)):
        if not isinstance(snapshot.get(key), kind):
            raise ValueError(f"missing snapshot source: {key}")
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


def remaining_evidence(old: Record, after: Record) -> str:
    for row in after["work"]:
        if (
            row["swarm"] == old["swarm"]
            and row["kind"] == "task"
            and row["key"] == old.get("task")
            and row.get("state") in TERMINAL
        ):
            return "settled"
    identity = (old["swarm"], old.get("execution"), old.get("generation"))
    for event in after.get("events", []):
        if (event["swarm"], event["key"], event["version"]) == identity and event["type"] == "execution.exited":
            return "settled"
    for event in after["starts"]:
        if (event["swarm"], event["key"], event["version"]) == identity:
            return "present"
    return "lost"


def classification(old: Record, current: Record | None, after: Record) -> str:
    if (
        current is None
        or (old["kind"] == "spoke-pending" and old.get("event") != current.get("event"))
        or (old.get("execution") and old["execution"] != current.get("execution"))
    ):
        return remaining_evidence(old, after)
    if current.get("state") in TERMINAL:
        return "settled"
    if old.get("generation") and current.get("generation", 0) > old["generation"]:
        return "reclaimed"
    if (
        old.get("owner")
        and current.get("owner") != old["owner"]
        and current.get("revision", 0) > old.get("revision", 0)
    ):
        return "reclaimed"
    reclaim = after.get("reclaims", {}).get(old["swarm"], {}).get(old.get("owner"))
    if reclaim and reclaim.get("task") == old["key"] and current.get("state") == "open":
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
