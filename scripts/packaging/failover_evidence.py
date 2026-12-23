import argparse
import json
import math
from pathlib import Path
from typing import Any

CRONS = (
    "priorities",
    "progress-sheet",
    "progress-email",
    "stall-drive",
    "resource-check",
    "master-loop",
    "safety-nudge",
    "order-reminder",
    "lab-unfreeze",
)
SERVICES = ("ledger", "inbox", "bus", "brain", "herdr", "serena")
LIVE = {"master:master", "master:master-2", "login", "remote-control", "merge", "service:brain", "service:serena"}
SCENARIOS = ("silence", "drain", "scheduler-death", "fallback", "stale-return")


class EvidenceError(ValueError):
    pass


def inventory() -> tuple[str, ...]:
    return (
        "master:master",
        "master:master-2",
        "login",
        "remote-control",
        "scheduler",
        "payloads",
        "merge",
        *(f"cron:{name}" for name in CRONS),
        *(f"service:{name}" for name in SERVICES),
    )


def number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise EvidenceError(f"invalid {label}")
    return float(value)


def validate_details(duty: str, details: dict[str, Any], host: str) -> None:
    if duty == "scheduler":
        if not details.get("dispatch_token") or details.get("dispatch_token") != details.get("current_token"):
            raise EvidenceError("scheduler: stale lease dispatch")
        if details.get("holder") != host:
            raise EvidenceError("scheduler: lease holder differs from observing host")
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
    if not isinstance(details, dict):
        raise EvidenceError(f"{duty}: missing details")
    if row["status"] == "unproven":
        return
    if row["host"] == "workstation" or "/workstation" in json.dumps(details):
        raise EvidenceError(f"{duty}: workstation dependency")
    if (duty in LIVE or live) and row["source"] != "live":
        raise EvidenceError(f"{duty}: fixture cannot prove live behavior")
    validate_details(duty, details, row["host"])


def grade(record: dict[str, Any], *, live: bool = False) -> dict[str, Any]:
    if record.get("scenario") not in SCENARIOS:
        raise EvidenceError("unknown scenario")
    budget = number(record.get("lease_seconds"), "lease budget") + number(record.get("launch_seconds"), "launch budget")
    if number(record.get("elapsed"), "elapsed budget") > budget:
        raise EvidenceError("recovery exceeded budget")
    rows = record.get("rows")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise EvidenceError("invalid inventory")
    duties = [row.get("duty") for row in rows]
    if len(duties) != len(inventory()) or set(duties) != set(inventory()):
        raise EvidenceError("missing, duplicate or unknown inventory row")
    for row in rows:
        validate_row(row, live=live)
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
