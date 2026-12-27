from typing import Any

# ruleid: store-client-copied-at-import
from scripts.swarm.store import redis_client

# ruleid: store-client-copied-at-import
from scripts.swarm.store import RedisStore, SwarmError, redis_client

# ruleid: store-client-copied-at-import
from scripts.swarm.store import redis_client as opened

# ruleid: store-client-copied-at-import
from scripts.swarm.store import (
    PREFIX,
    redis_client,
    store_errors,
)

# ok: store-client-copied-at-import
from scripts.swarm.store import RedisStore, store_errors

# ok: store-client-copied-at-import
from scripts.swarm import store

# ruleid: store-client-copied-at-import
from .store import redis_client

# ruleid: store-client-copied-at-import
from ..store import redis_client

# ruleid: store-client-copied-at-import
CLIENT = store.redis_client

# ruleid: store-client-copied-at-import
OPENED: Any = store.redis_client

# ok: store-client-copied-at-import
ERRORS = store.store_errors


def connect(environ: dict[str, str]) -> Any:
    # ok: store-client-copied-at-import
    from scripts.swarm.store import redis_client

    return RedisStore(redis_client(environ))


async def listed() -> Any:
    # ok: store-client-copied-at-import
    from scripts.swarm.store import redis_client as opened

    return opened()


def named_at_the_call() -> Any:
    # ok: store-client-copied-at-import
    return store.redis_client()
