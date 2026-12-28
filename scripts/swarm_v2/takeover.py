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
PASSED = (
    "{seat} acts as front door of swarm {slug} since {at}, no longer you. Leave the front door's duties to it: its "
    "crons, the progress email, page chat and the answers to the operator's items."
)
GONE, EMPTY = "whose hive is gone", "whose seat stood empty past the grace"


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
    if not fronts:
        empty = stand_in.front_empty(store, config, runtime.live_names(), now_ms)
        if empty is None or not empty.due:
            return Switch([])
        to = stand_in.candidate(store, config, now_ms)
        if to is None:
            return Switch([])
        if not stand_in.open_record(
            store.redis, slug, record.epoch, to, stand_in.home(store, config), "empty seat", now_ms
        ):
            return Switch([])
        stand_in.take_mail(store, slug)
        return Switch([f"{to.seat} acts as front door: empty seat", *_tell(slug, store)])
    if host(fronts[0][0]) != stand_in.home(store, config):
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
    """Keep the front door's record while a stand in acts. One whose own hive is lost, or whose seat stood empty past the
    grace, hands the duties to the next candidate. With none left for a lost hive the record closes and the front door is
    failed over; an empty seat on a hive that beats then waits for its own successor."""
    record = stand_in.current(store.redis, slug)
    fronts = frozenset(master.name for master, _ in lost if _leads(slug, master))
    if not record.state:
        return Switch([], fronts)
    acting = [master for master, _ in lost if master.seat == record.seat]
    both, why = fronts | {master.name for master in acting}, GONE
    if acting or _left_silent(slug, config, store, record, now_ms):
        if any(_talks(slug, config, store, master, now_ms) for master in acting):
            return Switch([], both)
        to = stand_in.candidate(store, config, now_ms)
    else:
        to, why = _after_empty(slug, config, store, record, runtime, now_ms), EMPTY
        if to is None:
            return Switch(_tell(slug, store), fronts)
    if to:
        if not stand_in.pass_on(store.redis, slug, record.epoch, to, now_ms):
            return Switch([], both)
        stand_in.take_mail(store, slug)
        return Switch([f"{to.seat} acts as front door after {record.seat}, {why}", *_tell(slug, store)], fronts)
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


def _after_empty(
    slug: str, config: SwarmConfig, store: RedisStore, record: stand_in.StandIn, runtime: Any, now_ms: int
) -> stand_in.Candidate | None:
    """Who takes over from an acting seat that had no working master for longer than the grace; None while one works or
    may still come up there, while the front door is back at home, and when no other master is live."""
    if not _stood_empty(slug, config, store, record, runtime, now_ms):
        return None
    if stand_in.front_is_back(store, slug, record, runtime, now_ms):
        return None
    return stand_in.candidate(store, config, now_ms, record.seat)


def _stood_empty(
    slug: str, config: SwarmConfig, store: RedisStore, record: stand_in.StandIn, runtime: Any, now_ms: int
) -> bool:
    """Whether the acting seat had no working master for longer than the grace. A master works once its hooks reported,
    or past its launch deadline once its hive reports it. Until that deadline a launch holds the seat, but only one that
    began inside the grace, so launches that die one after another do not."""
    from scripts.swarm import master_start, operator_grace

    seated = [agent for agent in store.agents(slug) if agent.seat == record.seat and agent.lane == MASTER]
    left = [agent for agent in seated if agent.state == FINISHED]
    launches = [(agent, agent.launched_at or agent.started_at) for agent in seated if agent.state != FINISHED]
    starting = [at for agent, at in launches if now_ms - at < master_start.deadline_ms(agent)]
    works = any(
        master_start.beat_at(store, slug, agent) >= at or (at not in starting and stand_in.runs(store, agent, now_ms))
        for agent, at in launches
    )
    live = runtime.live_names() if left and not works else set[str]()
    if works or any(operator_grace.sits(store, slug, agent, agent.name in live, now_ms) for agent in left):
        stand_in.seat_works(store.redis, slug)
        return False
    ends = stand_in.empty_since(store.redis, slug, record, now_ms) + config.master_move_grace * 1000
    return now_ms > ends and not any(at <= ends for at in starting)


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
    """Tell the acting master its duties once, by an id fixed by the first of the epochs it acts in without a break. The
    next master in the seat that acted before it is told once that they went on, so it does not follow the older note;
    while that seat is empty its mail would reach the front door."""
    from scripts.inbox.outbox import stable_id
    from scripts.inbox.store import DuplicateItem, InboxStore

    record, run, before = stand_in.current(store.redis, slug), dict[str, Any](), ""
    front = seat_address(slug, MASTER)
    for line in reversed(stand_in.history(store.redis, slug)):
        if line["seat"] != record.seat:
            before = line["seat"]
            break
        run = line
    if record.state != stand_in.ACTING or not run:
        return []
    at = datetime.fromtimestamp(run["at"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    epoch, told, inbox = str(run["epoch"]), list[str](), InboxStore(store.redis, keep_seat=True)
    ref = f"{stand_in.NOTE}{epoch}"
    with suppress(DuplicateItem):
        text = TAKEN.format(slug=slug, at=at, reason=record.reason, front=front)
        if record.reason == "empty seat":
            text = (
                "First repair the front door: inspect why the launch reported no hook and its startup failure "
                "evidence; start it on the next slot that holds a login, never again on one whose login has "
                "run out. Then " + text[0].lower() + text[1:]
            )
        inbox.send(stand_in.TAKER, record.seat, text, ref=ref, item_id=stable_id("stand-in", slug, epoch, record.seat))
        told.append(f"told {record.seat} that it acts as front door")
    if before in ("", front) or inbox.pool.empty(slug, before):
        return told
    with suppress(DuplicateItem):
        text = PASSED.format(seat=record.seat, slug=slug, at=at)
        item_id = stable_id("stand-in-passed", slug, epoch, before)
        inbox.send(stand_in.TAKER, before, text, ref=ref, fyi=True, item_id=item_id)
        told.append(f"told {before} that {record.seat} acts as front door")
    return told
