import asyncio
from types import SimpleNamespace
from typing import Any

from scripts.events.bus import StateStore
from scripts.feature_checks.hub_retire_refused import Readers
from scripts.swarm.naming import build

READER = "hub-position-proof"
FLOOR = 9


class Server(Readers):
    _prefix = "$JS.API"

    def __init__(self) -> None:
        self.gone = True

    async def stream_info(self, name: str) -> Any:
        from nats.js.errors import NotFoundError

        raise NotFoundError

    async def consumer_info(self, stream: str, name: str) -> Any:
        from nats.js.errors import NotFoundError

        if self.gone:
            raise NotFoundError
        return SimpleNamespace(ack_floor=SimpleNamespace(stream_seq=FLOOR))

    async def delete_consumer(self, stream: str, name: str) -> bool:
        self.gone = True
        return True


def retire(selected: Any, swarms: list[str]) -> bool:
    if selected.select(swarms):
        return False
    if selected._worker is not None:
        selected._worker.join(5)
        if selected._worker.is_alive():
            return False
    return True


def replace(store: StateStore, key: str, value: bytes | None) -> None:
    entry = store.get(key)
    assert entry is not None
    if value is None:
        store.delete(key, entry.revision)
    else:
        store.update(key, value, entry.revision)


def kept() -> bool:
    from scripts.events import memory, nats_readers
    from scripts.events.config import BusConfig
    from scripts.events.subjects import consumer_name, stream_name

    swarm = build("engineer", "a1b2c3", 1)
    missing = swarm + "-missing"
    bus = memory.open_bus(BusConfig())
    old, lasting = bus.state("hub-versions"), bus.state("hub-leases")
    stream = stream_name(swarm, "EVENTS")
    key = f"reader-position.{stream}.{consumer_name(READER)}"
    server: Any = Server()
    states = {swarm: "stopped"}

    def readers() -> Any:
        return nats_readers.Readers(asyncio.run, server, old, lambda swarms: states, (READER,), lasting)

    def saved(floor: int) -> bool:
        entry = lasting.get(key)
        return entry is not None and int(entry.value) == floor

    try:
        server.gone = False
        if not retire(readers(), [swarm, missing]) or not server.gone or not saved(FLOOR):
            return False
        if old.get(key) is not None or readers().resume(stream, READER) != FLOOR + 1:
            return False
        revision = old.create(key, str(FLOOR + 2).encode())
        if readers().resume(stream, READER) != FLOOR + 1 or not retire(readers(), [swarm, missing]):
            return False
        legacy = old.get(key)
        if legacy is None or legacy.revision != revision or not saved(FLOOR):
            return False
        replace(lasting, key, str(FLOOR + 3).encode())
        if readers().resume(stream, READER) != FLOOR + 4 or not retire(readers(), [swarm, missing]):
            return False
        legacy = old.get(key)
        if legacy is None or legacy.revision != revision or not saved(FLOOR + 3):
            return False
        marker = f"reader-missing.{missing.encode().hex()}"
        return old.get(marker) is not None and lasting.get(marker) is None
    finally:
        bus.close()
