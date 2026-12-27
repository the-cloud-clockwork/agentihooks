"""Live check that the installed close whose answer is lost is settled from the outcome the ledger saved: it is applied
once, and a refused one tells its reason. Played over one task held in memory and a work folder of its own."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG, AGENT, TASK = "probe", "engineer@probe", "t1"
REASON = "tasks/t1 stays open: no proof"


def settled() -> bool:
    """Whether a lost answer of an accepted and of a refused close is asked for again and read from its receipt."""
    return _played(True) == ("done", 1) and _played(False) == (REASON, 1)


def _played(accepted: bool) -> tuple[str, int]:
    """What the close ends with, the state it returns or the refusal it raises, and how often the ledger judged it."""
    from scripts.swarm import close_outcome, ledger_client
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger_workspace
    from scripts.swarm_ledger.api import mutations, resources

    guard: Any = mutations.GuardedOperations
    revision: Any = cast(Any, resources).resource_revision
    doc: dict[str, Any] = {"tasks": [{"id": TASK, "state": "claimed"}]}
    context: Any = MagicMock(meta={}, refused=[])
    judged: list[str] = []
    answers: list[dict[str, Any]] = []

    def judge(doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply_op: Any) -> bool:
        judged.append(op["id"])
        if accepted:
            doc["tasks"][0].update(op["fields"])
        else:
            ctx.refused.append(REASON)
        return accepted

    def call(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        sent = {key: value for key, value in ops[0].items() if key != "operation_id"}
        guards = {sent["item"]: revision({**doc, "_meta": context.meta}, sent["item"])}
        payload = {"operation_id": ops[0].get("operation_id", sent["id"]), "ops": [sent], "guards": guards}
        refusals: list[str] = []
        context.refused = refusals
        budget: Any = MagicMock(apply=judge)
        landed = guard(payload, budget, MagicMock(), MagicMock(), slug).apply(doc, sent, context, None)
        rejected = [] if landed else [sent["id"]]
        answers.append({"tasks": doc["tasks"], "rejected": rejected, "_meta": {"warnings": refusals}})
        if len(answers) == 1:
            raise SystemExit("ledger server not answering: the answer was lost")
        return answers[-1]

    ledger = MagicMock(call=call, Missing=type("Missing", (SystemExit,), {}))
    with (
        TemporaryDirectory() as folder,
        patch.object(ledger_workspace, "folder", return_value=Path(folder)),
        patch.object(ledger_client, "_ledger", return_value=ledger),
    ):
        try:
            row = close_outcome.close(ledger_client.LedgerClient(), SLUG, TASK, {"state": "done"}, AGENT)
            return str(row["state"]), len(judged)
        except SwarmError as refusal:
            return str(refusal).rpartition("refused: ")[2], len(judged)
