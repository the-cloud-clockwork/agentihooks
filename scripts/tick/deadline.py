from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

__all__ = ["Deadline", "held_to", "nearest", "spent"]


class Deadline:
    def __init__(self, expires_at: float, clock: Callable[[], float] = monotonic) -> None:
        self.expires_at = expires_at
        self.clock = clock

    @classmethod
    def after(cls, seconds: float, *, clock: Callable[[], float] = monotonic) -> "Deadline":
        return cls(clock() + seconds, clock)

    @property
    def remaining(self) -> float:
        return max(0.0, self.expires_at - self.clock())

    @property
    def expired(self) -> bool:
        return self.clock() >= self.expires_at

    def child(self, seconds: float) -> "Deadline":
        return Deadline(min(self.expires_at, self.clock() + seconds), self.clock)

    def live(self) -> float:
        """The seconds left, refusing a deadline that has already expired."""
        if self.expired:
            raise TimeoutError("tool deadline expired")
        return self.remaining


_HELD: ContextVar[Deadline | None] = ContextVar("held_deadline", default=None)


@contextmanager
def held_to(deadline: Deadline | None) -> Generator[None]:
    """End every limit ``nearest`` gives inside at this deadline at the latest; None changes nothing."""
    token = _HELD.set(nearest(deadline) if deadline else _HELD.get())
    try:
        yield
    finally:
        _HELD.reset(token)


def nearest(own: Deadline) -> Deadline:
    """A caller's own limit, or the one it is held to when that ends first."""
    held = _HELD.get()
    return own if held is None or own.remaining <= held.remaining else held


def spent() -> bool:
    """Whether the limit the caller is held to has expired."""
    held = _HELD.get()
    return held is not None and held.expired
