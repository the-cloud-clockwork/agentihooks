from dataclasses import asdict
from typing import Any

from scripts.swarm.store import _fields


class Store:
    def create(self, config: Any) -> None:
        # ok: feature-swarm-config-field-writes
        self.redis.hset(self.key(config.slug, "config"), mapping=_fields(config))

    def update(self, slug: str, config: Any, written: dict[str, str]) -> None:
        # ruleid: feature-swarm-config-field-writes
        self.redis.hset(self.key(slug, "config"), mapping=_fields(config))
        # ok: feature-swarm-config-field-writes
        self.redis.hset(self.key(slug, "config"), mapping=written)


def restore(store: Any, slug: str, config: Any) -> None:
    # ruleid: feature-swarm-config-field-writes
    store.redis.hset(store.key(slug, "config"), mapping=asdict(config))
    # ok: feature-swarm-config-field-writes
    store.update(slug, max_eng=config.max_eng)
