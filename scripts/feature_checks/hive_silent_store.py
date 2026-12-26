"""Live check that a presence beat of the installed hive ends in its time when the message server falls silent after an
answer, says why, and that the next beat covers the known swarms over a new connection, played over a stand in for the server."""

import asyncio
import io
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

EVERY_S, LIMIT_S = 1.0, 0.3


class _Bus:
    """A connection whose view of a swarm is the swarm's name."""

    def for_swarm(self, slug: str) -> str:
        return slug

    def close(self) -> None:
        return None


def beats_again() -> bool:
    """Whether of three beats the silent second one leaves the rest of its period as the wait, and the third one still beats
    the known swarm though the list of swarms is unread since the first."""
    from scripts.events import factory, nats
    from scripts.hive import lanes, presence
    from scripts.swarm import commands
    from scripts.swarm import store as swarm_store

    opened: list[_Bus] = []
    beaten: list[tuple[int, str]] = []
    waits: list[float] = []
    loop = nats._Loop()  # pyright: ignore[reportPrivateUsage]

    def open_bus(_config: object) -> _Bus:
        opened.append(_Bus())
        return opened[-1]

    def slugs() -> list[str]:
        if beaten:
            raise swarm_store.Unreachable("silent")
        return ["probe"]

    def source(_store: object) -> SimpleNamespace:
        return SimpleNamespace(slugs=slugs)

    def serving() -> bool:
        return len(waits) < 3

    def beat(slug: str, _hive: str, _at_ms: int) -> None:
        beaten.append((len(opened), slug))
        if len(beaten) == 2:
            loop.run(asyncio.Event().wait())

    log = io.StringIO()
    try:
        with (
            patch.object(factory, "open_bus", open_bus),
            patch.object(swarm_store, "connect", return_value="store"),
            patch.object(commands, "hive_id", return_value="probe-hive"),
            patch.object(lanes.readiness, "Source", source),
            patch.object(presence, "beat", beat),
            patch.object(presence, "BEAT_SECONDS", EVERY_S),
            patch.object(presence, "BEAT_LIMIT_S", LIMIT_S),
            redirect_stderr(log),
        ):
            lanes._present({"AGENTIHOOKS_BUS": "nats"}, serving, waits.append)  # pyright: ignore[reportPrivateUsage]
    finally:
        loop.close()
    told = "hive presence beat ended" in log.getvalue()
    return told and beaten == [(1, "probe"), (1, "probe"), (2, "probe")] and 0 < waits[1] <= EVERY_S - LIMIT_S
