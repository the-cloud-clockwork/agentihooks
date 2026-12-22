"""The swarm's keys for a hook, a process that lives for a fraction of a second. It follows the gate as every other client
does, but one hook opens one connection at most, it provisions nothing, no wait is long, and a gate that is held refuses
at once instead of holding the tool call. A NATS that did not answer is left alone for SILENT_S by every hook of the host.
"""

import asyncio
import contextlib
import hashlib
import os
import time
from collections.abc import Coroutine
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError

from scripts.inbox.record_client import BUCKET, GATE, HELD, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering, as_redis
from scripts.inbox.records import Record

CONNECT_S = 0.5
ANSWER_S = 1.0
SILENT_S = 15.0


def _mark(url: str) -> Path:
    home = os.environ.get("AGENTIHOOKS_HOME") or str(Path.home() / ".agentihooks")
    return Path(home) / "swarm" / f"nats-silent-{hashlib.sha256(url.encode()).hexdigest()[:12]}"


def _silent(url: str) -> bool:
    try:
        return 0 <= time.time() - _mark(url).stat().st_mtime < SILENT_S
    except OSError:
        return False


def _remember(url: str) -> None:
    with contextlib.suppress(OSError):
        mark = _mark(url)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()


class Brief(Answering):
    def __init__(self, bus: Any, url: str) -> None:
        super().__init__(bus, BUCKET)
        self._url = url

    def get(self, key: str) -> Record:
        """Only a gate that does not come counts as a silent NATS. A hook asks for it first, and a larger request can be
        slow on a NATS that answers."""
        try:
            return super().get(key)
        except RedisError:
            if key == GATE:
                _remember(self._url)
            raise

    def _run(self, call: Coroutine[Any, Any, Any]) -> Any:
        return super()._run(asyncio.wait_for(call, ANSWER_S))


class HookClient(StoreClient):
    def on_records(self) -> bool:
        side = self._gate()
        if side == HELD:
            raise RedisConnectionError("the swarm's keys are moving between Redis and NATS; try again")
        return side == ON_RECORDS


@lru_cache(maxsize=1)
def _opened(url: str, _pid: int) -> Brief:
    """The one connection. It starts TLS at once, because a server that also takes clients which wait for its greeting
    holds that greeting back for a while."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    config = replace(
        BusConfig.from_environ(),
        provision=False,
        scoped=True,
        connect_s=CONNECT_S,
        tls_first=url.startswith("tls://"),
    )
    try:
        with as_redis():
            return Brief(open_bus(config), url)
    except RedisError:
        _remember(url)
        raise


def open_briefly() -> Brief:
    """The store's bucket over the one connection of this process, which asks the server for nothing else."""
    from scripts.events.config import BACKEND_ENV, URL_ENV

    if os.environ.get(BACKEND_ENV) != "nats":
        raise RedisConnectionError("AGENTIHOOKS_SWARM_STORE is records and this process has no NATS settings")
    url = os.environ.get(URL_ENV) or ""
    if _silent(url):
        raise RedisConnectionError(f"nats did not answer a hook less than {SILENT_S:.0f} s ago")
    return _opened(url, os.getpid())


def follow(client: Any) -> HookClient:
    return HookClient(client, open_briefly)
