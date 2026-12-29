import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import cast

from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo
from nats.js.errors import APIError

from scripts.events import nats_replicas
from scripts.events.subjects import stream_name, subject


class _Server:
    def __init__(self, config: StreamConfig) -> None:
        self.kept = config

    async def add_stream(self, config: StreamConfig, *, name: str, num_replicas: int) -> StreamInfo:
        if replace(config, name=name, num_replicas=num_replicas) != self.kept:
            raise APIError(code=400, err_code=nats_replicas.NAME_IN_USE)
        return await self.stream_info(name)

    async def stream_info(self, name: str) -> StreamInfo:
        return cast(StreamInfo, SimpleNamespace(config=self.kept, cluster=None, did_create=False))


def opened_unchanged() -> bool:
    name = stream_name("event-age-probe", "EVENTS")
    wanted = StreamConfig(subjects=[f"{subject('event-age-probe', 'events')}.>"], duplicate_window=120.0)
    kept = replace(wanted, name=name, num_replicas=1, max_age=1_209_600)
    for changed, keep_age, accepted in ((False, True, True), (True, True, False), (False, False, False)):
        config = replace(kept, subjects=[f"{subject('event-age-other', 'events')}.>"]) if changed else kept
        server = _Server(config)
        try:
            answer = asyncio.run(
                nats_replicas.create(cast(JetStreamContext, server), 1, name, wanted, keep_age=keep_age)
            )
        except APIError as error:
            if accepted or error.err_code != nats_replicas.NAME_IN_USE:
                return False
        else:
            if not accepted or answer.config != kept:
                return False
        if server.kept != config or wanted.max_age is not None:
            return False
    return True
