"""Live check that the tick resumes a dead master and fills a numbered master seat only under the master launch lock,
starts nothing while another starter holds it or once another start took the seat, asked of the installed code over a
stand in store."""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, NAME, SEAT_NAME = "probe", "probe-master", "master-2"
NOW = 1_800_000_000_000
REFUSED = "another starter holds the lock"
LOCKED, STARTED, RELEASED = "locked", "started", "released"
Starter = Callable[[Any, Any], Any]


def _agent() -> Any:
    from scripts.swarm.store import MASTER, AgentRecord

    return AgentRecord(NAME, MASTER, SEAT_NAME, seat=f"{SEAT_NAME}@{SLUG}", state="working")


def _resume(store: Any, start: Callable[..., Any]) -> None:
    """One dead master judged by the reap pass."""
    from scripts.swarm import resume, tick
    from scripts.tick.steps import agents

    judging: Any = SimpleNamespace(slug=SLUG, store=store, ledger=None, runtime=None, rows={}, now_ms=NOW)
    with patch.object(resume, "recovery_pending", return_value=False), patch.object(tick, "_lost", start):
        agents._missing(judging, _agent())  # pyright: ignore[reportPrivateUsage]


def _fill(store: Any, start: Callable[..., Any]) -> None:
    """One numbered master seat filled by the detached launch, whose session starts once its record is prepared."""
    from scripts.handoff import transfers
    from scripts.swarm import seat_spawn, tick
    from scripts.swarm_v2 import master_fill, masters

    def place(*given: Any) -> Any:
        given[-1](_agent())
        return start()

    runtime, seats = MagicMock(), MagicMock()
    runtime.live_names.return_value = set[str]()
    seats.count.return_value = 2
    seats.retired.return_value = set[str]()
    store.redis.hget.return_value = None
    with ExitStack() as patched:
        for swapped in (
            patch.object(masters, "MasterSeats", return_value=seats),
            patch.object(seat_spawn, "placed_elsewhere", return_value=""),
            patch.object(seat_spawn, "no_slot", return_value=""),
            patch.object(transfers, "attach", return_value=None),
            patch.object(tick, "primed", return_value={}),
            patch.object(master_fill, "place", place),
        ):
            patched.enter_context(swapped)
        master_fill.launch(SLUG, store.config(SLUG), store, runtime, SEAT_NAME, {"owns": [], "masters": 2}, NOW)


def _done(path: Starter, recorded: bool, refusal: str = "") -> list[str]:
    """What ``path`` does, in order, where the lock answers ``refusal`` and the store holds the judged master or not."""
    from scripts.swarm import master_lock

    done: list[str] = []
    store: Any = MagicMock()
    store.agents.return_value = [_agent()] if recorded else []

    @contextmanager
    def held(*_given: Any) -> Generator[str]:
        done.append(LOCKED)
        yield refusal
        done.append(RELEASED)

    def start(*_given: Any) -> Any:
        done.append(STARTED)
        return MagicMock()

    with patch.object(master_lock, "held", held):
        path(store, start)
    return done


def locked() -> bool:
    """Whether both paths start under the lock, start nothing when refused and nothing once the seat changed hands,
    and the fill gives the lock back before its session starts."""
    return all(
        _done(path, needed) == order
        and STARTED not in _done(path, needed, REFUSED)
        and _done(path, not needed) == [LOCKED, RELEASED]
        for path, needed, order in (
            (_resume, True, [LOCKED, STARTED, RELEASED]),
            (_fill, False, [LOCKED, RELEASED, STARTED]),
        )
    )
