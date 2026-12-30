"""The steps of a close or a block that follow the saved task. The task is saved by then, so a message server that misses
an answer, or a ledger that misses the note of a block, is asked again for a short time, and what it never took is named
instead of raised."""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import dev_red, doc_report, operator_grace, prerequisite_wait, waits
from scripts.swarm.ledger_client import LedgerClient, LedgerUnreachable
from scripts.swarm.store import DISPATCH, AgentRecord, RedisStore

RETRY_S, PAUSE_S = 20.0, 1.0
LEFT = "the message server stayed silent, so the swarm's next pass settles {steps}"
REOPENING = "the record that reopens it"
AGAIN = "the message server stayed silent, so nothing reopens the task by itself; run this block again"
NOTE = "its note"
UNSAID = "the ledger did not take the note, so the task does not say why it is blocked; run this block again"
HELD = "the note about its patch"
UNPATCHED = "the ledger did not take the note about the saved patch, so the task does not name it; run this block again"
RUN_AGAIN = {HELD: UNPATCHED, NOTE: UNSAID, REOPENING: AGAIN}
Step = tuple[str, Callable[[], object]]


@dataclass(frozen=True)
class AfterBlock:
    """What the steps after a block take: the answer of ``prerequisite_wait.named``, a retry other than RETRY_S, and the
    note about the patch of a held push."""

    named: dict[str, Any] = field(default_factory=dict[str, Any])
    retry_s: float | None = None
    held: str = ""


PLAIN = AfterBlock()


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


def block_agent(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    note: str,
    ledger: LedgerClient,
    red_run: int | None = None,
    after: AfterBlock = PLAIN,
) -> dict[str, str]:
    """Save the task of ``agent`` as blocked, post ``note`` on it, then end the agent and record what reopens the task.
    The note about a held push goes before ``note``, since the page shows the newest comment as the reason. A block on
    the dev Tests run ``red_run`` gives its claim back uncounted. Returns ``run``'s answer."""
    dev_red.hold(store.redis, slug, agent.task, red_run)  # pyright: ignore[reportUnknownMemberType]
    ledger.update_task(slug, agent.task, {"state": "blocked"}, by=agent.name)  # pyright: ignore[reportUnknownMemberType]
    steps: list[Step] = [(HELD, lambda: _post_beside(ledger, slug, agent, after.held))] if after.held else []
    steps.append((NOTE, lambda: _post_once(ledger, slug, agent, note)))
    if after.named or waits.PULL_URL.search(note):
        steps.append((REOPENING, lambda: prerequisite_wait.hold(store, slug, agent, note, after.named)))
    steps += _leaving(store, slug, agent, "a block", "blocked its task and exited", red_run is not None)
    return run(steps, after.retry_s)


def _post_once(ledger: LedgerClient, slug: str, agent: AgentRecord, note: str) -> None:
    """Post ``note`` on the task of ``agent`` unless it is the agent's last comment there. A ledger that does not answer
    is a missed step like a silent message server; a note the ledger refuses is raised."""
    try:
        if ledger.last_comment(slug, agent.task, agent.name) != note:
            ledger.comment(slug, agent.task, note, by=agent.name)  # pyright: ignore[reportUnknownMemberType]
    except LedgerUnreachable as exc:
        raise StoreSilent(str(exc)) from exc


def _post_beside(ledger: LedgerClient, slug: str, agent: AgentRecord, note: str) -> None:
    """Post ``note`` on the task of ``agent`` beside its other comments; a ledger that does not answer is a missed
    step."""
    try:
        ledger.comment_beside(slug, agent.task, note, by=agent.name)
    except LedgerUnreachable as exc:
        raise StoreSilent(str(exc)) from exc


def _leaving(
    store: RedisStore, slug: str, agent: AgentRecord, action: str, exit_text: str, refund: bool = False
) -> list[Step]:
    return [
        ("its wait notices", lambda: waits.settle_notices(InboxStore(store.redis), agent, action)),
        ("its claim and seat", lambda: free_seat(store, slug, agent, refund)),
        ("its open inbox items", lambda: settle_mail(store, agent, exit_text)),
    ]


def free_seat(store: RedisStore, slug: str, agent: AgentRecord, refund: bool = False) -> None:
    """Release the claim and end the seat. A ``refund`` is taken first, since only the holder of a claim gets one."""
    if refund:
        store.refund_held_claim(slug, agent.task, agent.name, store.claim_generation(slug, agent.task))
    store.release(slug, agent.task, agent.name)
    operator_grace.end(store, slug, agent)


def settle_mail(store: RedisStore, agent: AgentRecord, exit_text: str) -> None:
    exits.settle(InboxStore(store.redis), agent.name, agent.seat if agent.lane == DISPATCH else "", exit_text)


def run(steps: Iterable[Step], retry_s: float | None = None) -> dict[str, str]:
    """Run each step, named by what stays open without it, and return ``left`` with the names the server never took.
    All steps share one deadline, ``RETRY_S`` unless given, and each is tried at least once, also after it."""
    deadline = time.monotonic() + (RETRY_S if retry_s is None else retry_s)
    left = [name for name, step in steps if not _taken(step, deadline)]
    settled = [name for name in left if name not in RUN_AGAIN]
    told = [RUN_AGAIN[name] for name in left if name in RUN_AGAIN]
    told += [LEFT.format(steps=", ".join(settled))] if settled else []
    return {"left": "; ".join(told)} if told else {}


def _taken(step: Callable[[], object], deadline: float) -> bool:
    while True:
        try:
            step()
            return True
        except (StoreGone, StoreSilent):
            if time.monotonic() >= deadline:
                return False
        time.sleep(PAUSE_S)
