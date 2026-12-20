from typing import Any

from scripts.hive import registry
from scripts.swarm.health.findings import Finding

KIND = "slow hive link"
SLOW_BEATS = 3
LATE_MS = 2 * registry.BEAT_SECONDS * 1000


def findings(hives: list[dict[str, Any]], now_ms: int) -> list[Finding]:
    found: list[Finding] = []
    for record in hives:
        if record.get("ephemeral") == "yes" or registry.quiet(record, now_ms):
            continue
        last = record.get("beat_at") or record.get("heartbeat_at", 0)
        slow = record.get("link_slow_beats", 0)
        if last and now_ms - last > LATE_MS:
            measure = now_ms - last
            summary = f"Hive {record['name']} last beat {measure // 1000} seconds ago"
            evidence = f"last beat at {last}"
            threshold = f"more than {LATE_MS // 1000} seconds between beats"
        elif slow >= SLOW_BEATS:
            measure = slow
            summary = f"Hive {record['name']} had {slow} consecutive slow Redis pings"
            evidence = f"last Redis ping took {record['link_rtt_ms']:g} ms"
            threshold = f"{SLOW_BEATS} consecutive pings above {registry.LINK_SLOW_MS} ms"
        else:
            continue
        found.append(Finding(KIND, record["id"], summary, (evidence,), threshold, measure))
    return found
