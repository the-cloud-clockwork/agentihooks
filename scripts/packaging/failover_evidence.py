import argparse
import json
import math
import re
from pathlib import Path
from typing import Any, TypeGuard

from scripts.swarm import seat_crons

SERVICES = ("ledger", "inbox", "bus", "brain", "herdr", "serena")
LIVE = {"master:master", "master:master-2", "login", "remote-control", "merge", "service:brain", "service:serena"}
SCENARIOS = ("silence", "drain", "scheduler-death", "fallback", "stale-return")
WORKSTATION = re.compile(r"/workstation(?![\w-])")


class EvidenceError(ValueError):
    pass


def crons() -> tuple[str, ...]:
    return tuple(cron.name for cron in seat_crons.CRONS)


def inventory() -> tuple[str, ...]:
    return (
        "master:master",
        "master:master-2",
        "login",
        "remote-control",
        "scheduler",
        "payloads",
        "merge",
        *(f"cron:{name}" for name in crons()),
        *(f"service:{name}" for name in SERVICES),
    )


def mapping(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def listing(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise EvidenceError(f"invalid {label}")
    return float(value)


def validate_details(duty: str, details: dict[str, Any], host: str) -> None:
    if duty.startswith("service:") and not details.get("receipt"):
        raise EvidenceError(f"{duty}: missing service receipt")
    if duty == "scheduler":
        if not details.get("dispatch_token") or details.get("dispatch_token") != details.get("current_token"):
            raise EvidenceError("scheduler: stale lease dispatch")
        if details.get("holder") != host:
            raise EvidenceError("scheduler: lease holder differs from observing host")
        if not details.get("seat"):
            raise EvidenceError("scheduler: lease names no seat")
    if duty.startswith("cron:") or duty == "payloads":
        if not details.get("receipt"):
            raise EvidenceError(f"{duty}: missing payload receipt")
    if duty.startswith("cron:"):
        if not all(details.get(key) for key in ("occurrence", "payload_sha256", "disposition")):
            raise EvidenceError(f"{duty}: incomplete occurrence receipt")
    if duty in LIVE and not details.get("receipt"):
        raise EvidenceError(f"{duty}: missing live receipt")
    if duty == "merge" and not all(details.get(key) for key in ("url", "merged_at", "head", "merge_commit")):
        raise EvidenceError("merge: incomplete live merge receipt")


def validate_row(row: dict[str, Any], *, live: bool) -> None:
    duty = row["duty"]
    if row.get("status") not in {"passed", "unproven"}:
        raise EvidenceError(f"{duty}: failed or invalid status")
    if not all(row.get(key) for key in ("host", "source", "command", "output")):
        raise EvidenceError(f"{duty}: missing provenance")
    number(row.get("at"), f"{duty} timestamp")
    details = row.get("details")
    if not mapping(details):
        raise EvidenceError(f"{duty}: missing details")
    if row["status"] == "unproven":
        return
    if row["host"] == "workstation" or WORKSTATION.search(json.dumps(details)):
        raise EvidenceError(f"{duty}: workstation dependency")
    if (duty in LIVE or live) and row["source"] != "live":
        raise EvidenceError(f"{duty}: fixture cannot prove live behavior")
    validate_details(duty, details, row["host"])


def validate_isolation(record: dict[str, Any]) -> None:
    isolation = record.get("isolation", {})
    shared = isolation.get("shared")
    if isolation.get("writable_mounts") != [] or shared != ["cluster", "nats", "redis"]:
        raise EvidenceError("isolation: undeclared shared dependency or writable mount")
    expected = "reachable" if record["scenario"] in ("drain", "scheduler-death") else "killed and disconnected"
    if isolation.get("workstation") != expected:
        raise EvidenceError("isolation: contradictory workstation reachability")
    replies = record.get("seat_replies", [])
    if {reply.get("seat") for reply in replies} != {"master", "master-2"} or len(replies) != 2:
        raise EvidenceError("missing both seat replies")
    if any(not reply.get("receipt") or not reply.get("probe") for reply in replies):
        raise EvidenceError("missing seat reply receipt")


def validate_scenario(record: dict[str, Any]) -> None:
    validate_isolation(record)
    if record["scenario"] == "drain":
        drain = record.get("drain", {})
        if not drain.get("source_reachable") or not drain.get("host_reachable"):
            raise EvidenceError("drain: source must remain reachable")
        if len(drain.get("receipts", [])) != 2 or len(drain.get("orders", [])) != 2:
            raise EvidenceError("drain: missing orderly handoff receipts")
    if record["scenario"] == "scheduler-death":
        death = record.get("death", {})
        if death.get("running") is not False or not death.get("container") or not death.get("lease", {}).get("pid"):
            raise EvidenceError("scheduler death: missing killed holder receipt")
    if record["scenario"] == "stale-return":
        returned = record.get("return", {})
        if len(returned.get("fenced", [])) != 2 or returned.get("stale_lease") != "refused":
            raise EvidenceError("stale return: missing fence and lease refusal")


def grade(record: dict[str, Any], *, live: bool = False) -> dict[str, Any]:
    if record.get("scenario") not in SCENARIOS:
        raise EvidenceError("unknown scenario")
    budget = number(record.get("lease_seconds"), "lease budget") + number(record.get("launch_seconds"), "launch budget")
    if number(record.get("elapsed"), "elapsed budget") > budget:
        raise EvidenceError("recovery exceeded budget")
    candidates: object = record.get("rows")
    if not listing(candidates):
        raise EvidenceError("invalid inventory")
    rows = [row for row in candidates if mapping(row)]
    if len(rows) != len(candidates):
        raise EvidenceError("invalid inventory")
    duties = [row.get("duty") for row in rows]
    if len(duties) != len(inventory()) or set(duties) != set(inventory()):
        raise EvidenceError("missing, duplicate or unknown inventory row")
    for row in rows:
        validate_row(row, live=live)
    if any(row["status"] == "passed" for row in rows):
        validate_scenario(record)
    unproven = sorted(row["duty"] for row in rows if row["status"] == "unproven")
    if live and unproven:
        raise EvidenceError(f"unproven: {', '.join(unproven)}")
    return {"accepted": not unproven, "unproven": unproven, "rows": len(rows), "budget": budget}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(json.dumps(grade(json.loads(args.evidence.read_text()), live=args.live), sort_keys=True))


if __name__ == "__main__":
    main()
