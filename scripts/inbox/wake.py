"""Wake pass run by the swarm tick: prompt idle herdr panes holding pending inbox items, escalate items nobody reads.

Ladder per pending item: up to three wakes one retry window apart, then an inbox item for the swarm master, one for all
the unread mail of an address, then an alert on the ledger page, closed when the item closes. Every step is appended to
the item's history, so the count survives restarts.
"""

import re
import uuid
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from scripts.hive import reports
from scripts.inbox import addresses, exits
from scripts.inbox.dispatch import Dispatcher
from scripts.inbox.seats import is_seat
from scripts.inbox.seen import SEEN_ON_LEDGER, SeenMarks
from scripts.inbox.store import CLOSED, OPEN, InboxStore, Item, redelivery_ms
from scripts.swarm import capabilities, idle, outage
from scripts.swarm.delivery import READY, post
from scripts.swarm.ledger_client import LedgerUnreachable
from scripts.swarm.store import MASTER, SLAVE, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_alerts, ledger_comments, ledger_kinds

MAX_WAKES = 3
WINDOW_ENV = "AGENTIHOOKS_INBOX_RETRY_WINDOW_S"
DEFAULT_WINDOW_S = 300
QUIET_ENV = "AGENTIHOOKS_INBOX_QUIET_S"
DEFAULT_QUIET_S = 180
IN_USE = "in use"
BY = "swarm"
WAKE_TEXT = (
    "You have unread inbox messages: run agentihooks msg inbox, then read each one and answer it with agentihooks "
    "msg reply or the swarm commands, never as text in this terminal, and close the rest."
)
NUDGE = (
    "Swarm check: you are idle and your task is still open. If you are waiting on checks or a deploy, declare it "
    "with agentihooks swarm {slug} wait <minutes> --reason <what> and keep waiting. Otherwise finish it with agentihooks swarm {slug} done "
    "and the proof your task's kind needs (--pr <url> of its merged pull request), or agentihooks swarm {slug} block with the reason. "
    f"{ledger_kinds.ON_DEV} "
    "Answer with those commands or agentihooks msg reply, never as text in this terminal."
)
WOKEN, TO_MASTER, TO_OPERATOR = "woken", "escalated_master", "escalated_operator"
PASSED, FROZEN = "passed_master", "frozen"
ALERTED = "alerted"
WAKE_FAILED, WAKE_SKIPPED = "wake_failed", "wake_skipped"
OUTCOMES = (WAKE_FAILED, WAKE_SKIPPED)
NO_BEAT = "no hook beat"
HIVE_WAKE = "hive-wake"
HELD = "held it until it can be closed"
SHUT = "closed it"
ESCALATION = "inbox-escalation:"
NOBODY = "Nobody has read "
ALERT_OUTCOME = "The message was closed."
UNREAD_ALERT = re.compile(rf"On ledger \S+: alert \S+ \({ledger_alerts.INBOX}\): ")
NOTICE = "unread-notice"
NOTICE_LIFE_S = 7 * 24 * 3600


def window_ms(environ):
    return int(environ.get(WINDOW_ENV) or DEFAULT_WINDOW_S) * 1000


def quiet_ms(environ):
    return int(environ.get(QUIET_ENV) or DEFAULT_QUIET_S) * 1000


def typed_wake(inbox, agent):
    return (
        bool(agent.pane_id)
        and agent.lane != MASTER
        and not capabilities.of_agent(agent).push_inbox
        and not Dispatcher(inbox).owner(agent.name)
    )


def decide(
    item: Any, pane: str | None, history: list[dict], now_ms: int, window: int, slug: str, since: int | None = 0
) -> str | None:
    """pane is the receiver's herdr status, None when it sits outside herdr, FROZEN for a master waiting on an input
    prompt while another master is live; the window clock skips the swarm's outage time since the item's last step,
    and starts no earlier than since. since None holds the item. An alert about an unread message goes straight to its
    last step, which raises nothing for an alert, and a notice about unread mail gets no step."""
    if item.state != "pending" or item.fyi or since is None:
        return None
    steps = [e.get("event") for e in history]
    if TO_OPERATOR in steps:
        return None
    last = last_step(since, history)
    due = now_ms - last - outage.paused_ms(slug, last, now_ms) >= window
    if pane == FROZEN:
        return PASSED if due else None
    if TO_MASTER in steps or _about_unread_alert(item):
        return TO_OPERATOR if due else None
    if _unread_notice(item):
        return None
    wakes = steps.count(WOKEN)
    if pane in READY and wakes < MAX_WAKES and (wakes == 0 or due):
        return WOKEN
    return TO_MASTER if due and not item.ref.startswith((ESCALATION, "spawn-stall:")) else None


def _about_unread_alert(item: Item) -> bool:
    """The item brings its reader a ledger alert that another message is unread."""
    return item.sender == ledger_alerts.SENDER and bool(UNREAD_ALERT.match(item.text))


def _unread_notice(item: Item) -> bool:
    """The item is a master's notice that mail of an address is unread."""
    return item.ref.startswith(ESCALATION) and item.text.startswith(NOBODY)


def last_step(since: int, history: list[dict]) -> int:
    """When the item's ladder last moved; a recorded wake outcome leaves the window clock where it was."""
    return max([since, *(e["at"] for e in history if e.get("event") not in OUTCOMES)])


def raised_note(master: str, raised_id: str) -> str:
    return f"raised to {master} as message {raised_id}"


def raised_id(entry: dict) -> str:
    """The master item a history entry raised, '' for any other entry."""
    return entry["reason"].rpartition(" ")[2] if entry.get("event") == TO_MASTER else ""


@dataclass(frozen=True)
class _WakeInputs:
    items: list[Item]
    receivers: dict[str, tuple[str, tuple[str, int] | None]]
    clocks: dict[str, int | None]
    histories: dict[str, list[dict]]
    seen: set[tuple[str, str]]


def _wake_inputs(inbox, slug, items, names, config, marks):
    aliases = inbox.names.resolve_many(
        list(dict.fromkeys(value for item in items for value in (item.address, item.sender)))
    )
    resolved = [replace(item, address=aliases[item.address], sender=aliases[item.sender]) for item in items]
    eligible = [
        item for item in resolved if item.address in names or item.sender in names or item.address.endswith(f"@{slug}")
    ]
    receivers = {address: _receiver(inbox, address) for address in dict.fromkeys(item.address for item in eligible)}
    clocks = {
        address: _seat_clock(inbox, receiver, held, names, config) for address, (receiver, held) in receivers.items()
    }
    histories = inbox.histories([item.id for item in eligible])
    pairs = list(
        dict.fromkeys(
            (receivers[item.address][0], item.ref) for item in eligible if item.ref and receivers[item.address][0]
        )
    )
    return _WakeInputs(eligible, receivers, clocks, histories, marks.seen_many(pairs))


def wake_pass(inbox, slug, agents, herdr, ledger, now_ms, window, quiet=DEFAULT_QUIET_S * 1000):
    return maintenance(inbox, slug, agents, now_ms, window) + [
        action
        for world in inbox.worlds()
        for action in _wake_world(
            world, slug, agents, herdr, ledger, _Clock(now_ms, window, quiet), _ladder(world, slug)
        )
        + clear_alerts(world, slug, ledger)
    ]


def maintenance(inbox, slug, agents, now_ms, window):
    actions = []
    names = {agent.name for agent in agents}
    for world in inbox.worlds():
        actions += [f"redelivered message {item.id}" for item in world.redeliver(now_ms, redelivery_ms())]
        actions += addresses.settle_unresolved(world, names, _ladder(world, slug), now_ms, window)
    return actions


def wake_item(inbox, slug, agents, herdr, ledger, item, clock):
    return _wake_world(inbox, slug, agents, herdr, ledger, clock, [] if outage.open_records(slug) else [item])


@dataclass(frozen=True)
class _Clock:
    now_ms: int
    window: int
    quiet: int


def _wake_world(
    inbox: InboxStore, slug: str, agents: list[Any], herdr: Any, ledger: Any, clock: _Clock, items: list[Item]
) -> list[str]:
    now_ms, window, quiet = clock.now_ms, clock.window, clock.quiet
    names, config = {a.name for a in agents}, _swarm_config(inbox, slug)
    panes = {a.name: a for a in agents if typed_wake(inbox, a)}
    boss = next((a for a in agents if a.lane == MASTER), None)
    master = _escalation_seat(inbox, slug, agents, boss)
    marks = SeenMarks(inbox.redis)
    statuses, tried = {}, dict[str, str | None]()
    reads, actions = _pass_frozen(inbox, slug, agents, _wake_inputs(inbox, slug, items, names, config, marks), clock)
    doc = None
    for item in reads.items:
        receiver, held = reads.receivers[item.address]
        if item.sender == BY and item.ref.startswith(f"{slug}:event:"):
            if doc is None:
                doc = ledger.state(slug)
            if _decided(item.ref, doc):
                inbox.settle(item.id, BY, "done", "decided on the ledger")
                continue
        if item.ref and receiver and (receiver, item.ref) in reads.seen:
            inbox.settle(item.id, receiver, "done", SEEN_ON_LEDGER)
            continue
        agent = panes.get(receiver)
        if agent and agent.name not in statuses:
            statuses[agent.name] = _pane_state(inbox.redis, slug, herdr, agent, now_ms, quiet)
        since = reads.clocks[item.address]
        step = decide(item, statuses.get(receiver), reads.histories[item.id], now_ms, window, slug, since)
        step = None if step in (TO_MASTER, TO_OPERATOR) and _departed(inbox, receiver, held, names) else step
        if step == WOKEN and _still_held(inbox, held):
            actions += _woken(inbox, item, (receiver, held), _wake(inbox.redis, slug, herdr, agent, tried), now_ms)
        elif (
            step == TO_MASTER
            and master not in ("", item.address)
            and receiver != boss.name
            and not _sent_from(inbox, item, boss, master)
        ):
            raised = _raise_unread(inbox, item, master, _answering(inbox, slug, agents))
            inbox.note(item.id, TO_MASTER, BY, raised_note(master, raised), now_ms)
            actions.append(f"raised message {item.id} to {master}")
        elif step in (TO_MASTER, TO_OPERATOR):
            notice = item.sender == ledger_alerts.SENDER
            if not notice and not _alert(inbox, slug, ledger, item):
                outcome = SHUT if inbox.get(item.id).state in CLOSED else HELD
                actions.append(f"the ledger page refused message {item.id}, {outcome}")
                continue
            shown = "its alert is already on the ledger page" if notice else "shown to the operator on the ledger page"
            inbox.note(item.id, TO_OPERATOR, BY, shown, now_ms)
            actions.append(f"raised message {item.id} to the operator")
        elif statuses.get(receiver) == NO_BEAT:
            reason = f"no hook beat from {receiver}, read as working"
            actions += _outcome(inbox, item, (WAKE_SKIPPED, receiver, reason), now_ms)
    return actions


def _woken(
    inbox: InboxStore, item: Item, target: tuple[str, tuple[str, int] | None], why: str | None, now_ms: int
) -> list[str]:
    """Note the wake on the item's history, or why it did nothing."""
    receiver, held = target
    if why is not None:
        return _outcome(inbox, item, (WAKE_FAILED, receiver, why), now_ms)
    if inbox.note(item.id, WOKEN, BY, f"prompted {receiver} to read its inbox", now_ms, held):
        return [f"woke {receiver} for message {item.id}"]
    return []


def _outcome(inbox: InboxStore, item: Item, outcome: tuple[str, str, str], now_ms: int) -> list[str]:
    """Record why a wake did nothing on the item's history, once per reason in a row, and name it for the tick log."""
    event, receiver, reason = outcome
    history = inbox.history(item.id)
    if history and (history[-1].get("event"), history[-1].get("reason")) == (event, reason):
        return []
    inbox.note(item.id, event, BY, reason, now_ms)
    verb = "failed" if event == WAKE_FAILED else "skipped"
    return [f"wake of {receiver} for message {item.id} {verb}: {reason}"]


def _escalation_seat(inbox, slug, agents, boss):
    """The lead master's seat, or a live master's while the lead waits on an input prompt."""
    if boss is None:
        return ""
    return _spare_master(inbox, slug, agents, boss.name) or boss.seat or boss.name


def _spare_master(inbox, slug, agents, receiver):
    """A live master seat to take the mail of receiver, a master waiting on an input prompt; '' for anyone else."""
    if not any(a.name == receiver and a.lane == MASTER and a.input_prompt for a in agents):
        return ""
    from scripts.inbox.pool import live_masters

    return (live_masters(inbox.redis, slug, agents) or [""])[0]


def _pass_frozen(inbox, slug, agents, reads, clock):
    """Items whose receiver is a master waiting on an input prompt move to a live master's seat once their window
    passes; the rest go on to the wake ladder."""
    actions, kept, spares = [], [], {}
    for item in reads.items:
        receiver = reads.receivers[item.address][0]
        if receiver not in spares:
            spares[receiver] = _spare_master(inbox, slug, agents, receiver)
        history, since = reads.histories[item.id], reads.clocks[item.address]
        if spares[receiver] and decide(item, FROZEN, history, clock.now_ms, clock.window, slug, since) == PASSED:
            actions += _pass(inbox, item, receiver, spares[receiver])
        else:
            kept.append(item)
    return replace(reads, items=kept), actions


def _pass(inbox, item, receiver, seat):
    reason = f"{receiver} waits on an input prompt; passed to {seat}, a live master"
    if inbox.redirect(item.id, BY, seat, reason, expected_receiver=None) is None:
        return []
    return [f"passed message {item.id} from {receiver} to {seat}"]


def wake_now(
    inbox: InboxStore,
    slug: str,
    agents: list[Any],
    herdr: Any,
    now_ms: int,
    window: int,
    quiet: int = DEFAULT_QUIET_S * 1000,
) -> list[str]:
    """The wake step alone, for Codex panes the moment an item lands; Claude sessions take items through the inbox
    channel, and escalation stays with the tick's wake pass."""
    actions, names, config = [], {a.name for a in agents}, _swarm_config(inbox, slug)
    for agent in agents:
        if agent.harness != "codex" or not typed_wake(inbox, agent) or outage.open_records(slug):
            continue
        mail = [(world, item) for world in inbox.worlds() for item in world.pending_mail(agent.name)]
        if not mail:
            continue
        state = _pane_state(inbox.redis, slug, herdr, agent, now_ms, quiet)
        due = [
            (world, item)
            for world, item in mail
            if _wake_due(world, item, state, (names, config), (now_ms, window, slug))
        ]
        if not due:
            continue
        why = _wake(inbox.redis, slug, herdr, agent, {})
        if why is not None:
            actions += [a for world, item in due for a in _outcome(world, item, (WAKE_FAILED, agent.name, why), now_ms)]
            continue
        for world, item in due:
            world.note(item.id, WOKEN, BY, f"prompted {agent.name} to read its inbox", now_ms)
            actions.append(f"woke {agent.name} for message {item.id}")
    return actions


def _sent_from(inbox, item, boss, master):
    """The master or an earlier occupant of its seat sent the item."""
    return item.sender == boss.name or inbox.seats.known_seat(item.sender) == master


def _wake_due(inbox, item, state, swarm, clock):
    now_ms, window, slug = clock
    since = _seat_clock(inbox, *_receiver(inbox, item.address), *swarm)
    return decide(item, state, inbox.history(item.id), now_ms, window, slug, since) == WOKEN


def _ladder(inbox, slug):
    """No wake, escalation or withdrawal step runs while the swarm has an open outage."""
    return [] if outage.open_records(slug) else inbox.pending()


def _decided(ref, doc):
    collection, _, item_id = ref.partition(":event:")[2].partition(":")[0].partition("/")
    row = next((r for r in doc.get(collection, []) if r.get("id") == item_id), {})
    if collection == "followups":
        return bool(row.get("done") or row.get("needs_operator"))
    return collection == "questions" and bool(
        row.get("out_of_scope") or any(a.get("text") and not a.get("deleted") for a in row.get("answers", []))
    )


def _receiver(inbox, address):
    """The session behind an address, and for a seat the (address, generation) its wake note is guarded by."""
    if not is_seat(address):
        return address, None
    held = inbox.seats.occupant(address)
    return held.occupant, (address, held.generation)


def _still_held(inbox, held):
    return held is None or inbox.seats.occupant(held[0]).generation == held[1]


def _departed(inbox: InboxStore, receiver: str, held: tuple[str, int] | None, names: set[str]) -> bool:
    if not _still_held(inbox, held):
        return True
    seat = inbox.seats.known_seat(receiver)
    if seat:
        return (
            receiver not in names or inbox.seats.occupant(seat).occupant != receiver or inbox.seats.left(receiver, seat)
        )
    return bool(inbox.seats.exit_of(receiver))


def _seat_clock(inbox, receiver, held, names, config):
    """When a seat item's window may start: None while the seat waits for a live successor it can still get, else when
    its occupant bound."""
    if held is None:
        return 0
    address, generation = held
    if (receiver not in names or inbox.seats.left(receiver, address)) and _refillable(address, config):
        return None
    bound = (e["at"] for e in inbox.seats.history(address) if e["generation"] == generation and "event" not in e)
    return max(bound, default=0)


def _refillable(address, config):
    return config is None or (config.state != "stopped" and not exits.no_successor(address, config))


def _swarm_config(inbox, slug):
    try:
        return RedisStore(inbox.redis).config(slug)
    except SwarmError:
        return None


def _status(herdr, agent):
    try:
        return herdr.agent_status(agent)
    except Exception:
        return "unknown"


def _pane_state(redis: Any, slug: str, herdr: Any, agent: Any, now_ms: int, quiet: int) -> str:
    """A ready pane counts as in use while the operator prompted it inside the quiet window or its input line holds text.
    A remote pane is read from its hook heartbeat; the local herdr cannot see it."""
    remote = reports.host(agent) or reports.admitted(agent)
    state = _beat_state(redis, slug, agent, now_ms) if remote else _status(herdr, agent)
    if state not in READY:
        return state
    last = idle.last_prompt(redis, slug, agent.name)
    if last is not None and now_ms - last < quiet:
        return IN_USE
    return IN_USE if not remote and _typing(herdr, agent) else state


def _beat_state(redis: Any, slug: str, agent: Any, now_ms: int) -> str:
    beat = idle.heartbeat(redis, slug, agent.name)
    if beat is None:
        return NO_BEAT
    busy = beat.get("state") == idle.WORKING and now_ms - beat["at"] < idle.STALE_MS
    return idle.WORKING if busy else idle.IDLE


def _typing(herdr, agent):
    try:
        return herdr.typed_input(agent)
    except Exception:
        return ""


def _wake(redis: Any, slug: str, herdr: Any, agent: Any, tried: dict[str, str | None]) -> str | None:
    """None once the pane was prompted or its hive took the wake order, else why the wake did nothing; one try per
    agent a pass, so every due item of that agent shares its outcome."""
    if agent.name not in tried:
        tried[agent.name] = _try_wake(redis, slug, herdr, agent)
    return tried[agent.name]


def _try_wake(redis: Any, slug: str, herdr: Any, agent: Any) -> str | None:
    host = reports.host(agent) or reports.admitted(agent)
    try:
        if host:
            if reports.Reports(redis).read(host) is None:
                return f"hive {host} is not reporting"
            if why := _hive_wake(redis, host, slug, agent):
                return why
        else:
            herdr.prompt(agent, WAKE_TEXT)
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        return (
            f"the wake order to hive {host} failed: {detail}"
            if host
            else f"herdr could not prompt {agent.name}: {detail}"
        )
    return None


def _hive_wake(redis: Any, host: str, slug: str, agent: Any) -> str | None:
    """Order the hive to wake the agent after reading its answer to the last order for this execution; None once
    ordered, else why no order went out. A refused or unanswered order clears, so the next pass orders again."""
    from scripts.hive.orders import DONE, RECEIPT_SECONDS, CommandOrder, Orders

    orders, key = Orders(redis), idle.key(slug, HIVE_WAKE, agent.name)
    prefix = f"wake:{agent.execution_id}:{agent.generation}:"
    last = redis.get(key)
    if last and last.startswith(prefix):
        ack = orders.command_ack(host, last)
        if ack is None or ack.status != DONE:
            redis.delete(key)
            if ack is None:
                return f"hive {host} has not answered the last wake order"
            return f"hive {host} refused the last wake order: {ack.failure or ack.status}"
    order_id = f"{prefix}{uuid.uuid4().hex}"
    orders.command(
        host, CommandOrder(order_id, "nudge", slug, agent.name, agent.execution_id, agent.generation, WAKE_TEXT)
    )
    redis.set(key, order_id, ex=RECEIPT_SECONDS)
    return None


def _gist(item):
    first = item.text.splitlines()[0] if item.text else ""
    return first[:200]


def _master_text(mail: list[Item]) -> str:
    """mail is the unread mail of one address, the oldest first."""
    oldest, address = mail[0], mail[0].address
    named = f"message {oldest.id} from {oldest.sender}"
    unread = f"{named} to {address}" if len(mail) == 1 else f"{len(mail)} messages to {address}. The oldest is {named}"
    return f"{NOBODY}{unread}: {_gist(oldest)}. Check on {address} or pass the work on, then close this one."


def _raise_unread(inbox: InboxStore, item: Item, master: str, answering: set[str]) -> str:
    """The id of the one open notice about the unread mail of item's address, renewed in place while a master in
    answering holds it, else sent to master."""
    key = inbox.key(NOTICE, item.address)
    pending: list[Item] = inbox.pending_items(item.address)
    waiting = {row.id: row for row in (*pending, item)}.values()
    text = _master_text([row for row in waiting if not (row.fyi or _about_unread_alert(row) or _unread_notice(row))])
    held = inbox.redis.get(key)
    if not held or not _renewed(inbox, held, text, answering):
        held = inbox.send(BY, master, text, ref=f"{ESCALATION}{item.id}").id
    inbox.redis.set(key, held, ex=NOTICE_LIFE_S)
    return held


def _answering(inbox: InboxStore, slug: str, agents: list[Any]) -> set[str]:
    """The live masters, without one that waits on an input prompt while another is live."""
    return {a.name for a in agents if a.lane == MASTER and not _spare_master(inbox, slug, agents, a.name)}


def _renewed(inbox: InboxStore, notice_id: str, text: str, answering: set[str]) -> bool:
    """Give the notice its new text in whichever world holds it open for a master in answering."""
    from scripts.hive import scope

    for world in [inbox] if scope.member() else InboxStore(inbox.redis).worlds():
        key = world.key("item", notice_id)
        if world.redis.exists(key):
            notice = world.get(notice_id)
            if notice.state in OPEN and _receiver(world, notice.address)[0] in answering:
                world.redis.hset(key, "text", text)
                return True
    return False


def _operator_text(item):
    plain = f"A message from {item.sender} to {item.address} is still unread after every wake and escalation"
    quoted = f"{plain}: {_gist(item)}"
    return plain + "." if ledger_comments.problems(quoted, "item") else quoted


def _alert(inbox: InboxStore, slug: str, ledger: Any, item: Item) -> bool:
    seat = inbox.seats.known_seat(item.address) or item.address
    bare = seat.partition("@")[0]
    if item.sender != "operator" and (bare == SLAVE or bare.startswith(f"{SLAVE}-")):
        key = f"{ledger_alerts.UNREAD_ADDRESS}{item.address}"
        inbox.redis.sadd(inbox.key(ALERTED, slug), key)
        return post(inbox, item, lambda: _renew_alert(inbox, slug, ledger, key, _alert_mail(inbox, item.address)))
    text = f"{_operator_text(item)} (message {item.id})"
    inbox.redis.sadd(inbox.key(ALERTED, slug), item.id)
    return post(inbox, item, lambda: ledger.raise_alert(slug, ledger_alerts.INBOX, text, item=item.id))


def _alert_worlds(inbox: InboxStore) -> list[InboxStore]:
    from scripts.hive import scope

    return [inbox] if scope.member() else InboxStore(inbox.redis).worlds()


def _alert_mail(inbox: InboxStore, address: str) -> list[Item]:
    waiting = {
        item.id: item
        for world in _alert_worlds(inbox)
        for item in world.pending_items(address)
        if item.sender != "operator" and not (item.fyi or _about_unread_alert(item) or _unread_notice(item))
    }
    return sorted(waiting.values(), key=lambda item: (item.created_at, item.sequence, item.id))


def _renew_alert(inbox: InboxStore, slug: str, ledger: Any, key: str, mail: list[Item]) -> bool:
    if not mail:
        return True
    text = _master_text(mail)
    if ledger_comments.problems(text, "item"):
        oldest = mail[0]
        text = (
            f"{NOBODY}{len(mail)} messages to {oldest.address}. The oldest is message {oldest.id} from {oldest.sender}."
        )
    kept = inbox.key("unread-alert-text", slug, key)
    if inbox.redis.get(kept) != text:
        if ledger.raise_alert(slug, ledger_alerts.INBOX, text, item=key) is False:
            return False
        inbox.redis.set(kept, text)
    return True


def _alert_ids(inbox: InboxStore, slug: str, limit: int | None) -> list[str]:
    items = sorted(inbox.redis.smembers(inbox.key(ALERTED, slug)))
    if limit is None:
        return items
    offset = bisect_right(items, inbox.redis.get(inbox.key("alert-cursor", slug)) or "")
    return (items[offset:] + items[:offset])[:limit]


def clear_alerts(
    inbox: InboxStore, slug: str, ledger: Any, guard: Callable[[], bool] = lambda: True, limit: int | None = None
) -> list[str]:
    key, stale, actions = inbox.key(ALERTED, slug), [], []
    for item_id in _alert_ids(inbox, slug, limit):
        if not guard():
            break
        if limit is not None:
            inbox.redis.set(inbox.key("alert-cursor", slug), item_id)
        try:
            if item_id.startswith(ledger_alerts.UNREAD_ADDRESS):
                mail = _alert_mail(inbox, item_id.removeprefix(ledger_alerts.UNREAD_ADDRESS))
                if mail:
                    _renew_alert(inbox, slug, ledger, item_id, mail)
                    continue
            elif any(
                world.redis.exists(world.key("item", item_id)) and world.get(item_id).state not in CLOSED
                for world in _alert_worlds(inbox)
            ):
                continue
        except SwarmError:
            continue
        stale.append(item_id)
    for item_id in _alerts_closed(ledger, slug, stale, guard):
        inbox.redis.srem(key, item_id)
        inbox.redis.delete(inbox.key("unread-alert-text", slug, item_id))
        actions.append(f"cleared the ledger alert for message {item_id}")
    return actions


def _alerts_closed(ledger: Any, slug: str, stale: list[str], guard: Callable[[], bool]) -> list[str]:
    """The stale ids whose alerts the ledger closed: all in one write, then one by one those that write left open or,
    when it failed with the ledger in reach, every one."""
    if not stale or not guard():
        return []
    try:
        left = set(ledger.close_items_alerts(slug, stale, ALERT_OUTCOME))
    except LedgerUnreachable:
        return []
    except SwarmError:
        left = set(stale)
    for item_id in [one for one in stale if one in left]:
        if not guard():
            break
        try:
            ledger.close_item_alerts(slug, item_id, ALERT_OUTCOME)
        except SwarmError:
            continue
        left.discard(item_id)
    return [item_id for item_id in stale if item_id not in left]
