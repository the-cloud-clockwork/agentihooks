"""Live check that each unclaimed task of an operator order that waits more than thirty minutes is a finding of its own
with the claim gate's verdict, also beside a claimed one, over one swarm held in memory."""

from typing import Any

SLUG = "probe"
START_MS = 1_800_000_000_000


def carried() -> bool:
    """Whether the free and the held task are named with their verdicts past the limit and none before it."""
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.health import focus_check, order_waiting
    from scripts.swarm.health.findings import MINUTE_MS
    from scripts.swarm.store import RedisStore, SwarmConfig

    def task(name: str, phase: str = "ordered", **fields: object) -> dict[str, Any]:
        return {"id": name, "title": name, "lane": "eng", "state": "open", "phase": phase, **fields}

    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(SLUG, "/repo", 3, 0))
    order = {"at": 1, "by": "operator", "quote": "Build it"}
    doc: dict[str, Any] = {
        "phases": [{"id": "ordered", "title": "Build", "ordered": order}, {"id": "later", "title": "Ship"}],
        "tasks": [
            task("free"),
            task("held", depends_on=["first"]),
            task("taken", state="claimed", claimed_by=naming.build("engineer", "123456", 1)),
            task("first", phase="later"),
        ],
    }

    def found(minutes: int) -> dict[str, tuple[str, ...]]:
        order_waiting.observe(store, SLUG, doc, START_MS + minutes * MINUTE_MS)
        rows: list[Any] = order_waiting.findings(store, SLUG)
        return {row.subject: row.evidence for row in rows}

    early = [found(minutes) for minutes in (0, order_waiting.MINUTES)]
    late = found(order_waiting.MINUTES + 1)
    return (
        early == [{}, {}]
        and set(late) == {"free", "held"}
        and late["free"] == (focus_check.CLAIMABLE,)
        and "first" in late["held"][0]
    )
