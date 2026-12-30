from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
    from scripts.handoff import transfers
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "transfers-batch-occupants"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 2, 0))
    api = cast(Any, transfers)
    ids: list[str] = []
    live: set[str] = set()
    seats: list[str] = []
    for number in (1, 2):
        seat = f"{naming.seat_label('eng', number)}@{slug}"
        seats.append(seat)
        old = AgentRecord(store.next_name(slug, "eng"), "eng", f"task-{number}", seat=seat)
        ids.append(api.record(store, slug, old, "continuation", "planted handoff", number)["id"])
        new = AgentRecord(store.next_name(slug, "eng"), "eng", old.task, seat=seat, state="running")
        store.put_agent(slug, new)
        store.seats.occupy(seat, new.name, number + 2)
        transfers.attach(store, slug, new)
        live.add(new.name)
    with (
        patch.object(store.seats, "occupants", wraps=store.seats.occupants) as batch,
        patch.object(store.seats, "occupant", wraps=store.seats.occupant) as single,
    ):
        transfers.observe(store, slug, live)
    return (
        batch.call_count == 1
        and single.call_count == 0
        and all(api.get(store, slug, key)["binding"]["state"] == "live" for key in ids)
        and {store.seats.occupant(seat).occupant for seat in seats} == live
    )
