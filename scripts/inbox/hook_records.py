"""The swarm's keys for a hook, a process that lives for a fraction of a second. It follows the gate as every other client
does, but one hook opens one connection for them at most, it provisions nothing, no wait is long, and a gate that is held
refuses at once instead of holding the tool call. A NATS that did not answer is left alone by the hook that asked, and
for SILENT_S by every hook of the host once a second one got no answer within SILENT_S. A login that cannot be read or is
refused is left alone as long, by the hooks that have the same one. It asks the leader of a bucket how far it is once in
BELIEVED_S and reads every key, one alone too, from any server that holds as much, so a key that does not exist costs the
leader no request.
"""

import asyncio
import os
import ssl
from collections.abc import Coroutine
from concurrent.futures import Future
from dataclasses import replace
from functools import lru_cache
from threading import Lock, Thread
from typing import TYPE_CHECKING, Any

from scripts.events.tls_first import opened, recently
from scripts.events.tls_first import remember as _remember
from scripts.inbox.hold_failure import describe, keep, previous, report
from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, StoreClient
from scripts.inbox.record_store import Answering, as_redis
from scripts.inbox.records import Record, Step
from scripts.storage.errors import NoSettings, NotPermitted, StoreError, StoreGone, StoreSilent

if TYPE_CHECKING:
    from scripts.events.config import BusConfig

CONNECT_S = 0.5
ANSWER_S = 1.0
SILENT_S = 15.0
BELIEVED_S = 2.0
_unanswered: set[str] = set()
_opening = Lock()


def _recently(what: str, life_s: float = SILENT_S) -> bool:
    return recently(what, life_s)


def _silent(url: str, step: str, budget_s: float | None, error: BaseException) -> None:
    if url not in _unanswered:
        _unanswered.add(url)
        first = f"{url} gave one hook no answer"
        current = describe(step, budget_s, error)
        if _recently(first):
            _remember(url)
            report(current, *previous(first, SILENT_S))
        else:
            _remember(first)
            keep(first, current)


class Brief:
    def __init__(self, bus: Any, url: str, login: str, bucket: str = BUCKET) -> None:
        self._bus = bus
        self.records = Answering(bus, bucket, run=self._run, believed_s=BELIEVED_S)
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
        except (StoreSilent, NotPermitted) as error:
            if key == GATE:
                _silent(self._url, "gate", ANSWER_S, error) if isinstance(error, StoreSilent) else _remember(
                    self._login
                )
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

    def since(self, root: str, after: int, revision: int) -> dict[str, Record] | None:
        return self.records.since(root, after, revision)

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


def _connected(config: "BusConfig") -> Any:
    from scripts.events.nats import open_bus

    return opened(config, open_bus)


@lru_cache(maxsize=1)
def _opened(url: str, login: str, _pid: int) -> Brief:
    try:
        config = _settings()
    except Exception as error:
        _remember(login)
        raise StoreGone(f"this session's NATS login cannot be read: {type(error).__name__}") from error
    try:
        with as_redis():
            return Brief(_connected(config), url, login)
    except (StoreError, ValueError) as error:
        cause = error.__cause__
        if isinstance(cause, OSError) and not isinstance(cause, ssl.SSLError):
            _silent(url, "opening", config.connect_s, cause)
        else:
            _remember(login)
        if isinstance(error, StoreError):
            raise
        raise StoreGone(f"this session's NATS login is malformed: {type(error).__name__}") from error


def open_briefly() -> Brief:
    """The store's buckets over the one connection of this process, which asks the server for nothing else."""
    from scripts.events.config import BACKEND_ENV, CREDENTIALS_ENV, NO_NATS, URL_ENV, store_environ

    environ = store_environ()
    if environ.get(BACKEND_ENV) != "nats":
        raise NoSettings(NO_NATS)
    url = environ.get(URL_ENV) or ""
    login = f"{url} {environ.get(CREDENTIALS_ENV) or ''}"
    with _opening:
        if url in _unanswered or _recently(url):
            raise StoreGone(f"nats did not answer a hook less than {SILENT_S:.0f} s ago")
        if _recently(login):
            raise StoreGone(f"nats refused this session's login less than {SILENT_S:.0f} s ago")
        return _opened(url, login, os.getpid())


def follow() -> StoreClient:
    return StoreClient(open_briefly)
