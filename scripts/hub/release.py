"""The shared release step of the hub: every path that gives an agent's claim back retires the agent first, so a task
opens for another agent only once the store retired the one that held it."""

import sys
from types import SimpleNamespace
from typing import Any, cast

from scripts.handoff import transfers
from scripts.swarm import launch_check
from scripts.swarm.store import AgentRecord, SwarmError

REFUSED = "its seat changed hands during the retire"


def unclaim(store: Any, slug: str, task_id: str, name: str, at: int) -> bool:
    """Retires the agent, then gives its claim on the task back. A store that refuses the retire keeps the claim and
    leaves the agent under a hub launch check, which tries again; False only then."""
    try:
        refusal = "" if store.drop_agent(slug, name) else REFUSED
    except SwarmError as exc:
        refusal = str(exc)
    if not refusal:
        store.release(slug, task_id, name)
        return True
    print(
        f"hub: events release swarm={slug} task={task_id} agent={name}: task kept closed, "
        f"the store refused to retire the agent, {refusal}",
        file=sys.stderr,
    )
    if not store.redis.hexists(store.key(slug, "launch-checks"), name):
        launch_check.begin(store, slug, AgentRecord(name, "", task_id), at, owner=launch_check.HUB)
    return False


def release(store: Any, ledger: Any, slug: str, task_id: str, name: str, at: int) -> bool:
    """Returns a claimed task to open: its pending life, its transfer, its agent and claim, then its ledger row; False
    when the store refused to retire the agent, which leaves the row as it was."""
    store.cancel_pending_life(slug, task_id)
    cast(Any, transfers).detach(store, slug, SimpleNamespace(name=name, task=task_id))
    if not unclaim(store, slug, task_id, name, at):
        return False
    ledger.update_task(
        slug,
        task_id,
        {"state": "open", "claimed_by": ""},
        if_state=("claimed", "pr"),
        if_match={"claimed_by": name},
    )
    return True
