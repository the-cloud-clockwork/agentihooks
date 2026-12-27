"""Live check that a restart of the front door's home machine is read once its hive settled and that the one agent which
did not come back is filed as one task the ledger takes, asked of the installed code over a stand in store."""

from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.swarm import naming

SLUG, HOME, MINUTE = "probe", "probe-hive", 60_000
START = 1_800_000_000_000
MASTER, BACK, LOST = (
    naming.build(lane, "a1b2c3", number) for lane, number in (("master", 1), ("engineer", 2), ("engineer", 3))
)


def _filed() -> list[str]:
    """What the passes before, during and after one restart file, of a machine whose agent LOST never comes back."""
    from scripts.hive import reports
    from scripts.scheduler import commands
    from scripts.swarm import progress_email, restart_check, seat_crons
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_ledger import ledger_tasks
    from scripts.swarm_v2 import stand_in

    filed, saved = dict[str, str](), dict[str, Any]()
    lanes = {MASTER: "master", BACK: "eng", LOST: "eng"}
    agents = [
        AgentRecord(name, lane, name, state="working", hive=HOME, launched_at=START - MINUTE)
        for name, lane in lanes.items()
    ]

    def add(_slug: str, fields: dict[str, Any], by: str) -> None:
        ledger_tasks.check({"op": "task_add", "by": by, **fields})
        assert fields["task"] not in filed
        filed[fields["task"]] = fields["description"]

    def held(_slug: str, task: str) -> str | None:
        return filed.get(task)

    def read(_store: Any, _slug: str, _key: str) -> dict[str, Any]:
        return dict(saved)

    def write(_store: Any, _slug: str, _key: str, _at: int, name: str, rows: Any) -> None:
        saved[name] = rows

    store, ledger = MagicMock(), SimpleNamespace(task=held, add_task=add)
    store.agents.return_value = agents
    config, report = SimpleNamespace(repo="probe"), dict[str, Any]()
    with ExitStack() as patched:
        for swapped in (
            patch.object(stand_in, "home", return_value=HOME),
            patch.object(stand_in, "current", return_value=SimpleNamespace(state="", seat="")),
            patch.object(stand_in, "runs", return_value=True),
            patch.object(reports.Reports, "read", return_value=report),
            patch.object(restart_check.kept, "read", read),
            patch.object(restart_check.kept, "write", write),
            patch.object(seat_crons, "document"),
            patch.object(commands, "entries", return_value=[]),
            patch.object(progress_email, "read", return_value=None),
        ):
            patched.enter_context(swapped)
        up, gone = [MASTER, BACK, LOST], [MASTER, BACK]
        settled = 10 + restart_check.SETTLE_MS // MINUTE
        for minute, started, names in (
            (0, -99, up),
            (5, -99, up),
            (10, 9, gone),
            (15, 9, gone),
            (settled, 9, gone),
            (60, 9, gone),
        ):
            now = START + minute * MINUTE
            report.update(observed_at=now, started_at=START + started * MINUTE, names=names)
            restart_check.run(SLUG, config, store, ledger, now)  # pyright: ignore[reportArgumentType]
    return list(filed.values())


def files_once() -> bool:
    """Whether one restart files one task, which names the agent that did not come back and nobody else."""
    filed = _filed()
    return len(filed) == 1 and LOST in filed[0] and "2) " not in filed[0]
