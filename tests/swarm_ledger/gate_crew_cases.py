"""What the claim gate reads of a crew and what it answers, for a store on SQLite and one on Postgres."""

import json
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any, cast

import pytest

from scripts.swarm import naming
from scripts.swarm_ledger import ledger_gate, storage
from scripts.swarm_ledger.repository import sqlite
from tests.swarm_ledger.test_ledger_hook import operator

DEPARTED = 12000
PAGES = 400


def agent(role: str, number: int) -> str:
    return naming.build(role, "abcdef", number)


ME, IDLE, CLAIMANT, LATER, SILENT = (agent("engineer", number) for number in range(1, 6))
MASTER, SECOND = agent("master", 1), agent("master", 2)
LEAD = "lead@a1-0"


def idle(**extra: Any) -> dict[str, Any]:
    return {"role": "member", "handled_rev": 0, "claims": [], "progress": "p", **extra}


def lead(**extra: Any) -> dict[str, Any]:
    return idle(role="orchestrator", **extra)


EVENTS = [
    operator(1, "tasks/t1"),
    operator(2, "tasks/t2"),
    operator(3, "tasks/t3"),
    operator(4, "chat", text="hello"),
    operator(5, "chat", text=f"@{IDLE} look"),
    operator(6, "notes/n1", note_text=f"@{IDLE} look", text="a note"),
    operator(7, "chat", text=f"@{agent('engineer', 99)} look"),
    operator(8, "chat", kind="sync requested"),
    operator(9, "chat", kind="chat cleared"),
    operator(10, "phases/p1"),
    operator(11, "tasks/t4"),
]
CREWS: dict[str, dict[str, dict[str, Any]]] = {
    "a plain crew": {
        IDLE: idle(),
        MASTER: lead(),
        SECOND: lead(),
        CLAIMANT: idle(claims=["tasks/t2"]),
        LATER: idle(claims=["tasks/t2", "tasks/t3"]),
    },
    "a claimant nobody mentions and without claims": {MASTER: lead(), SILENT: idle()},
    "a lead outside the master lane joined first": {LEAD: lead(), IDLE: idle(), SECOND: lead(), MASTER: lead()},
    "no lead in the master lane": {IDLE: idle(), LEAD: lead(), "other@a1-1": lead()},
    "many leads before the first master": {
        **{f"lead@a1-{number}": lead() for number in range(120)},
        MASTER: lead(),
    },
    "no lead": {IDLE: idle(), CLAIMANT: idle(claims=["phases/p1"])},
    "nested claims": {MASTER: lead(), CLAIMANT: idle(claims={"tasks/t3": {"held": True}})},
    "claims in one text": {MASTER: lead(), CLAIMANT: idle(claims="tasks/t3")},
    "a nested role": {CLAIMANT: idle(role={"kind": "orchestrator"}, claims=["tasks/t3"]), SECOND: lead()},
    "no role and no claims kept": {IDLE: {"handled_rev": 0}, MASTER: {"role": "orchestrator"}},
    "the caller leads": {IDLE: idle(), ME: lead(), SECOND: lead()},
}


def document(crew: dict[str, dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    members = dict(crew)
    members.setdefault(ME, idle())
    return {
        "phases": [{"id": "p1"}],
        "followups": [],
        "tasks": [
            {"id": "t1", "claimed_by": IDLE},
            {"id": "t2"},
            {"id": "t3", "claimed_by": agent("engineer", 98)},
            {"id": "t4", "claimed_by": SILENT},
        ],
        "_meta": {"rev": 11, "members": members, "events": events},
    }


def stored(repository: Any, crew: dict[str, dict[str, Any]], events: list[dict[str, Any]]) -> tuple[str, Any]:
    slug = f"crew-{uuid.uuid4().hex[:12]}"
    state = document(crew, events)
    repository.import_document(slug, state)
    return slug, json.loads(json.dumps(state))


def assert_same_answers(repository: Any, directory: Any, case: str) -> None:
    from unittest.mock import patch

    from scripts.swarm_ledger.repository import gate_read

    slug, whole = stored(repository, CREWS[case], EVENTS)
    leader = ledger_gate.orchestrator(whole["_meta"]["members"])
    whole["_meta"]["front_door"] = {"occupant": leader}
    with patch.object(gate_read, "lead", return_value=leader):
        for name in whole["_meta"]["members"]:
            for state in (storage.read_gate(directory, slug, name), storage.read_prompt(directory, slug, name, ())[0]):
                assert state is not None, (case, name)
                found, expected = state["_meta"]["members"], whole["_meta"]["members"]
                tasks = whole["tasks"]
                for event in EVENTS:
                    assert ledger_gate.owner(event, found, tasks) == ledger_gate.owner(event, expected, tasks), (
                        name,
                        event,
                    )
                assert ledger_gate.unhandled_for(state["_meta"], name, tasks) == ledger_gate.unhandled_for(
                    whole["_meta"], name, tasks
                )
                assert list(found) == [member for member in expected if member in found]


def large_crew(departed: int) -> dict[str, dict[str, Any]]:
    gone = {
        agent("master" if number % 6 == 0 else "engineer", number): lead() if number % 6 == 0 else idle()
        for number in range(1000, 1000 + departed)
    }
    return {IDLE: idle(), MASTER: lead(), **gone, CLAIMANT: idle(claims=["tasks/t2"])}


@contextmanager
def watched(monkeypatch: pytest.MonkeyPatch, watch: Callable[[Any], Any]) -> Generator[None]:
    """Every connection the gate opens goes through watch."""
    original = cast(Any, sqlite).read_only

    @contextmanager
    def opened(directory: object) -> Generator[Any]:
        with original(directory) as connection:
            yield watch(connection)

    with monkeypatch.context() as patched:
        patched.setattr(sqlite, "read_only", opened)
        yield


class PagesRead:
    """A Postgres connection that adds the pages each read touches to pages."""

    def __init__(self, connection: Any, pages: list[int]) -> None:
        self.connection, self.pages = connection, pages

    def __enter__(self) -> "PagesRead":
        self.connection.__enter__()
        return self

    def __exit__(self, *details: Any) -> Any:
        return self.connection.__exit__(*details)

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> Any:
        if sql.lstrip().startswith("SELECT") and "sqlite_master" not in sql:
            explained = self.connection.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", parameters)
            plan = explained.fetchone()[0][0]["Plan"]
            self.pages.append(plan["Shared Hit Blocks"] + plan["Shared Read Blocks"])
        return self.connection.execute(sql, parameters)


def assert_few_pages(repository: Any, directory: object, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import patch

    from scripts.swarm_ledger.repository import gate_read

    slug, _ = stored(repository, large_crew(DEPARTED), EVENTS)
    with repository.connect() as connection, connection:
        connection.execute("ANALYZE fields")
    pages: list[int] = []
    with (
        patch.object(gate_read, "lead", return_value=MASTER),
        watched(monkeypatch, lambda connection: PagesRead(connection, pages)),
    ):
        state = storage.read_gate(directory, slug, ME)
    assert state is not None
    assert list(state["_meta"]["members"]) == [IDLE, MASTER, CLAIMANT, ME]
    assert sum(pages) <= PAGES, pages
