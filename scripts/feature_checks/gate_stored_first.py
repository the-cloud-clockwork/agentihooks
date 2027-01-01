"""Live check that the CI lab stores the head of a release gate before it confirms the event that named it, asked of the
installed code over one made up event."""

from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
HEAD = "a" * 40


def _event() -> Any:
    """The envelope the receiver records for the passed authority check of a gate run."""
    from scripts.ci_lab import webhooks

    run = {"name": webhooks.GATE_JOB, "head_sha": HEAD, "conclusion": "success", "app": {"slug": webhooks.ACTIONS}}
    payload = {
        "action": "completed",
        "repository": {"html_url": REPO},
        "sender": {"login": "probe"},
        "check_run": {**run, "output": {"summary": None}},
    }
    [event] = webhooks.head_events("check_run", payload)
    return webhooks.envelope(event)


def kept() -> bool:
    """Whether one intake pass stores the gate head and then confirms its event, each once."""
    from scripts.ci_lab import scheduler

    order: list[str] = []

    def stored(*_: object) -> None:
        order.append("stored")

    def confirmed() -> None:
        order.append("confirmed")

    delivery: Any = MagicMock(event=_event())
    delivery.ack.side_effect = confirmed
    consumer: Any = MagicMock()
    consumer.fetch.return_value = [delivery]
    lab: Any = MagicMock()
    lab.client.get.return_value = None
    lab.ports.inbox = scheduler.BusInbox(consumer)
    lab.ports.hotfixes.return_value = frozenset[str]()
    lab.settings.served, lab.settings.trusted = None, frozenset({"probe"})
    lab._reconcile.return_value = ([], [])
    lab._hold.side_effect = stored
    installed: Any = scheduler.Scheduler
    installed._intake(lab, 0)
    return order == ["stored", "confirmed"]
