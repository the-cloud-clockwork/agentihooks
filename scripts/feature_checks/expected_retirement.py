from dataclasses import replace
from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "expected-retirement"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 2, 0))
    seat = f"{naming.seat_label('eng', 1)}@{slug}"
    first = store.start_execution(
        slug, AgentRecord(store.next_name(slug, "eng"), "eng", "missing", seat=seat, started_at=1)
    )
    store.redis.hdel(store.key(slug, "agents"), first.name)
    if not store.drop_agent(slug, first.name, expected=first):
        return False
    ended = store.execution(slug, first.execution_id)
    if ended is None or ended.state != "ended" or store.agents_named(slug, [first.name]):
        return False

    older = store.start_execution(
        slug,
        AgentRecord(store.next_name(slug, "eng"), "eng", "replacement", seat=seat, started_at=2),
        first.execution_id,
    )
    projected = store.redis.hget(store.key(slug, "agents"), older.name)
    named = store.names.entry(older.name)
    with patch.object(store, "project_agent", return_value=None):
        newer = store.start_execution(
            slug, replace(older, execution_id="", generation=0, started_at=3), older.execution_id
        )
    return (
        not store.drop_agent(slug, older.name, expected=older)
        and store.execution(slug, newer.execution_id) == newer
        and store.redis.hget(store.key(slug, "agents"), older.name) == projected
        and store.names.entry(older.name) == named
    )
