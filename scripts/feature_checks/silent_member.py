"""Live check that the installed measure calls a crew member of a quick swarm unresponsive only after one hour without
a sign of life while something waits for it, replaces it in place once, and never replaces one the operator talks to
or one inside a tool call that has not returned. Nothing is started or ended: the forced relaunch is a stand in."""

import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

QUICK = "quick-abc12345"
START = 1_800_000_000.0
HOUR = 3600.0


@dataclass(frozen=True)
class _Panes:
    state: str = "idle"
    text: str = ""
    shell: bool = False

    def status(self, pane_id: str) -> str:
        return self.state

    def typed(self, pane_id: str) -> str:
        return self.text

    def bare(self, pane_id: str) -> bool | None:
        return self.shell


def _swarm(home: str) -> Path:
    from scripts.quick import paths, registry, room, silence

    folder = Path(home) / QUICK
    seats = tuple(
        registry.Seat(place, seat, f"probe:{seat}", "claude", f"{QUICK}-{seat}")
        for place, seat in enumerate(("master", "eng-1", "eng-2", "eng-3", "eng-4"), 1)
    )
    registry.save(folder, registry.Swarm(QUICK, home, seats))
    paths.create(folder, [seat.seat for seat in seats])
    for seat in seats[1:]:
        silence.keep(folder, seat.seat, "typed", START)
    for seat in seats[2:]:
        room.post(folder, "master", seat.seat, "report", int(START))
    silence.keep(folder, "eng-4", "worked", START + 1, "call")
    return folder


def _finished() -> bool:
    """Whether a replacement whose successor did not start is finished at a later check: the pending seat owes one,
    it starts in the seat's bare pane though the dead agent is still listed there, and the debt ends with it."""
    from scripts.quick import registry, silence

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        folder = _swarm(home)
        swarm = registry.load(folder)
        silent = swarm.seat("eng-2") if swarm else None
        if silent is None:
            return False

        def force(quick: Path, seat: str) -> str:
            registry.set_state(quick, seat, registry.PENDING)
            return "pane-busy"

        def relaunch(quick: Path, seat: str) -> str:
            registry.set_state(quick, seat, registry.READY)
            return "started"

        late = START + 2 * HOUR
        first = silence.replace(folder, silent, _Panes(), late, force)
        waiting = registry.load(folder)
        debts = silence.owed(folder, waiting) if waiting else []
        busy = [silence.finish(folder, debt, _Panes("done"), late + 300, relaunch) for debt in debts]
        done = [silence.finish(folder, debt, _Panes("done", shell=True), late + 600, relaunch) for debt in debts]
        after = registry.load(folder)
        return (
            first == "replaced-pane-busy"
            and [debt.seat for debt in debts] == ["eng-2"]
            and busy == [""]
            and done == ["successor-started"]
            and after is not None
            and silence.owed(folder, after) == []
        )


def replaced() -> bool:
    """Whether, of four crew members quiet for two hours, only the one something waited for is replaced, once: the
    idle one, the one the operator types to and the one inside a tool call stay, and before the hour nobody goes. And
    whether a replacement whose successor did not start is finished at a later check."""
    from scripts.quick import registry, silence

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        folder = _swarm(home)
        swarm = registry.load(folder)
        if swarm is None:
            return False
        panes = {"eng-1": _Panes(), "eng-2": _Panes(), "eng-3": _Panes(text="wait"), "eng-4": _Panes("working")}
        forced: list[str] = []

        def force(quick: Path, seat: str) -> str:
            forced.append(seat)
            return "started"

        def go(at: float) -> list[str]:
            return [silence.replace(folder, seat, panes[seat.seat], at, force) for seat in silence.crew(swarm)]

        early = go(START + HOUR)
        late = go(START + 2 * HOUR)
        again = go(START + 2 * HOUR + 300)
        once = not any(early) and late == ["", "replaced-started", "", ""] and not any(again) and forced == ["eng-2"]
    return once and _finished()


if __name__ == "__main__":
    raise SystemExit(0 if replaced() else 1)
