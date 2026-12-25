"""One atomic change of several of the swarm's keys. It loads no NATS client, so any caller may import it."""

from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

JOINED: ContextVar[Any] = ContextVar("joined_step", default=None)


class Moved(Exception):
    """What a joined step read kept changing, so it stored nothing."""


def step[T](client: Any, body: "Callable[[Commands], T]", keys: Sequence[str] = ()) -> T:
    """One atomic change of several keys, which are read together first. body gets an object with the redis-py command
    names, sees its own changes, may run more than once, and stores nothing when it raises.

    client may be a pipeline, which then stages the step and answers it from execute."""
    return client.run_step(body, keys)


def unlink_persistent(client: Any, key: str) -> int:
    return step(
        client,
        lambda commands: commands.unlink(key) if commands.type(key) == "list" and commands.ttl(key) == -1 else 0,
        (key,),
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
