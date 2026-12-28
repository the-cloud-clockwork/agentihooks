from dataclasses import replace
from itertools import product
from typing import Any, cast
from unittest.mock import patch


def _case(hive: str, taken: bool, relay_first: bool, forged: bool) -> bool:
    from scripts.hive import auth, scope
    from scripts.inbox import bus, exits, record_bell, relay
    from scripts.inbox.seats import seat_address
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig

    records = cast(Any, fresh_proof)._LabRecords()
    redis: Any = cast(Any, fresh_proof)._lab_client(records)
    with (
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(redis, "scan_iter", return_value=()),
    ):
        store = RedisStore(redis)
        store.create(SwarmConfig("probe", "agentihooks", 1, 0))
        for member in ("m1", "m2"):
            redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
            redis.sadd(auth.INDEX, member)
        seat = seat_address("probe", MASTER)
        first = AgentRecord(store.next_name("probe", MASTER), MASTER, MASTER, seat=seat, hive="" if forged else "m1")
        first = store.start_execution("probe", first, "")
        store.seats.occupy(seat, first.name, 1)
        inbox = InboxStore(redis, world="")
        with patch.object(scope, "member", return_value="m1" if forged else ""):
            line = InboxStore(redis).send("operator", seat, "are you there")
        if taken:
            InboxStore(redis, world="m1").deliver(line.id, first.name)
        store.put_agent("probe", replace(first, state="finished"))

        def sweep() -> None:
            cast(Any, exits).sweep(inbox, "probe", store, dict[str, Any])

        def forward() -> None:
            relay.relay(redis)

        steps = (forward, sweep, forward) if relay_first else (sweep, forward, sweep)
        for step in steps:
            step()
        successor = AgentRecord(store.next_name("probe", MASTER), MASTER, MASTER, seat=seat, hive=hive)
        store.start_execution("probe", successor, first.execution_id)
        store.seats.occupy(seat, successor.name, line.created_at + 1)
        for step in steps:
            step()
        held = [item.id for item in InboxStore(redis, world=hive).pending_mail(successor.name)]
        return held == ([] if forged else [line.id])


def follows() -> bool:
    return all(
        _case(hive, taken, order, False) for hive, taken, order in product(("", "m2"), (False, True), (False, True))
    ) and all(_case(hive, False, order, True) for hive, order in product(("", "m2"), (False, True)))
