"""A step for masters and slaves that a stop ends at its telling tells on the next pass, and tells once when it ends
well."""

from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import master_alarm, tick_master
from scripts.swarm.health import night_watch
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.tick import MASTER_DOWN
from scripts.swarm.tick_stop import Stopped
from scripts.swarm_v2 import master_fill, master_scale, masters, revive_requests, slave_seats
from scripts.swarm_v2.masters_channel import MastersChannel
from scripts.tick.steps import masters as master_steps
from tests.store_double import StoreDouble
from tests.swarm.test_tick import FakeRuntime, tasks

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT, SLAVE_FRONT = f"master@{SLUG}", f"slave@{SLUG}"
MASTER_NAME, SLAVE_NAME = "sw-master-1", "sw-slave-1"
ENGINEER, SECOND_ENGINEER = "engineer@a1b2c3-0001", "engineer@a1b2c3-0002"
BROKEN = "master spawn failed: no key"
CHAT, POSTS = "ledger chat", "masters channel"
BASE = 1 + 5 * 60_000
PROMOTED = {"since": 1, "forced_at": BASE, "failure": BROKEN, "promoted": ENGINEER}


@dataclass
class World:
    """One place that tells: its step at a time, the call that tells, what was heard so far and what must be heard."""

    step: Callable[[int], Any]
    teller: tuple[Any, str]
    heard: Callable[[], list[tuple[str, str]]]
    wanted: list[tuple[str, str]]
    every_ms: int = 1000

    def play(self, number: int) -> Any:
        return self.step(BASE + number * self.every_ms)


def _store(*agents: AgentRecord) -> tuple[RedisStore, FakeRuntime]:
    store, runtime = RedisStore(StoreDouble()), FakeRuntime()
    store.create(SwarmConfig(SLUG, "/repo", max_eng=20, max_ci=0))
    store.update(SLUG, state="running")
    for agent in agents:
        store.put_agent(SLUG, agent)
        store.seats.occupy(agent.seat, agent.name, at=1)
        runtime.live.add(agent.name)
    return store, runtime


def _engineer(name: str = ENGINEER, seat: str = f"eng-1@{SLUG}") -> AgentRecord:
    return AgentRecord(name, "eng", "t1", state="working", seat=seat)


def _master() -> AgentRecord:
    return AgentRecord(MASTER_NAME, MASTER, MASTER, state="working", seat=FRONT)


def _slave() -> AgentRecord:
    return AgentRecord(SLAVE_NAME, SLAVE, SLAVE, state="working", seat=SLAVE_FRONT)


def _mail(store: RedisStore, *addresses: str) -> list[tuple[str, str]]:
    inbox = InboxStore(store.redis)
    return [(address, item.text) for address in addresses for item in inbox.inbox(address)]


def _said(ledger: Any) -> list[tuple[str, str]]:
    return [(CHAT, text) for text in ledger.notes]


def master_down(patch: pytest.MonkeyPatch) -> World:
    store, runtime = _store()
    ledger = tasks()
    InboxStore(store.redis).send("operator", FRONT, "is anyone there")

    def step(now_ms: int) -> Any:
        return master_steps._master_down(SLUG, store.config(SLUG), store, ledger, runtime, now_ms)

    return World(step, (ledger, "notify"), lambda: _said(ledger), [(CHAT, MASTER_DOWN)])


def _outage(state: dict[str, Any], launched: list[str], *agents: AgentRecord) -> tuple[RedisStore, Any, Any]:
    store, runtime = _store(*agents)
    ledger = tasks()
    tick_master._save(store, SLUG, state)

    def step(now_ms: int) -> Any:
        return tick_master.run(SLUG, store, ledger, runtime, now_ms, lambda: launched, {})

    return store, ledger, step


def nobody_to_promote(patch: pytest.MonkeyPatch) -> World:
    _, ledger, step = _outage({"since": 1}, [BROKEN])
    return World(step, (ledger, "notify"), lambda: _said(ledger), [(CHAT, tick_master.NOBODY_NOTICE.format(minutes=5))])


def promotion(patch: pytest.MonkeyPatch) -> World:
    store, ledger, step = _outage({"since": 1}, [BROKEN], _engineer())
    prompt = tick_master.prompt(SLUG, _engineer(), BROKEN, 5, BROKEN)
    return World(
        step,
        (ledger, "notify"),
        lambda: _said(ledger) + _mail(store, ENGINEER),
        [(CHAT, tick_master.PROMOTED_NOTICE.format(minutes=5)), (ENGINEER, prompt)],
    )


def _handed_back(teller: str) -> World:
    store, ledger, step = _outage(PROMOTED, [], _engineer(), _master())
    return World(
        step,
        (ledger, "notify") if teller == "notify" else (InboxStore, "send"),
        lambda: _said(ledger) + _mail(store, ENGINEER),
        [
            (CHAT, tick_master.HANDED_BACK_NOTICE),
            (ENGINEER, tick_master.HAND_BACK.format(master=MASTER_NAME, task="t1")),
        ],
    )


def hand_back_notice(patch: pytest.MonkeyPatch) -> World:
    return _handed_back("notify")


def hand_back_item(patch: pytest.MonkeyPatch) -> World:
    return _handed_back("send")


def promotion_ended_by_a_stop(patch: pytest.MonkeyPatch) -> World:
    store, ledger, step = _outage(PROMOTED, [], _engineer())
    store.update(SLUG, state="stopping")
    return World(
        step,
        (InboxStore, "send"),
        lambda: _said(ledger) + _mail(store, ENGINEER),
        [(CHAT, tick_master.STOPPED_NOTICE), (ENGINEER, tick_master.STOPPED.format(task="t1"))],
    )


def master_is_back(patch: pytest.MonkeyPatch) -> World:
    second = _engineer(SECOND_ENGINEER, f"eng-2@{SLUG}")
    store, _, step = _outage({"since": 1}, [], _engineer(), second, _master())
    told = [ENGINEER, SECOND_ENGINEER]
    master_alarm._save(store, SLUG, {"error": BROKEN, "at": 1, "told": told})
    back = master_alarm.BACK.format(slug=SLUG)
    return World(step, (InboxStore, "send"), lambda: _mail(store, *told), [(name, back) for name in told])


def master_count(patch: pytest.MonkeyPatch) -> World:
    store, runtime = _store(_master(), *(_engineer(f"sw-eng-{n}", f"eng-{n}@{SLUG}") for n in range(10)))
    master_scale.set_rule(store.redis, SLUG, "5")
    patch.setattr(master_fill, "run", lambda *_given: [])

    def step(now_ms: int) -> Any:
        return master_scale.run(SLUG, store.config(SLUG), store, runtime, {}, now_ms)

    def heard() -> list[tuple[str, str]]:
        return [(POSTS, post.text) for post in MastersChannel(store.redis)._posts(SLUG, 0)]

    return World(step, (MastersChannel, "announce"), heard, [(POSTS, master_scale.announcement(SLUG, 2, 10, {}))])


def _slave_pass(patch: pytest.MonkeyPatch, *agents: AgentRecord) -> tuple[RedisStore, FakeRuntime, Any]:
    from scripts.swarm import seat_crons

    store, runtime = _store(*agents)
    patch.setattr(seat_crons, "on_slave_retired", lambda *_given: None)
    patch.setattr(slave_seats, "_paired", lambda *_given: {})

    def step(now_ms: int) -> Any:
        return slave_seats.run(SLUG, store.config(SLUG), store, runtime, {}, now_ms, SimpleNamespace())

    return store, runtime, step


def slave_wake(patch: pytest.MonkeyPatch) -> World:
    store, _, step = _slave_pass(patch, _slave())
    wake = slave_seats.WAKE_ITEM.format(master=FRONT, slug=SLUG)
    return World(step, (InboxStore, "send"), lambda: _mail(store, SLAVE_FRONT), [(SLAVE_FRONT, wake)])


def slave_wake_closed(patch: pytest.MonkeyPatch) -> World:
    store, runtime, step = _slave_pass(patch, _slave())
    step(BASE)
    store.put_agent(SLUG, _master())
    store.seats.occupy(FRONT, MASTER_NAME, at=1)
    runtime.live.add(MASTER_NAME)

    def heard() -> list[tuple[str, str]]:
        return [(SLAVE_FRONT, item.state) for item in InboxStore(store.redis).inbox(SLAVE_FRONT)]

    return World(step, (InboxStore, "settle"), heard, [(SLAVE_FRONT, "done")])


def _respawning(patch: pytest.MonkeyPatch, store: RedisStore, runtime: FakeRuntime) -> list[tuple[str, str]]:
    respawned: list[tuple[str, str]] = []

    def respawn_seat(*given: Any) -> list[str]:
        respawned.append((given[3], "respawned"))
        store.put_agent(SLUG, _master())
        store.seats.occupy(FRONT, MASTER_NAME, at=1)
        runtime.live.add(MASTER_NAME)
        return [f"spawned master {MASTER_NAME}"]

    patch.setattr(master_steps, "respawn_seat", respawn_seat)
    return respawned


def asked_revive(patch: pytest.MonkeyPatch) -> World:
    store, runtime, step = _slave_pass(patch)
    respawned = _respawning(patch, store, runtime)
    revive_requests.ask(store, SLUG, FRONT, BASE)
    return World(
        step,
        (master_steps, "respawn_seat"),
        lambda: list(respawned),
        [("master", "respawned")],
        night_watch.REVIVE_GAP_MS,
    )


CHATS = [master_down, nobody_to_promote, promotion, hand_back_notice]
WORLDS = [
    *CHATS,
    hand_back_item,
    promotion_ended_by_a_stop,
    master_is_back,
    master_count,
    slave_wake,
    slave_wake_closed,
    asked_revive,
]


def _broken_once(patch: pytest.MonkeyPatch, world: World, error: BaseException, told: bool) -> None:
    """The next telling of ``world`` raises ``error``, after it was ``told`` or in its place."""
    owner, name = world.teller
    tell, left = getattr(owner, name), [error]

    def call(*args: Any, **kwargs: Any) -> Any:
        if not left:
            return tell(*args, **kwargs)
        if told:
            tell(*args, **kwargs)
        raise left.pop()

    patch.setattr(owner, name, call)


@pytest.mark.feature("told-before-marked")
@pytest.mark.parametrize("told", [False, True], ids=["stopped before it told", "stopped before it marked"])
@pytest.mark.parametrize("build", WORLDS)
def test_a_step_stopped_at_its_telling_tells_on_the_next_pass(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[pytest.MonkeyPatch], World], told: bool
) -> None:
    world = build(monkeypatch)
    _broken_once(monkeypatch, world, Stopped(), told)
    with pytest.raises(Stopped):
        world.play(1)
    world.play(2)
    heard = world.heard()
    assert set(world.wanted) <= set(heard)
    world.play(3)
    assert world.heard() == heard


@pytest.mark.feature("told-before-marked")
@pytest.mark.parametrize("build", WORLDS)
def test_a_step_that_ends_well_tells_once(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[pytest.MonkeyPatch], World]
) -> None:
    world = build(monkeypatch)
    for number in (1, 2, 3):
        world.play(number)
    heard = world.heard()
    assert [heard.count(one) for one in world.wanted] == [1] * len(world.wanted)


@pytest.mark.feature("told-before-marked")
@pytest.mark.parametrize("build", CHATS)
def test_a_notice_the_ledger_did_not_take_ends_no_step_and_is_told_on_the_next_pass(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[pytest.MonkeyPatch], World]
) -> None:
    world = build(monkeypatch)
    _broken_once(monkeypatch, world, SwarmError("connection reset"), told=False)
    assert any("connection reset" in action for action in world.play(1))
    world.play(2)
    heard = world.heard()
    assert [heard.count(one) for one in world.wanted] == [1] * len(world.wanted)


@pytest.mark.feature("told-before-marked")
def test_a_wake_the_inbox_refuses_keeps_the_down_episode(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox.store import InboxError

    store, _, step = _slave_pass(monkeypatch, _slave())
    monkeypatch.setattr(InboxStore, "send", lambda *_given, **_named: (_ for _ in ()).throw(InboxError("no room")))
    assert any("no room" in action for action in step(BASE))
    assert slave_seats.down_records(store, SLUG)[FRONT]["since_ms"] == BASE
    assert [agent.name for agent in store.agents(SLUG)] == [SLAVE_NAME]


@pytest.mark.feature("told-before-marked")
def test_a_refused_close_of_the_wake_item_is_closed_on_the_next_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox.store import InboxError

    world = slave_wake_closed(monkeypatch)
    _broken_once(monkeypatch, world, InboxError("no room"), told=False)
    assert any("no room" in action for action in world.play(1))
    assert world.play(2) == [slave_seats.MASTER_BACK.format(master=FRONT)]
    assert world.heard() == world.wanted


@pytest.mark.feature("told-before-marked")
@pytest.mark.parametrize("ends", ["a master binds", "the swarm stops"])
@pytest.mark.parametrize("promoted", [False, True])
def test_a_notice_still_owed_goes_out_when_the_outage_ends(promoted: bool, ends: str) -> None:
    owed = tick_master.PROMOTED_NOTICE if promoted else tick_master.NOBODY_NOTICE
    state = PROMOTED if promoted else {"since": 1, "forced_at": BASE, "failure": BROKEN, "nobody_told": True}
    held = [_master()] if ends == "a master binds" else []
    store, ledger, step = _outage({**state, tick_master.OWED: owed.format(minutes=5)}, [], _engineer(), *held)
    if not held:
        store.update(SLUG, state="stopping")
    step(BASE + 1)
    step(BASE + 2)
    after = tick_master.HANDED_BACK_NOTICE if held else tick_master.STOPPED_NOTICE
    assert ledger.notes == [f"{owed.format(minutes=5)} {after if promoted else tick_master.OVER}"]
    assert tick_master.read(store, SLUG) == {}


@pytest.mark.feature("told-before-marked")
def test_a_revive_asked_again_while_it_is_served_waits_for_the_next_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, step = _slave_pass(monkeypatch)
    again = BASE + 1

    def respawn_seat(*_given: Any) -> list[str]:
        revive_requests.ask(store, SLUG, FRONT, again)
        return ["started"]

    monkeypatch.setattr(master_steps, "respawn_seat", respawn_seat)
    revive_requests.ask(store, SLUG, FRONT, BASE)
    step(again)
    client: Any = store.redis
    assert client.hgetall(store.key(SLUG, revive_requests.KEY)) == {FRONT: str(again)}


@pytest.mark.feature("told-before-marked")
def test_an_owed_post_names_the_count_and_the_owners_of_now(monkeypatch: pytest.MonkeyPatch) -> None:
    world = master_count(monkeypatch)
    _broken_once(monkeypatch, world, Stopped(), told=False)
    with pytest.raises(Stopped):
        world.play(1)
    actions = world.play(2)
    assert actions == ["posted the owed notice of 2 master seats"]
    assert masters.seats(SLUG, 2)[1] in world.heard()[0][1]
