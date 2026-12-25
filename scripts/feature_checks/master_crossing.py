"""Live check that a master in seat two messages the holder of a task the front door owns, that its slave does as that
master, and that the master is refused once its seat is not live, asked of the installed fence over one task."""

import os
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, TASK, PHASE, MESSAGE = "probe", "probe-task", "probe-phase", "probe-message"
FRONT, SECOND, THIRD = f"master@{SLUG}", f"master-2@{SLUG}", f"master-3@{SLUG}"
MASTER, SLAVE, HOLDER = "master@abcdef-0002", "slave@abcdef-0003", "engineer@abcdef-0004"
HELD = {FRONT: "master@abcdef-0001", SECOND: MASTER, THIRD: "master@abcdef-0005"}
DOC = {"phases": [{"id": PHASE}], "tasks": [{"id": TASK, "phase": PHASE}]}


def _same(name: str) -> str:
    return name


def _sent(sender: str, held: dict[str, str]) -> tuple[Any, ...]:
    """What a message of ``sender`` to the holder leaves behind: the refusal, or the seat told and the record kept."""
    from scripts.inbox import seats as inbox_seats
    from scripts.inbox import store as inbox_store
    from scripts.swarm import ledger_client
    from scripts.swarm import store as swarm_store
    from scripts.swarm_v2 import master_fence, masters, slave_seats

    assert slave_seats.master_of_slave, "loaded before the patches, so it keeps the real store"
    inbox: Any = MagicMock()
    inbox.receiver_task.return_value = TASK
    inbox.names.resolve.side_effect = _same
    inbox.names.slug_of.return_value = SLUG
    record = swarm_store.AgentRecord(MASTER, "master", "master", seat=SECOND)
    with (
        patch.dict(os.environ, {master_fence.SWITCH: "on"}),
        patch.object(masters, "held", return_value=held),
        patch.object(masters, "MasterSeats") as table,
        patch.object(master_fence, "retiring", return_value=set[str]()),
        patch.object(master_fence, "log"),
        patch.object(master_fence, "_ledger_state", return_value=DOC),
        patch.object(swarm_store, "RedisStore") as store,
        patch.object(inbox_seats, "SeatRegistry") as registry,
        patch.object(inbox_store, "InboxStore") as told,
        patch.object(ledger_client, "LedgerClient") as ledger,
    ):
        table.return_value.count.return_value = len(HELD)
        table.return_value.owners.return_value = {PHASE: FRONT}
        store.return_value.agents.return_value = [record]
        registry.return_value.seat_of.return_value = f"slave-2@{SLUG}"
        try:
            crossing = master_fence.check_send(inbox, sender, HOLDER)
        except inbox_store.InboxError as exc:
            return (str(exc).partition(";")[0],)
        master_fence.crossed(inbox, crossing, MESSAGE)
        lines = [(*call.args[:2], call.kwargs["fyi"]) for call in told.return_value.send.call_args_list]
        return lines, [call.args for call in ledger.return_value.cross_message.call_args_list]


def crosses() -> bool:
    """Whether seat two and its slave reach the holder with one line and one record, and an empty seat two does not."""
    crossed = [
        _sent(sender, HELD) == ([(sender, FRONT, True)], [(SLUG, TASK, sender, MESSAGE)]) for sender in (MASTER, SLAVE)
    ]
    empty = {seat: name for seat, name in HELD.items() if seat != SECOND}
    refused = (f"tasks/{TASK} belongs to {FRONT}, so {SECOND} cannot message its claimant",)
    return all(crossed) and _sent(MASTER, empty) == refused and _sent(SLAVE, empty) == refused
