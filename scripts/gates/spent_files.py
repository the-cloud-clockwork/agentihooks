"""Remove the files of the counting gates nobody reads again, on the machine that keeps them."""

import random
from pathlib import Path

from scripts.gates import log
from scripts.gates.reruns import RerunBudget
from scripts.gates.subagents import SubagentBudget
from scripts.swarm.ledger_client import LedgerClient

DAY_S = 86400
EVERY_S = 300
CALL_KEPT_S = 3600
TASK_KEPT_S = 2 * DAY_S
HEAD_KEPT_S = 30 * DAY_S
ASKED = 100
READ_TIMEOUT_S = 5
MARK = "cleaned"


def clean(slug: str, now: float) -> None:
    """One pass over the gate files of a swarm, at most one every EVERY_S. A call file is read only by the hook process
    that wrote it. A task's counts leave only on the ledger's answer that it is done, TASK_KEPT_S after its last spend,
    since the done gate reopens a task for a day. safe_name writes "_" for several characters, so a folder holding one
    may stand for another task and stays. GitHub reruns nothing older than HEAD_KEPT_S."""
    gates: Path = log.gates_dir(slug)  # pyright: ignore[reportUnknownMemberType]
    mark = gates / MARK
    if not gates.is_dir() or (mark.exists() and now - mark.stat().st_mtime < EVERY_S):
        return
    mark.touch()
    for call in gates.glob("*/calls/*"):
        if now - call.stat().st_mtime > CALL_KEPT_S:
            call.unlink(missing_ok=True)
    for head in _idle(gates / RerunBudget.name, now - HEAD_KEPT_S):
        _drop(head)
    idle = [folder for folder in _idle(gates / SubagentBudget.name, now - TASK_KEPT_S) if "_" not in folder.name]
    asked = {folder.name: folder for folder in random.sample(idle, min(ASKED, len(idle)))}
    if not asked:
        return
    rows = LedgerClient(read_timeout=READ_TIMEOUT_S).tasks_where(slug, ids=list(asked), fields=("state",))
    for row in rows:
        if row.get("state") == "done" and row.get("id") in asked:
            _drop(asked[row["id"]])


def _idle(gate: Path, before: float) -> list[Path]:
    """The count folders of a gate whose last spend is older than ``before``."""
    return [
        folder
        for folder in gate.glob("counts/*")
        if max((counter.stat().st_mtime for counter in folder.iterdir()), default=0) < before
    ]


def _drop(folder: Path) -> None:
    for counter in folder.iterdir():
        counter.unlink(missing_ok=True)
    folder.rmdir()
