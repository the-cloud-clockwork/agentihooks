import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo, StreamsListIterator

from . import nats_replicas
from .bus import StateStore, WorkQueue
from .config import SCOPED_STATE_BUCKETS, QueuePolicy
from .nats import NatsEventLog, NatsWorkQueue, _seconds
from .nats_legacy import EVENTS_MAX_AGE_S
from .nats_names import existing_stream
from .nats_state import ScopedStateStore
from .resource_names import legacy_stream_name
from .scope import ScopedLog, queue_lane
from .subjects import PREFIX, STOPS, in_swarm, stream_name, subject

if TYPE_CHECKING:
    from .nats import NatsBus
    from .nats_readers import Readers


async def discover_swarms(js: JetStreamContext) -> list[str]:
    offset, swarms = 0, []
    while True:
        page = await js.streams_info_iterator(offset=offset)
        for info in page:
            name = info.config.name
            matched = re.fullmatch(r"AGENTIHOOKS[-_]([0-9a-f]+)[-_]EVENTS", name)
            if matched:
                swarms.append(bytes.fromhex(matched[1]).decode())
        offset += len(page.streams)
        if offset >= page.total:
            return swarms
        if not page.streams:
            raise RuntimeError("NATS stream inventory did not advance")


async def reconcile_event_age(js: JetStreamContext, age: float | None) -> dict[str, str]:
    offset = 0
    failed: dict[str, str] = {}
    update = cast(Callable[..., Awaitable[StreamInfo]], js.update_stream)
    try:
        while True:
            page = cast(StreamsListIterator, await js.streams_info_iterator(offset=offset))
            for info in page:
                name = info.config.name
                if name is None or not re.fullmatch(r"AGENTIHOOKS[-_](?:[0-9a-f]+[-_])?EVENTS", name):
                    continue
                if info.config.max_age == age or not info.config.max_age and not age:
                    continue
                try:
                    await update(config=replace(info.config, max_age=age))
                except Exception as error:
                    failed[name] = f"{type(error).__name__}: {error}"
            offset += len(page.streams)
            if offset >= page.total:
                return failed
            if not page.streams:
                raise RuntimeError("NATS stream inventory did not advance")
    except Exception as error:
        failed["inventory"] = f"{type(error).__name__}: {error}"
        return failed


class NatsScopedBus:
    def __init__(self, root: "NatsBus", swarm: str) -> None:
        self._root, self._swarm = root, swarm
        self._queues: dict[str, NatsWorkQueue] = {}
        self._buckets: dict[str, ScopedStateStore] = {}
        self._lock = threading.Lock()
        streams = {
            resource: root._loop.run(
                existing_stream(root._js, stream_name(swarm, resource), legacy_stream_name(swarm, resource))
            )
            for resource in ("EVENTS", "DEAD")
        }
        if root._config.provision:
            for resource, family in [("EVENTS", "events"), ("DEAD", "dead")]:
                root._loop.run(
                    nats_replicas.create(
                        root._js,
                        root._config.replicas,
                        streams[resource],
                        StreamConfig(
                            subjects=[f"{subject(swarm, family)}.>"],
                            duplicate_window=_seconds(root._config.dedupe_window_ms),
                            max_age=EVENTS_MAX_AGE_S if resource == "EVENTS" else None,
                        ),
                        keep_age=resource == "EVENTS",
                    )
                )
            root._loop.run(
                nats_replicas.create(
                    root._js,
                    root._config.replicas,
                    stream_name(swarm, STOPS),
                    StreamConfig(
                        subjects=[f"{subject(swarm, STOPS.lower())}.>"],
                        duplicate_window=_seconds(root._config.dedupe_window_ms),
                    ),
                )
            )
            for bucket in SCOPED_STATE_BUCKETS:
                self.state(bucket)
        self.stops = ScopedLog(
            NatsEventLog(
                root._loop,
                root._js,
                root._config.queue,
                stream_name(swarm, STOPS),
                root._config.provision,
                swarm,
                root._config.credentials,
            ),
            swarm,
            STOPS.lower(),
        )
        events = NatsEventLog(
            root._loop,
            root._js,
            root._config.queue,
            streams["EVENTS"],
            root._config.provision,
            swarm,
            root._config.credentials,
        )
        self._event_log = events
        self.events = ScopedLog(events, swarm, "events")
        self.dead = ScopedLog(
            NatsEventLog(
                root._loop,
                root._js,
                root._config.queue,
                streams["DEAD"],
                root._config.provision,
                swarm,
                root._config.credentials,
            ),
            swarm,
            "dead",
        )
        self.lab_heads = root.lab_heads

    def select_readers(self, readers: "Readers") -> None:
        self._event_log.select_readers(readers)

    def for_swarm(self, swarm: str) -> "NatsScopedBus":
        if swarm != self._swarm:
            raise ValueError("a scoped bus cannot change its swarm")
        return self

    def queue(self, name: str, policy: QueuePolicy) -> WorkQueue:
        lane = queue_lane(self._swarm, name)
        with self._lock:
            queue = self._queues.get(lane)
            if queue is None:
                scoped = f"{PREFIX}.{self._swarm}.ready.{lane}"
                queue = self._queues[lane] = NatsWorkQueue(
                    self._root._loop, self._root._js, scoped, policy, self._root._config, self._swarm
                )
            elif queue.policy != policy:
                raise ValueError(f"work queue {name!r} already has another policy")
            return queue

    def state(self, bucket: str) -> StateStore:
        with self._lock:
            store = self._buckets.get(bucket)
            if store is None:
                store = self._buckets[bucket] = ScopedStateStore(self._root, self._swarm, bucket)
            return store

    def request(self, subject: str, data: bytes, timeout_ms: int) -> bytes:
        if not in_swarm(self._swarm, subject):
            raise ValueError(f"a scoped bus cannot request outside swarm {self._swarm!r}")
        return self._root.request(subject, data, timeout_ms)

    def close(self) -> None:
        pass
