import re
from datetime import datetime
from typing import Any, cast

from hooks.secrets import redact

LIMIT = 10
MESSAGE_LIMIT = 200
GITHUB_RUN = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/([0-9]+)")


def message(value: str) -> str:
    masked = redact(value, mode="strict").strip().splitlines()
    return masked[0][:MESSAGE_LIMIT] if masked else "none"


def stamp(value: str) -> float:
    if value == "none":
        return 0
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("a flake attempt time needs its timezone")
    return at.timestamp()


def check(op: dict[str, Any]) -> None:
    if "runs" not in op:
        return
    if op.get("op") != "add_item" or op.get("list") != "followups" or op.get("by") != "swarm":
        raise ValueError("only the swarm adds flake runs to a follow up")
    from jsonschema import Draft202012Validator

    from scripts.swarm_ledger.api.schemas import KIND_TYPES

    if not cast(Any, Draft202012Validator(KIND_TYPES["add_item"]["runs"])).is_valid(op["runs"]):
        raise ValueError("flake runs need at most ten checked attempts and an omitted count")
    rows = op["runs"]["attempts"]
    for row in rows:
        _check_row(row)
    op["runs"]["attempts"] = [{**row, "message": message(row["message"])} for row in rows]


def _check_row(row: dict[str, str]) -> None:
    stamp(row["at"])
    link = GITHUB_RUN.fullmatch(row["url"])
    if row["source"] == "actions":
        if not re.fullmatch(r"[0-9]{1,30}", row["run"]) or (
            row["url"] != "none" and (not link or link[1] != row["run"])
        ):
            raise ValueError("an Actions attempt needs its run number and matching GitHub link")
    elif row["url"] != "none":
        raise ValueError("a lab attempt names its unit without an invented link")
