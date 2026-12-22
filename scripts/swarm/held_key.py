"""A key that names its holder: taken, renewed and dropped only by that holder, in one step on Redis and on NATS
records."""

from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import Script, step

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

TAKE = """
local held = redis.call('GET', KEYS[1])
if held and held ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
return 1
"""
DROP = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


def take(client: Any, key: str, holder: str, life_ms: int) -> bool:
    """Hold key for life_ms more, unless another holder has it."""

    def body(commands: "Commands") -> int:
        if commands.get(key) not in (None, holder):
            return 0
        commands.set(key, holder, px=life_ms)
        return 1

    return bool(step(client, body, Script(TAKE, (key,), (holder, life_ms))))


def drop(client: Any, key: str, holder: str) -> bool:
    """Drop key if holder still has it."""

    def body(commands: "Commands") -> int:
        return commands.delete(key) if commands.get(key) == holder else 0

    return bool(step(client, body, Script(DROP, (key,), (holder,))))
