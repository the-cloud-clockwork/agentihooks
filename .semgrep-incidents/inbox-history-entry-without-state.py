from typing import Any


def taker_of_every_entry(entries: list[dict[str, Any]]) -> str:
    # ruleid: inbox-history-entry-without-state
    return next((entry["by"] for entry in reversed(entries) if entry["state"] in ("delivered", "read")), "")


def taker_past_events(entries: list[dict[str, Any]]) -> str:
    # ok: inbox-history-entry-without-state
    return next((entry["by"] for entry in reversed(entries) if entry.get("state") in ("delivered", "read")), "")
