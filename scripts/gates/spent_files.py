"""Remove the files of the counting gates nobody reads again, on the machine that keeps them."""

from contextlib import suppress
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
    """One pass over the gate files of a swarm, at most one every EVERY_S. A call file is read only while its call may
    still be denied, long before CALL_KEPT_S. A task's counts leave only on the ledger's answer that it is done,
    TASK_KEPT_S after its last spend, since the done gate reopens a task for a day. safe_name writes "_" for several
    characters, so a folder holding one may stand for another task and stays. GitHub reruns nothing older than
    HEAD_KEPT_S."""
    gates: Path = log.gates_dir(slug)  # pyright: ignore[reportUnknownMemberType]
    mark = gates / MARK
    if not gates.is_dir() or (mark.exists() and now - mark.stat().st_mtime < EVERY_S):
        return
    mark.touch()
    for call in gates.glob("*/calls/*"):
        with suppress(FileNotFoundError):
            if now - call.stat().st_mtime > CALL_KEPT_S:
                call.unlink()
    for head in (gates / RerunBudget.name).glob("counts/*"):
        _drop(head, now - HEAD_KEPT_S)
    tasks = {
        folder.name: folder
        for folder in (gates / SubagentBudget.name).glob("counts/*")
        if "_" not in folder.name and _last_spend(folder) < now - TASK_KEPT_S
    }
    if not tasks:
        return
    cursor = mark.read_text(encoding="utf-8")
    asked = sorted(tasks, key=lambda name: (name <= cursor, name))[:ASKED]
    mark.write_text(asked[-1], encoding="utf-8")
    for row in LedgerClient(read_timeout=READ_TIMEOUT_S).tasks_where(slug, ids=asked, fields=("state",)):
        if row.get("state") == "done" and row.get("id") in asked:
            _drop(tasks[row["id"]], now - TASK_KEPT_S)


def _last_spend(folder: Path) -> float:
    """When the counts in ``folder`` last changed; a folder a spend has just made holds no counter yet."""
    return max(path.stat().st_mtime for path in (folder, *folder.iterdir()))


def _drop(folder: Path, before: float) -> None:
    """Remove the counts in ``folder`` unless one was spent since ``before``."""
    if _last_spend(folder) >= before:
        return
    for counter in folder.iterdir():
        counter.unlink()
    folder.rmdir()
