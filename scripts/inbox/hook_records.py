"""The swarm's keys for a hook, a process that lives for a fraction of a second. It follows the gate as every other client
does, but one hook opens one connection for them at most, it provisions nothing, no wait is long, and a gate that is held
refuses at once instead of holding the tool call. A NATS that did not answer is left alone for SILENT_S by every hook of
the host. A login that cannot be read or is refused is left alone as long, by the hooks that have the same one.
"""

import asyncio
import contextlib
import hashlib
import os
import ssl
import time
from collections.abc import Coroutine
from concurrent.futures import Future
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError, RedisError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, StoreClient
from scripts.inbox.record_store import Answering, as_redis
from scripts.inbox.records import Record, Step

if TYPE_CHECKING:
    from scripts.events.config import BusConfig

CONNECT_S = 0.5
ANSWER_S = 1.0
SILENT_S = 15.0
GREETS_S = 600.0


def _mark(what: str) -> Path:
    home = os.environ.get("AGENTIHOOKS_HOME") or str(Path.home() / ".agentihooks")
    return Path(home) / "swarm" / f"nats-{hashlib.sha256(what.encode()).hexdigest()[:12]}"


def _recently(what: str, life_s: float = SILENT_S) -> bool:
    try:
        return 0 <= time.time() - _mark(what).stat().st_mtime < life_s
    except OSError:
        return False


def _remember(what: str) -> None:
    with contextlib.suppress(OSError):
        mark = _mark(what)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()


class Brief:
    def __init__(self, bus: Any, url: str, login: str, bucket: str = BUCKET) -> None:
        self._bus = bus
        self.records = Answering(bus, bucket, run=self._run)
        self._url, self._login = url, login
        self.logins = Brief(bus, url, login, LOGIN_BUCKET) if bucket == BUCKET else self

    def of(self, key: str) -> "Brief":
        from scripts.events.record_names import bucket_of

        return self.logins if bucket_of(key) == LOGIN_BUCKET else self

    def __getattr__(self, name: str) -> Any:
        return getattr(self.records, name)

    def get(self, key: str) -> Record:
        try:
            return self.records.get(key)
        except (RedisTimeout, NoPermissionError) as error:
            if key == GATE:
                _remember(self._url if isinstance(error, RedisTimeout) else self._login)
            raise

    @property
    def bus(self) -> Any:
        return self.records.bus

    def many(self, keys: list[str]) -> dict[str, Record]:
        return self.records.many(keys)

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        return self.records.at_once(keys)

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        return self.records.below(root, beside, revision)

    def now_ms(self) -> int:
        return self.records.now_ms()

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        return self.records.notes(root)

    def verify(self, step: Step, keys: list[str]) -> None:
        self.records.verify(step, keys)

    def commit(self, step: Step) -> None:
        self.records.commit(step)

    def _run(self, call: Coroutine[Any, Any, Any]) -> Any:
        from nats.errors import TimeoutError as BusTimeout

        async def within() -> Any:
            try:
                return await asyncio.wait_for(call, ANSWER_S)
            except TimeoutError as error:
                raise BusTimeout from error

        return self._bus._loop.run(within())


def _settings() -> "BusConfig":
    """The bus settings of this process. Reading the login can be a request to another server, so it has a limit too."""
    from scripts.events.config import BusConfig, store_environ

    found: Future[BusConfig] = Future()

    def read() -> None:
        try:
            found.set_result(BusConfig.from_environ(store_environ()))
        except Exception as error:
            found.set_exception(error)

    Thread(target=read, daemon=True).start()
    return replace(found.result(ANSWER_S), provision=False, scoped=True, connect_s=CONNECT_S)


def _connected(config: "BusConfig", url: str) -> Any:
    """The connection. Over TLS it starts the handshake at once, because a server that takes that holds its greeting back
    for a while. One that greets first makes the handshake fail at once, and then the usual way has the rest of the time."""
    from scripts.events.nats import open_bus

    greets = f"{url} greets first"
    if not url.startswith("tls://") or _recently(greets, GREETS_S):
        return open_bus(config)
    begun = time.monotonic()
    try:
        return open_bus(replace(config, tls_first=True))
    except ssl.SSLError:
        bus = open_bus(replace(config, connect_s=max(CONNECT_S - (time.monotonic() - begun), 0.01)))
    _remember(greets)
    return bus


@lru_cache(maxsize=1)
def _opened(url: str, login: str, _pid: int) -> Brief:
    try:
        config = _settings()
    except Exception as error:
        _remember(login)
        raise RedisConnectionError(f"this session's NATS login cannot be read: {type(error).__name__}") from error
    try:
        with as_redis():
            return Brief(_connected(config, url), url, login)
    except (RedisError, ValueError) as error:
        cause = error.__cause__
        _remember(url if isinstance(cause, OSError) and not isinstance(cause, ssl.SSLError) else login)
        if isinstance(error, RedisError):
            raise
        raise RedisConnectionError(f"this session's NATS login is malformed: {type(error).__name__}") from error


def open_briefly() -> Brief:
    """The store's buckets over the one connection of this process, which asks the server for nothing else."""
    from scripts.events.config import BACKEND_ENV, CREDENTIALS_ENV, URL_ENV, store_environ

    environ = store_environ()
    if environ.get(BACKEND_ENV) != "nats":
        raise RedisConnectionError("AGENTIHOOKS_SWARM_STORE is records and this process has no NATS settings")
    url = environ.get(URL_ENV) or ""
    login = f"{url} {environ.get(CREDENTIALS_ENV) or ''}"
    if _recently(url):
        raise RedisConnectionError(f"nats did not answer a hook less than {SILENT_S:.0f} s ago")
    if _recently(login):
        raise RedisConnectionError(f"nats refused this session's login less than {SILENT_S:.0f} s ago")
    return _opened(url, login, os.getpid())


def follow(client: Any) -> StoreClient:
    return StoreClient(client, open_briefly, held_s=0.0)
