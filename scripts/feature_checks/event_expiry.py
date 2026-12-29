import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import cast

from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo

from scripts.events import nats_scope
from scripts.events.nats import EVENT_STREAM
from scripts.events.nats_legacy import EVENTS_MAX_AGE_S
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name, subject


@dataclass
class _Page:
    streams: list[StreamInfo]
    total: int

    def __iter__(self) -> Iterator[StreamInfo]:
        return iter(self.streams)


class _Server:
    def __init__(self, configs: list[StreamConfig]) -> None:
        self.configs = {config.name: config for config in configs}
        self.updates: list[StreamConfig] = []
        self.refused: str | None = None

    async def streams_info_iterator(self, offset: int) -> _Page:
        configs = list(self.configs.values())
        return _Page(
            [cast(StreamInfo, SimpleNamespace(config=config)) for config in configs[offset : offset + 2]],
            len(configs),
        )

    async def update_stream(self, config: StreamConfig) -> None:
        if config.name == self.refused:
            raise RuntimeError("age update refused")
        self.configs[config.name] = config
        self.updates.append(config)


async def _reconciled() -> bool:
    swarm = "event-expiry-probe"
    configs = [
        StreamConfig(
            name=name,
            subjects=[f"{subject(swarm, 'events')}.>"],
            max_age=age,
            max_bytes=12345,
            duplicate_window=120.0,
        )
        for name, age in (
            (stream_name(swarm, "EVENTS"), None),
            (legacy_stream_name(swarm, "EVENTS"), 3600.0),
            (EVENT_STREAM, 3600.0),
            (stream_name(swarm, "DEAD"), None),
        )
    ]
    server = _Server(configs)
    js = cast(JetStreamContext, server)
    expected = {
        config.name: replace(config, max_age=EVENTS_MAX_AGE_S) if index < 3 else config
        for index, config in enumerate(configs)
    }
    if await nats_scope.reconcile_event_age(js, EVENTS_MAX_AGE_S) or server.configs != expected:
        return False
    if len(server.updates) != 3:
        return False
    if await nats_scope.reconcile_event_age(js, EVENTS_MAX_AGE_S) or len(server.updates) != 3:
        return False
    server.refused = configs[0].name
    failed = await nats_scope.reconcile_event_age(js, None)
    expected = {
        name: config if name == server.refused else replace(config, max_age=None) for name, config in expected.items()
    }
    return failed == {server.refused: "RuntimeError: age update refused"} and server.configs == expected


def reconciled() -> bool:
    return asyncio.run(_reconciled())
