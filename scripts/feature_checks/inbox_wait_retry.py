"""Live check that the installed inbox wait listens again after a missed answer of the store in any of its steps, and
names a store that stays silent to the end, played over a store and a clock of its own."""

from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch

AGENT, MAIL, WAIT_S = "engineer@probe", "mail", 3
STEPS = ("refuse_replaced", "pubsub", "subscribe", "pending_mail")


def _heard(step: str, answers: Any) -> Any:
    """What a wait gives its caller, an error included, while ``step`` answers with ``answers``."""
    from scripts.inbox import cli, receive
    from scripts.storage.errors import StoreError

    store, refuse, times = MagicMock(), MagicMock(), [0.0]
    store.pending_mail.return_value = [MAIL]
    calls: dict[str, Any] = {
        "refuse_replaced": refuse,
        "pubsub": store.redis.pubsub,
        "subscribe": store.redis.pubsub.return_value.subscribe,
        "pending_mail": store.pending_mail,
    }
    calls[step].side_effect = answers

    def pause(seconds: float) -> None:
        times.append(times[-1] + seconds)

    with (
        patch.object(cli, "refuse_replaced", refuse),
        patch.object(receive, "monotonic", lambda: times[-1]),
        patch.object(receive, "sleep", pause),
    ):
        try:
            return receive.receive(store, AGENT, WAIT_S)
        except StoreError as error:
            return error


def goes_on() -> bool:
    """Whether a step missed once still brings the mail and one missed to the end brings the store's own error."""
    from scripts.storage.errors import StoreGone, StoreSilent

    return all(
        _heard(step, [error, DEFAULT]) == [MAIL] and _heard(step, error) is error
        for step in STEPS
        for error in (StoreGone("cut"), StoreSilent("no answer"))
    )
