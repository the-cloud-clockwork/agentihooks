import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

DEPARTED = 3000
STEPS = 200


def _document(departed: int) -> dict[str, Any]:
    from scripts.swarm import naming

    def agent(role: str, number: int) -> str:
        return naming.build(role, "abcdef", number)

    idle = {"role": "member", "handled_rev": 0, "claims": []}
    lead = {**idle, "role": "orchestrator"}
    gone = {
        agent("master" if number % 6 == 0 else "engineer", number): lead if number % 6 == 0 else idle
        for number in range(100, 100 + departed)
    }
    members = {
        agent("engineer", 1): idle,
        agent("master", 1): lead,
        **gone,
        agent("engineer", 2): {**idle, "claims": ["tasks/t2"]},
        agent("engineer", 3): idle,
    }
    targets = ["tasks/t1", "tasks/t2", "chat"]
    events = [
        {"rev": rev, "by": naming.OPERATOR, "kind": "comment", "target": target}
        for rev, target in enumerate(targets, start=1)
    ]
    events.append({**events[-1], "rev": 4, "text": f"@{agent('engineer', 1)} look"})
    return {
        "phases": [{"id": "p1"}],
        "tasks": [{"id": "t1", "claimed_by": agent("engineer", 1)}, {"id": "t2"}],
        "_meta": {"rev": 4, "members": members, "events": events},
    }


def holds() -> bool:
    """A gate read answers as the whole crew does and does no more work with many departed members than with few."""
    from scripts.swarm_ledger import composition, ledger_gate, storage
    from scripts.swarm_ledger.repository import sqlite

    composition.wire()
    opened = cast(Any, sqlite).read_only
    counted = [0]

    def step() -> int:
        counted[0] += 1
        return 0

    @contextmanager
    def watched(directory: object) -> Iterator[Any]:
        with opened(directory) as connection:
            connection.set_progress_handler(step, 100)
            yield connection

    work: list[int] = []
    try:
        with (
            TemporaryDirectory(prefix="agentihooks-gate-crew-") as folder,
            patch.object(storage, "shared", return_value=None),
            patch.object(sqlite, "read_only", watched),
        ):
            repository = cast(Any, storage.build(Path(folder) / storage.DATABASE))
            for departed in (400, DEPARTED):
                whole = _document(departed)
                repository.import_document(f"crew-{departed}", whole)
                name = list(whole["_meta"]["members"])[-1]
                counted[0] = 0
                state = storage.read_gate(Path(folder), f"crew-{departed}", name)
                work.append(counted[0])
                if state is None:
                    return False
                for event in whole["_meta"]["events"]:
                    if ledger_gate.owner(event, state["_meta"]["members"], whole["tasks"]) != ledger_gate.owner(
                        event, whole["_meta"]["members"], whole["tasks"]
                    ):
                        return False
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        return False
    return work[1] <= work[0] + 5 and work[1] <= STEPS
