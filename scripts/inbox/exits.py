"""Mail left pending for a swarm agent that exits: moved to its seat when the work goes on, else withdrawn and its
sender told."""

import hashlib
import json
import re
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator
    from types import SimpleNamespace

    from scripts.inbox.seats import ExitsPage
    from scripts.inbox.store import InboxStore, Item
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

BY = "swarm"
UNKNOWN_OWNER = "the agent it was sent to is unknown, so no branch was checked"
LANE_SEAT = re.compile(r"(eng|ci|plan|review)-(\d+)@.+")
MOVING_SEAT = re.compile(r"((eng|ci|plan|review|expert)-\d+|(master|slave)(-\d+)?|dispatcher)@.+")
MASTER_SEAT = re.compile(r"master(-\d+)?@.+")
FOREIGN_SENDER = "refused: the hive member that sent it does not run its sender"
SLAVE_SEAT = re.compile(r"slave(-\d+)?@.+")
COUNT_OPENING = "Health findings on swarm "


@contextmanager
def _mail_calls(inbox: "InboxStore", address: str, function: str) -> "Generator[None, None, None]":
    from scripts.inbox import store_calls

    around = store_calls.CURRENT.get()
    if around is None:
        yield
        return
    requests = store_calls.Count(around)
    try:
        with store_calls.into(requests):
            yield
    finally:
        if requests.calls:
            around.named(f"exits:{function}:{inbox.world or 'controller'}:{address}", requests.seconds, requests.calls)


def settle(inbox: "InboxStore", name: str, seat: str, exit_text: str, worlds: "_WorldPass | None" = None) -> None:
    """seat is where the work goes on, '' when nobody takes it up; a slave holds no ledger task, so its mail goes on at
    its seat for as long as that seat can get a next slave. A master's mail passes to its successor, or waits for one
    while none is spawned yet. worlds is the sweep's pass, which skips a world whose Redis stops answering."""
    with _mail_calls(inbox, name, "settle"):
        seat = seat or _next_slave_seat(inbox, name)
        inbox.seats.record_exit(name, seat, exit_text)
        held = inbox.seats.known_seat(name)
        if worlds is None:
            mail = OpenMail()
            for world in inbox.worlds():
                _settle_world(world, name, held, seat, exit_text, mail)
            return
        for world in list(worlds.up):
            worlds.run(world, lambda w: _settle_world(w, name, held, seat, exit_text, worlds.mail))


class OpenMail:
    """The open mail of agents that left and of their seats, read together in each inbox before they are settled one
    after another. A successor the settling passes mail to is read again, as it may have left too."""

    def __init__(self) -> None:
        self._read: "dict[tuple[str, str], list[Item]]" = {}

    def read_ahead(self, inbox: "InboxStore", addresses: "Iterable[str]", quiet: "Iterable[str]" = ()) -> None:
        """quiet are addresses this inbox just answered it holds no open mail at."""
        found: dict[str, list[Item]] = {address: [] for address in quiet}
        found |= inbox.open_items_of([address for address in addresses if address not in found])
        self._read |= {(inbox.world, address): items for address, items in found.items()}

    def at(self, inbox: "InboxStore", address: str) -> "list[Item]":
        key = (inbox.world, address)
        if key not in self._read:
            self._read[key] = inbox.open_items_of([address])[address]
        return self._read[key]

    def passed_to(self, address: str) -> None:
        self._read = {key: items for key, items in self._read.items() if key[1] != address}


def _next_slave_seat(inbox: "InboxStore", name: str) -> str:
    """The slave seat name held while it can still get a next slave, else ''."""
    from scripts.swarm.store import RedisStore

    held = inbox.seats.known_seat(name)
    if not SLAVE_SEAT.fullmatch(held):
        return ""
    return "" if _slave_seats_closed(RedisStore(inbox.redis), held.partition("@")[2], [held])[held] else held


def _slave_seats_closed(store: "RedisStore", slug: str, held: list[str]) -> dict[str, str]:
    """Why each of the swarm's slave seats held gets no next slave, '' while it can: a master that is only down or being
    replaced gets a slave again. store is the controller's, which alone holds the swarm and its master seats."""
    from scripts.inbox.seats import seat_address
    from scripts.swarm_v2 import masters
    from scripts.swarm_v2.slave_seats import master_of_slave

    if not held:
        return {}
    if slug not in store.slugs():
        return dict.fromkeys(held, "the swarm is gone")
    if (state := store.config(slug).state) in ("stopping", "stopped"):
        return dict.fromkeys(held, f"the swarm is {state}")
    seats = masters.MasterSeats(store.redis)
    kept = set(masters.seats(slug, seats.count(slug))) - set(seats.retired(slug))
    paired = {seat: seat_address(slug, master_of_slave(seat.partition("@")[0])) for seat in held}
    return {
        seat: "" if master in kept else f"its master seat {master} is retired or no longer counted"
        for seat, master in paired.items()
    }


@contextmanager
def _left_when_moving(item_id: str) -> "Iterator[None]":
    """Leave a message another writer changed at every try as it is, with a line in the log."""
    from scripts.inbox.store import Contended, Moved

    try:
        yield
    except (Contended, Moved):
        print(f"agentihooks inbox: left message {item_id} as it is: it changed at every try", file=sys.stderr)


def _settle_world(inbox: "InboxStore", name: str, held: str, seat: str, exit_text: str, mail: OpenMail) -> None:
    """held is the seat name left, '' for none."""
    with _mail_calls(inbox, name, "_settle_world"):
        from scripts.swarm.naming import NameRegistry

        own = mail.at(inbox, name)
        if not own and not (held and mail.at(inbox, held)):
            return
        names = NameRegistry(inbox.redis)
        master = names.entry(name).get("type") == "master"
        successor = names.successor(name) if master else ""
        if master and held:
            _return_pool_mail(inbox, name, held, exit_text, mail)
        for item in own:
            with _left_when_moving(item.id):
                if ended := _life_notice_end(item, name, exit_text):
                    inbox.settle(item.id, item.sender, "done", ended)
                elif successor:
                    passed = f"{name} {exit_text}; passed to {successor}, its successor"
                    inbox.redirect(item.id, BY, successor, passed, name)
                    mail.passed_to(successor)
                elif seat and _task_continues(inbox, item, seat):
                    inbox.redirect(
                        item.id, BY, seat, f"{name} {exit_text}; moved to {seat} for its next occupant", name
                    )
                elif master:
                    continue
                else:
                    reason = f"cancelled: {name} {exit_text} before closing it"
                    _end_told(inbox, item, reason, _told(item, name, exit_text), name)
        if held and not master:
            _settle_taken_seat_mail(inbox, name, held, exit_text, bool(seat), mail)


def _return_pool_mail(inbox: "InboxStore", name: str, held: str, exit_text: str, mail: OpenMail) -> None:
    """Give back the seat mail a gone master held, but end the hive hand off order that was meant for its life."""
    with _mail_calls(inbox, held, "_return_pool_mail"):
        from scripts.hive import handoff_order

        for item in mail.at(inbox, held):
            with _left_when_moving(item.id):
                if handoff_order.is_order(item) and _takers(inbox, [item])[item.id] in ("", name):
                    inbox.settle(item.id, item.sender, "done", _life_notice_end(item, name, exit_text))
                else:
                    inbox.return_to_pool(item.id, held, name)


def _settle_taken_seat_mail(
    inbox: "InboxStore", name: str, held: str, exit_text: str, goes_on: bool, mail: OpenMail
) -> None:
    with _mail_calls(inbox, held, "_settle_taken_seat_mail"):
        items = mail.at(inbox, held)
        takers = _takers(inbox, (item for item in items if item.state != "pending"))
        occupancies = inbox.seats.history(held) if items and SLAVE_SEAT.fullmatch(held) else []
        for item in items:
            with _left_when_moving(item.id):
                if item.state != "pending":
                    if takers[item.id] == name:
                        _settle_taken(inbox, item, held, name, exit_text, goes_on)
                elif _owner(occupancies, item) == name:
                    if ended := _life_notice_end(item, name, exit_text):
                        inbox.settle(item.id, item.sender, "done", ended)


def _settle_taken(inbox: "InboxStore", item: "Item", held: str, name: str, exit_text: str, goes_on: bool) -> None:
    """Seat mail a gone life took: back to pending for the seat's next occupant when the work goes on, else closed. A
    notice is closed only while name is still its taker, as the takers of a seat's mail were read together before."""
    with _mail_calls(inbox, held, "_settle_taken"):
        if goes_on and not _task_continues(inbox, item, held):
            exit_text = f"left its seat and task {item.task}"
            goes_on = False
        if ended := _life_notice_end(item, name, exit_text):
            if _takers(inbox, [item])[item.id] == name:
                inbox.settle(item.id, item.sender, "done", ended)
        elif goes_on:
            inbox.redirect(item.id, BY, held, f"{name} {exit_text}; back to {held} for its next occupant", held, name)
        else:
            reason = f"cancelled: {name} {exit_text} before closing it"
            _end_told(inbox, item, reason, _told(item, name, exit_text), held, name)


def _end_told(
    inbox: "InboxStore", item: "Item", reason: str, text: str, address: str, receiver: str | None = ""
) -> None:
    """Withdraw item and tell its sender; nobody is told of an item that moved meanwhile or that the swarm sent."""
    owed = "" if item.sender == BY else text
    if inbox.withdraw(item.id, BY, reason, address, receiver, owed=owed) and owed:
        _tell(inbox, item, owed)


def _tell(inbox: "InboxStore", item: "Item", text: str) -> None:
    """Send the notice owed for a withdrawn item under an id of its own, so it is written once, and strike it. One that
    another process writes at the same time stays owed until the next sweep finds it sent."""
    from scripts.inbox.store import DuplicateItem
    from scripts.storage.errors import Changed

    try:
        inbox.send(BY, notice_address(inbox, item), text, fyi=True, item_id=_notice_id(item.id))
    except DuplicateItem:
        pass
    except Changed:
        return
    inbox.strike_owed(item.id)


def _notice_id(item_id: str) -> str:
    from scripts.inbox.outbox import stable_id

    return stable_id("withdrawn", item_id)


def _tell_owed(inbox: "InboxStore", owed: dict[str, str]) -> None:
    """Send the notices a silent store kept from their senders. One that any inbox holds was sent, though its answer was
    lost; one the inbox refuses stays owed, and one whose item ended its life is dropped."""
    from scripts.inbox.store import Gone, InboxError
    from scripts.storage.errors import StoreRefused

    for item_id, text in owed.items():
        try:
            item = inbox.get(item_id)
            if _was_sent(inbox, item_id):
                inbox.strike_owed(item_id)
            else:
                _tell(inbox, item, text)
        except Gone:
            inbox.strike_owed(item_id)
        except (InboxError, StoreRefused) as exc:
            said = f"agentihooks inbox: the notice of message {item_id} was refused and stays owed: {exc}"
            print(said, file=sys.stderr)


def _was_sent(inbox: "InboxStore", item_id: str) -> bool:
    from scripts.inbox.store import Gone

    try:
        inbox.locate_anywhere(_notice_id(item_id))
    except Gone:
        return False
    return True


def _task_continues(inbox: "InboxStore", item: "Item", seat: str) -> bool:
    """Every slave of a seat has the same work, so its mail goes on whatever task the item names."""
    from scripts.swarm.store import RedisStore

    if SLAVE_SEAT.fullmatch(seat):
        return True
    occupant = inbox.names.resolve(inbox.seats.occupant(seat).occupant)
    task = RedisStore(inbox.redis).execution_registry.current_task(seat.split("@", 1)[1], occupant, seat)
    return item.fyi or not item.task or not task or item.task == task


def _life_notice_end(item: "Item", name: str, exit_text: str) -> str:
    """The close reason of a notice meant only for the life that left; '' for any other item."""
    from scripts.gates import push_stop
    from scripts.hive import handoff_order
    from scripts.inbox.addresses import is_seat
    from scripts.swarm import quota_notice

    if item.fyi and not is_seat(item.address):
        return f"{name} {exit_text}; its information ended with it"
    if handoff_order.is_order(item):
        return f"{name} {exit_text}; its hive hand off order ended with it"
    if push_stop.is_notice(item):
        return push_stop.left(name, exit_text)
    if quota_notice.is_notice(item):
        return f"{name} {exit_text}; its quota notice ended with it"
    if item.sender == BY and ":overrun:" in item.ref:
        return f"{name} {exit_text}; its overrun request ended with it"
    if SLAVE_SEAT.fullmatch(item.address) and _repeats(item):
        return f"{name} {exit_text}; its repeating notice ended with it"
    return ""


def _repeats(item: "Item") -> bool:
    """A notice that comes again by itself or needs no answer: a cron's delivery, the duty reminder of the tick, a rise
    of the health counts or the swarm's own information."""
    if item.scheduler_cron or ":master-loop:" in item.ref:
        return True
    return item.sender == BY and (item.fyi or item.text.startswith(COUNT_OPENING))


def replace_cron(inbox: "InboxStore", sent: "Item") -> None:
    """Close the older open items of the cron that sent this one at the seat that got it, so the seat holds one."""
    from scripts.inbox.seats import is_seat

    if not is_seat(sent.address):
        return
    home = inbox.home_store(sent.address)
    item = home.get(sent.id)
    for old in home.open_items(item.address):
        same = old.scheduler_cron and (old.sender, old.text) == (item.sender, item.text)
        if same and old.id != item.id and old.created_at <= item.created_at:
            home.settle(old.id, old.sender, "done", f"replaced by {item.id}, the next one of its cron")


def _takers(inbox: "InboxStore", items: "Iterable[Item]") -> dict[str, str]:
    """Who last got or read each item, '' for nobody, read together: a seat can hold hundreds of open ones."""
    from scripts.inbox.store import last_taker

    histories = inbox.histories([item.id for item in items])
    return {item_id: last_taker(entries) for item_id, entries in histories.items()}


def close_swarm(inbox: "InboxStore", slug: str) -> None:
    for world in inbox.worlds():
        _close_world(world, slug)


def _close_world(inbox: "InboxStore", slug: str) -> None:
    from scripts.inbox.seats import of_swarm
    from scripts.inbox.store import CLOSED

    prefix = inbox.key("address", "")
    for key in inbox.redis.scan_iter(match=prefix + "*"):
        address = key[len(prefix) :]
        if not of_swarm(address, slug, inbox.names):
            continue
        for item in inbox.open_items(address):
            if item.state not in CLOSED:
                inbox.withdraw(item.id, BY, f"cancelled: swarm closed; {address} has no further work", address)


def notice_address(inbox: "InboxStore", item: "Item") -> str:
    from scripts.inbox.seats import is_seat, master_of
    from scripts.inbox.store import OPERATOR
    from scripts.swarm.store import RedisStore

    sender = item.sender
    store = RedisStore(inbox.redis)
    if sender == OPERATOR:
        return master_of(inbox.names.resolve(item.address), store.names) or item.address
    master = master_of(sender, store.names)
    if not master or is_seat(sender):
        return sender
    slug = master.split("@", 1)[1]
    store = RedisStore(inbox.redis)
    if not store.seats.known_seat(sender):
        return sender
    if store.execution_registry.current_task(slug, sender) is not None:
        return sender
    return master


def _sweep_part[T](inbox: "InboxStore", slug: str, phase: str, read: "Callable[[], T]") -> T:
    with _mail_calls(inbox, slug, f"sweep.{phase}"):
        return read()


def sweep(inbox: "InboxStore", slug: str, store: "RedisStore", live_rows: "Callable[[], dict]") -> list[str]:
    """live_rows reads the ledger's tasks at sweep time: a task closed after the tick's own read settles as closed.
    Returns a line for each world skipped this pass because its Redis timed out or dropped, and one for a page of the
    whole listing left out for the same reason.
    """
    worlds = _sweep_part(inbox, slug, "phase.discover", lambda: _WorldPass(inbox.worlds()))
    _sweep_part(inbox, slug, "phase.reopened", lambda: _take_reopened(worlds, slug, store))
    seats = _sweep_part(inbox, slug, "phase.unsettled_seats", lambda: store.seats.unsettled_seats(slug))
    page, left_out = _sweep_part(inbox, slug, "phase.listing", lambda: _listed_page(slug, store))
    settled = set[str]()
    if page is not None:
        known = {name for name, _ in seats}
        fresh = [entry for entry in page.seats if entry[0] not in known]
        settled = _sweep_part(
            inbox,
            slug,
            "phase.already_settled",
            lambda: _settled_everywhere(worlds, [name for name, _ in [*seats, *fresh]]),
        )
        seats = seats if worlds.skipped else [*seats, *fresh]
    live = [
        agent
        for agent in _sweep_part(inbox, slug, "phase.live_agents", lambda: store.agents(slug))
        if agent.state != "finished"
    ]
    active = {agent.name for agent in live}
    _sweep_part(
        inbox, slug, "phase.reopen_exits", lambda: store.seats.reopen_exits(slug, active - {name for name, _ in seats})
    )
    tasks = {row.get("claimed_by"): row for row in _sweep_part(inbox, slug, "phase.live_tasks", live_rows).values()}
    gone = [(name, seat) for name, seat in seats if name not in active and name not in settled]
    outcomes = _sweep_part(inbox, slug, "phase.exit_outcomes", lambda: store.seats.exits([name for name, _ in gone]))
    pending = gone
    for _ in range(len(gone)):
        names = [name for name, _ in pending]
        quiets = {
            w: q
            for w in list(worlds.up)
            if (q := _sweep_part(w, slug, "phase.quiet", lambda: worlds.run(w, lambda w: w.quiet(names)))) is not None
        }
        quiet = set.intersection(*quiets.values()) if quiets else set()
        due = [(name, seat) for name, seat in pending if not (outcomes[name] and name in quiet)]
        if not due:
            break
        pending = [entry for entry in pending if entry not in due]
        leaving = [address for entry in due for address in entry]
        for world, found in quiets.items():
            _sweep_part(
                world,
                slug,
                "phase.read_mail",
                lambda: worlds.run(world, lambda w: worlds.mail.read_ahead(w, leaving, found)),
            )
        for name, seat in due:
            goes_to, exit_text = _gone_exit(seat, tasks.get(name, {}).get("state"), outcomes[name])
            _sweep_part(inbox, slug, "phase.settle", lambda: settle(inbox, name, goes_to, exit_text, worlds))
    marked = _sweep_part(
        inbox, slug, "phase.mark_settled", lambda: _mark_settled(worlds, [name for name, _ in pending])
    )
    listed = page.seats if page is not None else []
    held = _sweep_part(
        inbox, slug, "phase.held_seats", lambda: store.seats.swept_seats(slug, {seat for _, seat in [*seats, *listed]})
    )
    if not worlds.skipped:
        if page is not None:
            _sweep_part(
                inbox,
                slug,
                "phase.record_listing",
                lambda: store.seats.list_exits(slug, {name for name, _ in seats} - settled - marked, page.after),
            )
        _sweep_part(inbox, slug, "phase.close_exits", lambda: store.seats.close_exits(slug, marked))
    if _sweep_part(
        inbox, slug, "phase.all_quiet", lambda: _all_quiet(worlds, held | {agent.seat for agent in live if agent.seat})
    ):
        return [*worlds.skipped, *left_out]
    _sweep_part(inbox, slug, "phase.move_seat_mail", lambda: _move_seat_mail(inbox, worlds, live))
    for world in list(worlds.up):
        _sweep_part(
            world,
            slug,
            "phase.seat_sweep",
            lambda: worlds.run(world, lambda w: _settle_world_seats(w, slug, store, held, live, active)),
        )
    return [*worlds.skipped, *left_out]


def _take_reopened(worlds: "_WorldPass", slug: str, store: "RedisStore") -> None:
    """Hand the swarm's agents that mail reached since the last sweep back to it, before their note is dropped."""
    for world, names in _reopened(worlds, slug, store, _reopened_once_told):
        store.seats.reopen_exits(slug, names)
        worlds.run(world, lambda w: w.take_reopened(names))


def _reopened_once_told(inbox: "InboxStore") -> set[str]:
    """The agents mail reached, once the notices the inbox still owes are sent; one read asks for both."""
    reopened, owed = inbox.sweep_notes()
    _tell_owed(inbox, owed)
    return reopened


def _reopened(
    worlds: "_WorldPass", slug: str, store: "RedisStore", read: "Callable[[InboxStore], set[str]]"
) -> "Iterator[tuple[InboxStore, list[str]]]":
    """Each world that notes agents of the swarm mail reached, with their names."""
    from scripts.swarm.naming import legacy_slug, parse

    for world in list(worlds.up):
        reached = worlds.run(world, read)
        if not reached:
            continue
        code = store.names.code_of(slug)
        names = [
            name for name in reached if (found.code == code if (found := parse(name)) else legacy_slug(name) == slug)
        ]
        if names:
            yield world, names


def forget_swarm(inbox: "InboxStore", slug: str, store: "RedisStore") -> None:
    """Drop the notes of a removed swarm's agents that mail reached, while its code still names them."""
    worlds = _WorldPass(inbox.worlds())
    for world, names in _reopened(worlds, slug, store, lambda w: w.reopened_exits()):
        worlds.run(world, lambda w: w.take_reopened(names))


def _settled_everywhere(worlds: "_WorldPass", names: list[str]) -> set[str]:
    """Those of names every reachable world already found settled, which the sweep does not read again."""
    found = [s for world in list(worlds.up) if (s := worlds.run(world, lambda w: w.settled_among(names))) is not None]
    return set.intersection(*found) if found else set()


def _listed_page(slug: str, store: "RedisStore") -> "tuple[ExitsPage | None, list[str]]":
    """One page of the whole listing while its marker is missing, or a line for a page whose read failed."""
    from scripts.events.bus import CallRanOut
    from scripts.storage.errors import StoreGone, StoreSilent

    try:
        return store.seats.exits_page(slug), []
    except (StoreGone, StoreSilent, CallRanOut) as exc:
        line = f"left a page of the whole listing of exits out of this pass: its store timed out or dropped: {exc}"
        print(line, file=sys.stderr)
        return None, [line]


def _mark_settled(worlds: "_WorldPass", names: list[str]) -> set[str]:
    """Mark the gone agents this pass found quiet with an exit, in every world still reachable; those marked in each."""
    marked = [worlds.run(world, lambda w: w.mark_exits_settled(names)) or set() for world in list(worlds.up)]
    return set(names).intersection(*marked)


def _all_quiet(worlds: "_WorldPass", seats: set[str]) -> bool:
    """No reachable world holds open mail at any of the seats, so the sweep has nothing left to move or settle."""
    addresses = sorted(seats)
    found = [worlds.run(world, lambda w: w.quiet(addresses)) for world in list(worlds.up)]
    return all(quiet is None or seats <= quiet for quiet in found)


def _master_mail_stamp(item: "Item", world: str) -> dict[str, str]:
    content = [item.id, item.sender, item.address, item.text, item.ref, item.fyi, item.task, item.created_at]
    return {"id": item.id, "world": world, "digest": hashlib.sha256(json.dumps(content).encode()).hexdigest()}


def master_mail_from_occupant(world: "InboxStore", item: "Item", history: list[dict[str, Any]]) -> bool:
    from scripts.hive import scope

    stamp = _master_mail_stamp(item, world.world)
    if any(entry.get("event") == "mail-moved" and entry.get("detail") == stamp for entry in history):
        return True
    held = next(
        (entry for entry in reversed(history) if "event" not in entry and entry["at"] <= item.created_at),
        None,
    )
    if held is None or not held["occupant"]:
        return False
    return scope.placement(world.redis, item.address.partition("@")[2], held["occupant"]) == world.world


def refuse_master_mail(world: "InboxStore", item: "Item", history: list[dict[str, Any]], by: str) -> bool:
    if (
        MASTER_SEAT.fullmatch(item.address)
        and world.world
        and world.home(item.sender) != world.world
        and not master_mail_from_occupant(world, item, history)
    ):
        world.withdraw(item.id, by, FOREIGN_SENDER)
        return True
    return False


def _move_seat_mail(inbox: "InboxStore", worlds: "_WorldPass", live: list) -> None:
    by_world = {world.world: world for world in worlds.up}
    moving = [agent for agent in live if MOVING_SEAT.fullmatch(agent.seat)]
    held = inbox.seats.occupants(agent.seat for agent in moving)
    seated = [agent for agent in moving if held[agent.seat].occupant == agent.name]
    homes = inbox.homes([agent.name for agent in seated])
    moves = [(agent, by_world[homes[agent.name]]) for agent in seated if homes[agent.name] in by_world]
    for world in list(worlds.up):
        candidates = [(agent, home) for agent, home in moves if world is not home and home in worlds.up]
        if candidates:
            worlds.run(world, lambda w: _move_world_mail(w, candidates))


def _move_world_mail(world: "InboxStore", candidates: list) -> None:
    quiet = world.quiet([agent.seat for agent, _ in candidates])
    masters = [agent.seat for agent, _ in candidates if MASTER_SEAT.fullmatch(agent.seat)]
    histories = world.seats.histories(masters) if masters else {}
    for agent, home in candidates:
        with _mail_calls(world, agent.seat, "_move_world_mail"):
            if agent.seat in quiet:
                continue
            where = f"hive {home.world}" if home.world else "the controller"
            history = histories.get(agent.seat, [])
            for item in world.open_items(agent.seat):
                master = MASTER_SEAT.fullmatch(agent.seat)
                with _left_when_moving(item.id):
                    if master and refuse_master_mail(world, item, history, BY):
                        continue
                    if master:
                        from scripts.inbox.store import now_ms

                        stamp = _master_mail_stamp(item, home.world)
                        if not any(
                            entry.get("event") == "mail-moved" and entry.get("detail") == stamp for entry in history
                        ):
                            world.seats.note(item.address, "mail-moved", stamp, now_ms())
                            history.append({"event": "mail-moved", "detail": stamp})
                    world.move_world(item.id, home, BY, f"moved to {where}, where {agent.name} runs {agent.seat}")


def _gone_exit(seat: str, state: str | None, outcome: dict) -> tuple[str, str]:
    """Where a gone agent's mail goes on and the exit text its senders read."""
    if state in ("done", "blocked"):
        return "", "finished its task and exited" if state == "done" else "blocked its task and exited"
    if outcome:
        return outcome["seat"], outcome["reason"]
    return seat, "exited"


class _WorldPass:
    """The inbox worlds a sweep pass still reaches; a world whose Redis times out or drops leaves the pass."""

    def __init__(self, worlds: list["InboxStore"]) -> None:
        self.up = list(worlds)
        self.skipped: list[str] = []
        self.mail = OpenMail()

    def run[T](self, world: "InboxStore", function: "Callable[[InboxStore], T]") -> T | None:
        from scripts.storage.errors import StoreGone, StoreSilent

        try:
            return function(world)
        except (StoreGone, StoreSilent) as exc:
            self.up.remove(world)
            where = f"hive {world.world}" if world.world else "the controller"
            self.skipped.append(f"skipped the inbox of {where} this pass: its Redis timed out or dropped: {exc}")
            print(self.skipped[-1], file=sys.stderr)
            return None


def _settle_world_seats(
    inbox: "InboxStore", slug: str, store: "RedisStore", seats: set[str], live: list, active: set
) -> None:
    """The open mail of every seat is read once for all steps, so a step may meet an item the one before it closed or
    moved, which each write checks on the item itself.
    """
    filled = {agent.seat for agent in live if agent.seat}
    opened = _sweep_part(inbox, slug, "seats.open_mail", lambda: inbox.open_items_of(sorted(seats | filled)))
    mail = {seat: items for seat, items in opened.items() if items}
    _sweep_part(
        inbox,
        slug,
        "seats.notices",
        lambda: _settle_seat_notices(inbox, {seat: items for seat, items in mail.items() if seat in seats}, active),
    )
    _sweep_part(inbox, slug, "seats.peer", lambda: _settle_peer_mail(inbox, slug, store, active, live, mail))
    empty = {seat: items for seat, items in mail.items() if seat not in filled}
    if empty and _sweep_part(inbox, slug, "seats.known_swarm", lambda: slug in store.slugs()):
        _sweep_part(inbox, slug, "seats.unfillable", lambda: _settle_unfillable(inbox, store, slug, empty))


def _settle_seat_notices(inbox: "InboxStore", mail: "dict[str, list[Item]]", active: set[str]) -> None:
    """Push stop and wait ended notices left on a seat: closed once the agent that got them has gone. Other mail a
    gone life took is settled by its exit record. mail is the open mail of each seat."""
    from scripts.gates import push_stop
    from scripts.swarm.waits import notice_task

    tasks = {item.id: notice_task(item) for items in mail.values() for item in items}
    notices: dict[str, list[Item]] = {}
    taken: dict[str, list[Item]] = {}
    for seat, items in mail.items():
        for item in items:
            if tasks[item.id] or push_stop.is_notice(item) or _life_notice_end(item, "", ""):
                notices.setdefault(seat, []).append(item)
            elif item.state != "pending":
                taken.setdefault(seat, []).append(item)
    _sweep_part(inbox, "*", "seats.left_behind", lambda: _settle_left_behind(inbox, taken, active))
    occupancies = inbox.seats.histories(list(notices))
    owned = [(seat, item, _owner(occupancies[seat], item)) for seat, items in notices.items() for item in items]
    outcomes = inbox.seats.exits(sorted({owner for _, _, owner in owned if owner} - active))
    for seat, item, owner in owned:
        task = tasks[item.id]
        if owner in active:
            continue
        if not owner:
            reason = UNKNOWN_OWNER
        elif task:
            reason = f"{owner} left its seat before picking task {task} back up"
        elif push_stop.is_notice(item):
            reason = push_stop.left(owner, "left its seat")
        else:
            reason = _life_notice_end(item, owner, outcomes[owner].get("reason", "left its seat"))
        with _left_when_moving(item.id):
            inbox.settle_at(seat, item.id, item.sender, reason)


def _settle_left_behind(inbox: "InboxStore", taken: "dict[str, list[Item]]", active: set[str]) -> None:
    """The mail of each seat that a gone life took and that its own exit left open."""
    takers = _takers(inbox, (item for items in taken.values() for item in items))
    gone = sorted(set(takers.values()) - active)
    outcomes = {taker: outcome for taker, outcome in inbox.seats.exits(gone).items() if outcome}
    names = inbox.names.entries(list(outcomes))
    left = {taker: outcome for taker, outcome in outcomes.items() if names[taker].get("type") != "master"}
    for seat, items in taken.items():
        for item in items:
            if outcome := left.get(takers[item.id]):
                with _left_when_moving(item.id):
                    _settle_taken(inbox, item, seat, takers[item.id], outcome["reason"], bool(outcome["seat"]))


def _settle_peer_mail(
    inbox: "InboxStore",
    slug: str,
    store: "RedisStore",
    active: set[str],
    agents: "list[AgentRecord]",
    mail: "dict[str, list[Item]]",
) -> None:
    """agents are the live ones as the sweep read them; the tasks of those whose seat holds mail are read again after
    that mail, since an agent may have moved on by now."""
    seats = {agent.name: agent.seat for agent in agents if agent.seat in mail and not SLAVE_SEAT.fullmatch(agent.seat)}
    old = [
        (seats[name], item)
        for name, task in store.execution_registry.current_tasks(slug, seats).items()
        if task is not None
        for item in mail[seats[name]]
        if not item.fyi and item.task and item.task != task
    ]
    takers = _takers(inbox, (item for _, item in old))
    for seat, item in old:
        owner = takers[item.id]
        if owner in active:
            continue
        exit_text = f"left its seat and task {item.task}"
        reason = f"cancelled: {owner or seat} {exit_text} before closing it"
        with _left_when_moving(item.id):
            _end_told(inbox, item, reason, _told(item, owner, exit_text), seat, owner or None)


def _settle_unfillable(inbox: "InboxStore", store: "RedisStore", slug: str, mail: "dict[str, list[Item]]") -> None:
    config = store.config(slug)
    closed = _slave_seats_closed(store, slug, [seat for seat in mail if SLAVE_SEAT.fullmatch(seat)])
    for seat, items in mail.items():
        why = closed[seat] if seat in closed else no_successor(seat, config)
        if not why:
            continue
        for item in items:
            reason = f"cancelled: {seat} can get no successor: {why}"
            text = (
                f"{seat} can get no successor: {why}, so your message {item.id}: "
                f"{item.text.splitlines()[0][:200]} is closed. "
                "Send it to whoever carries that work on if it still matters."
            )
            owed = "" if item.sender == BY else text
            with _left_when_moving(item.id):
                if not inbox.withdraw(item.id, BY, reason, seat, owed=owed):
                    continue
                _withdraw_escalations(inbox, item.id, seat)
                if owed:
                    _tell(inbox, item, owed)


def _withdraw_escalations(inbox: "InboxStore", item_id: str, seat: str) -> None:
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore
    from scripts.inbox.wake import raised_id

    worlds = [inbox] if scope.member() else InboxStore(inbox.redis).worlds()
    for entry in inbox.history(item_id):
        if raised := raised_id(entry):
            for world in worlds:
                if world.redis.exists(world.key("item", raised)):
                    reason = f"cancelled: message {item_id} is closed, {seat} can get no successor"
                    with _left_when_moving(raised):
                        world.withdraw(raised, BY, reason)


def no_successor(seat: str, config: "SwarmConfig | SimpleNamespace") -> str:
    found = LANE_SEAT.fullmatch(seat)
    if not found:
        return ""
    if config.state == "stopped":
        return "the swarm stopped"
    lane = found.group(1)
    cap = {"eng": config.max_eng, "ci": config.max_ci, "plan": config.max_plan, "review": config.max_review}[lane]
    return f"the {lane} lane cap is {cap}" if int(found.group(2)) > cap else ""


def _owner(occupancies: "list[dict[str, Any]]", item: "Item") -> str:
    """The agent the notice was sent to: the seat's occupant when it was sent, by the seat's history."""
    held = [entry["occupant"] for entry in occupancies if entry["at"] <= item.created_at]
    return (held[-1:] or [""])[0]


def _told(item, name, exit_text):
    gist = item.text.splitlines()[0][:200] if item.text else ""
    return (
        f"{name} {exit_text} before closing your message {item.id}: {gist}. "
        "It is closed; send it to whoever carries that work on if it still matters."
    )
