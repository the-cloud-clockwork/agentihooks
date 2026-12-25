"""One store client per hook process, with short limits and one ping, shared by the heartbeat, inbox and gates."""

import importlib
import os
from collections.abc import Mapping, MutableMapping
from typing import Any

from scripts.events.config import refuse_redis
from scripts.swarm import hook_process

_clients: dict[tuple[str, int], Any] = {}


def client(environ: MutableMapping[str, str] | None = None) -> Any:
    """Return this process's client for the swarm's keys; a ping that failed once raises again without a new try."""
    importlib.import_module("hooks.config")
    store: Any = importlib.import_module("scripts.swarm.store")
    env = os.environ if environ is None else environ
    store._adopt_saved_member(env)
    key = (str(store.redis_url(env)), os.getpid())
    held = _clients.get(key)
    if held is None:
        held = _clients[key] = _connect(env)
    if isinstance(held, BaseException):
        raise held
    return held


def _connect(environ: Mapping[str, str]) -> Any:
    """Open and ping a client with a hook's short limits, or return the error it raised."""
    from scripts.storage.errors import StoreError

    try:
        refuse_redis({**os.environ, **environ})
        found = hook_process.follow()
        found.ping()
        return found
    except StoreError as exc:
        return exc
