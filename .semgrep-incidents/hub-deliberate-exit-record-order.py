from collections.abc import Callable
from typing import Protocol

from scripts.swarm import deliberate_exit
from scripts.swarm.store import RedisStore


class Destructive(Protocol):
    def _resumed(self, store: RedisStore, slug: str, name: str) -> str:
        # ruleid: hub-deliberate-exit-record-order
        if deliberate_exit.take(store, slug, name):
            return ""
        return "resume"


class Preserved(Protocol):
    def _resumed(self, store: RedisStore, slug: str, name: str) -> str:
        # ok: hub-deliberate-exit-record-order
        if deliberate_exit.recorded(store, slug, name):
            return ""
        return "resume"


def consume_after_mark(store: RedisStore, slug: str, name: str, mark: Callable[[], None]) -> None:
    mark()
    # ok: hub-deliberate-exit-record-order
    deliberate_exit.take(store, slug, name)
