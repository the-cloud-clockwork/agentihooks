"""Live check that a scheduler pass drops history nothing can need, asked of the installed scheduler on records in
memory."""

import os
from typing import Any, cast
from unittest.mock import patch

NOW = 30 * 86400
SPENT, PENDING = f"{1:032x}:{1:032x}", f"{2:032x}:{2:032x}"


def reaped() -> bool:
    """Whether a pass removes a spent delivery mark and a gone pod's document and keeps a pending delivery's mark and a
    served pod's document. The wake lists stay out of it: their scan asks more than the records in memory answer."""
    from scripts.events.redis_state import AtomicStateStore
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import fresh_proof

    def wait(row: dict[str, Any]) -> None:
        row.update(state="pending", pending={"id": PENDING.split(":")[0]})

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    state = AtomicStateStore(StoreClient(lambda: records), "scheduler-probe")
    member = {"AGENTIHOOKS_DEPLOYMENT": "cloud", "AGENTIHOOKS_HIVE_ID": "probe"}
    with patch.dict(os.environ, member), patch.object(Scheduler, "_reap_wakes"):
        gone, served = Scheduler(state, machine="gone"), Scheduler(state, machine="served")
        gone.interval(owner="probe", payload="gone", every=60, now=0).start(now=0)
        waiting = served.interval(owner="probe", payload="served", every=60, now=NOW)
        cast(Any, served).update(waiting.id, wait)
        for delivery in (SPENT, PENDING):
            state.create(f"delivered.{delivery}", delivery.encode())
        Scheduler(state, machine="own").run_due(now=NOW)
        keys = [f"delivered.{SPENT}", gone.name("entries"), f"delivered.{PENDING}", served.name("entries")]
        return [entry is not None for entry in state.get_many(keys)] == [False, False, True, True]
