"""Lets a host of the drill wait for a message server that a stalled drive holds up, and measures its slowest answer."""

import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from functools import wraps
from typing import Any, cast

from nats.aio.client import Client
from nats.aio.subscription import Subscription

from scripts.events import nats_batch

PRODUCT_S = 5.0
ANSWER_S = 15.0


class Answers:
    def __init__(self) -> None:
        self.slowest = 0.0

    def timed(self, ask: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        """ask with the product's limit for an answer replaced by ANSWER_S; it is asked once, as before."""

        @wraps(ask)
        async def waited(*args: Any, **more: Any) -> Any:
            if (more.get("timeout") or 0) >= PRODUCT_S:
                more["timeout"] = ANSWER_S
            began = time.monotonic()
            try:
                return await ask(*args, **more)
            finally:
                self.slowest = max(self.slowest, time.monotonic() - began)

        return waited


@contextmanager
def late_answers() -> Generator[Answers]:
    """Every bus call of this process waits ANSWER_S; an error that ends it names the slowest answer last."""
    answers = Answers()
    nats_batch.TIMEOUT_S = ANSWER_S
    for owner, name in ((Client, "request"), (Subscription, "next_msg")):
        setattr(owner, name, answers.timed(cast(Callable[..., Awaitable[Any]], getattr(owner, name))))
    try:
        yield answers
    except Exception as error:
        error.add_note(f"slowest answer {answers.slowest:.1f}s")
        raise
