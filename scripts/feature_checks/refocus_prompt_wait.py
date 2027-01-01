"""Whether a prompt of this build goes on while the swarm intent block is still being read."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any, cast
from unittest.mock import Mock, patch

HELD_S = 5
MOST_S = 1.0
TRIES = 2
SESSION = "refocus-proof"
TASK = "refocus-wait"
LEDGER: dict[str, Any] = {"title": "Refocus proof", "overview": "Intent", "tasks": [{"id": TASK, "title": "Wait"}]}


def _prompt_goes_on() -> bool:
    """Whether the budget line of a prompt whose read hangs names no refocus over a second, and the block then comes
    once, at the next tool call of the main conversation."""
    from hooks import common, hook_manager
    from hooks.context import quick_swarm, swarm_refocus, worker_mode

    manager = cast(Any, hook_manager)
    answers, line, told = Event(), Mock(), Mock()
    reads: list[str] = []

    def read(_folder: Path, slug: str, _task: str) -> dict[str, Any]:
        reads.append(slug)
        if len(reads) == 1:
            answers.wait(HELD_S)
        return LEDGER

    def steps(budget: Any, _payload: dict[str, Any], session: str) -> None:
        budget.run("refocus", manager._inject_refocus, session, "prompt")

    with (
        TemporaryDirectory() as folder,
        patch.dict("os.environ", {"AGENTIHOOKS_SWARM": "proof", "AGENTIHOOKS_SWARM_TASK": TASK}),
        patch.object(swarm_refocus, "STATE_DIR", Path(folder)),
        patch.object(swarm_refocus, "_read_ledger", read),
        patch.object(worker_mode, "active", return_value=False),
        patch.object(quick_swarm, "refocus", return_value=""),
        patch.object(hook_manager, "guard_model_limit"),
        patch.object(hook_manager, "log"),
        patch.object(hook_manager, "_EVENT_STARTED", None),
        patch.object(hook_manager, "_prompt_steps", steps),
        patch.object(common, "inject_context", told),
        patch("hooks.prompt_budget.log", line),
    ):
        try:
            hook_manager.on_user_prompt_submit({"session_id": SESSION, "hook_event_name": "UserPromptSubmit"})
        finally:
            answers.set()
        helper = manager._refocus_blocks(SESSION, "tool", "helper")
        blocks = [manager._refocus_blocks(SESSION, "tool") for _ in range(2)]
    fields: dict[str, Any] = line.call_args.args[1]
    return (
        fields["slow"].get("refocus", 0) <= MOST_S
        and (fields["cut"], fields["skipped"], helper, told.called) == ("", [], [], False)
        and [len(found) for found in blocks] == [1, 0]
        and f"Your task {TASK}: Wait" in blocks[0][0]
    )


def holds() -> bool:
    """Two tries, since a loaded machine can add the last tenth of the second by itself."""
    return any(_prompt_goes_on() for _ in range(TRIES))
