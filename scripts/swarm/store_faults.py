"""The errors a call to the swarm store raises, on Redis and on NATS records alike.

A module that only handles them takes them from here, inside the function that needs them, and imports no Redis client.
"""

from scripts.storage.errors import Changed, StoreError, StoreGone, StoreSilent

__all__ = ["Changed", "StoreError", "StoreGone", "StoreSilent"]
