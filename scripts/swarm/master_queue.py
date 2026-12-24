"""The routes by which the master seat queues a pull request though it claims no task: the spawn stall route for a
launch fix, and the focused urgent route for the pull request of any open, urgent task inside the focus, on any head
branch."""

from typing import Any

from scripts.swarm import focused_urgent, stall_queue

URGENT = "focused urgent"


def urgent(slug: str, url: str, ledger: Any) -> dict[str, str] | None:
    """The queue journal context naming the focused urgent route and its task when ``url`` serves an open, urgent task
    inside the open focus, on any head branch, else None."""
    task = focused_urgent.task(slug, url, ledger)
    return {"route": URGENT, "task": task} if task else None


def route(store: Any, slug: str, url: str, ledger: Any) -> dict[str, str] | None:
    """The queue journal context of the first route that lets the master seat queue ``url``, else None."""
    return stall_queue.route(store, slug, url, ledger) or urgent(slug, url, ledger)
