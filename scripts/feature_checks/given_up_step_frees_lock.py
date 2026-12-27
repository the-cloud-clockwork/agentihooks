"""Live check that a placing step given up at its budget on a slow store lets the next one have the placement lock, and
that nothing it stores afterwards gets through, asked of the installed tick engine over a stand in store."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any, cast
from unittest.mock import patch

SLOW_S, NEXT_S, WAIT_S = 2.0, 10.0, 30.0


def freed() -> bool:
    from scripts.inbox.record_store import Answering
    from scripts.inbox.records import Records, Step, Write
    from scripts.swarm import tick
    from scripts.swarm.tick_stop import Stopped
    from scripts.tick import engine, pool
    from scripts.tick.deadline import Deadline
    from scripts.tick.step import Context
    from scripts.tick.steps import CallStep

    answered, ended = Event(), Event()
    held: list[bool] = []
    refused: list[str] = []
    stored: list[str] = []
    records = Answering.__new__(Answering)

    def store(_records: Any, step: Step) -> None:
        stored.extend(step.writes)

    def slow(_tick: Any, _get: Any) -> list[str]:
        held.append(lock.locked())
        answered.wait(WAIT_S)
        try:
            records.commit(Step(records, writes={"late": Write(b"")}))
        except Stopped:
            refused.append("late")
            raise
        finally:
            ended.set()
        return []

    def following(_tick: Any, _get: Any) -> list[str]:
        records.commit(Step(records, writes={"next": Write(b"")}))
        return []

    def run(name: str, call: Any, budget_s: float) -> engine.StepRecord:
        step = CallStep(name, "probe", call, placing=True)
        step.floor_s = budget_s
        return engine.run_step(step, Context(cast(Any, None), Deadline.after(WAIT_S)))

    with TemporaryDirectory() as folder:
        lock = pool.HostLock(Path(folder) / "placing.lock")
        with patch.object(tick, "PLACING", lock), patch.object(Records, "commit", store):
            first = run("dispatch seat", slow, SLOW_S)
            second = run("expert seats", following, NEXT_S)
            answered.set()
            ended.wait(WAIT_S)
    placed = first.abandoned and second.outcome == engine.OK and stored == ["next"]
    return placed and held == [True] and refused == ["late"]
