"""The talk count: an eng, ci or review agent's talk writes between outcomes, counted in the ledger server.

Every route to a ledger write lands in the server, so the count wraps the server's op path rather than a tool call.
It refuses no write; the ceremony health finding reads the count against BUDGET.
"""

from collections.abc import Callable
from contextlib import suppress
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


def _connect():
    from scripts.swarm.store import redis_client

    return redis_client()


class Budget:
    def __init__(self, slug, connect=_connect, home=None):
        self.slug, self.connect, self.home = slug, connect, home
        self._redis = None

    def apply(
        self,
        doc: dict[str, Any],
        op: dict[str, Any],
        ctx: Any,
        apply: Callable[[dict[str, Any], dict[str, Any], Any], bool],
    ) -> bool:
        """Apply the write, then count a worker's talk write or record its outcome; a count that fails never holds
        the write. Talk owed to the operator and talk by an operator launched agent stay uncounted."""
        from scripts.swarm.naming import lane_of, resolve_name

        by = resolve_name(str(op.get("by")))
        outcome, talk = outcome_op(op), talk_op(op)
        counted = lane_of(by) in WORKER_LANES and bool(outcome or (talk and not self._exempt(doc, by, ctx)))
        done = apply(doc, op, ctx)
        if not (done and counted):
            return done
        with suppress(Exception):
            progress = self._marks()
            if outcome:
                progress.outcome(by, outcome, ctx.at)
            elif progress.read(by).outcome_at:
                progress.talk(by)
        return done

    def _exempt(self, doc: dict[str, Any], by: str, ctx: Any) -> bool:
        import ledger_gate

        from scripts.swarm.naming import NameRegistry

        with suppress(Exception):
            if self._redis is None:
                self._redis = self.connect()
            owes = bool(ledger_gate.unhandled_for(ctx.meta, by, doc["tasks"]))
            return owes or bool(NameRegistry(self._redis).entry(by).get("operator"))
        return True

    def _marks(self) -> "Progress":
        from scripts.gates.progress import Progress

        if self._redis is None:
            self._redis = self.connect()
        return Progress(self._redis, self.slug)
