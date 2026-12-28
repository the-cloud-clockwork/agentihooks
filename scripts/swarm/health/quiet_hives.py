"""One health finding per lasting hive that went quiet; the tick sweep removes quiet ephemeral hives instead."""

from collections.abc import Mapping
from typing import Any

from scripts.hive import fold, registry
from scripts.swarm.health.findings import MINUTE_MS, Finding

KIND = "quiet hive"
THRESHOLD = f"no heartbeat for {registry.QUIET_MS // MINUTE_MS} minutes"


def findings(
    redis: Any, now_ms: int, hives: list[dict[str, Any]] | None = None, inside: Mapping[str, str] | None = None
) -> list[Finding]:
    """Return a finding for each non ephemeral hive whose last heartbeat is older than the registry quiet window. A
    masters member that went quiet with its hive is named in the hive's own finding."""
    if hives is None:
        hives = registry.hives(redis)
        inside = fold.owners(redis, hives)
    silent = [
        (record, subject, title)
        for record, subject, title in fold.titled(hives, inside)
        if record.get("ephemeral") != "yes" and registry.quiet(record, now_ms)
    ]
    subjects, owner = {subject for _, subject, _ in silent}, inside or {}
    found: list[Finding] = []
    for record, subject, title in silent:
        if owner.get(record["id"]) in subjects:
            continue
        minutes: int = (now_ms - record["heartbeat_at"]) // MINUTE_MS
        parts = [part for part, _, _ in silent if owner.get(part["id"]) == record["id"]]
        found.append(
            Finding(
                KIND,
                subject,
                f"{title} has sent no heartbeat for {minutes} minutes",
                (
                    f"last heartbeat at {record['heartbeat_at']}",
                    *(f"masters member {part['name']} last heartbeat at {part['heartbeat_at']}" for part in parts),
                ),
                THRESHOLD,
                minutes,
            )
        )
    return found
