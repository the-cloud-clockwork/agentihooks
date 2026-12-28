"""Operator writes on a swarm ledger as inbox items: a task's to the agent that claimed it, a chat line to its
addressee (for @swarm and @master the lead master, with an information only copy of @swarm for every other live agent),
everything else to the lead master, the front door: a backend master receives no operator write beyond a sync
order and the @swarm information copy. The lead is the lead seat while it is live, else the lowest numbered live
master. A gone addressee falls back to the lead. A comment of a live master seat or its slave on a claimed task is an
item for the live holder too, under the writer's name and with no fallback."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from scripts.inbox import outbox
from scripts.inbox.seen import write_ref
from scripts.swarm import naming
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmError, connect, store_errors
from scripts.swarm_ledger.ledger_gate import IGNORED_KINDS, MENTION_RE
from scripts.swarm_v2 import masters

if TYPE_CHECKING:
    from scripts.inbox.store import InboxStore, Item

OPERATOR = "operator"
SYNC_ORDER = "sync requested"
EVERYONE = "swarm"
COMMENT_KINDS = ("comment added", "comment edited")
SENT_TTL_S = 30 * 24 * 3600
ENTRY_LISTS = ("tasks", "phases", "questions", "followups", "notes")
PLAN_EVENT_TARGETS = ("plans/", "slices/")
MASTER_RULE = (
    "Answer the operator's ledger chat or comment first on this same message with agentihooks msg reply <id>; "
    "the answer shows under his line."
)
ANSWER_RULE = (
    "Answer the operator in your next turn: reply to this message saying what you will do. If the work is not "
    "yours, send it to {master} with agentihooks msg send naming why, and say so in your reply. "
    "Never only forward it."
)
INFO_RULE = "For your awareness only: {master} answers this line for the swarm. Do not reply to it; close it done."


def _live(agents):
    return [a for a in agents if a.state != "finished"]


def live_names(slug: str) -> frozenset[str] | None:
    """The live agents of swarm slug, the only claimants an operator write reaches; None without a readable swarm."""
    try:
        store = connect()
        store.config(slug)
        return frozenset(a.name for a in _live(store.agents(slug)))
    except (SwarmError, *store_errors()):
        return None


def addresses(slug, event, doc, agents, held):
    live = _live(agents)
    master = masters.lead_of(slug, held)
    if event.get("kind") == SYNC_ORDER:
        return [a.seat or a.name for a in live]
    target = event.get("target", "")
    found = []
    if target == "chat" or target.startswith("notes/"):
        to = mentioned(event)
        if to == EVERYONE:
            everyone = [a.seat or a.name for a in live]
            return everyone if master in everyone else [*everyone, master]
        if to == MASTER:
            return [master]
        found = [a for a in live if to in (a.name, a.lane) and a.lane != MASTER]
    elif target.startswith("tasks/"):
        task_id = target.split("/")[1]
        claimant = next((t.get("claimed_by") for t in doc.get("tasks", []) if t.get("id") == task_id), "")
        found = [a for a in live if claimant and a.name == claimant]
    return [a.seat or a.name for a in found] or [master]


def mentioned(event):
    mention = MENTION_RE.match(event.get("note_text", event.get("text", "")))
    return mention.group(1) if mention else ""


def informed(event, address, master):
    """A line to the whole swarm is the master's to answer; every other agent gets it for awareness only."""
    return address != master and mentioned(event) == EVERYONE


def master_address(redis, slug, agents):
    return masters.lead_of(slug, list(masters.held(redis, slug, agents)))


def primed(text, event, address, master):
    """An operator chat line carries the rule that its receiver answers it, so no agent only forwards it."""
    if event.get("target") != "chat":
        return text
    if informed(event, address, master):
        return f"{text}\n{INFO_RULE.format(master=master)}"
    rule = MASTER_RULE if address == master else ANSWER_RULE.format(master=master)
    return f"{text}\n{rule}"


def entry(event):
    """The ledger entry an operator write sits on, where an answer to it lands; '' for chat and writes on no entry."""
    if event["kind"].startswith("note "):
        return f"notes/{event['id']}"
    head, _, rest = event["target"].partition("/")
    return f"{head}/{rest.partition('/')[0]}" if head in ENTRY_LISTS and rest else ""


def relays(event: dict[str, Any]) -> bool:
    """Whether the relay looks at an event: any operator write, and a comment the master lane writes on a task."""
    return event.get("by") == OPERATOR or _master_comment(event)


def _master_comment(event: dict[str, Any]) -> bool:
    """A comment on a task under a master's or slave's name; one released from held scope is told by its release."""
    return (
        event.get("kind") in COMMENT_KINDS
        and str(event.get("target", "")).startswith("tasks/")
        and "released" not in event
        and naming.lane_of(event.get("by", "")) in naming.MASTER_KINDS
    )


def _speakers(agents: list[AgentRecord], held: dict[str, str]) -> set[str]:
    """The names whose task comments reach the holder: who holds a live master seat, and the live slave beside it."""
    slaves = {
        a.name
        for a in agents
        if a.lane == SLAVE and a.state not in masters.GONE and a.seat.replace(SLAVE, MASTER, 1) in held
    }
    return slaves | set(held.values())


def _comment_mail(event: dict[str, Any], doc: dict[str, Any], live: list[AgentRecord]) -> tuple[str, dict[str, Any]]:
    """The address of the live holder a master's comment goes to and the event it reads, an amended comment with its
    whole text; no address when nobody else holds the task or the comment is not the writer's own word to him."""
    task_id, by = event["target"].split("/")[1], event["by"]
    tasks: list[dict[str, Any]] = doc.get("tasks", [])
    task = next((t for t in tasks if t.get("id") == task_id), {})
    comments: list[dict[str, Any]] = task.get("comments", [])
    entry = next((c for c in comments if c["id"] == event["id"]), {})
    if entry.get("by", by) != by or {"to", "notice", "deleted"} & entry.keys():
        return "", event
    holder = next((a for a in live if a.name == task.get("claimed_by") and a.name != by), None)
    if holder is None:
        return "", event
    if "text" in entry and "diff" in event:
        event = {key: value for key, value in event.items() if key != "diff"} | {"text": entry["text"]}
    return holder.seat or holder.name, event


def relay(
    inbox: "InboxStore",
    store: RedisStore,
    slug: str,
    doc: dict,
    events: list[dict],
    line: Callable[[dict], str],
) -> list["Item"]:
    """Send each new operator write, and each new comment of a live master seat on a claimed task, once; a write
    already relayed is skipped. No swarm on the ledger sends nothing."""
    try:
        store.config(slug)
    except SwarmError:
        return []
    agents, sent = store.agents(slug), []
    seated = masters.held(inbox.redis, slug, agents)
    held, speakers = list(seated), _speakers(agents, seated)
    for event in events:
        if event.get("by") == OPERATOR:
            sent += _relay_operator(inbox, slug, doc, event, line, agents, held)
        elif event.get("by") in speakers and _master_comment(event):
            sent += _relay_comment(inbox, slug, doc, event, line, agents)
    return sent


def _relay_comment(
    inbox: "InboxStore",
    slug: str,
    doc: dict[str, Any],
    event: dict[str, Any],
    line: Callable[[dict[str, Any]], str],
    agents: list[AgentRecord],
) -> list["Item"]:
    ref = write_ref(slug, event)
    mark = inbox.key("ledger-sent", ref)
    address, told = _comment_mail(event, doc, _live(agents))
    if not address or inbox.redis.exists(mark):
        return []
    text = f"On ledger {slug}: {line(told)}"
    item = outbox.post(inbox, outbox.Post(event["by"], address, text, ref=ref, item=outbox.stable_id(ref, address)))
    inbox.redis.set(mark, 1, ex=SENT_TTL_S)
    return [item] if item else []


def _relay_operator(
    inbox: "InboxStore",
    slug: str,
    doc: dict[str, Any],
    event: dict[str, Any],
    line: Callable[[dict[str, Any]], str],
    agents: list[AgentRecord],
    held: list[str],
) -> list["Item"]:
    if event.get("kind") in IGNORED_KINDS:
        return []
    if event.get("kind") == "added" and event["target"].startswith(PLAN_EVENT_TARGETS):
        return []
    ref = write_ref(slug, event)
    mark = inbox.key("ledger-sent", ref)
    if inbox.redis.exists(mark):
        return []
    sent: list[Item] = []
    text = f"On ledger {slug}: {line(event)}"
    master = masters.lead_of(slug, held)
    for address in addresses(slug, event, doc, agents, held):
        primer = primed(text, event, address, master)
        fyi = informed(event, address, master)
        item_id = outbox.stable_id(ref, address)
        if on := entry(event):
            inbox.about(item_id, on)
        mail = outbox.Post(OPERATOR, address, primer, ref=ref, fyi=fyi, item=item_id)
        item = outbox.post(inbox, mail)
        sent += [item] if item else []
    inbox.redis.set(mark, 1, ex=SENT_TTL_S)
    return sent
