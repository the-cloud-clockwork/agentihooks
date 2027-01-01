from typing import Any

from scripts.swarm import lab_capacity
from scripts.swarm.health.findings import MINUTE_MS, Finding

KIND = "lab build behind"
LIMIT_MINUTES = 190


def findings(store: Any, slug: str, now_ms: int) -> list[Finding]:
    """One finding while a fresh reading of the swarm's lab shows a build that stopped being the published one more
    than the limit ago."""
    block = lab_capacity.status(store, slug) or {}
    build = block.get("build", {})
    since = build.get("since", 0)
    if not since or now_ms - block["at"] > lab_capacity.FRESH_MS or now_ms - since <= LIMIT_MINUTES * MINUTE_MS:
        return []
    minutes = (now_ms - since) // MINUTE_MS
    return [
        Finding(
            KIND,
            slug,
            f"the lab runs a build that stopped being the published one {minutes} minutes ago",
            (f"running {build['running']}", f"published {build['published']}", f"overtaken at {since}"),
            f"more than {LIMIT_MINUTES} minutes behind the published build",
            minutes,
        )
    ]
