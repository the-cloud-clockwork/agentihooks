"""One health finding per hive that has had fewer live pods than it wants for ten minutes. Kubernetes sets no time limit
for a pod that never becomes ready, so this is what reports one."""

from typing import Any

from scripts.hive import pod_identity, registry
from scripts.swarm.health.findings import MINUTE_MS, Finding

KIND = "missing hive pod"
MINUTES = 10


def findings(hives: list[dict[str, Any]], now_ms: int) -> list[Finding]:
    """A finding for each beating hive short of pods past the limit; one whose pods all went quiet is a quiet hive."""
    if not pod_identity.enabled():
        return []
    found: list[Finding] = []
    for record in hives:
        since: int | None = record.get(registry.SHORT_SINCE)
        if since is None or not registry.live(record, now_ms) or now_ms - since < MINUTES * MINUTE_MS:
            continue
        live, minutes = registry.live_members(record, now_ms), (now_ms - since) // MINUTE_MS
        found.append(
            Finding(
                KIND,
                record["id"],
                f"Hive {record['name']} has had {len(live)} of its {record[registry.WANTED]} pods live for {minutes} minutes",
                (f"live: {', '.join(live) or 'none'}",),
                f"fewer live pods than the hive wants for {MINUTES} minutes",
                minutes,
                evidence_identity=(since,),
            )
        )
    return found
