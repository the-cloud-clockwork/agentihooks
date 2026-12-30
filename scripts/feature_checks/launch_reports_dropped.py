from types import SimpleNamespace
from typing import Any, cast

from scripts.inbox.record_layout import INLINE_ITEMS
from scripts.swarm import automated_gc, fresh_proof, launch_check, naming
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick.steps.claims import Runtime

SLUG, AT = "probe", 1_800_000_000_000


def dropped() -> bool:
    lab = cast(Any, fresh_proof)
    records = lab._LabRecords()

    def page(begin: int, *, root: str = "", count: int = 17) -> tuple[dict[str, int], int]:
        rows = sorted(
            (row.revision, key)
            for key, row in records._held.items()
            if row.value is not None and row.revision >= max(begin, 1) and (not root or key.startswith(f"{root}."))
        )
        return {key: sequence for sequence, key in rows[:count]}, rows[count][0] if len(rows) > count else 0

    records.stored = page
    store = cast(Any, RedisStore(lab._lab_client(records)))
    with store.redis.pipeline() as pipe:
        for number in range(2000):
            pipe.set(f"foreign-{number}", "x")
        pipe.execute()
    batch = getattr(launch_check, "REPORT_BATCH", 100)
    agents = [
        AgentRecord(naming.build("engineer", "a1b2c3", number), "eng", f"task-{number}", state=state)
        for number, state in enumerate(("working", "working", "ended"), 1)
    ]
    for agent in agents:
        store.put_agent(SLUG, agent)
    live, held, ended = agents
    miss = {"profile": {"expected": "engineer", "actual": "master"}}
    for agent in agents:
        launch_check.record(store, SLUG, agent, miss, AT, 1, held=agent == held)
    key = store.key(SLUG, "launch-check-reports")
    for number in range(max(batch + 1, INLINE_ITEMS + 1)):
        agent = AgentRecord(naming.build("engineer", "a1b2c3", number + 4), "eng", f"old-{number}")
        launch_check.record(store, SLUG, agent, miss, AT, 1)
    before = int(store.redis.hlen(key))
    changes = list[int]()
    for _ in range(100):
        automated_gc.run(SLUG, store, SimpleNamespace(), cast(Runtime, SimpleNamespace()), AT + 1)
        after = int(store.redis.hlen(key))
        changes.append(before - after)
        before = after
        if after == 2:
            break
    return (
        store.redis.hlen(key) == 2
        and launch_check.report(store, SLUG, ended.task) == {}
        and launch_check.report(store, SLUG, live.task).get("state") == "failed"
        and launch_check.report(store, SLUG, held.task).get("held") is True
        and launch_check.judged(store, SLUG, [held]) == {held.name}
        and sum(change > 0 for change in changes) > 1
        and max(changes) <= batch
        and changes[0] > 0
    )
