from collections import defaultdict
from dataclasses import dataclass
from typing import Any, cast

from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name

Record = dict[str, Any]
TERMINAL = {"done", "settled", "dead", "cancelled", "blocked", "handed_off", "completed", "failed"}
UNTIMED = "source keeps no valid last change time"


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


@dataclass(frozen=True)
class _Index:
    tasks: dict[tuple[Any, ...], list[Record]]
    keyed: dict[tuple[Any, ...], list[tuple[int, Record]]]
    caused: dict[tuple[Any, ...], list[tuple[int, Record]]]
    offers: dict[tuple[Any, ...], list[Record]]
    exited: set[tuple[Any, ...]]
    started: set[tuple[Any, ...]]


def _index(after: Record) -> _Index:
    """The records of the second copy under the keys a work row asks for, each list in the order of its source."""
    tasks = defaultdict[tuple[Any, ...], list[Record]](list)
    keyed = defaultdict[tuple[Any, ...], list[tuple[int, Record]]](list)
    caused = defaultdict[tuple[Any, ...], list[tuple[int, Record]]](list)
    offers = defaultdict[tuple[Any, ...], list[Record]](list)
    for row in after["work"]:
        if row["kind"] == "task":
            tasks[(row["swarm"], row["key"])].append(row)
    events: list[Record] = after.get("events", [])
    for position, event in enumerate(events + after["starts"]):
        data: Record = event.get("data") or {}
        offer = (event["swarm"], event.get("cause"), data.get("task"), data.get("task_generation"))
        keyed[(event["swarm"], event["key"])].append((position, event))
        caused[offer].append((position, event))
        if position >= len(events):
            offers[offer].append(event)
    return _Index(
        tasks,
        keyed,
        caused,
        offers,
        {(e["swarm"], e["key"], e["version"]) for e in events if e.get("type") == "execution.exited"},
        {(e["swarm"], e["key"], e["version"]) for e in after["starts"]},
    )


def reclaimed_execution(old: Record, after: Record, index: _Index | None = None) -> bool:
    if old.get("task_generation") is None:
        return False
    for row in (index or _index(after)).tasks.get((old["swarm"], old.get("task")), ()):
        if row.get("generation", 0) <= old["task_generation"] or row.get("owner") == old.get("name"):
            continue
        reclaim = after["reclaims"][old["swarm"]].get(row.get("owner"), {})
        if reclaim.get("continue_from", "").startswith("origin/"):
            return True
    return False


def offered_execution(old: Record, after: Record, index: _Index | None = None) -> str | None:
    if old["kind"] != "spoke-pending":
        return None
    index = index or _index(after)
    generation = old.get("task_generation", old.get("generation"))
    found = index.offers.get((old["swarm"], old.get("event"), old.get("task"), generation))
    if not found:
        return None
    execution = {**old, "kind": "execution", "execution": found[0]["key"], "generation": found[0]["version"]}
    return remaining_evidence(execution, after, index)


def remaining_evidence(old: Record, after: Record, index: _Index | None = None) -> str:
    index = index or _index(after)
    if offered := offered_execution(old, after, index):
        return offered
    if reclaimed_execution(old, after, index):
        return "reclaimed"
    for row in index.tasks.get((old["swarm"], old.get("task")), ()):
        if (
            row.get("state") in TERMINAL
            and old.get("task_generation") is not None
            and row.get("generation") == old["task_generation"]
            and old.get("name")
            and row.get("owner") == old["name"]
        ):
            return "settled"
    identity = (old["swarm"], old.get("execution"), old.get("generation"))
    if identity in index.exited:
        return "settled"
    if old["kind"] != "live-execution" and identity in index.started:
        return "present"
    return "lost"


def classification(old: Record, current: Record | None, after: Record, index: _Index | None = None) -> str:
    if old["kind"] == "task" and current is not None:
        previous, following = old.get("generation", 0), current.get("generation", 0)
        states = ("open", "claimed", "pr", "done")
        if (following < previous and (following or current.get("state") not in TERMINAL)) or (
            following == previous
            and (
                (
                    old.get("state") in states
                    and current.get("state") in states
                    and states.index(current["state"]) < states.index(old["state"])
                )
                or (
                    old.get("owner")
                    and current.get("owner") != old["owner"]
                    and (following or current.get("state") not in TERMINAL)
                )
            )
        ):
            return "lost"
    if old["kind"] == "inbox" and old.get("source") == "redis" and (not current or current.get("source") != "redis"):
        return "lost"
    if (
        current
        and current.get("state") in TERMINAL
        and (not old.get("execution") or current.get("execution") == old["execution"])
    ):
        if old["kind"] == "spoke-pending" and current.get("revision", 0) <= old.get("revision", 0):
            return remaining_evidence(old, after, index)
        return "settled"
    if (
        current is None
        or (old["kind"] == "spoke-pending" and old.get("event") != current.get("event"))
        or (old.get("execution") and old["execution"] != current.get("execution"))
    ):
        return remaining_evidence(old, after, index)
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
        return UNTIMED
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
    grouped = defaultdict[tuple[Any, ...], list[tuple[Record, int | None]]](list)
    for event, cutoff in chosen.values():
        grouped[(event["swarm"], event["data"]["name"], event["version"])].append((event, cutoff))
    for group in duplicates({"starts": before["starts"] + after["starts"]}):
        matching = grouped[(group["swarm"], group["name"], group["generation"])]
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


def _work_evidence(row: Record, current: Record | None, after: Record, index: _Index) -> list[Record]:
    evidence = list[Record]()
    if current is not None:
        evidence.append(current)
    found = dict[int, Record]()
    if row.get("execution"):
        found.update(index.keyed.get((row["swarm"], row["execution"]), ()))
    if row.get("event"):
        generation = row.get("task_generation", row.get("generation"))
        found.update(index.caused.get((row["swarm"], row["event"], row.get("task"), generation), ()))
    evidence.extend(found[position] for position in sorted(found))
    if current is None and row.get("task"):
        tasks = index.tasks.get((row["swarm"], row["task"]), [])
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
    index = _index(after)
    for row in before["work"]:
        if row.get("state") in TERMINAL and not row.get("prior_state"):
            continue
        current = indexed.get(row["id"])
        verdict = classification(row, current, after, index)
        if row["kind"] == "task" and current is not None and verdict != "lost":
            result[verdict].append(row)
            continue
        reason = unproven_reason([row], before_cut) or unproven_reason(
            _work_evidence(row, current, after, index), after_cut
        )
        if reason:
            entry = {**row, "reason": reason}
            if row["kind"] == "task":
                entry["second"] = current and {key: current.get(key) for key in ("state", "owner", "generation")}
            result["unproven"].append(entry)
        elif row.get("state") not in TERMINAL:
            result[verdict].append(row)
    _compare_starts(before, after, result, cutoffs)
    _compare_dead(before, after, result, cutoffs)
    return result


def summary(result: Record) -> Record:
    reasons: dict[str, int] = defaultdict(int)
    for row in result.get("unproven", []):
        reasons[f"{row['kind']}: {row['reason']}"] += 1
    identity = (
        "id",
        "kind",
        "swarm",
        "key",
        "state",
        "name",
        "owner",
        "task",
        "task_generation",
        "execution",
        "generation",
        "event",
        "source",
        "revision",
        "changed_ms",
    )
    return {
        **{name: len(rows) for name, rows in result.items()},
        "unproven_reasons": dict(sorted(reasons.items())),
        "lost_rows": [{key: row[key] for key in identity if key in row} for row in result["lost"]],
        "untimed_rows": [
            {key: row[key] for key in (*identity, "stream", "new", "second") if key in row}
            for row in result.get("unproven", [])
            if row["reason"] == UNTIMED
        ],
    }
