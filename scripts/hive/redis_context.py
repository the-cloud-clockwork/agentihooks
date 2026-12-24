from collections.abc import Callable
from typing import Any, cast

from redis import Redis

from scripts.storage.errors import StoreRefused

SINGLE_KEY = frozenset(
    "GET|SET|SETEX|PSETEX|GETDEL|GETSET|EXISTS|EXPIRE|PEXPIRE|TTL|PTTL|INCR|INCRBY|DECR|DECRBY|"
    "HGET|HSET|HGETALL|HDEL|HINCRBY|HEXISTS|HKEYS|HLEN|HSTRLEN|LPUSH|RPUSH|LTRIM|LRANGE|LLEN|"
    "SADD|SREM|SMEMBERS|SCARD|SISMEMBER|ZADD|ZREM|ZRANGE|ZCARD|XADD|XACK|XDEL|XLEN|XRANGE|XPENDING|"
    "XAUTOCLAIM|XGROUP CREATE|XGROUP DESTROY|XGROUP SETID".split("|")
)


def command_keys(args: tuple[Any, ...]) -> tuple[str, ...]:
    if len(args) < 2:
        return ()
    command = str(args[0]).upper()
    if command in {"EVAL", "EVALSHA"} and len(args) > 2:
        return tuple(str(key) for key in args[3 : 3 + int(args[2])])
    if command in {"XREAD", "XREADGROUP"} and "STREAMS" in args:
        streams = args[args.index("STREAMS") + 1 :]
        return tuple(str(key) for key in streams[: len(streams) // 2])
    if command in {"DEL", "UNLINK", "MGET", "WATCH"}:
        return tuple(str(key) for key in args[1:])
    return (str(args[1]),) if command in SINGLE_KEY else ()


def contextual(client: Redis) -> Redis:
    execute = cast(Callable[..., Any], getattr(client, "execute_command"))

    def execute_command(*args: Any, **kwargs: Any) -> Any:
        try:
            return execute(*args, **kwargs)
        except StoreRefused as exc:
            if keys := command_keys(args):
                exc.add_note(f"Redis {args[0]} keys: {', '.join(keys)}")
            raise

    client.execute_command = execute_command
    return client
