"""The master inbox pool of a swarm with two or more live masters: items for the front door seat wait here in arrival
order, and each is claimed by exactly one live master, in round robin seat order. Operator items never enter it."""

from typing import Any, cast

from scripts.inbox import intent
from scripts.inbox.seats import is_seat, master_of, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.inbox.store import POOL_HOLDER, POOL_SKIP
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import MASTER, AgentRecord, RedisStore
from scripts.swarm_v2 import masters, stand_in

PREFIX = f"{ROOT}:inbox:pool"
POOLS = f"{PREFIX}s"
OPERATOR = "operator"
CLAIMER = "inbox"
CLAIM_ATTEMPTS = 3
STARTING = "starting"
DROPPED = object()


def slug_of(address: str) -> str:
    """The swarm whose front door master seat address is, '' for any other address."""
    seat, _, slug = address.partition("@")
    return slug if is_seat(address) and seat == MASTER else ""


def number(address: str) -> int:
    seat = address.partition("@")[0]
    return 1 if seat == MASTER else int(seat.removeprefix(f"{MASTER}-"))


def unlaunched(agent: AgentRecord) -> bool:
    """A master record still starting with no pane and no launch time: its launch never placed a session."""
    return agent.state == STARTING and not agent.pane_id and not agent.launched_at


def live_masters(redis, slug: str, agents: list | None = None) -> list[str]:
    records: list[AgentRecord] = RedisStore(redis).agents(slug) if agents is None else agents
    absent = {agent.name for agent in records if agent.input_prompt or unlaunched(agent)}
    return [seat for seat, name in masters.held(redis, slug, records).items() if is_seat(seat) and name not in absent]


def turn(live: list[str], last: str, skip: str | None) -> str:
    """The live master after last in seat order, passing over skip while another master is live."""
    choices = [seat for seat in live if seat != skip] or live
    later = [seat for seat in choices if last and number(seat) > number(last)]
    return (later or choices)[0]


def _keeps_master_sender(sender: str, *, scheduler_cron: bool) -> bool:
    from scripts.swarm import seat_crons

    role = sender.partition("@")[0].partition("-")[0]
    return (
        role == "slave"
        or (role == "master" and not scheduler_cron)
        or (scheduler_cron and sender == seat_crons.SAFETY_OWNER)
    )


class MasterPool:
    def __init__(self, inbox) -> None:
        self.inbox = inbox
        self.redis = inbox.redis

    def key(self, slug: str, *parts: str) -> str:
        return self.inbox.key("pool", slug, *parts)

    def masters_for(self, sender: str, address: str) -> list[str]:
        """The live masters an item from sender to address is pooled across; empty sends it as before, as it does when
        a live master's inbox sits in another hive member's keys, and while another master stands in for the front
        door, whose seat then gets only notes for itself."""
        slug = slug_of(address)
        if not slug or sender == OPERATOR or stand_in.current(self.redis, slug).state:
            return []
        live = live_masters(self.redis, slug)
        if any(self.inbox.home(seat) != self.inbox.world for seat in live):
            return []
        return live if len(live) > 1 or (live and address not in live) else []

    def rerouted(self, requested: str, address: str) -> tuple[str, str]:
        """An item for an empty backend master seat is sent to the front door seat instead, so the pool hands it to a
        live master; every other address is kept."""
        if not (is_seat(address) and address.startswith(f"{MASTER}-")):
            return requested, address
        door = master_of(address)
        if not self.empty(slug_of(door), address):
            return requested, address
        return door, door

    def empty(self, slug: str, address: str) -> bool:
        """No master is in the seat: the seat was retired, its registry occupant has finished, retired, been asked to
        retire, left it or never launched, or it has none and no live master record names the seat."""
        redis = cast(Any, self.redis)
        seats = cast(Any, self.inbox).seats
        if address in masters.MasterSeats(redis).retired(slug):
            return True
        from scripts.swarm import master_retire

        store = RedisStore(redis)
        agents: list[AgentRecord] = cast(Any, store).agents(slug)
        gone = {agent.name for agent in agents if agent.state in masters.GONE or unlaunched(agent)}
        occupant: str = seats.occupant(address).occupant
        if occupant:
            asked = bool(master_retire.reason(store, slug, occupant))
            return occupant in gone or seats.left(occupant, address) or asked
        named = [a.name for a in agents if a.lane == MASTER and a.seat == address and a.name not in gone]
        return all(master_retire.reason(store, slug, name) for name in named)

    def stage_add(self, pipe, item) -> None:
        """pipe is in MULTI; the score is the item's place in its front door's arrival order."""
        slug = slug_of(item.address)
        pipe.zadd(self.key(slug), {item.id: item.sequence})
        pipe.sadd(self.inbox.key("pools"), slug)

    def stage_remove(self, pipe, item) -> None:
        if slug := slug_of(item.address):
            pipe.zrem(self.key(slug), item.id)

    def holds(self, pipe, item) -> bool:
        slug = slug_of(item.address)
        if not slug:
            return False
        pipe.watch(self.key(slug))
        return pipe.zscore(self.key(slug), item.id) is not None

    def waiting(self, pipe, address: str) -> set[str]:
        """The ids waiting in the pool of the front door seat address; empty for any other address."""
        slug = slug_of(address)
        if not slug:
            return set()
        pipe.watch(self.key(slug))
        return set(pipe.zrange(self.key(slug), 0, -1))

    def takes_back(self, holder: str | None) -> bool:
        """An unconfirmed item returns to the pool while another master is live or its holder is gone."""
        if not holder:
            return False
        live = live_masters(self.redis, slug_of(master_of(holder)))
        return len(live) > 1 or holder not in live

    def reclaimable(self, pipe, holder: str) -> bool:
        self.inbox.seats.watch(pipe, holder)
        return holder not in live_masters(self.redis, slug_of(master_of(holder)))

    def keys_of(self, address: str) -> list[str]:
        slug = slug_of(address)
        keys = (self.key(slug), self.key(slug, "last"), self.key(slug, "holders"))
        return [key for key in keys if slug and self.redis.exists(key)]

    def distribute_all(self) -> list:
        return [item for slug in sorted(self.redis.smembers(self.inbox.key("pools"))) for item in self.distribute(slug)]

    def unclaimed(self) -> bool:
        """Whether an item waits in any pool, which a master that comes live later has to be given."""
        return any(self.redis.zcard(self.key(slug)) for slug in self.redis.smembers(self.inbox.key("pools")))

    def distribute(self, slug: str) -> list:
        """Hand the items waiting when the pass began, oldest first, to the next live master; stop early when another
        process is claiming from the pool, since that process carries on. A later item waits for its own sender's
        pass or the next redelivery."""
        live = live_masters(self.redis, slug)
        self._reclaim(slug, live)
        routed = self._routes(slug, live)
        claimed = []
        for _ in range(self.redis.zcard(self.key(slug)) + 1):
            item = self._claim_next(slug, live, routed)
            if item is None:
                break
            if item is not DROPPED:
                claimed.append(item)
        return claimed

    def _reclaim(self, slug, live):
        """Unsettled items a master that is gone claimed go back to the pool."""
        for seat in sorted(self.redis.smembers(self.key(slug, "holders")) - set(live)):
            retry = False
            for item in self.inbox.open_items(seat):
                moved = self.inbox.return_to_pool(item.id, seat)
                if moved is None and self.redis.hget(self.inbox.key("item", item.id), POOL_HOLDER) == seat:
                    retry = True
            if not retry:
                self.redis.srem(self.key(slug, "holders"), seat)

    def _routes(self, slug, live):
        """None with intent grouping off; else the matched master per waiting item, None leaving it to round robin."""
        if not intent.enabled():
            return None
        items = self.inbox.listed_in(self.key(slug), [item_id for item_id, _ in self.redis.zscan_iter(self.key(slug))])
        return intent.routes(self, slug, items, live)

    def _claim_next(self, slug: str, live: list[str], routed: dict[str, str | None] | None) -> "object | None":
        from scripts.storage.errors import Changed

        for _ in range(CLAIM_ATTEMPTS):
            try:
                return self._try_claim(slug, live, routed)
            except Changed:
                continue
        return None

    def _try_claim(self, slug: str, live: list[str], routed: dict[str, str | None] | None) -> "object | None":
        from scripts.swarm_v2 import slave_seats

        pool, last = self.key(slug), self.key(slug, "last")
        with self.redis.pipeline() as pipe:
            pipe.watch(pool, last)
            head = pipe.zrange(pool, 0, 0)
            if not head:
                if not pipe.exists(self.key(slug, "holders")):
                    pipe.multi()
                    pipe.srem(self.inbox.key("pools"), slug)
                    pipe.execute()
                return None
            if not live and slug:
                return None
            item_key = self.inbox.key("item", head[0])
            pipe.watch(item_key)
            if pipe.hget(item_key, "state") != "pending":
                pipe.multi()
                pipe.zrem(pool, head[0])
                pipe.execute()
                return DROPPED
            item = self.inbox.get(head[0])
            if not slug:
                pipe.multi()
                pipe.zrem(pool, item.id)
                self.inbox.stage_pending(pipe, item, item.address)
                pipe.execute()
                return item
            skip = pipe.hget(item_key, POOL_SKIP)
            seat = (routed or {}).get(item.id)
            if seat not in live or seat == skip:
                seat = turn(live, pipe.get(last) or "", skip)
            slave_bare = slave_seats.slave_of(seat.partition("@")[0])  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportOptionalMemberAccess]
            slave_address = seat_address(slug, slave_bare) if slave_bare else ""  # pyright: ignore[reportUnknownArgumentType]
            delivered = seat  # pyright: ignore[reportUnknownVariableType]
            if (
                slave_address
                and pipe.hget(self.inbox.seats.key(slave_address), "occupant")
                and not item.ref.startswith("inbox-escalation:")
                and not _keeps_master_sender(item.sender, scheduler_cron=item.scheduler_cron)
            ):
                delivered = slave_address
            pipe.multi()
            pipe.zrem(pool, item.id)
            pipe.set(last, seat)
            pipe.sadd(self.key(slug, "holders"), seat)
            if routed is not None:
                intent.remember(pipe, self, slug, seat, item)
            moved = self.inbox.stage_claim(pipe, item, delivered, CLAIMER)
            pipe.execute()
            return moved
