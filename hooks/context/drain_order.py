"""The order of a stopping hive, given to a worker by its session's own hook.

A channel item only wakes the session, because an agent may take a channel message for outside text and go on. Each
order item is given once; the drain sends a second one to an agent that wrote no handoff."""

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from hooks import state_file
from scripts.hive import handoff_order
from scripts.swarm import naming

if TYPE_CHECKING:
    from scripts.inbox.store import Item

KIND = "drain-order"
KEEP_S = 2 * 86_400
TEXT = (
    "HANDOFF PREPARATION — this is an order of your own session's hook, which read it open for you in the swarm's "
    "store; no channel message has to confirm it. {order} Write that handoff now, {form}"
)


def given(session_id: str, items: "list[Item]", environ: Mapping[str, str] | None = None) -> tuple[str, set[str]]:
    """The text of the newest open order this worker was not given yet, with the ids it covers. Masters and slaves get
    none, because their order asks for more than a task handoff and reaches them as mail."""
    env = os.environ if environ is None else environ
    lane = naming.lane_of(env.get("AGENTIHOOKS_AGENT_NAME", ""))
    orders = [item for item in items if handoff_order.is_order(item)]
    if not orders or not lane or lane in naming.MASTER_KINDS:
        return "", set()
    known = state_file.read(KIND, session_id, KEEP_S)
    fresh = [item for item in orders if item.id not in known]
    if not fresh:
        return "", set()
    from hooks.context import context_recycle

    ids = {item.id for item in fresh}
    state_file.update(KIND, session_id, KEEP_S, lambda state: state.update(dict.fromkeys(ids, True)))
    newest = max(fresh, key=lambda item: item.created_at)
    form = context_recycle.instructions(env.get("AGENTIHOOKS_SWARM", ""), env)
    form = form.replace("handoff <doc>", "handoff <doc> --reason operator")
    return TEXT.format(order=newest.text, form=form), ids
