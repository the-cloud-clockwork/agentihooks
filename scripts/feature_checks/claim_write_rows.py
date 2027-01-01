"""Live check that a hub claim fetches no more ledger rows for a long discussed phase, for the stamps of other tasks or
for a long event log, and few rows under the ledger lock however many operation records and alerts are stored. It writes throwaway SQLite ledgers in a child whose home is a temporary folder and that knows no
ledger database."""

import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SLUG = "probe"
MANY = 300
TASK = {"title": "Probe", "phase": "p1", "lane": "eng", "description": "Done when the stored claim names its agent."}
CONTENT = {"title": "Probe", "phases": [{"title": "Proof", "description": "d"}], "tasks": [TASK]}
CLAIM = {
    "op": "task_update",
    "id": "claim",
    "by": "swarm",
    "item": "tasks/t1",
    "fields": {"state": "claimed", "claimed_by": "engineer@a1b2c3-0004", "workspace": "~/probe"},
    "if_state": ["open"],
    "if_match": {"claimed_by": "", "claim_generation": 0},
}


class Answer:
    """One statement's fetched rows, answering what the ledger repository asks of a cursor."""

    def __init__(self, cursor: Any) -> None:
        self.rows: list[Any] = cursor.fetchall()
        self.rowcount: int = cursor.rowcount

    def __iter__(self) -> Iterator[Any]:
        return iter(self.rows)

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[Any]:
        return self.rows


class Counted:
    """A connection that counts the rows its statements hand over."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.fetched = 0

    def execute(self, sql: str, parameters: Any = ()) -> Answer:
        answer = Answer(self.connection.execute(sql, parameters))
        self.fetched += len(answer.rows)
        return answer

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


class Held:
    """A connection that counts the rows handed over after it took the ledger's write lock."""

    def __init__(self, connection: Any, beside: int) -> None:
        self.counted = Counted(connection)
        self.beside = beside
        self.before: int | None = None

    @property
    def began(self) -> bool:
        return self.before is not None

    @property
    def under(self) -> int:
        return 0 if self.before is None else self.counted.fetched - self.before

    def execute(self, sql: str, parameters: Any = ()) -> Answer:
        answer = self.counted.execute(sql, parameters)
        if sql == "BEGIN IMMEDIATE":
            self.before = self.counted.fetched
        return answer

    def __enter__(self) -> "Held":
        self.counted.connection.__enter__()
        return self

    def __exit__(self, *raised: Any) -> Any:
        return self.counted.connection.__exit__(*raised)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.counted, name)


def watched(repository: Any) -> list[Held]:
    """The connections the repository opens from now on, each with how many were open beside it."""
    connect = repository.connect
    opened: list[Held] = []
    live: list[Held] = []

    @contextmanager
    def counted() -> Generator[Held]:
        with connect() as connection:
            held = Held(connection, len(live))
            opened.append(held)
            live.append(held)
            try:
                yield held
            finally:
                live.remove(held)

    repository.connect = counted
    return opened


def bulky(document: dict[str, Any], count: int = MANY) -> None:
    """Fill the ledger with count stored operation records and MANY open alerts."""
    document["_meta"]["api_operations"] = {
        str(seq): {"seq": seq, "operation_id": f"o{seq}", "digest": "d" * 64, "results": {f"o{seq}": True}}
        for seq in range(count)
    }
    document["alerts"] = [
        {
            "id": f"al-5-{index}",
            "text": f"alert {index}",
            "source": "seat",
            "target": "master",
            "state": "open",
            "at": 5,
            "rev": 1,
        }
        for index in range(MANY)
    ]


def quiet(document: dict[str, Any]) -> None:
    document["phases"][0]["comments"] = []


def discussed(document: dict[str, Any]) -> None:
    document["phases"][0]["comments"] = [
        {"id": f"c{index}", "by": "boss", "at": 5, "text": "word"} for index in range(MANY)
    ]


def stamped(document: dict[str, Any]) -> None:
    quiet(document)
    stamps: dict[str, Any] = document["_meta"]["stamps"]
    stamps.update({f"tasks/t9/field{index}": {"at": 5, "rev": 1, "by": "boss"} for index in range(MANY)})


def logged(document: dict[str, Any]) -> None:
    quiet(document)
    said = {"at": 5, "rev": 1, "by": "boss", "kind": "message added", "target": "chat"}
    document["_meta"]["events"] = [{**said, "text": f"word {index}"} for index in range(MANY)]


def fetched(folder: Path, grow: Callable[[dict[str, Any]], None]) -> int | None:
    """How many rows a claim fetches from a ledger that grow changed, None when the claim is not stored."""
    from scripts.swarm_ledger import storage
    from scripts.swarm_ledger.repository import task_write

    repository = cast(Any, storage.build(folder / grow.__name__ / "ledger.sqlite3"))
    repository.create(SLUG, CONTENT, size="swarm")
    document = repository.export_document(SLUG)
    grow(document)
    repository.import_document(SLUG, document, replace=True)
    repository.apply_ops(SLUG, ops=[{"op": "add", "id": "settle", "thread": "chat", "text": "settle"}])
    repository.current(SLUG)
    with repository.connect() as connection, connection:
        counted = Counted(connection)
        written = task_write.update(repository, counted, SLUG, CLAIM, None)
    stored = written is not None and not written.rejected and written.task.get("state") == "claimed"
    return counted.fetched if stored else None


def under_lock(folder: Path) -> int | None:
    """How many rows a claim fetches while it holds the lock of a ledger full of operation records and alerts, None
    when the claim is not stored."""
    from scripts.swarm_ledger import storage

    repository = cast(Any, storage.build(folder / "bulky" / "ledger.sqlite3"))
    repository.create(SLUG, CONTENT, size="swarm")
    document = repository.export_document(SLUG)
    bulky(document)
    repository.import_document(SLUG, document, replace=True)
    repository.apply_ops(SLUG, ops=[{"op": "add", "id": "settle", "thread": "chat", "text": "settle"}])
    repository.current(SLUG)
    opened = watched(repository)
    written = repository.apply_task_update(SLUG, CLAIM)
    stored = written is not None and not written.rejected and written.task.get("state") == "claimed"
    return sum(connection.under for connection in opened) if stored else None


def steady() -> bool:
    with tempfile.TemporaryDirectory() as home:
        counts = [fetched(Path(home), grow) for grow in (quiet, discussed, stamped, logged)]
        held = under_lock(Path(home))
    return counts[0] is not None and len(set(counts)) == 1 and held is not None and held < MANY


def few_rows() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks"}
        env.pop(URL, None)
        command = [sys.executable, "-m", "scripts.feature_checks.claim_write_rows"]
        try:
            child = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not steady())
