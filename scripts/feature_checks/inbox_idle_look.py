"""Live check that an idle look of the inbox channel asks the records one question and reads nothing, and that a message
whose ring was missed is pushed at the next look, asked of the installed loop over records held in memory."""

import asyncio
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import anyio

from scripts.events import state
from scripts.feature_checks import loaded_modules
from scripts.hive import scope
from scripts.inbox import bus, channel, record_bell
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof, naming

LIMIT_S = 10.0
LOOKS = 10
SETTLED = 3


async def _ten_looks_then_mail() -> bool:
    me, sender = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))
    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    questions: list[int] = []

    def moved(keys: list[str], after: int) -> tuple[bool, int]:
        sent = records.sent
        found = records.many(keys)
        records.sent = sent
        questions.append(after)
        return after == 0 or any(one.revision > after for one in found.values()), records._revision

    records.moved, records.tells_moves = moved, True
    redis: Any = StoreClient(lambda: records)
    waits: list[tuple[int, int]] = []
    pushed: list[tuple[str, int]] = []
    sent: list[str] = []

    def listen(timeout: float) -> None:
        waits.append((records.sent, len(questions)))
        if len(waits) == SETTLED + LOOKS:
            sent.append(inbox.send(sender, me, "after ten idle looks").id)

    async def send(note: Any) -> None:
        pushed.append((note.params["meta"]["item_id"], len(waits)))
        raise anyio.ClosedResourceError

    bell = SimpleNamespace(subscribe=lambda name: None, get_message=listen, close=lambda: None)  # pyright: ignore[reportUnknownLambdaType]
    ready = anyio.Event()
    ready.set()
    types = SimpleNamespace(JSONRPCNotification=SimpleNamespace)
    message = SimpleNamespace(SessionMessage=lambda note: note)  # pyright: ignore[reportUnknownLambdaType]
    package = SimpleNamespace(types=types, shared=SimpleNamespace(message=message))
    modules: dict[str, Any] = {
        "mcp": package,
        "mcp.types": types,
        "mcp.shared": package.shared,
        "mcp.shared.message": message,
    }
    with (
        loaded_modules.lent(modules),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(redis, "scan_iter", return_value=()),
        patch.object(redis, "pubsub", return_value=bell),
        patch.multiple(channel, SETTLE_S=0, RETRY_FIRST_S=0),
        redirect_stderr(StringIO()),
    ):
        inbox = InboxStore(redis, world="", session_id="probe")
        try:
            with anyio.move_on_after(LIMIT_S):
                await channel._push(inbox, me, SimpleNamespace(send=send), ready)  # pyright: ignore[reportPrivateUsage]
        except anyio.ClosedResourceError:
            before, after = waits[SETTLED - 1], waits[SETTLED - 1 + LOOKS]
            asked_once = after == (before[0], before[1] + LOOKS)
            return asked_once and pushed == [(sent[0], SETTLED + LOOKS)]
    return False


def asks_once() -> bool:
    """Whether ten idle looks ask ten questions and the message sent after them comes at the next look."""
    return asyncio.run(_ten_looks_then_mail())
