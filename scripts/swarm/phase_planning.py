"""The tick's phase pass: add the release task of a release phase whose build tasks are done, and tell the master once
of a building phase that holds no task.

Only a running or drained swarm acts. Every write is keyed to facts in the ledger, so a second tick adds nothing.
"""

from typing import Any

from scripts.doctor import priming
from scripts.inbox.store import InboxStore
from scripts.swarm import phase_state
from scripts.swarm.ledger_events import SENDER, Mail
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_comments

ACTIVE = ("running", "drained")
RELEASE = "release-{}"
UNPLANNED = (
    "Phase {id} {title} has no tasks, so nothing builds it: add its tasks, or add a plan task to it so a planner "
    "slices it."
)
RELEASE_CONTRACT = {
    "must": "The phase summary is a comment on the phase, and a changelog entry is merged into dev in every repo it touched.",
    "check": "Read the phase comments, and the changelog on dev in each repo the phase touched.",
    "judge": "the master",
}


def planning_pass(
    inbox: InboxStore, store: RedisStore, slug: str, doc: dict[str, Any], ledger: Any, config: SwarmConfig
) -> list[str]:
    if config.state not in ACTIVE:
        return []
    mail = Mail(inbox, store, slug)
    actions: list[str] = []
    for phase in doc["phases"]:
        if phase_state.lifecycle(phase, doc) != "building":
            continue
        mine = [t for t in doc["tasks"] if t.get("phase") == phase["id"] and not t.get("out_of_scope")]
        if _release_due(phase, mine):
            actions += _add_release(slug, phase, ledger)
        elif not mine and config.template != priming.TEMPLATE:
            actions += mail.send(f"plan-unplanned:{phase['id']}", mail.master, UNPLANNED.format(**phase))
    return actions


def _release_due(phase: dict[str, Any], mine: list[dict[str, Any]]) -> bool:
    rid = RELEASE.format(phase["id"])
    return bool(phase.get("release") and mine) and all(t["id"] != rid and t.get("state") == "done" for t in mine)


def _add_release(slug: str, phase: dict[str, Any], ledger: Any) -> list[str]:
    pid, title = phase["id"], phase["title"]
    named = f"Release phase {title}"
    task = {
        "task": RELEASE.format(pid),
        "title": "Release this phase" if ledger_comments.problems(named, "item") else named,
        "lane": "eng",
        "kind": "ops",
        "phase": pid,
        "description": (
            f"Release phase {pid} {title}: post the phase summary as a comment on the phase, and merge a changelog "
            "entry into dev in every repo the phase touched. Version bumps and the release dance stay with the operator."
        ),
        "contract": RELEASE_CONTRACT,
    }
    ledger.add_task(slug, task, SENDER)
    return [f"added release-{pid} for phase {pid}"]
