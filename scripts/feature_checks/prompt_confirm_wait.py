"""Whether a prompt of this build goes on while the store that confirms its shown inbox messages answers late."""

from threading import Event
from typing import Any, cast
from unittest.mock import Mock, patch

HELD_S = 5
MOST_S = 1.0
TRIES = 2
SESSION = "confirm-proof"


class _Store:
    """An inbox with one shown message, whose first answer comes late and is lost with the hook that asked."""

    def __init__(self, answers: Event) -> None:
        self.session_id, self.confirmed, self._answers, self._asked = "", 0, answers, 0

    def confirm_shown(self, _receiver: str, _before: int) -> list[Any]:
        self._asked += 1
        if self._asked == 1:
            self._answers.wait(HELD_S)
        else:
            self.confirmed += 1
        return []


def _prompt_goes_on() -> bool:
    """Whether the budget line of a prompt with a late store names no confirm over a second, and the stop confirms."""
    from hooks import hook_manager
    from hooks.context import inbox_delivery, worker_mode

    manager = cast(Any, hook_manager)
    answers, line = Event(), Mock()
    store = _Store(answers)

    def steps(budget: Any, _payload: dict[str, Any], session: str) -> None:
        budget.run("confirm_inbox", manager._confirm_inbox_in_time, session)

    with (
        patch.dict("os.environ", {"AGENTIHOOKS_AGENT_NAME": SESSION}),
        patch.object(inbox_delivery, "connect", return_value=store),
        patch.object(worker_mode, "active", return_value=False),
        patch.object(hook_manager, "guard_model_limit"),
        patch.object(hook_manager, "log"),
        patch.object(hook_manager, "_EVENT_STARTED", None),
        patch.object(hook_manager, "_prompt_steps", steps),
        patch("hooks.prompt_budget.log", line),
    ):
        try:
            hook_manager.on_user_prompt_submit({"session_id": SESSION, "hook_event_name": "UserPromptSubmit"})
            held = store.confirmed
            manager._confirm_inbox(SESSION)
        finally:
            answers.set()
    fields: dict[str, Any] = line.call_args.args[1]
    return (
        fields["slow"].get("confirm_inbox", 0) <= MOST_S
        and (fields["cut"], fields["skipped"]) == ("", [])
        and (held, store.confirmed) == (0, 1)
    )


def holds() -> bool:
    """Two tries, since a loaded machine can add the last tenth of the second by itself."""
    return any(_prompt_goes_on() for _ in range(TRIES))
