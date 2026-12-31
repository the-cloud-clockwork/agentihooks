from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch


def holds() -> bool:
    from hooks import hook_manager
    from hooks.context import swarm_refocus, worker_mode
    from scripts.swarm import naming
    from scripts.swarm_ledger import ledger_hook, storage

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
    observed: list[tuple[dict[str, Any] | None, str]] = []

    def exercise(folder: Path, write: Callable[[str, dict[str, Any]], None]) -> bool:
        def consume(budget: Any, payload: dict[str, Any], session_id: str) -> None:
            observed.append((ledger_hook.gate_state(slug, name), swarm_refocus.refocus_context(session_id, "prompt")))

        with (
            patch.dict(
                "os.environ", {"LEDGER_DIR": str(folder), "AGENTIHOOKS_SWARM": slug, "AGENTIHOOKS_SWARM_TASK": task}
            ),
            patch.object(storage, "shared", return_value=""),
            patch.object(ledger_hook, "LEDGER_DIR", folder),
            patch.object(swarm_refocus, "STATE_DIR", folder / "refocus"),
            patch.object(worker_mode, "active", return_value=False),
            patch.object(hook_manager, "guard_model_limit"),
            patch.object(hook_manager, "log"),
            patch.object(hook_manager, "PromptBudget"),
            patch.object(hook_manager, "_prompt_steps", side_effect=consume),
        ):
            for title in ("before", "after"):
                document["tasks"][0]["title"] = title
                write(slug, document)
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
        return values == [("before", True), ("after", True)]

    return storage.prompt_reads_shared(exercise)
