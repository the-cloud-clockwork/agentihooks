import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from redis.exceptions import ConnectionError, RedisError, TimeoutError

from scripts.hive import registry


class Failure(TypedDict):
    step: str
    error: str
    count: int


@dataclass
class WriteFailures:
    active: dict[str, Failure] = field(default_factory=dict)
    dirty: bool = False

    def step(self, name: str, action: Callable[[], None]) -> bool:
        try:
            action()
        except (ConnectionError, TimeoutError):
            raise
        except RedisError as exc:
            previous = self.active.get(name)
            self.active[name] = {
                "step": name,
                "error": f"{type(exc).__name__}: {exc}",
                "count": previous["count"] + 1 if previous else 1,
            }
            self.dirty = True
            print(f"hive {name} failed ({type(exc).__name__}: {exc}); skipping this step", file=sys.stderr)
            return False
        if self.active.pop(name, None) is not None:
            self.dirty = True
        return True

    def publish(self, redis: Any, local_id: str) -> None:
        if not self.dirty:
            return
        try:
            registry.beat(redis, local_id, {"daemon_write_failures": list(self.active.values())})
        except (ConnectionError, TimeoutError):
            raise
        except RedisError as exc:
            print(f"hive failure report failed ({type(exc).__name__}: {exc}); retrying next beat", file=sys.stderr)
        else:
            self.dirty = False
