"""Health findings for hives that went quiet or keep failing daemon writes."""

from typing import Any

from scripts.hive import registry
from scripts.swarm.health.findings import MINUTE_MS, Finding

KIND = "quiet hive"
THRESHOLD = f"no heartbeat for {registry.QUIET_MS // MINUTE_MS} minutes"


def findings(redis: Any, now_ms: int) -> list[Finding]:
    """Return daemon write failures and lasting hives past their quiet window."""
    found: list[Finding] = []
    for record in registry.hives(redis):
        found.extend(_daemon_write_findings(record))
        if record.get("ephemeral") == "yes" or not registry.quiet(record, now_ms):
            continue
        minutes: int = (now_ms - record["heartbeat_at"]) // MINUTE_MS
        found.append(
            Finding(
                KIND,
                record["id"],
                f"Hive {record['name']} has sent no heartbeat for {minutes} minutes",
                (f"last heartbeat at {record['heartbeat_at']}",),
                THRESHOLD,
                minutes,
            )
        )
    return found


def _daemon_write_findings(record: dict[str, Any]) -> list[Finding]:
    return [
        Finding(
            "daemon write failure",
            f"{record['id']}/{failure['step']}",
            f"Hive {record['name']} keeps failing its {failure['step']} step",
            (failure["error"],),
            "three consecutive failed writes",
            failure["count"],
        )
        for failure in record.get("daemon_write_failures", [])
        if failure["count"] >= 3
    ]
