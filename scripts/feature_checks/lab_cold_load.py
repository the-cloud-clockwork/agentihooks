import json
from typing import Any, cast

from scripts.ci_lab import queue, scheduler
from scripts.ci_lab.units import Priority, Unit

WAITING = 24


def counted() -> bool:
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    records = proof._LabRecords()
    client = proof._lab_client(records)
    members = tuple(f"tests/part_{number:04}.py::test_{'case_' * 10}{number:04}" for number in range(1000))
    units = [Unit("test", f"u{number:04}", members, "") for number in range(WAITING)]
    needs = {unit.key: queue.Requirement(slots=1 + number % 3) for number, unit in enumerate(units)}
    names = queue.Queue(client).enqueue(units, "head", needs)
    expected: dict[str, list[float]] = {}
    slots: dict[str, int] = {}
    for offset, (name, tier) in enumerate((("promotion", Priority.PROMOTION), ("backfill", Priority.BACKFILL))):
        grade = {"revision": 1, "tier": int(tier), "hits": 0, "jobs": names[offset::2]}
        client.hset(scheduler.RECORDS, name, json.dumps(grade))
        client.hset(scheduler.REVISIONS, name, 1)
        client.sadd(scheduler.LIVE, name)
        requirements = [1 + number % 3 for number in range(offset, WAITING, 2)]
        slots[name] = sum(requirements)
        expected[name] = [scheduler.UNIT_ESTIMATE_S * amount for amount in requirements]
    engine = scheduler.Scheduler(proof._lab_client(records), *cast(Any, (None, None, None)))
    records.sent = 0
    load = engine.load(1000)
    return records.sent <= 5 * WAITING + 40 and load.pending_slots == slots and load.pending == expected
