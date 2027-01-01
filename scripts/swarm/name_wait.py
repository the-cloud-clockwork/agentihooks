"""A fix that landed on dev waits for its fresh session check, or first for the name of that check, with no agent.

Only a planning seat sets the name, so the merge pass asks the slave seat for it once for each landing, with the names
of the checks the task's own commits registered. A block the protocol refuses and a park with no open dependency ask
here whether the name is all their task still lacks."""

import contextlib
from collections.abc import Callable
from typing import Any, cast

from scripts.handoff import check as handoff_check
from scripts.handoff.resolve import Resolver
from scripts.inbox.outbox import stable_id
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import after_save, change_class, done_gate, fresh_proof, ledger_events, stack
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_kinds, task_dependencies
from scripts.tick.deadline import spent

ASKED = "unnamed-check"
ASK = (
    "Task {task} landed on dev at {url} and waits with no agent, because it names no fresh session check. {checks} "
    "Read its comments first, since its agent may have said what is left. Then name the check: agentihooks api "
    "--slug {slug} --as <your name> task set {task} {named}. The swarm closes the task once a session started after "
    "the release shows that check passing."
)
REGISTERED = "Its own commits registered {names}."
NONE = (
    "Its own commits registered no check: name one that shows the change, or clear awaiting on the task, so the next "
    "engineer registers one."
)
UNREAD = "The files of its commits could not be read on GitHub, so look there for the check they registered."


def asked(store: RedisStore, slug: str, task: dict[str, Any]) -> bool:
    """Whether the slave seat was already asked to name the check of this landing."""
    return bool(store.redis.get(store.key(slug, ASKED, task["id"])) == task.get("pr_url"))


def ask(store: RedisStore, slug: str, task: dict[str, Any]) -> list[str]:
    """Ask the slave seat of the front door master to name the check of a landing that waits for it. The message id comes
    from the landing, so a pass that ends before it notes the message sends nothing twice. When the pass's time for it
    ended before the names were read, a later pass asks."""
    from scripts.swarm_v2 import slave_seats

    checks = _checks(task)
    if checks == UNREAD and spent():
        return []
    mail = cast(Any, ledger_events.Mail)(InboxStore(store.redis), store, slug)
    address = slave_seats.slave_seat_address(slug, mail.master)
    unexplained = task.get(change_class.FIELD) == change_class.FIX and not task.get(change_class.REPAIRS)
    named = f"{fresh_proof.FIELD}=<name>" + (f" {change_class.REPAIRS}=<proven cause>" if unexplained else "")
    text = ASK.format(task=task["id"], url=task["pr_url"], checks=checks, slug=slug, named=named)
    with contextlib.suppress(DuplicateItem):
        item_id = stable_id(ASKED, slug, task["id"], task["pr_url"])
        mail.inbox.send(ledger_events.SENDER, address, text, item_id=item_id)
    store.redis.set(store.key(slug, ASKED, task["id"]), task["pr_url"], ex=ledger_events.SENT_TTL_S)
    return [f"told {address}: task {task['id']} waits for the name of its fresh session check"]


def _checks(task: dict[str, Any]) -> str:
    try:
        names = fresh_proof.registered_by(task)
    except SwarmError:
        return UNREAD
    return REGISTERED.format(names=", ".join(names)) if names else NONE


def landing(store: RedisStore, slug: str, agent: AgentRecord, ledger: Any, task: dict[str, Any], repo: str) -> str:
    """The link of the commit on dev the task of ``agent`` landed by when the name of its check is all a close by it
    lacks; '' for any other task, also when git or GitHub cannot say."""
    if task.get(fresh_proof.FIELD) or cast(Any, ledger_kinds).unmet(task):
        return ""
    needs: list[str] = task.get("depends_on") or []
    needed: list[dict[str, Any] | None] = [ledger.task(slug, need) for need in needs]
    if not all(task_dependencies.finished(row or {}, task) for row in needed):
        return ""
    try:
        link = stack.landing_link(task, agent, repo)
        if not link or done_gate.off_dev(task, link, ledger_events.landed):
            return ""
        refused = fresh_proof.require_landed(store.redis, slug, {**task, "pr_url": link})
    except SwarmError:
        return ""
    return link if fresh_proof.NAMELESS in refused else ""


def leave(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    ledger: Any,
    task: dict[str, Any],
    repo: str,
    keep: Callable[[], object],
) -> dict[str, Any]:
    """Leave the task of ``agent`` to the wait for the name of its check when that is all it lacks, after ``keep`` kept
    what the agent has to say, and end the agent. Returns the report for the agent, empty for any other task."""
    from scripts.swarm import ready

    link = landing(store, slug, agent, ledger, task, repo)
    if not link:
        return {}
    keep()
    fields = {"pr_url": link, "proof": done_gate.evidenced(task, {}, link)}
    if not ready.wait_fresh(ledger, slug, task, fields, agent.name, SwarmError(fresh_proof.NAMELESS)):
        raise SwarmError(f"task {agent.task} is no longer claimed by {agent.name}")
    return end(store, slug, agent, link, named=False)


def keep_handoff(store: RedisStore, slug: str, agent: AgentRecord, text: str, ledger: Any) -> None:
    """Keep the handoff a parking agent wrote with its task, or refuse one that is not complete."""
    if found := handoff_check.problems(text, Resolver(slug, store.redis, ledger.item)):
        raise SwarmError(handoff_check.refusal(found))
    cast(Any, store).put_handoff(slug, agent.task, text, seat=agent.seat)


def end(store: RedisStore, slug: str, agent: AgentRecord, link: str, named: bool) -> dict[str, Any]:
    """End the agent of a landed fix that waits for its fresh session check, or for the name of that check first, and
    return the report for it; the merge pass closes the task."""
    left = after_save.landed(store, slug, agent)
    asks = "" if named else "asks the slave seat for the name of its fresh session check, "
    after = f"stop now; the swarm {asks}closes the task once its fresh session check passes, and closes this session"
    return {"task": agent.task, "state": "open", "awaiting": fresh_proof.FRESH, "pr_url": link, **left, "next": after}
