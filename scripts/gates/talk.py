"""The talk count: an eng, ci or review agent's talk writes between outcomes, counted in the ledger server.

Every route to a ledger write lands in the server, so the count wraps the server's op path rather than a tool call.
It refuses no write; the ceremony health finding reads the count against BUDGET. The op path runs under the ledger's
lock, so it only notes what to count; the trips to the state store run once the write is published.
"""

from collections.abc import Callable, Collection
from concurrent.futures import Executor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.gates.progress import Progress

BUDGET = 10
WORKER_LANES = ("eng", "ci", "review")
TALK_THREADS = ("chat",)
OUTCOME_FIELDS = (("state", "task {}"), ("pr_url", "pull request recorded"), ("proof", "proof recorded"))


def talk_op(op):
    if op.get("op") == "add_item":
        return op.get("list") == "followups"
    thread = str(op.get("thread"))
    return op.get("op") in ("add", "edit") and "by" in op and (thread in TALK_THREADS or thread.endswith("/comments"))


def outcome_op(op):
    fields = op.get("fields") if op.get("op") == "task_update" else None
    if not isinstance(fields, dict):
        return ""
    return next((text.format(fields[key]) for key, text in OUTCOME_FIELDS if key in fields), "")


worker: Executor | None = None


def _connect():
    from scripts.swarm.store import redis_client

    return redis_client()


@dataclass(frozen=True)
class Counted:
    """One admitted write to count: a worker's outcome, or its talk where the outcome is empty."""

    by: str
    outcome: str
    at: int


class Budget:
    def __init__(self, slug: str, connect: Callable[[], Any] = _connect, home: Path | None = None) -> None:
        self.slug, self.connect, self.home = slug, connect, home
        self._redis = None
        self.noted: dict[str, Counted] = {}

    def apply(
        self,
        doc: dict[str, Any],
        op: dict[str, Any],
        ctx: Any,
        apply: Callable[[dict[str, Any], dict[str, Any], Any], bool],
    ) -> bool:
        """Apply the write, then note a worker's talk write or outcome for ``publish``. Talk owed to the operator stays
        uncounted."""
        outcome = outcome_op(op)
        if not (outcome or talk_op(op)):
            return apply(doc, op, ctx)
        from scripts.swarm.naming import lane_of

        by = ctx.author(str(op.get("by")))
        counted = lane_of(by) in WORKER_LANES and bool(outcome or not self._owes(doc, by, ctx))
        done = apply(doc, op, ctx)
        if done and counted:
            self.noted[op["id"]] = Counted(by, outcome, ctx.at)
        return done

    def publish(self, rejected: Collection[str]) -> None:
        """Count the noted writes the ledger kept, after their commit; behind the reply where the process has a
        worker."""
        noted, self.noted = self.noted, {}
        kept = [row for op_id, row in noted.items() if op_id not in rejected]
        if not kept:
            return
        if worker is None:
            self._count(kept)
        else:
            worker.submit(self._count, kept)

    def _count(self, rows: list[Counted]) -> None:
        """Count each row; one that fails is dropped. Talk by an operator launched agent stays uncounted."""
        for row in rows:
            with suppress(Exception):
                progress = self._marks()
                if row.outcome:
                    progress.outcome(row.by, row.outcome, row.at)
                elif progress.read(row.by).outcome_at and not self._launched(row.by):
                    progress.talk(row.by)

    def _owes(self, doc: dict[str, Any], by: str, ctx: Any) -> bool:
        from scripts.swarm_ledger import ledger_gate

        with suppress(Exception):
            events = ledger_gate.operator_events(ctx.meta)
            return bool(ledger_gate.pending_for(ctx.meta, by, events, doc["tasks"], {}))
        return True

    def _launched(self, by: str) -> bool:
        from scripts.swarm.naming import NameRegistry

        return bool(NameRegistry(self._redis).entry(by).get("operator"))

    def _marks(self) -> "Progress":
        from scripts.gates.progress import Progress

        if self._redis is None:
            self._redis = self.connect()
        return Progress(self._redis, self.slug)
