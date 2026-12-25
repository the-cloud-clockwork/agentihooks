"""Live check that the CI lab keeps a gate or branch event until its grade is stored, asked of the installed code over
made up heads."""

import subprocess
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
HEAD = "a" * 40
BASE = "b" * 40


def _request(base: str) -> Any:
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority

    return GradeRequest(REPO, HEAD, base, Priority.PULL_REQUEST, "probe", False, gate=True)


def stored_in_one_step() -> bool:
    """Whether a start takes its head out of the waiting heads only in the transaction that stores the grade."""
    from scripts.ci_lab import scheduler

    lab: Any = MagicMock()
    pipe: Any = MagicMock()
    pipe.hgetall.return_value, pipe.get.return_value, pipe.hget.return_value = {}, None, None

    def transaction(store: Callable[[Any], None], *_: str) -> None:
        store(pipe)

    def resolution(request: Any, _: int) -> tuple[Any, bool]:
        return request, False

    lab.client.transaction.side_effect = transaction
    lab.grade.return_value = lab._merge_group.return_value = None
    lab._supersede.return_value = lab._replace_others.return_value = {}
    lab._merge_resolution.side_effect = resolution
    lab.builds.wait.return_value = None
    lab.ports.expander.expand.return_value = scheduler.Plan(HEAD, BASE, {})
    installed: Any = scheduler.Scheduler
    installed._start(lab, _request(BASE), "probe", "", 0, "probe", 0)
    removed = [call.args for call in pipe.hdel.call_args_list]
    return removed == [(scheduler.WAITING, "probe")] and not lab.client.hdel.called


def base_read_again() -> bool:
    """Whether a gate whose base git cannot read once is held without one and gets it at the next read."""
    from scripts.ci_lab import head_bases

    bases: Any = MagicMock()
    bases.gate_base.side_effect = [subprocess.TimeoutExpired("git", 1), BASE]
    held = head_bases.resolved(_request(""), bases, [])
    return held is not None and held.base == "" and head_bases.read_again(held, bases).base == BASE


def older_left_out() -> bool:
    """Whether a pass holds a newer push before it confirms its event, and leaves a late repeat of an older one out."""
    from scripts.ci_lab import scheduler, webhooks

    order: list[str] = []
    times: dict[str, int] = {}
    deliveries: list[Any] = []

    def confirmed() -> None:
        order.append("confirmed")

    def remember(key: str, value: int, **_: int) -> None:
        times[key] = value

    def held(request: Any, *_: object) -> str:
        order.append(str(request.head))
        return "held"

    for head, sent in ((HEAD, 2000), (BASE, 1000)):
        event = webhooks.HeadEvent("push", REPO, head, BASE, "probe", "pushed", lane="dev", sent_ms=sent)
        delivery: Any = MagicMock(event=webhooks.envelope(event))
        delivery.ack.side_effect = confirmed
        deliveries.append(delivery)
    consumer: Any = MagicMock()
    consumer.fetch.return_value = deliveries
    lab: Any = MagicMock()
    lab.client.get.side_effect = times.get
    lab.client.set.side_effect = remember
    lab.ports.inbox = scheduler.BusInbox(consumer)
    lab.ports.hotfixes.return_value = frozenset[str]()
    lab.settings.served, lab.settings.trusted = None, frozenset({"probe"})
    lab._reconcile.return_value = ([], [])
    lab._hold.side_effect = held
    installed: Any = scheduler.Scheduler
    installed._intake(lab, 0)
    return order == [HEAD, "confirmed", "confirmed"]


def kept() -> bool:
    """Whether the installed lab keeps an event through all three."""
    return stored_in_one_step() and base_read_again() and older_left_out()
