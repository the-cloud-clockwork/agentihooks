from typing import Any

from scripts.swarm import promotion_watch


def check() -> bool:
    causes = [
        ("split (3.12)", "The runner lost communication with the server"),
        *[(f"unit (3.12, {shard})", "Artifact not found for name: split-3.12") for shard in range(1, 21)],
        ("dep-manifest", "Artifact not found for name: collected-3.12"),
        ("shard-check (3.12)", "Artifact not found for name: collected-3.12"),
    ]
    named: dict[str, dict[str, Any]] = {name: {"name": name, "steps": []} for name, _ in causes}
    found = promotion_watch.outages(causes, named, {})
    return len(found) == 1 and found[0][0] == promotion_watch.OUTAGE
