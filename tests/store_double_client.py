"""The store double itself: the production StoreClient over records held in memory. Tests take it from store_double.py.

StoreServer holds the keys, so two doubles of one server share them. Every command runs the production code; only what
the records ask of a NATS server is answered here.
"""

import json
import time
from collections.abc import Callable, Coroutine, Iterator, Mapping
from itertools import batched
from threading import RLock
from types import SimpleNamespace
from typing import Any

from scripts.events.bus import StateConflict
from scripts.events.nats_batch import Last
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.inbox.record_bell import Bell
from scripts.inbox.record_client import GATE, NO_SERVER, ON_RECORDS, Listener, StoreClient, StorePipeline
from scripts.inbox.record_commands import COMMANDS
from scripts.inbox.record_layout import HEADS
from scripts.inbox.record_step import Script
from scripts.inbox.record_store import STEP, Answering, Call, as_redis
from scripts.inbox.records import LAST, LAST_OF, LIFE, Message
from tests import redis_key_guard

MAX_PAYLOAD = 1024 * 1024
AT_ONCE = 500
RENAMED = {"delete": "DEL", "incr": "INCRBY", "decr": "DECRBY"}
UNNAMED = frozenset(
    "name key keys value values items fields mapping amount start end num min max time time_ms when src dst id".split()
)
WHOLE: dict[str, tuple[Any, ...]] = {
    "string": ("get",), "hash": ("hgetall",), "list": ("lrange", 0, -1), "set": ("smembers",), "zset": ("zrange", 0, -1),
    "stream": ("xrange",),
}  # fmt: skip
NEVER_SENT = frozenset({"eval", "execute_command", "pipeline_execute_command", "immediate_execute_command"})


class MemoryLoop:
    """Runs one call of the bus to its end on the thread that makes it, one at a time."""

    def __init__(self, server: "StoreServer") -> None:
        self._server, self._lock = server, RLock()

    def run[T](self, call: Coroutine[Any, Any, T]) -> T:
        try:
            self._server.check()
            with self._lock:
                call.send(None)
        except StopIteration as done:
            return done.value
        finally:
            call.close()
        raise AssertionError("a call to the records in memory waits for something")


class MemoryConnection:
    max_payload = MAX_PAYLOAD

    def __init__(self, server: "StoreServer") -> None:
        self._server = server
        self.stats = {"reconnects": 0}
        self.listening: list[tuple[str, Callable[[Any], Coroutine[Any, Any, None]]]] = []

    @property
    def is_connected(self) -> bool:
        return self._server.connected

    async def publish(self, subject: str, data: bytes) -> None:
        for wanted, heard in [*self.listening]:
            if wanted == subject:
                await heard(SimpleNamespace(subject=subject, data=data))

    async def subscribe(self, subject: str, cb: Callable[[Any], Coroutine[Any, Any, None]]) -> Any:
        self.listening.append((subject, cb))
        return self.listening[-1]

    async def flush(self) -> None:
        return None


class MemoryBus:
    def __init__(self, server: "StoreServer") -> None:
        self._config = SimpleNamespace(credentials=None)
        self._nc = MemoryConnection(server)
        self._loop = MemoryLoop(server)


class MemoryBell(Bell):
    def unsubscribe(self) -> None:
        held, self._held = self._held, {}
        for one in held.values():
            self._bus._nc.listening.remove(one)


class MemoryRecords(Answering):
    """The production records with the requests they make of a NATS server answered from a dict. A record's life ends on
    time.time, so it follows a patched one."""

    def __init__(self, server: "StoreServer", bucket: str, logins: str = "") -> None:
        super().__init__(server.bus, bucket)
        self.logins = MemoryRecords(server, logins) if logins else self
        self._server, self._consumers = server, False
        self._stored: dict[str, tuple[Last, float]] = {}
        self._sequence = 0

    def now_ms(self) -> int:
        with as_redis():
            self._server.check()
        return int(time.time() * 1000)

    def _last(self, subject: str) -> Last | None:
        last, ends = self._stored.get(subject, (None, 0.0))
        if last is not None and ends <= time.time():
            del self._stored[subject]
            return None
        return last

    def _matching(self, wanted: str) -> dict[str, Last]:
        """The last message of every subject below wanted, which ends in the > that stands for the rest."""
        names = [name for name in self._stored if name.startswith(wanted.removesuffix(">"))]
        return {name: last for name in names if (last := self._last(name)) is not None}

    async def _last_all(self, keys: list[str]) -> tuple[list[Any], bool]:
        return [self._last(self._prefix + key) for key in keys], True

    async def _by_name(self, names: list[str]) -> dict[str, Last]:
        return {name: last for name in names if (last := self._last(name)) is not None}

    async def _below(self, wanted: str, beside: str, revision: int) -> dict[str, Last]:
        return self._matching(self._prefix + wanted)

    async def _since(self, wanted: str, after: int, revision: int) -> dict[str, Last] | None:
        return {name: last for name, last in self._matching(wanted).items() if last.seq > after}

    async def _headers(self, wanted: str) -> dict[str, Last]:
        return self._matching(wanted)

    async def _subjects(self, wanted: str) -> list[str]:
        return [*self._matching(wanted)]

    async def _publish(self, messages: list[Message], name: str) -> None:
        """Store a batch when every subject it names is at the sequence it expects there, else none of it."""
        for subject, _, headers in messages:
            last = self._last(headers.get(LAST_OF, subject))
            if LAST in headers and int(headers[LAST]) != (last.seq if last else 0):
                raise StateConflict(f"a record of {self._stream} changed meanwhile")
        for subject, data, headers in messages:
            if LAST_OF in headers:
                continue
            self._sequence += 1
            ends = time.time() + int(headers[LIFE].removesuffix("s")) if LIFE in headers else float("inf")
            self._stored[subject] = Last(data, headers, self._sequence), ends


class StoreServer:
    """What the doubles of one store share: its keys, whether it can be reached, and on_command, which gets each
    command as Redis would be sent it, before it runs, and may raise to fail it. on_alone gets those that go to the store
    alone, which leaves out what a pipeline executes. requests is how often they went to the store: once for a command
    alone or on a pipeline that watches, once for all a pipeline executes."""

    def __init__(self) -> None:
        self._connected = True
        self.requests = 0
        self.on_command: Callable[..., object] | None = None
        self.on_alone: Callable[..., object] | None = None
        self.bus = MemoryBus(self)
        self._records = MemoryRecords(self, BUCKET, LOGIN_BUCKET)
        self._records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, now: bool) -> None:
        self.bus._nc.stats["reconnects"] += now and not self._connected
        self._connected = now

    def check(self) -> None:
        if not self._connected:
            raise ConnectionError("the test cut the store off")

    def records(self) -> Answering:
        return self._records


class NoPool:
    __slots__ = ()

    def reset(self) -> None:
        return None


class NoRedis:
    """The Redis of a swarm that runs none: what the client asks a server about its logins finds nobody there. It takes
    the settings a client is given for its connections, which are never made."""

    connection_pool = NoPool()

    def get_connection_kwargs(self) -> dict[str, Any]:
        return {}

    def set_retry(self, _: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in NO_SERVER:
            return self._unreachable
        raise NotImplementedError(f"the store double has no Redis behind it, where {name} would go")

    def _unreachable(self, *_: Any, **__: Any) -> Any:
        from scripts.storage.redis_backend import redis

        raise redis.ConnectionError("no Redis runs here")


def _words(value: Any) -> list[Any]:
    if isinstance(value, Mapping):
        return [word for pair in value.items() for word in pair]
    return [*value] if isinstance(value, (list, tuple, set, frozenset)) else [value]


def wire(call: Call) -> tuple[Any, ...]:
    """A call as the command Redis would be sent: its name, its key and what follows, each option after its name."""
    name, args, kwargs = call
    if name == STEP:
        script: Script = args[2]
        return ("EVAL", script.text, len(script.keys), *script.keys, *script.args)
    sent = [RENAMED.get(name, name.upper())]
    for arg in args:
        sent += [] if arg is None else _words(arg)[:: -1 if name == "zadd" and isinstance(arg, Mapping) else 1]
    for option, value in kwargs.items():
        if value is None or value is False:
            continue
        sent += [] if option in UNNAMED else [option.upper()]
        sent += [] if value is True else _words(value)
    return tuple(sent)


class NeverSent:
    """Refuses a spy on a method the store never calls, which would see nothing and let its test pass."""

    def __setattr__(self, name: str, value: Any) -> None:
        if name in NEVER_SENT:
            raise NotImplementedError(f"nothing calls {name} here; set on_command of the StoreServer")
        super().__setattr__(name, value)


class PipelineDouble(NeverSent, StorePipeline):
    def __init__(self, client: "StoreDouble", transaction: bool) -> None:
        super().__init__(client, transaction)
        self._double = client

    @property
    def command_stack(self) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(wire(call), {}) for call in self.calls]

    @property
    def watching(self) -> bool:
        return self._started

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if not (name.startswith("_") or name in COMMANDS or name == "publish" or hasattr(StoreDouble, name)):
            raise NotImplementedError(f"the swarm's store has no answer to {name}")
        return super().__getattr__(name)

    def watch(self, *names: str) -> bool:
        self._double.see("WATCH", *names)
        return super().watch(*names)

    def _add(self, call: Call) -> Any:
        if self._started and not self.explicit and (call[0] == STEP or call[0] in COMMANDS):
            self._double.see(*wire(call))
        return super()._add(call)

    def execute(self, raise_on_error: bool = True) -> list[Any]:
        """A published message is seen once the step is stored, when the client publishes it."""
        sent = [wire(call) for call in self.calls if call[0] != "publish"]
        if sent and (self.transaction or self.explicit):
            sent = [("MULTI",), *sent, ("EXEC",)]
        self._double.server.requests += bool(self.calls or self._started)
        try:
            for command in sent:
                self._double.see(*command, alone=False)
        except BaseException:
            self.reset()
            raise
        return super().execute(raise_on_error)


class StoreDouble(NeverSent, StoreClient, Any):
    """A client of a StoreServer. Any as a base lets a type checker take it for the Redis client a caller names."""

    def __init__(self, server: StoreServer | None = None, decode_responses: bool = True) -> None:
        if not decode_responses:
            raise ValueError("the swarm's store answers in text; only a proof of the Redis backend reads bytes")
        self.server = server or StoreServer()
        records = self.server.records()
        super().__init__(NoRedis(), lambda: records)

    def see(self, *command: Any, alone: bool = True) -> None:
        """Announce a command. One that goes to the store alone is a request; a pipeline that executes counts its own."""
        with as_redis():
            self.server.check()
        self.server.requests += alone
        redis_key_guard.refuse_production(command)
        if self.server.on_command is not None:
            self.server.on_command(*command)
        if alone and self.server.on_alone is not None:
            self.server.on_alone(*command)

    def _one(self, call: Call) -> Any:
        self.see(*wire(call))
        return super()._one(call)

    def close(self) -> None:
        return None

    def pipeline(self, transaction: bool = True, shard_hint: Any = None) -> PipelineDouble:
        return PipelineDouble(self, transaction)

    def keys(self, pattern: str = "*") -> list[str]:
        self.see("KEYS", pattern)
        return super().keys(pattern)

    def scan_iter(self, match: str | None = None, count: int | None = None, _type: str | None = None) -> Iterator[str]:
        self.see("SCAN", 0, "MATCH", match or "*")
        return super().scan_iter(match, count, _type)

    def scan(
        self, cursor: int = 0, match: str | None = None, count: int | None = None, _type: str | None = None
    ) -> tuple[int, list[str]]:
        self.see("SCAN", cursor, "MATCH", match or "*")
        return super().scan(cursor, match, count, _type)

    def publish(self, channel: str, message: Any) -> int:
        self.see("PUBLISH", channel, message)
        return super().publish(channel, message)

    def pubsub(self, **options: Any) -> Listener:
        bus = self.store.records.bus
        return Listener(self, ON_RECORDS, MemoryBell(bus) if isinstance(bus, MemoryBus) else Bell(bus))

    def mset(self, mapping: Mapping[str, Any]) -> bool:
        self.see("MSET", *_words(mapping))
        for pairs in batched(mapping.items(), AT_ONCE):
            self.store.transact([("set", pair, {}) for pair in pairs])
        return True

    def dbsize(self) -> int:
        self.see("DBSIZE")
        return len(self.store.scan("*"))

    def dump(self, name: str) -> bytes | None:
        """The type and value of a key in bytes that are the same for the same value, for tests that compare them."""
        self.see("DUMP", name)
        [kind] = self.store.read([("type", (name,), {})])
        if kind not in WHOLE:
            return None
        command, *span = WHOLE[kind]
        [value] = self.store.read([(command, (name, *span), {"withscores": True} if kind == "zset" else {})])
        return json.dumps([kind, sorted(value) if kind == "set" else value], sort_keys=True).encode()

    def flushall(self) -> bool:
        self.see("FLUSHALL")
        records = self.server.records()
        for held in (records, records.logins):
            for names in batched(held.notes(HEADS), AT_ONCE):
                held.run(lambda step, names=names: [step.drop(name) for name in names])
        return True

    flushdb = flushall


def _method(base: Any, name: str) -> Callable[..., Any]:
    def command(self: Any, *args: Any, **kwargs: Any) -> Any:
        return base.__getattr__(self, name)(*args, **kwargs)

    command.__name__ = name
    return command


for _name in COMMANDS:
    setattr(StoreDouble, _name, _method(StoreClient, _name))
    setattr(PipelineDouble, _name, _method(StorePipeline, _name))
