from collections.abc import Mapping
from typing import Any

from scripts.hive import fold, registry
from scripts.swarm.health.findings import Finding


def findings(
    redis: Any, hives: list[dict[str, Any]] | None = None, inside: Mapping[str, str] | None = None
) -> list[Finding]:
    if hives is None:
        hives = registry.hives(redis)
        inside = fold.owners(redis, hives)
    return [
        Finding(
            "daemon write failure",
            f"{subject}/{failure['step']}",
            f"{title} keeps failing its {failure['step']} step",
            (failure["error"],),
            "three consecutive failed writes",
            failure["count"],
        )
        for record, subject, title in fold.titled(hives, inside)
        for failure in record.get("daemon_write_failures", [])
        if failure["count"] >= 3
    ]
