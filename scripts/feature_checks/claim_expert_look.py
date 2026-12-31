"""Live check that a claim asks the store as often one after another for two hives as for eight while an expert waits."""

from threading import get_ident
from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
FEW, MANY = 2, 8


def _asked(hives: int) -> tuple[int, int] | None:
    """The requests the hive count of a claim and its look for waiting experts make one after another; None when that look
    does not name the first of the hives for the waiting expert."""
    from scripts.hive import registry
    from scripts.hub.admission import Admission
    from scripts.hub.seat_eligibility import Eligibility
    from scripts.swarm import expert_lineage, expert_mission, fresh_proof, lease, naming
    from scripts.swarm.store import RedisStore, SwarmConfig

    records: Any = cast(Any, fresh_proof)._LabRecords
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(SLUG, "/repo", 2, 2, max_agents=50))
    now, names = lease.now_ms(store), [f"hive-{number}" for number in range(hives)]
    for hive in names:
        registry.update(store.redis, hive, ["max-agents=8"])
        registry.beat(store.redis, hive, {"heartbeat_at": now, "repos": ["/repo"]})
    master = naming.build("master", store.config(SLUG).code, 1)
    lineage = expert_lineage.start(store, SLUG, expert_mission.TEMPLATE, "/missions/probe.md", "high", master, now)
    unread, read, own, asked = cast(Any, None), records.many, get_ident(), list[int]()
    hub: Any = Admission(store, unread, unread, lambda: now)

    def counted(self: Any, keys: list[str]) -> dict[str, Any]:
        if get_ident() == own:
            asked.append(len(keys))
        return read(self, keys)

    def every_hive(self: Eligibility, *_: object) -> list[dict[str, Any]]:
        return self.hives

    try:
        with (
            patch.object(Admission, "_accounts", return_value=[]),
            patch.object(Eligibility, "candidates", every_hive),
            patch.object(records, "many", counted),
        ):
            refusal, full = hub._full(names[0], 0), len(asked)
            asked.clear()
            found = hub._expert_waiting()
    finally:
        hub._readers.shutdown(wait=True)
    return (full, len(asked)) if not refusal and found == {names[0]: [(SLUG, lineage.id)]} else None


def steady() -> bool:
    """Whether neither the hive count of a claim nor its look for waiting experts asks more for more hives."""
    few = _asked(FEW)
    return few is not None and all(few) and few == _asked(MANY)
