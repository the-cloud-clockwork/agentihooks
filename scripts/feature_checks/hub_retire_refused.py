"""Check that the installed code retires the readers of a stopped swarm beside the rounds of a hub. The message server is
a stand in that holds every delete until the round ended and then refuses it, so no server is asked."""

import asyncio
import io
import threading
from contextlib import redirect_stderr
from types import SimpleNamespace
from typing import Any, Protocol
from unittest.mock import patch

RUNNING, STOPPED, READER = "probe-running", "probe-stopped", "hub-probe"
HELD_S = 5
FLOOR = 41


class Readers(Protocol):
    async def stream_info(self, name: str) -> Any: ...

    async def consumer_info(self, stream: str, name: str) -> Any: ...

    async def delete_consumer(self, stream: str, name: str) -> bool: ...


class Server(Readers):
    """The readers of one stopped swarm, whose delete waits for the round and is refused until it is granted."""

    _prefix = "$JS.API"

    def __init__(self) -> None:
        self.granted = False
        self.round_ended = threading.Event()
        self.asked: list[str] = []
        self.held_a_round = False
        self.gone: set[str] = set()

    async def stream_info(self, name: str) -> Any:
        from nats.js.errors import NotFoundError

        raise NotFoundError

    async def consumer_info(self, stream: str, name: str) -> Any:
        from nats.js.errors import NotFoundError

        if name in self.gone:
            raise NotFoundError
        return SimpleNamespace(ack_floor=SimpleNamespace(stream_seq=FLOOR))

    async def delete_consumer(self, stream: str, name: str) -> bool:
        from scripts.events.nats_replicas import Refused

        self.asked.append(name)
        self.held_a_round |= not self.round_ended.wait(HELD_S)
        if not self.granted:
            raise Refused
        self.gone.add(name)
        return True


def settled() -> None:
    """Wait for the retirements at work beside the rounds."""
    from scripts.events.nats_readers import RETIRE_THREAD

    for thread in threading.enumerate():
        if thread.name == RETIRE_THREAD:
            thread.join(2 * HELD_S)


def _judged() -> bool:
    from scripts.events import memory, nats_readers
    from scripts.events.config import BusConfig
    from scripts.events.subjects import stream_name

    server: Any = Server()
    now = [1_000]
    positions = memory.open_bus(BusConfig()).state(READER)
    states = {RUNNING: "running", STOPPED: "stopped"}
    readers = nats_readers.Readers(asyncio.run, server, positions, lambda swarms: states, (READER,))
    tries: list[int] = []
    said = io.StringIO()
    hour = nats_readers.MISSING_MS
    with patch.object(nats_readers, "wall_ms", lambda: now[0]), redirect_stderr(said):
        for later, granted in ((0, False), (hour - 1, False), (1, False), (hour, True)):
            now[0] += later
            server.granted = granted
            server.round_ended.clear()
            if readers.select([RUNNING, STOPPED]) != [RUNNING]:
                return False
            server.round_ended.set()
            settled()
            tries.append(len(server.asked))
    place = readers.resume(stream_name(STOPPED, "EVENTS"), READER)
    told = said.getvalue().count(f".CONSUMER.DELETE.{stream_name(STOPPED, 'EVENTS')}.{READER} ")
    return tries == [1, 1, 2, 3] and told == 1 and place == FLOOR + 1 and bool(server.gone) and not server.held_a_round


def beside_rounds() -> bool:
    """Whether a refused delete holds and ends no round, is told once and tried each hour, and a granted one is made."""
    try:
        return _judged()
    except Exception:
        return False
