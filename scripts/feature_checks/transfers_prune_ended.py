"""Live check that the installed pruning drains ended handoff transfers in steps the record store takes and keeps the
others, asked over a made up store."""

from typing import Any, cast

SWARM, NOW, ENDED = "probe", 1_800_000_000_000, 503


def holds() -> bool:
    from scripts.handoff import transfers
    from scripts.inbox.records import BATCH_LIMIT
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import AgentRecord, RedisStore

    api, lab = cast(Any, transfers), cast(Any, fresh_proof)
    records = lab._LabRecords()
    store: Any = RedisStore(lab._lab_client(records))
    current = naming.build("engineer", "abcdef", 1)
    old = NOW - api.PRUNE_AFTER_MS - 1

    def put(name: str, state: str = "live", stamp: int = old, successor: str = "", at: int = 0) -> None:
        row = {
            "id": name,
            "seat": f"{name}@{SWARM}",
            "task": f"task {name}",
            "at": at,
            "predecessor": "gone",
            "successor": successor,
            "binding": {"state": state, "at": stamp},
        }
        with store.redis.pipeline() as pipe:
            api._write(pipe, store, SWARM, row)
            pipe.execute()

    for number in range(ENDED):
        put(f"ended{number}", "absent" if number % 2 else "live", at=1)
    put("pending", "pending")
    put("recent", stamp=NOW)
    put("running", successor=current)
    put("restored")
    store.put_agent(SWARM, AgentRecord(current, "eng", "task", seat=f"running@{SWARM}"))
    store.put_restored(SWARM, [{"transfer": "restored"}])

    sizes: list[int] = []
    commit = records.commit

    def counted(step: Any) -> None:
        sizes.append(len({**step.unchecked, **step.writes}))
        commit(step)

    records.commit = counted
    for _ in range(ENDED // api.PRUNE_BATCH + 2):
        api.prune(store, SWARM, NOW)
    left = set(store.redis.hkeys(store.key(SWARM, "transfers")))
    return max(sizes, default=0) <= BATCH_LIMIT and left == {"pending", "recent", "running", "restored"}
