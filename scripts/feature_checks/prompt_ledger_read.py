from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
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
