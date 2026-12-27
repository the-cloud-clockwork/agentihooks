"""The store the operator's terminal reads its publications and host keys from."""

from collections.abc import Mapping

from scripts.storage.errors import StoreError
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_v2.kubernetes.terminal import HostKeys


class TransportRefused(SwarmError):
    pass


def connect(environ: Mapping[str, str]) -> RedisStore:
    from scripts.swarm.store import redis_client

    try:
        return RedisStore(redis_client({**environ}))
    except StoreError as error:
        raise TransportRefused(f"the swarm's store refused the connection: {error}") from None


def host_keys(environ: Mapping[str, str]) -> HostKeys:
    return HostKeys(connect(environ))
