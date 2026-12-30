from typing import Any

from scripts.hive import join_report
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.health.findings import Finding


def findings(store: Any, slug: str) -> list[Finding]:
    found: list[Finding] = []
    for agent in store.agents(slug):
        if agent.lane not in ("master", "slave") or agent.state in TERMINAL_STATES:
            continue
        report = join_report.read(store.redis, agent)
        diagnostic = report.get("master_google", {})
        count = diagnostic.get("count", 0)
        if report.get("status") != "running" or count <= 0:
            continue
        evidence = [f"last error: {diagnostic['error']}"]
        if diagnostic.get("status") is not None:
            evidence.append(f"HTTP status: {diagnostic['status']}")
        found.append(
            Finding(
                "google holder renewal",
                agent.name,
                f"{agent.name} has {count} consecutive Google sign in renewal failures",
                tuple(evidence),
                "one failed renewal",
                count,
            )
        )
    return found
