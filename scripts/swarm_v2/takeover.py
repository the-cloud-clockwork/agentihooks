"""The switch of the stand in: when the home hive of the front door is gone, the lowest live master on another hive takes
its duties from its own seat, with no fence and no launch. Every step is decided from the stand in record, so a pass that
was cut goes on in the next one."""

from contextlib import suppress
from datetime import datetime, timezone
from typing import Any, NamedTuple

from scripts.hive import registry
from scripts.hive.join_report import host
from scripts.inbox.seats import seat_address
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters, stand_in

STARTING, FINISHED = "starting", "finished"
SILENT = "hive {hive} has been silent for {seconds} seconds"
TAKEN = (
    "You act as front door of swarm {slug} since {at}, because {reason}. Until {front} is back you do its duties from "
    "your own seat: its crons, the progress email, page chat and the answers to the operator's items. Its open items "
    "are in your inbox. Write to the operator only in answer to him. An item tells you when the duties go back."
)


class Switch(NamedTuple):
    """What a pass did, and the masters that keep their record in it."""

    said: list[str]
    held: frozenset[str] = frozenset()


def settle(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    lost: list[tuple[AgentRecord, int]],
    runtime: Any,
    now_ms: int,
) -> Switch:
    """Open, pass on or close the record for the masters whose hives are lost, before any of them is failed over."""
    record = stand_in.current(store.redis, slug)
    fronts = [(master, age) for master, age in lost if _leads(slug, master)]
    held = frozenset(master.name for master, _ in fronts)
    if record.state:
        return _go_on(slug, config, store, lost, runtime, now_ms)
    if not fronts or host(fronts[0][0]) != stand_in.home(store, config):
        return Switch([])
    [(front, age)] = fronts
    to = stand_in.candidate(store, config, now_ms)
    if to is None:
        if _starting(slug, store, host(front), now_ms):
            return Switch([], held)
        if stand_in.history(store.redis, slug):
            stand_in.return_mail(store, slug)
        return Switch([])
    if stand_in.leased_by(store.redis, slug) or _talks(slug, config, store, front, now_ms):
        return Switch([], held)
    reason = SILENT.format(hive=host(front), seconds=age // 1000)
    if not stand_in.open_record(store.redis, slug, record.epoch, to, host(front), reason, now_ms):
        return Switch([], held)
    stand_in.take_mail(store, slug)
    return Switch([f"{to.seat} acts as front door: {reason}", *_tell(slug, store)], held)


def stands_ready(store: RedisStore, slug: str, master: AgentRecord, now_ms: int) -> bool:
    """Whether another master takes the duties once the home hive of this front door master falls silent."""
    if not _leads(slug, master):
        return False
    away = [a for a in store.agents(slug) if a.lane == MASTER and a.name != master.name and host(a) != host(master)]
    if not away:
        return False
    config = store.config(slug)
    return host(master) == stand_in.home(store, config) and stand_in.candidate(store, config, now_ms) is not None


def _go_on(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    lost: list[tuple[AgentRecord, int]],
    runtime: Any,
    now_ms: int,
) -> Switch:
    """Keep the front door's record while a stand in acts. One whose own hive is lost hands the duties to the next
    candidate; with none left the record closes and the front door is failed over."""
    record = stand_in.current(store.redis, slug)
    fronts = frozenset(master.name for master, _ in lost if _leads(slug, master))
    if not record.state:
        return Switch([], fronts)
    acting = [master for master, _ in lost if master.seat == record.seat]
    if not acting and not _left_silent(slug, config, store, record, now_ms):
        return Switch(_tell(slug, store), fronts)
    both = fronts | {master.name for master in acting}
    if any(_talks(slug, config, store, master, now_ms) for master in acting):
        return Switch([], both)
    if to := stand_in.candidate(store, config, now_ms):
        if not stand_in.pass_on(store.redis, slug, record.epoch, to, now_ms):
            return Switch([], both)
        stand_in.take_mail(store, slug)
        return Switch(
            [f"{to.seat} acts as front door after {record.seat}, whose hive is gone", *_tell(slug, store)], fronts
        )
    if _starting(slug, store, record.home, now_ms):
        return Switch([], both)
    if not fronts and silent_ms(store, config, record.home, now_ms):
        from scripts.swarm import master_move

        master_move.supersede(store, slug, runtime.live_names(), now_ms)
    if not stand_in.close_record(store.redis, slug, record.epoch, now_ms):
        return Switch([], both)
    stand_in.return_mail(store, slug)
    return Switch([f"no master is left to stand in after {record.seat}, so the stand in ends"])


def _leads(slug: str, agent: AgentRecord) -> bool:
    return masters.is_lead(slug, agent)  # pyright: ignore[reportUnknownMemberType]


def silent_ms(store: RedisStore, config: SwarmConfig, hive: str, now_ms: int) -> int:
    """Milliseconds the hive has been silent past the grace, 0 while it beats or never beat."""
    record = registry.show(store.redis, hive) if hive else None
    beat: int = record["heartbeat_at"] if record else 0
    age = now_ms - beat
    return age if beat and age > config.master_move_grace * 1000 else 0


def _left_silent(slug: str, config: SwarmConfig, store: RedisStore, record: stand_in.StandIn, now_ms: int) -> bool:
    """Whether nobody holds the acting seat and the hive its last master ran on is silent. A seat that changes its
    session on a hive that beats keeps the duties."""
    if any(a.seat == record.seat and a.lane == MASTER and a.state != FINISHED for a in store.agents(slug)):
        return False
    last = store.execution_occupants(slug).get(record.seat)
    return silent_ms(store, config, host(last) if last else record.hive, now_ms) > 0


def _talks(slug: str, config: SwarmConfig, store: RedisStore, master: AgentRecord, now_ms: int) -> bool:
    """Whether the operator talks to a master whose own hooks still reach the store, though its hive does not."""
    from scripts.swarm import master_start, operator_grace

    fresh = now_ms - master_start.beat_at(store, slug, master) <= config.master_move_grace * 1000
    return fresh and operator_grace.held(store.redis, slug, master.name, now_ms)


def _starting(slug: str, store: RedisStore, away: str, now_ms: int) -> bool:
    """Whether a numbered master is on its way up on another beating hive than ``away``."""
    from scripts.swarm import master_start

    return any(
        agent.lane == MASTER
        and agent.state == STARTING
        and not _leads(slug, agent)
        and host(agent) != away
        and now_ms - (agent.launched_at or agent.started_at) < master_start.deadline_ms(agent)
        and _beats(store, host(agent), now_ms)
        for agent in store.agents(slug)
    )


def _beats(store: RedisStore, hive: str, now_ms: int) -> bool:
    record = registry.show(store.redis, hive) if hive else None
    return record is not None and registry.live(record, now_ms)


def _tell(slug: str, store: RedisStore) -> list[str]:
    """Tell the acting master its duties once, by an id fixed by the first of the epochs it acts in without a break."""
    from scripts.inbox.outbox import stable_id
    from scripts.inbox.store import DuplicateItem, InboxStore

    record, run = stand_in.current(store.redis, slug), dict[str, Any]()
    for line in reversed(stand_in.history(store.redis, slug)):
        if line["seat"] != record.seat:
            break
        run = line
    if record.state != stand_in.ACTING or not run:
        return []
    at = datetime.fromtimestamp(run["at"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    text = TAKEN.format(slug=slug, at=at, reason=record.reason, front=seat_address(slug, MASTER))
    item_id = stable_id("stand-in", slug, str(run["epoch"]), record.seat)
    with suppress(DuplicateItem):
        InboxStore(store.redis, keep_seat=True).send(
            stand_in.TAKER, record.seat, text, ref=f"{stand_in.NOTE}{run['epoch']}", item_id=item_id
        )
        return [f"told {record.seat} that it acts as front door"]
    return []
