"""What the reads of a ledger store hold open while they assemble their rows, for the live check of those reads."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm_ledger.repository import sqlite

SLUG = "probe"
TITLED = {"title": "Probe"}
TASKS = [{"id": "t0"}]


def _open(connection: sqlite3.Connection) -> bool:
    try:
        return connection.in_transaction
    except sqlite3.ProgrammingError:
        return False


def commit_first(folder: Path) -> bool:
    """Whether the reads of all task rows, of one ledger, of every ledger and of a whole ledger, over a fresh store
    under ``folder``, each return the stored parts and hold no open transaction while building them."""
    reads = cast(Any, sqlite)
    used: list[sqlite3.Connection] = []
    held: list[bool] = []
    fetched, assemble = reads.fetched, reads.assemble
    load, placed = reads.load, reads.placed

    def fetching(connection: sqlite3.Connection, slug: str, keys: tuple[list[Any], ...]) -> Any:
        used.append(connection)
        return fetched(connection, slug, keys)

    def assembling(rows: dict[str, tuple[Any, ...]]) -> Any:
        held.append(any(_open(connection) for connection in used))
        return assemble(rows)

    def reading(connection: sqlite3.Connection, slug: str) -> Any:
        used.append(connection)
        return load(connection, slug)

    def placing(found: Any) -> Any:
        held.append(any(_open(connection) for connection in used))
        return placed(found)

    repository = reads.SQLiteLedgerRepository(folder / reads.DATABASE)
    repository.import_document(SLUG, {**TITLED, "tasks": TASKS, "_meta": {"rev": 1}})
    repository.forget()
    with patch.multiple(sqlite, fetched=fetching, assemble=assembling, load=reading, placed=placing):
        read = (
            repository.task_rows(SLUG)[2],
            reads.read_ledger(folder, SLUG, "title"),
            reads.read_ledgers(folder, "title"),
            repository.current(SLUG).state["tasks"],
        )
    return read == (TASKS, TITLED, {SLUG: TITLED}, TASKS) and held == [False] * 4


def prompt_shared() -> bool:
    from hooks import hook_manager
    from hooks.context import swarm_refocus, worker_mode
    from scripts.swarm import naming
    from scripts.swarm_ledger import ledger_hook, storage
    from scripts.swarm_ledger.repository import sqlite

    name = naming.build("engineer", "abc123", 1)
    slug, task = "prompt-proof", "prompt-read"
    target = f"tasks/{task}"
    document: dict[str, Any] = {
        "title": "Prompt read proof",
        "overview": "Intent",
        "phases": [{"id": "phase", "done": False}],
        "followups": [],
        "tasks": [{"id": task, "title": "before", "claimed_by": name}],
        "_meta": {
            "rev": 1,
            "members": {name: {"role": "member", "handled_rev": 0, "claims": [target]}},
            "events": [{"rev": 1, "by": naming.OPERATOR, "kind": "comment", "target": target}],
        },
    }
    reads: list[object] = []
    observed: list[tuple[dict[str, Any] | None, str]] = []
    repository_module = cast(Any, sqlite)
    read_only = repository_module.read_only

    @contextmanager
    def counted(directory: object) -> Generator[Any]:
        reads.append(directory)
        with read_only(directory) as connection:
            yield connection

    with TemporaryDirectory() as temporary:
        folder = Path(temporary)

        def consume(budget: Any, payload: dict[str, Any], session_id: str) -> None:
            observed.append((ledger_hook.gate_state(slug, name), swarm_refocus.refocus_context(session_id, "prompt")))

        with (
            patch.dict(
                "os.environ", {"LEDGER_DIR": temporary, "AGENTIHOOKS_SWARM": slug, "AGENTIHOOKS_SWARM_TASK": task}
            ),
            patch.object(storage, "shared", return_value=""),
            patch.object(ledger_hook, "LEDGER_DIR", folder),
            patch.object(swarm_refocus, "STATE_DIR", folder / "refocus"),
            patch.object(worker_mode, "active", return_value=False),
            patch.object(hook_manager, "guard_model_limit"),
            patch.object(hook_manager, "log"),
            patch.object(hook_manager, "PromptBudget"),
            patch.object(hook_manager, "_prompt_steps", side_effect=consume),
            patch.object(sqlite, "read_only", counted),
        ):
            repository = repository_module.SQLiteLedgerRepository(folder / sqlite.DATABASE)
            for title in ("before", "after"):
                document["tasks"][0]["title"] = title
                repository.import_document(slug, document, replace=True)
                if title == "after":
                    swarm_refocus.mark_compacted("prompt-proof")
                hook_manager.on_user_prompt_submit(
                    {"session_id": "prompt-proof", "hook_event_name": "UserPromptSubmit"}
                )
    values = [
        (gate.get("tasks", [{}])[0].get("title"), f"Your task {task}: {title}" in intent)
        for (gate, intent), title in zip(observed, ("before", "after"))
        if gate is not None
    ]
    return len(reads) == 2 and values == [("before", True), ("after", True)]
