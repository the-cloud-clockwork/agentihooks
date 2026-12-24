"""One atomic change of several of the swarm's keys, on whichever side they live. It loads no NATS client, so plain Redis
callers may import it."""

from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

UNLINK_PERSISTENT = """
if redis.call("TYPE", KEYS[1]).ok ~= "list" or redis.call("TTL", KEYS[1]) ~= -1 then
    return 0
end
return redis.call("UNLINK", KEYS[1])
"""


JOINED: ContextVar[Any] = ContextVar("joined_step", default=None)


class Moved(Exception):
    """What a joined step read kept changing, so it stored nothing."""


@dataclass(frozen=True)
class Script:
    """The Lua a step runs while the keys are in Redis."""

    text: str
    keys: tuple[str, ...] = ()
    args: tuple[Any, ...] = ()


def step[T](client: Any, body: "Callable[[Commands], T]", script: Script) -> T:
    """One atomic change of several keys: script on Redis, body on records. body gets an object with the redis-py
    command names, sees its own changes, may run more than once, and stores nothing when it raises.

    client may be a pipeline, which then stages the step and answers it from execute."""
    run = getattr(client, "run_step", None)
    if run is not None:
        return run(body, script)
    return client.eval(script.text, len(script.keys), *script.keys, *script.args)


def unlink_persistent(client: Any, key: str) -> int:
    return step(
        client,
        lambda commands: commands.unlink(key) if commands.type(key) == "list" and commands.ttl(key) == -1 else 0,
        Script(UNLINK_PERSISTENT, (key,)),
    )


def as_one[T](client: Any, body: Callable[[], T], keys: Iterable[str] = (), checked: bool = True) -> T:
    """The answer of body, whose commands on client and its pipelines, those of this thread alone, are one step on
    records: keys are read together first, each command sees the changes before it and all of them are stored at once
    after body, or none when it raises.

    A record body read that moved meanwhile runs it once more on fresh reads and then raises Moved; without checked
    only the ones it changed count. On Redis the commands of body run one by one, as they do without this."""
    run = getattr(client, "run_as_one", None)
    return body() if run is None else run(body, keys, checked)


@contextmanager
def apart() -> Generator[None, None, None]:
    """Commands in here are stored at once, whatever becomes of the joined step around them."""
    token = JOINED.set(None)
    try:
        yield
    finally:
        JOINED.reset(token)
