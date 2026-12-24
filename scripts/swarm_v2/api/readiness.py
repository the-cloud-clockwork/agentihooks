"""Open readiness checks the store of the swarm's keys: NATS once they are there, else Redis on a separate connection with
bounded waits and no retries."""

import threading
from time import monotonic
from typing import Any, cast


def available(client: Any) -> bool:
    from redis import ConnectionPool, Redis, RedisError
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    from scripts.storage import redis_backend  # noqa: F401

    asks: Any = getattr(cast(object, client).__class__, "answers", None)
    if asks is not None:
        try:
            if asks(client):
                return True
        except RedisError:
            return False
    source = client.connection_pool
    options = source.connection_kwargs | {
        "socket_timeout": 2,
        "socket_connect_timeout": 2,
        "retry": Retry(NoBackoff(), 0),
        "retry_on_timeout": False,
        "retry_on_error": [],
        "health_check_interval": 0,
    }
    pool = ConnectionPool(connection_class=source.connection_class, **options)
    try:
        return bool(cast(Any, Redis(connection_pool=pool)).ping())
    except RedisError:
        return False
    finally:
        pool.disconnect()


class Probe:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.running = threading.Lock()
        self.worker: threading.Thread | None = None
        self.outcome: list[bool]

    def check(self) -> bool:
        deadline = monotonic() + 4
        if not self.running.acquire(timeout=max(0, deadline - monotonic())):
            return False
        try:
            if self.worker is None or not self.worker.is_alive():
                outcome = [False]

                def ping() -> None:
                    outcome[0] = available(self.client)

                self.worker = threading.Thread(target=ping, daemon=True)
                self.outcome = outcome
                self.worker.start()
            worker = self.worker
            outcome = self.outcome
        finally:
            self.running.release()

        worker.join(timeout=max(0, deadline - monotonic()))
        return not worker.is_alive() and outcome[0]
