"""One atomic change of several of the swarm's keys, on whichever side they live. It loads no NATS client, so plain Redis
callers may import it."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands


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
