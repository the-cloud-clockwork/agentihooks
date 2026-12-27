"""Live check of the installed retire ask: a made up master with a live slave beside it is asked for its handoff, over
a store in memory, and the ask lies pending at the master's own seat and not at the slave's. It reads and writes
nothing of a real swarm or hive and sends nothing."""

import os
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
NOW_MS = 1_800_000_000_000
OK = "the ask for a handoff lies at the master's own seat though a live slave sits beside it"
FAIL = "FAIL: the ask for a handoff lies at {found}, not only at the master's seat {seat}"


def play() -> tuple[str, list[str]]:
    """The master's seat and the seats that hold a pending retire ask once the tick's hold asked a live master with a
    live slave beside it."""
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.seats import seat_address
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, master_retire
    from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import slave_seats

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    seat = seat_address(SLUG, MASTER)
    beside = slave_seats.slave_seat_address(SLUG, seat)
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder, master_retire.MINUTES: "5"}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        store.create(SwarmConfig(SLUG, "/repo", 1, 0))
        seated: dict[str, AgentRecord] = {}
        for lane, address in ((MASTER, seat), (SLAVE, beside)):
            name: str = store.next_name(SLUG, lane)
            record = AgentRecord(name, lane, lane, seat=address, state="working", started_at=NOW_MS)
            seated[lane] = store.start_execution(SLUG, record)
            store.seats.occupy(address, name, NOW_MS)
        master_retire.hold(store, SLUG, seated[MASTER], "a play", True, NOW_MS)
        asks = {
            address: [item for item in InboxStore(store.redis).inbox(address) if item.state == "pending"]
            for address in (seat, beside)
        }
        return seat, [
            address
            for address, items in asks.items()
            if any(item.ref.startswith(f"{master_retire.REF}:") for item in items)
        ]


def main() -> int:
    seat, found = play()
    if found == [seat]:
        print(OK)
        return 0
    print(FAIL.format(found=" and ".join(found) or "no seat", seat=seat))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
