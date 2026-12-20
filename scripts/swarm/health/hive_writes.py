from typing import Any

from scripts.hive import registry
from scripts.swarm.health.findings import Finding


def findings(redis: Any, hives: list[dict[str, Any]] | None = None) -> list[Finding]:
    return [
        Finding(
            "daemon write failure",
            f"{record['id']}/{failure['step']}",
            f"Hive {record['name']} keeps failing its {failure['step']} step",
            (failure["error"],),
            "three consecutive failed writes",
            failure["count"],
        )
        for record in (registry.hives(redis) if hives is None else hives)
        for failure in record.get("daemon_write_failures", [])
        if failure["count"] >= 3
    ]
