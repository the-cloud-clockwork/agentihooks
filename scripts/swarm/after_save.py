"""The steps of a close that follow the saved task. The task is closed by then, so a message server that misses an answer
is asked again for a short time, and what it never took is named for the swarm's next pass instead of raised."""

import time
from collections.abc import Callable, Iterable
from typing import Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import doc_report, operator_grace, waits
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import DISPATCH, AgentRecord, RedisStore

RETRY_S, PAUSE_S = 20.0, 1.0
LEFT = "the message server stayed silent, so the swarm's next pass settles {steps}"
Step = tuple[str, Callable[[], object]]


def done(
    store: RedisStore, ledger: LedgerClient, slug: str, agent: AgentRecord, task: dict[str, Any], at_ms: int
) -> dict[str, str]:
    """End the agent of the closed ``task`` and report its doc items; returns ``run``'s answer."""

    def report() -> str:
        inbox, watchdog = InboxStore(store.redis), store.config(slug).watchdog_address
        return doc_report.report(inbox, ledger, slug, task, at_ms, watchdog)  # pyright: ignore[reportUnknownMemberType]

    steps = _leaving(store, slug, agent, "done", "finished its task and exited")
    return run([*steps, ("its doc item report", report)] if task.get(doc_report.ITEMS) else steps)


def landed(store: RedisStore, slug: str, agent: AgentRecord) -> dict[str, str]:
    """End the agent of a landing that waits for its fresh session check; returns ``run``'s answer."""
    action = "a landing that waits for its fresh session check"
    return run(_leaving(store, slug, agent, action, "landed its fix and exited"))


def _leaving(store: RedisStore, slug: str, agent: AgentRecord, action: str, exit_text: str) -> list[Step]:
    return [
        ("its wait notices", lambda: waits.settle_notices(InboxStore(store.redis), agent, action)),
        ("its claim and seat", lambda: free_seat(store, slug, agent)),
        ("its open inbox items", lambda: settle_mail(store, agent, exit_text)),
    ]


def free_seat(store: RedisStore, slug: str, agent: AgentRecord) -> None:
    store.release(slug, agent.task, agent.name)
    operator_grace.end(store, slug, agent)


def settle_mail(store: RedisStore, agent: AgentRecord, exit_text: str) -> None:
    exits.settle(InboxStore(store.redis), agent.name, agent.seat if agent.lane == DISPATCH else "", exit_text)


def run(steps: Iterable[Step]) -> dict[str, str]:
    """Run each step, named by what stays open without it, and return ``left`` with the names the server never took.
    All steps share one deadline, and each is tried at least once, also after it."""
    deadline = time.monotonic() + RETRY_S
    left = [name for name, step in steps if not _taken(step, deadline)]
    return {"left": LEFT.format(steps=", ".join(left))} if left else {}


def _taken(step: Callable[[], object], deadline: float) -> bool:
    while True:
        try:
            step()
            return True
        except (StoreGone, StoreSilent):
            if time.monotonic() >= deadline:
                return False
        time.sleep(PAUSE_S)
