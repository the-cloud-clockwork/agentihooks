from dataclasses import replace
from typing import Any, cast


def holds() -> bool:
    from scripts.handoff import transfers
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "handoff-actual-successor"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    api: Any = transfers
    store.create(SwarmConfig(slug, "/repo", 1, 0))
    seat = f"{naming.seat_label('eng', 1)}@{slug}"
    old = AgentRecord(store.next_name(slug, "eng"), "eng", "task", seat=seat, state="finished")
    original = api.record(store, slug, old, "continuation", "## Next\n1. Read the task\n", 1)
    first: AgentRecord = store.start_execution(slug, replace(old, name=store.next_name(slug, "eng"), state="running"))
    store.seats.occupy(seat, first.name, 2)
    if transfers.attach(store, slug, first) is None:
        return False
    transfers.observe(store, slug, {first.name})
    if not store.drop_agent(slug, first.name, at=3):
        return False
    replacement: AgentRecord = store.start_execution(
        slug,
        replace(first, name=store.next_name(slug, "eng"), execution_id="", generation=0),
        first.execution_id,
    )
    store.seats.occupy(seat, replacement.name, 4)
    rebound = transfers.attach(store, slug, replacement, seat)
    if rebound is None or rebound["binding"] != {"state": "pending"}:
        return False
    transfers.observe(store, slug, {replacement.name})
    confirmed = transfers.confirm(store, slug, rebound["id"], replacement, rebound["next"], 5)
    return (
        confirmed["id"] == original["id"]
        and confirmed["handoff"] == original["handoff"]
        and confirmed["successor"] == replacement.name
        and confirmed["generation"] == store.seats.occupant(seat).generation
        and confirmed["binding"]["state"] == "live"
        and confirmed["continuity"]["state"] == "confirmed"
        and confirmed["continuity"]["by"] == replacement.name
    )
