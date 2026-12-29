import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from nats.js.api import StreamConfig, StreamInfo
from nats.js.errors import APIError, NotFoundError

from scripts.events import nats_replicas, nats_scope
from scripts.events.config import BusConfig
from scripts.events.nats import NatsBus
from scripts.events.nats_legacy import EVENTS_MAX_AGE_S
from scripts.events.subjects import STOPS, stream_name, subject


class _Server:
    def __init__(self, config: StreamConfig) -> None:
        self.kept = {config.name: config}

    async def add_stream(self, config: StreamConfig, *, name: str, num_replicas: int) -> StreamInfo:
        wanted = replace(config, name=name, num_replicas=num_replicas)
        if name in self.kept and wanted != self.kept[name]:
            raise APIError(code=400, err_code=nats_replicas.NAME_IN_USE)
        self.kept[name] = wanted
        return await self.stream_info(name)

    async def stream_info(self, name: str) -> StreamInfo:
        if name not in self.kept:
            raise NotFoundError()
        return cast(StreamInfo, SimpleNamespace(config=self.kept[name], cluster=None, did_create=False))


def opened_unchanged() -> bool:
    swarm = "event-age-probe"
    for resource, changed, accepted in (
        ("EVENTS", False, True),
        ("EVENTS", True, False),
        ("DEAD", False, False),
        (STOPS, False, False),
    ):
        name = stream_name(swarm, resource)
        wanted = StreamConfig(
            subjects=[f"{subject(swarm, resource.lower())}.>"],
            duplicate_window=120.0,
            max_age=EVENTS_MAX_AGE_S if resource == "EVENTS" else None,
        )
        kept = replace(wanted, name=name, num_replicas=1, max_age=3_600)
        if changed:
            kept = replace(kept, subjects=[f"{subject('event-age-other', 'events')}.>"])
        server = _Server(kept)
        root = cast(
            NatsBus,
            SimpleNamespace(
                _js=server,
                _loop=SimpleNamespace(run=asyncio.run),
                _config=BusConfig(scoped=True, dedupe_window_ms=120_000),
                lab_heads=object(),
            ),
        )
        try:
            with patch.object(nats_scope, "SCOPED_STATE_BUCKETS", ()):
                nats_scope.NatsScopedBus(root, swarm)
        except APIError as error:
            if accepted or error.err_code != nats_replicas.NAME_IN_USE:
                return False
        else:
            if not accepted:
                return False
        if server.kept[name] != kept:
            return False
    return True
