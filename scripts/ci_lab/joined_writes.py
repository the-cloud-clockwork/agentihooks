"""The writes of the lab queue that wait for its turn at the same time, stored as one step.

A store write waits for the message servers, up to a second on 26 December, and each write of the queue held the turn
alone for it, so about 65 a minute filled it while free workers waited for a claim.
"""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from threading import Condition
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import lease_times
from scripts.ci_lab.turn_times import Holds
from scripts.inbox.record_step import step
from scripts.storage.errors import StoreGone, StoreSilent

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

__all__ = ["MOST", "Joined"]

MOST = 32


@dataclass(eq=False)
class _Write:
    name: str
    body: "Callable[[Commands], Any]"
    keys: Sequence[str]
    ended: bool = False
    answer: Any = None
    error: Exception | None = None

    def end(self, answer: Any = None, error: Exception | None = None) -> None:
        self.answer, self.error, self.ended = answer, error, True


class Joined:
    """The writes that share one turn. One waiting thread at a time stores all that wait, at most MOST, in the order
    they came: each body sees the changes of those before it, and each caller gets the answer or the error of its own."""

    def __init__(self, holds: Holds | None = None) -> None:
        self.holds = holds or Holds()
        self._ready = Condition()
        self._waiting: list[_Write] = []
        self._storing = False

    def store(
        self,
        turn: AbstractContextManager[object],
        client: Any,
        name: str,
        body: "Callable[[Commands], Any]",
        keys: Sequence[str],
    ) -> Any:
        """The answer of the body, stored in one step with the writes that wait beside it."""
        write = _Write(name, body, keys)
        with self._ready:
            self._waiting.append(write)
        while some := self._next(write):
            try:
                with self.holds.taken(turn, name if len(some) == 1 else f"{len(some)} together"):
                    _store(client, some)
            finally:
                self._over(write, some)
        if write.error is not None:
            raise write.error
        return write.answer

    def _next(self, write: _Write) -> list[_Write]:
        """Wait until no other thread stores and take what waits then; nothing once the write has ended."""
        with self._ready:
            if self._storing:
                with lease_times.waited():
                    self._ready.wait_for(lambda: write.ended or not self._storing)
            if write.ended:
                return []
            self._storing = True
            some, self._waiting = self._waiting[:MOST], self._waiting[MOST:]
            return some

    def _over(self, write: _Write, some: Sequence[_Write]) -> None:
        """Let the next thread store. What an interrupted thread left unstored waits again, except its own write."""
        with self._ready:
            self._waiting[:0] = [one for one in some if not one.ended and one is not write]
            self._storing = False
            self._ready.notify_all()


def _store(client: Any, some: Sequence[_Write]) -> None:
    """Store the writes in one step. A step that failed with an answer stored nothing, so each of its writes is then
    stored by itself; without an answer it may be stored, so all of them fail as one alone would."""
    try:
        if len(some) == 1:
            answers = [step(client, some[0].body, some[0].keys)]
        else:
            pipe = client.pipeline(transaction=True)
            for one in some:
                step(pipe, one.body, one.keys)
            answers = pipe.execute()
    except Exception as error:
        alone = len(some) > 1 and not isinstance(error, StoreGone | StoreSilent)
        for one in some:
            if alone:
                _store(client, [one])
            else:
                one.end(error=error)
        return
    for one, answer in zip(some, answers, strict=True):
        one.end(answer)
