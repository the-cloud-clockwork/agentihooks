from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.inbox.seats import seat_address
from scripts.swarm.naming import build
from scripts.swarm.store import MASTER, AgentRecord
from scripts.swarm.tick import Placed


class _Seats:
    def __init__(self, name: str, exited: bool) -> None:
        self.held = SimpleNamespace(occupant=name, generation=1)
        self.exit_generation = int(exited)

    def occupant(self, seat: str) -> Any:
        return self.held

    def left(self, name: str, seat: str) -> bool:
        return self.exit_generation == self.held.generation

    def occupy(self, seat: str, name: str, at: int) -> None:
        self.held.generation += 1


def _adopt(exited: bool, live: bool = True, finished: bool = False) -> tuple[bool, int]:
    from scripts.swarm import master_move, swarm_priority
    from scripts.tick.steps import masters

    slug, code = "probe", "123456"
    name = build(MASTER, code, 1)
    seat = seat_address(slug, MASTER)
    seats = _Seats(name, exited)
    store = MagicMock()
    store.seats = seats
    store.agents.return_value = [AgentRecord(name, MASTER, MASTER, seat=seat, state="finished")] if finished else []
    store.execution_occupants.return_value = {}

    def live_names() -> set[str]:
        return {name} if live else set()

    def recover(name: str) -> Placed:
        return Placed(pane_id="%1", harness="codex")

    runtime = SimpleNamespace(live_names=live_names, recover=recover)
    config = SimpleNamespace(code=code)
    with (
        patch.object(master_move, "superseded", return_value=False),
        patch.object(swarm_priority, "master_settled"),
    ):
        cast(Any, masters)._recover_master(slug, config, store, runtime, 100)
        if store.put_agent.called:
            store.agents.return_value = [store.put_agent.call_args.args[1]]
        cast(Any, masters)._recover_master(slug, config, store, runtime, 101)
    return store.put_agent.called, seats.held.generation


def restored() -> bool:
    return (
        _adopt(True) == (True, 2)
        and _adopt(False) == (True, 1)
        and _adopt(True, live=False) == (False, 1)
        and _adopt(True, finished=True) == (False, 1)
    )
