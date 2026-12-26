"""Live check that a presence beat of the installed hive ends in its time when the message server falls silent after an
answer, says why, and that the next beat covers the known swarms over a new connection, played over a stand in for the server."""

import asyncio
import io
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

EVERY_S, LIMIT_S = 1.0, 0.3


def beats_again() -> bool:
    """Whether of three beats the silent second one leaves the rest of its period as the wait, and the third one still beats
    the known swarm though the list of swarms is unread since the first."""
    from scripts.events import factory, nats
    from scripts.hive import lanes, presence
    from scripts.swarm import commands
    from scripts.swarm import store as swarm_store

    opened: list[object] = []
    beaten: list[tuple[int, str]] = []
    waits: list[float] = []
    loop = nats._Loop()  # pyright: ignore[reportPrivateUsage]

    def open_bus(_config: object) -> SimpleNamespace:
        opened.append(object())
        return SimpleNamespace(for_swarm=lambda slug: slug, close=lambda: None)

    def slugs() -> list[str]:
        if beaten:
            raise swarm_store.Unreachable("silent")
        return ["probe"]

    def beat(slug: str, _hive: str, _at_ms: int) -> None:
        beaten.append((len(opened), slug))
        if len(beaten) == 2:
            loop.run(asyncio.Event().wait())

    log = io.StringIO()
    try:
        with (
            patch.object(factory, "open_bus", open_bus),
            patch.object(swarm_store, "connect", lambda: "store"),
            patch.object(commands, "hive_id", lambda: "probe-hive"),
            patch.object(lanes.readiness, "Source", lambda _store: SimpleNamespace(slugs=slugs)),
            patch.multiple(presence, beat=beat, BEAT_SECONDS=EVERY_S, BEAT_LIMIT_S=LIMIT_S),
            redirect_stderr(log),
        ):
            lanes._present({"AGENTIHOOKS_BUS": "nats"}, lambda: len(waits) < 3, waits.append)  # pyright: ignore[reportPrivateUsage]
    finally:
        loop.close()
    told = "hive presence beat ended" in log.getvalue()
    return told and beaten == [(1, "probe"), (1, "probe"), (2, "probe")] and 0 < waits[1] <= EVERY_S - LIMIT_S
