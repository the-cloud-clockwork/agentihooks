from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch


def _seat_guards(store: Any, slug: str, now_ms: int) -> bool:
    from scripts import seat_priority
    from scripts.swarm import dispatch_seat, expert_seat, naming, seat_launch, seat_spawn

    config = store.config(slug)
    lineage = SimpleNamespace(id=naming.seat_label("expert", 1), workstation=False)
    runtime = SimpleNamespace(hive_launch=object())
    triggers = [{"id": "waiting", "kind": "priority"}]
    before = store.agents(slug)
    with (
        patch.object(seat_spawn, "placed_elsewhere", return_value=""),
        patch.object(seat_spawn, "no_slot", return_value=""),
        patch.object(seat_launch, "start", return_value=["would launch"]) as launch,
    ):
        dispatch = cast(Any, dispatch_seat)._settle(slug, config, store, runtime, {}, triggers, now_ms)
        expert = cast(Any, expert_seat)._hold(slug, config, store, runtime, lineage, now_ms)
    for member in (dispatch_seat.SEAT, lineage.id):
        seat_priority.forget(store.redis, f"swarm:{slug}", f"{slug}/{member}")
    return (
        len(dispatch) == 1
        and "agents in the swarm" in dispatch[0]
        and "agents in the swarm" in expert
        and not launch.called
        and store.agents(slug) == before
    )


def holds() -> bool:
    from scripts import seat_priority
    from scripts.hive import lanes
    from scripts.swarm import fresh_proof, lease, naming, swarm_priority
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    owner = naming.build("engineer", "123456", 1)
    slug: str = cast(Any, naming).proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": "downscale-cap"}
    )
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 3, 3, max_plan=3, max_agents=2))
    for kind in ("master", "slave"):
        name = naming.build(kind, store.config(slug).code, 1)
        store.put_agent(slug, AgentRecord(name, kind, ""))
    now_ms = lease.now_ms(store)

    def held(lane: str, task: str = "") -> str:
        return swarm_priority.hold(
            store, slug, seat_priority.Request(f"{slug}/{task or lane}", lane), now_ms, task, dry_run=True
        )

    if lanes.swarm_room(store, slug, "") != (2, 2) or not _seat_guards(store, slug, now_ms):
        return False
    if not all("agents in the swarm" in held(lane) for lane in ("dispatch", "expert", "eng", "ci", "plan")):
        return False
    if any(held(lane) for lane in ("master", "slave")):
        return False
    store.update(slug, max_agents=0)
    if lanes.swarm_room(store, slug, "") != (0, 0) or any(held(lane) for lane in ("dispatch", "expert", "eng")):
        return False
    store.update(slug, max_agents=3)
    store.put_handoff(slug, "older", "continuation", envelope={"reason": "quota"})
    store.put_handoff(slug, "younger", "continuation", envelope={"reason": "quota"})
    swarm_priority.publish(
        store,
        slug,
        [{"task": "older", "lane": "eng", "at": now_ms - 2}, {"task": "younger", "lane": "plan", "at": now_ms - 1}],
        now_ms,
    )
    if not all("waiting handoff older" in held(lane, task) for lane, task in (("ci", "new"), ("plan", "younger"))):
        return False
    if held("eng", "older"):
        return False
    expert = seat_priority.Request(f"{slug}/{naming.seat_label('expert', 2)}", "expert")
    seat_priority.remember(store.redis, f"swarm:{slug}", expert, "waiting for room")
    return "waiting expert" in held("eng", "older") and not swarm_priority.hold(
        store, slug, expert, now_ms, dry_run=True
    )
