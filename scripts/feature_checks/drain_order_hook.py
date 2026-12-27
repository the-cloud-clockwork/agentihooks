"""Live check of the installed drain order: a worker of a made up swarm on a stopping hive gets the order from its own
session's hook, over a store in memory and a folder that ends with the check. It sends nothing to a real agent."""

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG, HIVE, SESSION = "probe", "probe-hive", "probe-session"
HEAD = "HANDOFF PREPARATION"
TIMES = (0, 299, 300, 600)


@contextmanager
def _lab() -> Generator[tuple[Any, str]]:
    """An inbox in memory with the name of one worker of the made up swarm."""
    from hooks import config
    from hooks.context import inbox_delivery
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, naming

    lab = cast(Any, fresh_proof)
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        inbox = InboxStore(lab._lab_client(lab._LabRecords()), session_id=SESSION)
        with (
            patch.object(inbox_delivery, "connect", return_value=inbox),
            patch.object(inbox, "redeliver", return_value=[]),
        ):
            yield inbox, naming.build("engineer", "abcdef", 1)


def _call(name: str) -> bool:
    """Whether a tool call of ``name`` one moment later gives it the order as the hook's own text."""
    from hooks.context import inbox_delivery

    later = inbox_delivery.now_ms() + 1_000
    with patch.object(inbox_delivery, "now_ms", return_value=later):
        told = inbox_delivery.pending_context(
            SESSION, {"AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_WORKER_MODE": ""}
        )
    return told.startswith(HEAD) and f"agentihooks swarm {SLUG} handoff" in told


def told_by_the_hook() -> list[bool]:
    """What two tool calls after a channel delivery give, then one after an order that was lifted."""
    from scripts.hive import handoff_order

    text = handoff_order.ROLL.format(hive=HIVE, slug=SLUG)
    with _lab() as (inbox, name):
        inbox.deliver(inbox.send(handoff_order.SENDER, name, text).id, name)
        given = [_call(name), _call(name)]
        lifted = inbox.send(handoff_order.SENDER, name, text)
        inbox.deliver(lifted.id, name)
        inbox.settle(lifted.id, handoff_order.SENDER, "cancel", "the hive stays")
        return [*given, _call(name)]


def ordered_again() -> list[tuple[int, int]]:
    """The orders of the worker and the notes that name it, at each of ``TIMES``."""
    from scripts.hive import handoff_order
    from scripts.hive.drain_repeat import Repeats
    from scripts.inbox.seats import seat_address  # pyright: ignore[reportUnknownVariableType]

    with _lab() as (inbox, name):
        ordered = {(SLUG, name): inbox.send(handoff_order.SENDER, name, handoff_order.ROLL).id}
        waiting = cast(Any, [(SLUG, SimpleNamespace(name=name, lane="eng", task="t1"))])
        repeats, seen = Repeats(), list[tuple[int, int]]()
        for now in TIMES:
            repeats.run(inbox, ordered, waiting, handoff_order.ROLL, HIVE, now)
            notes = [item for seat in ("master", "slave") for item in inbox.inbox(seat_address(SLUG, seat))]
            seen.append((len(inbox.inbox(name)), len(notes)))
        return seen


def followed() -> bool:
    """Whether the hook gives an open order once and never a lifted one, and the drain repeats it once in time."""
    return told_by_the_hook() == [True, False, False] and ordered_again() == [(1, 0), (1, 0), (2, 1), (2, 1)]
