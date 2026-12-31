import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import cast

from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo

from scripts.events import nats
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name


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

    async def streams_info_iterator(self, offset: int) -> _Page:
        configs = list(self.configs.values())
        return _Page(
            [cast(StreamInfo, SimpleNamespace(config=config)) for config in configs[offset : offset + 2]],
            len(configs),
        )

    async def stream_info(self, name: str) -> StreamInfo:
        return cast(StreamInfo, SimpleNamespace(config=self.configs[name]))

    async def update_stream(self, config: StreamConfig) -> None:
        self.configs[config.name] = config
        self.updates.append(config)


async def _reconciled() -> bool:
    configs = [
        StreamConfig(name=nats.EVENT_STREAM, max_age=None),
        StreamConfig(name=stream_name("marks-age-probe", "EVENTS"), max_age=14 * 24 * 3600.0),
        StreamConfig(name=legacy_stream_name("marks-age-ended", "EVENTS"), max_age=14 * 24 * 3600.0),
        StreamConfig(name=stream_name("marks-age-probe", "DEAD"), max_age=None),
        StreamConfig(name=nats.MARKS_STREAM, max_age=None, max_bytes=-1, max_msgs_per_subject=1),
    ]
    server = _Server(configs)
    js = cast(JetStreamContext, server)
    age = nats.HANDLED_MARKS_MAX_AGE_S
    before = dict(server.configs)
    if set(await nats.reconcile_marks_age(js, age)) != {nats.EVENT_STREAM} or server.configs != before:
        return False
    server.configs[nats.EVENT_STREAM] = replace(configs[0], max_age=14 * 24 * 3600.0)
    expected = {**server.configs, nats.MARKS_STREAM: replace(configs[-1], max_age=age)}
    if await nats.reconcile_marks_age(js, age) or server.configs != expected or len(server.updates) != 1:
        return False
    if await nats.reconcile_marks_age(js, age) or len(server.updates) != 1:
        return False
    server.configs[nats.EVENT_STREAM] = replace(configs[0], max_age=age / 2)
    if set(await nats.reconcile_marks_age(js, age)) != {nats.EVENT_STREAM} or len(server.updates) != 1:
        return False
    expected = {**server.configs, nats.MARKS_STREAM: configs[-1]}
    return not await nats.reconcile_marks_age(js, None) and server.configs == expected and len(server.updates) == 2


def reconciled() -> bool:
    return asyncio.run(_reconciled())
