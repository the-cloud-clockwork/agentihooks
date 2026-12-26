"""Phase checkboxes kept by the tick: a phase with tasks is done exactly when every one of them is done.

A phase without tasks is left to the master. Each change carries a status comment. A reopened phase is told to the
master at once, done phases together in one message ten minutes after the first of them closed.
"""

import contextlib
import json
from dataclasses import dataclass
from typing import Any

from scripts.inbox.outbox import stable_id
from scripts.inbox.store import DuplicateItem, now_ms
from scripts.swarm import orders
from scripts.swarm.ledger_events import MINUTE_MS, SENDER, Mail
from scripts.swarm.phase_projection import projected_phase_tasks

TICKED = "Every task in this phase is done, so the swarm ticked it."
REOPENED = "A task that is not done landed in this phase, so the swarm reopened it."
KEPT = "phases-done"
COLLECT_MS = 10 * MINUTE_MS
NAMES = 10


@dataclass(frozen=True)
class PhaseChange:
    """A phase the phase pass ticks or reopens: its id and title, its new done state, its task count and open tasks,
    whether an operator order stands on it and whether it was made only to plan one thin task."""

    phase_id: str
    title: str
    done: bool
    count: int
    open_ids: tuple[str, ...]
    ordered: bool = False
    thin: bool = False


def phase_changes(doc: dict[str, Any]) -> list[str | PhaseChange]:
    """Return each phase whose tasks call for a tick or a reopen, writing nothing, from the pass document alone."""
    under = projected_phase_tasks(doc)
    return [change for phase in doc.get("phases", []) if (change := _change(phase, under)) is not None]


def _change(phase: dict[str, Any], under: dict[str, list[tuple[str, str]]]) -> PhaseChange | None:
    """Return the change ``phase`` needs from the states of its tasks, or nothing when its checkbox already agrees."""
    mine = [(tid, state) for tid, state in under.get(phase["id"], []) if state != "out_of_scope"]
    if phase.get("out_of_scope") or not mine:
        return None
    open_ids = tuple(tid for tid, state in mine if state != "done")
    done = not open_ids
    if done == bool(phase.get("done")):
        return None
    ordered = orders.marked(phase) is not None
    thin = not ordered and len(mine) == 1 and phase["id"] == f"enhance-{mine[0][0]}"
    return PhaseChange(phase["id"], phase["title"], done, len(mine), open_ids, ordered, thin)


def apply_change(inbox: Any, store: Any, slug: str, ledger: Any, change: PhaseChange) -> str:
    """Set the checkbox ``change`` names and return the action line; keep a done phase for ``tell_done`` and tell the
    master of a reopened one."""
    ledger.set_phase(slug, change.phase_id, change.done, TICKED if change.done else REOPENED)
    kept = _kept(store, slug)
    if not change.done:
        if kept.pop(change.phase_id, None):
            store.redis.set(store.key(slug, KEPT), json.dumps(kept))
        text = (
            f"For your information: phase {change.phase_id} {change.title} reopened for {', '.join(change.open_ids)}."
        )
        mail = Mail(inbox, store, slug)
        mail.inbox.send(SENDER, mail.master, text, fyi=True)
    elif not change.thin:
        named = change.ordered or change.count > 1
        row = {"id": change.phase_id, "title": change.title, "count": change.count, "named": named, "at": now_ms()}
        store.redis.set(store.key(slug, KEPT), json.dumps({**kept, change.phase_id: row}))
    return f"phase {change.phase_id} {'ticked' if change.done else 'reopened'}"


def _kept(store: Any, slug: str) -> dict[str, dict[str, Any]]:
    """The done phases the master was not told of yet, by phase id."""
    raw = store.redis.get(store.key(slug, KEPT))
    return json.loads(raw) if raw else {}


def tell_done(inbox: Any, store: Any, slug: str) -> list[str]:
    """Tell the master in one message of every phase kept since the first closed ten minutes ago, and drop them.

    The message id comes from the kept phases, so a pass that ends before it drops them sends nothing twice.
    """
    kept = _kept(store, slug)
    rows = sorted(kept.values(), key=lambda row: (not row["named"], row["at"], row["id"]))
    if not rows or now_ms() - min(row["at"] for row in rows) < COLLECT_MS:
        return []
    mail = Mail(inbox, store, slug)
    with contextlib.suppress(DuplicateItem):
        item_id = stable_id(KEPT, slug, json.dumps(rows))
        mail.inbox.send(SENDER, mail.master, _done_text(rows), fyi=True, item_id=item_id)
    store.redis.delete(store.key(slug, KEPT))
    return [f"told {mail.master}: {len(rows)} done phases"]


def _done_text(rows: list[dict[str, Any]]) -> str:
    """The message for the done phases of ``rows``: every row marked named, then others up to ten names in all."""
    if len(rows) == 1:
        (row,) = rows
        return f"For your information: phase {row['id']} {row['title']} is done, all {row['count']} tasks closed."
    shown = rows[: max(NAMES, sum(row["named"] for row in rows))]
    names = "; ".join(f"{row['id']} {row['title']} ({row['count']})" for row in shown)
    more = f"; and {len(rows) - len(shown)} more" if len(rows) > len(shown) else ""
    return f"For your information: {len(rows)} phases are done, each with its count of closed tasks: {names}{more}."
