"""Live check that a session with sixty unread messages gets one list and the operator's message, and that the prompt hook
of such a delivery runs none of its slow steps, asked of the installed channel and hook over messages held in memory."""

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from scripts.feature_checks import loaded_modules

SEAT, STOP = "eng-1@probe", "stop the release"
SLOW = {"confirm_inbox", "swarm_ledger", "quota_policy", "refocus"}
BEFORE_THE_STEPS = ("_keep_typed_time", "_quick_grace", "_prompt_secrets", "_operator_words", "_order_limits")


def _pushed(passes: int) -> list[dict[str, Any]]:
    """What the channel writes into a session in ``passes`` passes over the same sixty one waiting messages."""
    from scripts.inbox import channel
    from scripts.inbox.store import OPERATOR, Item

    waiting = [Item(f"m{n}", "sender", SEAT, f"message {n}", "pending", n, n) for n in range(60)]
    waiting.append(Item("his", OPERATOR, SEAT, STOP, "pending", 60, 60))
    sent: list[dict[str, Any]] = []

    def claim(store: Any, me: str, limit: int, skip: Any, choose: Callable[[list[Item]], list[Item]]) -> list[Item]:
        return choose(waiting)[:limit]

    async def send(note: Any) -> None:
        sent.append(note.params)

    async def run() -> None:
        session, pushed = SimpleNamespace(send=send), channel.Pushed()
        for _ in range(passes):
            await channel._deliver(MagicMock(), SEAT, session, pushed)  # pyright: ignore[reportPrivateUsage]

    types = SimpleNamespace(JSONRPCNotification=SimpleNamespace)
    message = SimpleNamespace(SessionMessage=lambda note: note)  # pyright: ignore[reportUnknownLambdaType]
    package = SimpleNamespace(types=types, shared=SimpleNamespace(message=message))
    modules: dict[str, Any] = {
        "mcp": package,
        "mcp.types": types,
        "mcp.shared": package.shared,
        "mcp.shared.message": message,
    }
    with loaded_modules.lent(modules), patch.object(channel, "claim", claim):
        asyncio.run(run())
    return sent


def _steps(prompt: str) -> set[str]:
    """The names of the budgeted steps the prompt hook runs for ``prompt``, none of them really run."""
    from hooks import hook_manager
    from hooks.context import keep_going

    budget = MagicMock()
    quiet = {name: Mock(return_value=False) for name in BEFORE_THE_STEPS}
    with (
        patch.multiple(hook_manager, **quiet),
        patch.object(hook_manager, "master_checkpoints"),
        patch.object(keep_going, "tell"),
    ):
        hook_manager._prompt_steps(budget, {"session_id": "probe", "prompt": prompt}, "probe")  # pyright: ignore[reportPrivateUsage]
    return {call.args[0] for call in budget.run.call_args_list}


def listed() -> bool:
    """Whether three passes give the operator's message and then one list of the sixty, and a delivery alone skips the
    slow steps."""
    sent = _pushed(3)
    if [note["content"] for note in sent[:1]] != [STOP] or len(sent) != 2:
        return False
    counted = sent[1]["meta"].get("waiting") == "60" and "item_id" not in sent[1]["meta"]
    return counted and not SLOW & _steps('<channel source="inbox" waiting="60">') and _steps("go on") >= SLOW
