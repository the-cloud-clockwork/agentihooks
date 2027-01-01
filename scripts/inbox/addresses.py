from hooks.context.broadcast import get_active_sessions
from scripts.inbox.seats import is_seat, of_swarm
from scripts.inbox.store import Gone, InboxStore, now_ms

ENDED = frozenset({"dead", "closed", "superseded", "handed_off"})


def check_address(inbox: InboxStore, sender: str, address: str) -> None:
    resolved = inbox.seats.recipient(address)
    if resolved == "operator" or inbox.names.entry(resolved):
        return
    if is_seat(resolved) and inbox.seats.occupant(resolved).generation:
        return
    sessions = get_active_sessions(cleanup=True)
    live = {name for sid, row in sessions.items() for name in (sid, row.get("name", "")) if name}
    if resolved in live or remote_session(inbox, resolved):
        return
    seat = sender if is_seat(sender) else inbox.seats.seat_of(sender)
    slug = seat.split("@", 1)[1] if seat else inbox.names.slug_of(sender)
    valid = {"operator"}
    if slug:
        seats = inbox.seats.swarm_seats(slug)
        valid.update(seats)
        valid.update(held.occupant for held in inbox.seats.occupants(seats).values() if held.occupant)
        valid.update(name for name in live if of_swarm(name, slug, inbox.names))
    else:
        valid.update(live)
    raise Gone(f"unknown inbox address {address}; valid addresses: {', '.join(sorted(valid))}")


def remote_session(inbox: InboxStore, address: str) -> bool:
    from scripts.hive import headroom, hive_state, scope

    if not address or not scope.member():
        return False
    at = now_ms()
    for hive in hive_state.index(inbox.redis):
        reading = headroom.read(inbox.redis, hive, at) or {}
        if any(address in names for names in (*reading.get("sessions", {}).values(), reading.get("addresses", ()))):
            return True
    return False


def dispatcher_status(inbox: InboxStore, address: str) -> dict:
    from scripts.swarm.store import DISPATCH, FULL, RedisStore

    seat = address if is_seat(address) else inbox.seats.known_seat(address)
    if not seat.startswith("dispatcher@"):
        return {}
    slug = seat.removeprefix("dispatcher@")
    store = RedisStore(inbox.redis)
    owner = next((a.name for a in store.agents(slug) if a.lane == DISPATCH and a.state != "finished"), "")
    activation = "recorded consumer" if owner else "pending lifecycle checks"
    if raw := inbox.redis.hgetall(store.key(slug, "config")):
        if raw["state"] in ("stopping", "stopped") or (raw["state"] == "paused" and not owner):
            activation = raw["state"]
        elif raw.get("autonomy") != FULL:
            activation = "autonomy"
    return {"dispatch": {"owner": seat, "consumer": owner, "activation": activation}}


def resolves(inbox: InboxStore, address: str, live: set[str]) -> bool:
    address = inbox.names.resolve(address)
    if address == "operator" or address in live:
        return True
    if is_seat(address):
        return bool(inbox.seats.occupant(address).generation)
    entry = inbox.names.entry(address)
    if entry and not entry.get("retired_at"):
        return True
    seat = inbox.seats.known_seat(address)
    outcome = inbox.seats.exit_of(address)
    return bool(seat and (not outcome or outcome["seat"]))


def host_sessions() -> tuple[set[str], set[str]]:
    """The session ids and names this host's registry holds as alive, and those it holds only as ended."""
    alive: set[str] = set()
    ended: set[str] = set()
    for sid, row in get_active_sessions(cleanup=True, include_all=True).items():
        status = row.get("status", "alive")
        held = {name for name in (sid, row.get("name", "")) if name}
        if status == "alive":
            alive |= held
        elif status in ENDED:
            ended |= held
    return alive, ended - alive


def shared(inbox: InboxStore, address: str) -> bool:
    """Whether the shared store says who holds the address: a seat, a swarm name or a recorded one. Any other
    address is a session only its own host's registry knows."""
    return bool(
        "@" in address or inbox.names.slug_of(address) or inbox.names.entry(address) or inbox.seats.known_seat(address)
    )


def settle_unresolved(inbox: InboxStore, names: set[str], items: list, now_ms: int, window: int) -> list[str]:
    """Withdraw the items past the window whose recipient no longer resolves. A session the shared store does not
    know is withdrawn only on this host's own evidence that it ended, never because this host has not seen it."""
    live: set[str] | None = None
    ended: set[str] = set()
    actions: list[str] = []
    known: set[str] = set()
    resolved = inbox.names.resolve_many(list(dict.fromkeys(item.address for item in items)))
    for item in items:
        address = resolved[item.address]
        if now_ms - item.created_at < window:
            continue
        if live is None:
            alive, ended = host_sessions()
            live = names | alive
        if address in known:
            continue
        if resolves(inbox, address, live) or not (address in ended or shared(inbox, address)):
            known.add(address)
            continue
        if inbox.withdraw(item.id, "swarm", f"cancelled: recipient no longer resolves: {address}", item.address):
            actions.append(f"closed message {item.id}: recipient no longer resolves")
    return actions


def settle_ended(inbox: InboxStore, act: bool, now_ms: int, window: int) -> list[str]:
    """The pending items past the window of sessions this host's registry holds as ended, withdrawn when acting:
    the host that saw a session end settles its mail, since no other host holds that evidence."""
    _, ended = host_sessions()
    found: list[str] = []
    for world in inbox.worlds() if ended else []:
        for item in world.pending():
            if item.address not in ended or now_ms - item.created_at < window or shared(world, item.address):
                continue
            reason = f"cancelled: recipient no longer resolves: {item.address}"
            if not act or world.withdraw(item.id, "swarm", reason, item.address):
                found.append(item.id)
    return found
