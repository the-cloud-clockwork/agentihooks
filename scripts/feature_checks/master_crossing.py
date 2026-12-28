"""Live check that a master in seat two messages the holder of a task the front door owns, that its slave does as that
master, and that the master is refused once its seat is not live, asked of the installed fence over one task."""

import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, TASK, PHASE, MESSAGE = "probe", "probe-task", "probe-phase", "probe-message"
FRONT, SECOND, THIRD = f"master@{SLUG}", f"master-2@{SLUG}", f"master-3@{SLUG}"
MASTER, SLAVE, HOLDER = "master@abcdef-0002", "slave@abcdef-0003", "engineer@abcdef-0004"
HELD = {FRONT: "master@abcdef-0001", SECOND: MASTER, THIRD: "master@abcdef-0005"}
NAMED_LIKE_A_SLAVE = "slave-probe"
TASKS = (TASK, NAMED_LIKE_A_SLAVE)
DOC = {"phases": [{"id": PHASE}], "tasks": [{"id": task, "phase": PHASE} for task in TASKS]}


def _same(name: str) -> str:
    return name


def _posted(record: tuple[str, str, str, str]) -> list[tuple[Any, ...]]:
    """The posts of the masters channel once the ledger's fence admitted ``record``."""
    from scripts.swarm import seat_fence
    from scripts.swarm_v2 import master_fence, masters_channel

    slug, task, by, message = record
    op = {"op": master_fence.MESSAGE, "id": message, "by": by, "item": f"tasks/{task}", "message": message}
    ctx = SimpleNamespace(author=_same, meta={}, stamps={}, refused=[], rev=1, at=0)
    with (
        patch.object(seat_fence, "refusal", return_value=""),
        patch.object(masters_channel, "MastersChannel") as channel,
    ):
        fence: Any = master_fence.Fence(slug, connect=MagicMock())
        fence.apply(DOC, op, ctx, MagicMock(return_value=True))
        fence.publish([])
        return [call.args[1:4] for call in channel.return_value.decision.call_args_list]


def _sent(sender: str, held: dict[str, str], task: str = TASK) -> tuple[Any, ...]:
    """What a message of ``sender`` to the engineer who holds ``task`` leaves behind: the refusal, or the inbox items,
    records and posts."""
    from scripts.inbox import seats as inbox_seats
    from scripts.inbox import store as inbox_store
    from scripts.swarm import ledger_client
    from scripts.swarm import store as swarm_store
    from scripts.swarm_v2 import master_fence, masters, masters_channel, slave_seats

    assert slave_seats.master_of_slave and masters_channel.MastersChannel, "loaded before the patches"
    inbox: Any = MagicMock()
    inbox.receiver_task.return_value = task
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
        records = [call.args for call in ledger.return_value.cross_message.call_args_list]
        posts = [post for kept in records for post in _posted(kept)]
        return told.return_value.send.call_count, records, posts


def _crossed(sender: str, task: str) -> bool:
    text = f"{SECOND} messaged the holder of tasks/{task} for {FRONT} in message {MESSAGE}"
    return _sent(sender, HELD, task) == (0, [(SLUG, task, sender, MESSAGE)], [(SECOND, sender, text)])


def crosses() -> bool:
    """Whether seat two and its slave reach the holder with one record, one post on the masters channel and no inbox
    item for the owning seat, also when the holder's task is named like a slave seat, and an empty seat two does not."""
    crossed = [_crossed(sender, task) for sender in (MASTER, SLAVE) for task in TASKS]
    empty = {seat: name for seat, name in HELD.items() if seat != SECOND}
    refused = (f"tasks/{TASK} belongs to {FRONT}, so {SECOND} cannot message its claimant",)
    return all(crossed) and _sent(MASTER, empty) == refused and _sent(SLAVE, empty) == refused
