from dataclasses import asdict
from typing import Any

from scripts.swarm.store import _fields


class RedisStore:
    def create(self, config: Any) -> None:
        if not self.redis.hsetnx(self.key(config.slug, "config"), "slug", config.slug):
            raise ValueError(config.slug)
        # ok: feature-swarm-config-field-writes
        self.redis.hset(self.key(config.slug, "config"), mapping=_fields(config))

    def update(self, slug: str, config: Any, written: dict[str, str]) -> None:
        # ruleid: feature-swarm-config-field-writes
        self.redis.hset(self.key(slug, "config"), mapping=_fields(config))
        # ok: feature-swarm-config-field-writes
        self.redis.hset(self.key(slug, "config"), mapping=written)


class Snapshot:
    def create(self, config: Any) -> None:
        # ruleid: feature-swarm-config-field-writes
        self.redis.hset(self.key(config.slug, "config"), mapping=_fields(config))


def restore(store: Any, slug: str, config: Any) -> None:
    # ruleid: feature-swarm-config-field-writes
    store.redis.hset(store.key(slug, "config"), mapping=asdict(config))
    # ok: feature-swarm-config-field-writes
    store.redis.hset(store.key(slug, "config"), mapping={"max_eng": str(config.max_eng)})


def through_a_name(store: Any, slug: str, config: Any) -> None:
    # ruleid: feature-swarm-config-field-writes
    fields = _fields(config)
    store.redis.hset(store.key(slug, "config"), mapping=fields)
