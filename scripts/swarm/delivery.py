"""Swarm chat over the inbox: addressed swarm chat becomes inbox items.

The inbox hooks deliver an item at the receiver's next tool call and the tick's wake pass prompts idle panes.
Replies addressed to the operator are posted as a comment on the ledger entry his item sat on, else on the page chat.
"""

import contextlib
import functools
import json
from collections.abc import Callable
from typing import Any

from scripts.inbox import links, outbox
from scripts.inbox.seats import master_of
from scripts.inbox.seen import SeenMarks
from scripts.inbox.store import CLOSED, DuplicateItem, Gone, InboxError, InboxStore, Item, replied
from scripts.swarm.ledger_client import LedgerUnreachable
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm_v2 import master_fence, stand_in

READY = ("idle", "done")
OPERATOR = "operator"
BY = "swarm"
LEGACY_PREFIX = "[swarm chat] "
MARK = "[swarm delivery]"
REFUSED = (
    "The ledger page refused to show your message {id} to the operator: {reason}. "
    "Rewrite it in plain words and send it again."
)
HANDED = (
    "The ledger page did not show your message {id} to the operator: {door} acts as front door now "
    "and answers him. Do not send yours again."
)
UNSHOWN = (
    "Your message {id} to the operator has not reached the ledger page: {reason}. "
    "It stays queued and the swarm posts it again on every tick until the page accepts it."
)


class HerdrMessenger:
    def __init__(self, herdr=None):
        from scripts.swarm import runtime

        self.herdr = herdr or runtime.herdr_call
        self.target = runtime.pane_target

    def agent_status(self, agent):
        result = self.herdr(["agent", "get", self.target(agent)])
        found = result.get("agent", result)
        state = found.get("agent_status") or found.get("status") or "unknown"
        if agent.harness == "codex" and state == "blocked":
            from scripts.swarm.pane import content_refusal, refusal_input

            capture = self.herdr(["pane", "read", agent.pane_id, "--source", "visible", "--format", "ansi"])
            if content_refusal(agent.harness, capture["text"]) and not refusal_input(capture["text"]):
                return "idle"
        return state

    def prompt(self, agent, text):
        self.herdr(["agent", "prompt", self.target(agent), marked(text)])

    def typed_input(self, agent):
        from scripts.swarm.pane import content_refusal, refusal_input, typed_input

        capture = self.herdr(["pane", "read", agent.pane_id, "--source", "visible", "--format", "ansi"])
        if content_refusal(agent.harness, capture["text"]):
            return refusal_input(capture["text"])
        return typed_input(capture["text"])


def marked(text):
    """A prompt the swarm types into a pane, marked so the hooks never count it as the operator's."""
    return f"{MARK} {text}"


def envelope(item: Item, delivery_id: str, recipient: str) -> str:
    metadata = {
        "item_id": item.id,
        "delivery_id": delivery_id,
        "sender": item.sender,
        "recipient": recipient,
        "task": item.task,
        "kind": "fyi" if item.fyi else "message",
    }
    return f"{MARK}\n{json.dumps(metadata)}\n\n{item.text}"


def recipients(store, slug, to, sender):
    to, sender = store.names.resolve(to), store.names.resolve(sender)
    agents = [a for a in store.agents(slug) if a.name != sender and a.state != "finished"]
    if to in ("", "all"):
        return agents
    found = [a for a in agents if to in (a.lane, a.name, a.seat)]
    if not found:
        raise SwarmError(f"nobody in swarm {slug} answers to {to}")
    return found


def _admitted(
    inbox: InboxStore, sender: str, found: list[AgentRecord]
) -> list[tuple[AgentRecord, master_fence.Crossing | None]]:
    """Each receiver with the crossing its message makes; one refused receiver refuses the whole send."""
    admitted: list[tuple[AgentRecord, master_fence.Crossing | None]] = []
    for agent in found:
        links.check_send(inbox, sender, agent.name)
        admitted.append((agent, master_fence.check_send(inbox, sender, agent.name)))
    return admitted


def send(store: Any, slug: str, text: str, sender: str, to: str, fyi: bool = False) -> list[str]:
    found = recipients(store, slug, to, sender)
    inbox = InboxStore(store.redis)
    for agent, crossing in _admitted(inbox, sender, found):
        if item := outbox.post(inbox, outbox.Post(sender, agent.name, text, fyi=fyi, task=agent.task)):
            master_fence.crossed(inbox, crossing, item.id)
    return [a.name for a in found]


def queue(slug, text, sender, to, fyi=False):
    """A swarm say while Redis is unreachable: its recipients are looked up when the outbox replays."""
    entry = outbox.record("say", sender, {"slug": slug, "to": to, "text": text, "fyi": fyi})
    return outbox.submit(None, entry, None)


def apply_say(inbox: InboxStore, sender: str, entry: dict[str, Any]) -> list[str]:
    args, store = entry["args"], RedisStore(inbox.redis)
    try:
        slug = store.names.swarm_slug(args["slug"])
        found = recipients(store, slug, args["to"], sender)
    except SwarmError as exc:
        raise InboxError(str(exc)) from exc
    for agent, crossing in _admitted(inbox, sender, found):
        item = outbox.stable_id(entry["item"], agent.name)
        with contextlib.suppress(DuplicateItem):
            inbox.send(sender, agent.name, args["text"], fyi=args["fyi"], task=agent.task, item_id=item)
            master_fence.crossed(inbox, crossing, item)
    return [a.name for a in found]


def relay_to_page(inbox: Any, slug: str, agents: list[Any], ledger: Any) -> int:
    names = {a.name for a in agents}
    pending = inbox.pending_items(OPERATOR)
    senders = inbox.names.resolve_many([item.sender for item in pending])
    outside = sorted(set(senders.values()) - names)
    slugs = inbox.names.slugs_of(outside) if outside else {}
    shown = 0
    for item in pending:
        sender = senders[item.sender]
        if item.state != "pending" or (sender not in names and slugs[sender] != slug):
            continue
        write = functools.partial(
            show, ledger, slug, item, sender, inbox.entry_of(item.id), operator_line(inbox, slug, item)
        )
        try:
            posted = post(inbox, item, write)
        except LedgerUnreachable as exc:
            unshown(inbox, item, exc)
            break
        if not posted:
            continue
        close_line(inbox, item)
        inbox.close(item.id, OPERATOR, "done", "shown on the ledger page")
        shown += 1
    return shown


def show(ledger: Any, slug: str, item: Any, sender: str, entry: str, line: str) -> bool | None:
    if entry:
        return ledger.relay_comment(slug, entry, item.text, sender, item.id, line)
    return ledger.relay(slug, item.text, sender, item.id, line)


def operator_line(inbox: InboxStore, slug: str, item: Item) -> str:
    if not item.ref:
        return ""
    try:
        asked = inbox.receiving(item.ref)
    except InboxError:
        return ""
    ledger, _, rest = asked.ref.partition(":")
    if asked.sender != OPERATOR or ledger != slug:
        return ""
    return rest.partition(":")[2]


def post(inbox: InboxStore, item: Item, write: Callable[[], bool | None]) -> bool:
    """Run the ledger write that shows an inbox item; a refusal closes only that item and tells its sender why."""
    refused: str | SwarmError
    try:
        refused = "the swarm notice was dropped" if write() is False else ""
    except LedgerUnreachable:
        raise
    except SwarmError as exc:
        refused = exc
    if refused:
        acting = acting_for(inbox, item) if item.ref and item.address == OPERATOR else ""
        if not may_cancel(inbox, item, refused, acting):
            return False
        closed = inbox.settle(item.id, item.address, "cancel", f"refused by the ledger page: {refused}")
        if closed and item.sender != BY and not moved_on(inbox, item.sender):
            if acting:
                tell_handed(inbox, item, acting)
            else:
                inbox.send(BY, item.sender, REFUSED.format(id=item.id, reason=refused))
        return False
    return True


def tell_handed(inbox: InboxStore, item: Item, acting: str) -> None:
    """Tell the sender that the acting seat answers the operator now. The note stays at the sender's own seat: moved to the
    acting seat with the rest of the front door's mail, it would tell that seat not to answer."""
    own = InboxStore(inbox.redis, persist=inbox.persist, keep_seat=True)
    own.send(BY, item.sender, HANDED.format(id=item.id, door=acting), ref=f"{stand_in.NOTE}{item.id}", fyi=True)


def unshown(inbox, item, reason):
    """The page did not answer: the item stays pending for the next pass and its sender's master hears it once."""
    door, _ = inbox.front_door_of(item.sender)
    with contextlib.suppress(DuplicateItem):
        inbox.send(
            BY,
            door or item.sender,
            UNSHOWN.format(id=item.id, reason=reason),
            fyi=True,
            item_id=outbox.stable_id("unshown", item.id),
        )


def moved_on(inbox, sender):
    """A retired sender holding no seat: a notice to it lands with whoever took its seat, or with nobody."""
    entry = inbox.names.entry(sender)
    return bool(entry.get("retired_at")) and not inbox.seats.seat_of(sender)


def may_cancel(inbox: InboxStore, item: Item, refused: str | SwarmError, acting: str = "") -> bool:
    """False while the item a refused answer closed cannot be opened again yet: the answer waits for the next pass."""
    if not (item.ref and (acting or inbox.entry_of(item.id))):
        return True
    reason = f"reopened: the answer was refused by the ledger page: {refused}"
    try:
        if acting:
            hand_over(inbox, item, acting, reason)
        else:
            inbox.reopen(item, BY, reason)
    except InboxError:
        return False
    return True


def acting_for(inbox: InboxStore, item: Item) -> str:
    """The seat that answers the operator in place of the item's sender: the one a stand in record names, or the front
    door once a former stand in gave the duties back. '' for every other sender. The sender's seat is read as the
    page's write gate reads it, so one whose seat has a new holder by now counts too."""
    door, holds = inbox.front_door_of(item.sender)
    if holds or not door:
        return ""
    if door != master_of(door):
        return door
    held = inbox.seats.known_seat(inbox.names.resolve(item.sender))
    return door if held != door and stand_in.acted(inbox.redis, door.partition("@")[2], held) else ""


def hand_over(inbox: InboxStore, answer: Item, acting: str, reason: str) -> None:
    """Open the operator's line that a refused answer closed and move it to the acting seat, whichever hive's inbox
    holds it; a line that seat already has, or that closed otherwise, stays as it is."""
    worlds = inbox.worlds()
    held = next((world for world in worlds if world.redis.exists(world.key("item", answer.ref))), None)
    if held is None:
        return
    held.reopen(answer, BY, reason)
    line = held.get(answer.ref)
    if line.sender != OPERATOR or line.state in CLOSED or line.address == acting:
        return
    inbox.settle_everywhere(outbox.stable_id(line.ref, acting), acting, "done", "the line itself came to this seat")
    SeenMarks(inbox.redis).forget(inbox.seats.occupant(acting).occupant, line.ref, [world.world for world in worlds])
    held.redirect(line.id, BY, acting, reason)


def close_line(inbox: InboxStore, answer: Item) -> None:
    """Close the operator's line the page now shows this answer to, which a handover that stopped halfway left open."""
    for world in inbox.worlds() if answer.ref else ():
        with contextlib.suppress(Gone):
            if world.get(answer.ref).sender == OPERATOR:
                world.settle(answer.ref, OPERATOR, "done", replied(answer.id))


def migrate_outbox(store, slug, inbox):
    """Move what the retired herdr outbox still holds into the inbox."""
    outbox = store.key(slug, "outbox")
    moved = 0
    while (raw := store.redis.lindex(outbox, 0)) is not None:
        entry = json.loads(raw)
        sender, text = "swarm", entry["text"]
        if text.startswith(LEGACY_PREFIX) and ": " in text:
            sender, text = text[len(LEGACY_PREFIX) :].split(": ", 1)
        inbox.send(sender, entry["to"], text)
        store.redis.lpop(outbox)
        moved += 1
    return moved
