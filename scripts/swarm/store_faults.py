"""The errors a call to the swarm store raises, on Redis and on NATS records alike.

A module that only handles them takes them from here, inside the function that needs them, and imports no Redis client.
"""

from redis.exceptions import ConnectionError as StoreGone
from redis.exceptions import RedisError as StoreError
from redis.exceptions import TimeoutError as StoreSilent
from redis.exceptions import WatchError as Changed

__all__ = ["Changed", "StoreError", "StoreGone", "StoreSilent"]
