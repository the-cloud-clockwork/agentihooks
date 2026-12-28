"""Live check that a pass which raises does not end the push loop of the inbox channel, and that a closed session stream
does, asked of the installed loop over messages held in memory."""

import asyncio
from collections.abc import Callable
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import anyio

from scripts.feature_checks import loaded_modules
from scripts.inbox import channel
from scripts.inbox.store import Item
from scripts.swarm import naming

LIMIT_S = 2.0


async def _pushed_then_ended(stream_error: type[Exception]) -> bool:
    """Whether the loop outlives a first pass that raises, pushes the item that arrives after it once, and ends with the
    error of a session stream that is gone by then."""
    me, sender = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))
    passes: list[int] = []
    sent: list[str] = []

    def claim(store: Any, me: str, limit: int, skip: Any, choose: Callable[[list[Item]], list[Item]]) -> list[Item]:
        passes.append(limit)
        if len(passes) == 1:
            raise RuntimeError("planted pass failure")
        return choose([Item("later", sender, me, "after the failed pass", "pending", 1, 1)])

    async def send(note: Any) -> None:
        sent.append(note.params["meta"]["item_id"])
        raise stream_error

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
        patch.multiple(channel, claim=claim, SETTLE_S=0, RETRY_FIRST_S=0),
        redirect_stderr(StringIO()),
    ):
        try:
            with anyio.move_on_after(LIMIT_S):
                await channel._push(MagicMock(), me, SimpleNamespace(send=send), ready, MagicMock())  # pyright: ignore[reportPrivateUsage]
        except Exception as error:
            return isinstance(error, stream_error) and sent == ["later"]
    return False


def survives() -> bool:
    """Whether the loop goes on after a failed pass and ends with its session, closed or broken."""
    stream_errors = (anyio.ClosedResourceError, anyio.BrokenResourceError)
    return all(asyncio.run(_pushed_then_ended(stream_error)) for stream_error in stream_errors)
