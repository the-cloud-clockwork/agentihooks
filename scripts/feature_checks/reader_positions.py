import asyncio
from types import SimpleNamespace
from typing import Any

from scripts.events.bus import StateStore
from scripts.swarm.naming import build, proof_slug

READER = "hub-position-proof"
FLOOR = 9


class Server:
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

    swarm = proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": build("engineer", "a1b2c3", 1), "AGENTIHOOKS_SWARM_TASK": "positions"}
    )
    missing = swarm + "-missing"
    bus = memory.open_bus(BusConfig())
    old, lasting = bus.state("hub-versions"), bus.state("hub-leases")
    stream = stream_name(swarm, "EVENTS")
    key = f"reader-position.{stream}.{consumer_name(READER)}"
    server: Any = Server()
    states = {swarm: "stopped"}

    def readers() -> Any:
        return nats_readers.Readers(asyncio.run, server, old, lambda swarms: states, (READER,), lasting)

    def equal(floor: int) -> bool:
        entries = [store.get(key) for store in (old, lasting)]
        return all(entry is not None and int(entry.value) == floor for entry in entries)

    try:
        old.create(key, b"5")
        if not retire(readers(), [swarm, missing]) or not equal(5):
            return False
        replace(lasting, key, b"7")
        if readers().resume(stream, READER) != 8 or not retire(readers(), [swarm, missing]) or not equal(7):
            return False
        replace(old, key, b"8")
        if readers().resume(stream, READER) != 9 or not retire(readers(), [swarm, missing]) or not equal(8):
            return False
        legacy = nats_readers.Readers(asyncio.run, server, old, lambda swarms: states, (READER,))
        if legacy.resume(stream, READER) != 9:
            return False
        replace(old, key, None)
        if readers().resume(stream, READER) != 9:
            return False
        server.gone = False
        if not retire(readers(), [swarm, missing]) or not server.gone or not equal(FLOOR):
            return False
        marker = f"reader-missing.{missing.encode().hex()}"
        return old.get(marker) is not None and lasting.get(marker) is None
    finally:
        bus.close()
