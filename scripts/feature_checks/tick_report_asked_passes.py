"""Live check that the installed tick report reads the rows of the passes it is asked for and no older ones, counted on
records held in memory."""

import json
from typing import Any, cast

SLUG = "probe"
BEGAN = 1_798_434_300_000
APART_MS = 200_000
PASSES, ASKED, ROWS = 12, 2, 5


def bounded() -> bool:
    """Whether a report of the newest passes reads just their step and record rows and counts every one of them."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import fresh_proof, tick_report
    from scripts.swarm.store import RedisStore

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    client: Any = StoreClient(lambda: records)
    store = RedisStore(client)
    streams = {name: store.key(SLUG, f"tick:{name}") for name in ("passes", "steps", "records")}
    ran = {"wall_s": 1.0, "own_cpu_s": 1.0, "reaped_child_cpu_s": 0.0, "start_s": 0.0, "outcome": "ok"}
    counts = {"abandoned": False, "held": False, "skipped": False, "dropped": 0}
    for number in range(PASSES):
        start = BEGAN + number * APART_MS
        row = {"pass_id": f"p{number}", "step": "launch", **ran, **counts}
        for at in range(start, start + ROWS):
            client.xadd(streams["steps"], {"record": json.dumps(row)}, id=f"{at}-0")
            client.xadd(streams["records"], {"record": json.dumps(row)}, id=f"{at}-0")
        ended = {"pass_id": f"p{number}", "start_ms": start, "end_ms": start + 9000, "wall_s": 9.0}
        client.xadd(streams["passes"], {"record": json.dumps(ended)}, id=f"{start + 9000}-0")

    read = dict.fromkeys(streams.values(), 0)

    class Counted:
        def __getattr__(self, name: str) -> Any:
            return getattr(client, name)

        def xrevrange(self, name: str, **bounds: Any) -> Any:
            found = client.xrevrange(name, **bounds)
            read[name] += len(found)
            return found

    store.redis = cast(Any, Counted())
    report = tick_report.read(store, SLUG, ASKED)
    asked = ASKED * ROWS
    counted = [row["count"] for row in report["steps"]] == [asked] == [row["records"] for row in report["records"]]
    return counted and read[streams["steps"]] == read[streams["records"]] == asked
