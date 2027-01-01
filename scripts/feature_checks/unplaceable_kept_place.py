"""Live check that an ordered task no live hive may take keeps no place, over a made up swarm and made up hives."""

from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
    from scripts import seat_priority
    from scripts.hive import registry
    from scripts.swarm import fresh_proof, lease, naming, readiness, swarm_priority
    from scripts.swarm.store import RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "unplaceable-kept-place"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 3, 3, max_agents=4))
    now_ms = lease.now_ms(store)
    hives = [
        {"id": readiness.ROOT, "heartbeat_at": now_ms, "excluded": ["eng"]},
        {"id": "cluster", "heartbeat_at": now_ms, "excluded": ["master"]},
    ]

    def kept(**fields: object) -> str:
        urgent = {"id": "urgent", "title": "urgent", "phase": "p", "state": "open", "lane": "eng", **fields}
        urgent["ordered"] = {"at": now_ms}
        doc: dict[str, Any] = {
            "overview": "",
            "tasks": [urgent],
            "phases": [{"id": "p", "title": "p", "depends_on": []}],
        }
        view = readiness.view_of(store.config(slug), doc, ())
        with patch.object(registry, "hives", return_value=hives):
            ranked = swarm_priority.handoffs(store, view, now_ms, focused=frozenset({"urgent"}))
        swarm_priority.publish(store, slug, ranked, now_ms)
        return swarm_priority.hold(store, slug, seat_priority.Request(f"{slug}/next", "eng"), now_ms, "next")

    return "ordered focused task urgent" in kept() and not kept(workstation=True) and not kept(hive="gone")


def status_holds() -> bool:
    from scripts.hive import registry
    from scripts.swarm import fresh_proof, lease, naming, readiness, status, swarm_priority
    from scripts.swarm.store import RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "unplaceable-status"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 3, 3, max_agents=4))
    at = lease.now_ms(store)
    task = {
        "id": "urgent",
        "title": "Ordered repair",
        "state": "open",
        "lane": "eng",
        "ordered": {"at": at},
        "hive": "closed",
    }
    view = readiness.view_of(store.config(slug), {"tasks": [task], "phases": []}, ())
    hives: list[dict[str, Any]] = [{"id": "other", "heartbeat_at": at, "excluded": []}]
    with patch.object(registry, "hives", return_value=hives):
        answer = swarm_priority.handoffs(store, view, at, focused=frozenset({"urgent"}))
    swarm_priority.publish(store, slug, answer, at)
    with patch.object(status, "now_ms", return_value=at):
        found = status.ordered_placement_findings(store, slug)
    shown = swarm_priority.placement_status(store, slug, at)
    return (
        shown["state"] == "fresh"
        and [row["task"] for row in shown["tasks"]] == ["urgent"]
        and len(found) == 1
        and found[0].subject == "urgent"
        and "Ordered repair" in found[0].summary
        and found[0].measure == 1
    )
