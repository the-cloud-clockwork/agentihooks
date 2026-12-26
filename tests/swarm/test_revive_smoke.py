"""The live run of a dead master brought back by its slave: how it judges each stage, what it reads of the store and
which processes it ends. No session, herdr, hive daemon or store server runs here."""

import json
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import hand_start_smoke as cut
from scripts.swarm import revive_smoke as revive
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
LAUNCH_CHECKED = True
ITEM, EPOCH_MS, NEVER = "wake-1", 1_000_000, 10.0**9
SEATED, JUDGED, WHOLE, CLOSES = 60.0, 40.0, 60.0, 80.0
LAUNCHED = 100.0
NEVER_LAUNCHED = "the launch of the master never ends"
BARE = "the first master holds no hive and no execution"
UNSEATED = ("no slave comes", NEVER_LAUNCHED, BARE)
GRACE_MS = 120_000
LATE_MS = {
    "the tick revives it": 125_000,
    "the late master stays starting": 125_000,
    "the start is at the two minutes": GRACE_MS,
    "the start is one millisecond inside": GRACE_MS - 1,
    "the master started before the wake": -5_000,
}
TICK_DID_IT = "so the tick revived the seat itself"
DEAD: dict[str, Any] = {
    "name": "master@5ea700-0001",
    "seat": f"master@{revive.SLUG}",
    "state": "working",
    "harness": "codex",
    "model": "gpt-5",
    "effort": "medium",
    "hive": cut.HIVE,
    "pane_id": "w1:p2",
    "execution_id": "execution-1",
    "started_at": EPOCH_MS,
    "launched_at": EPOCH_MS,
}
NEXT = {**DEAD, "name": "master@5ea700-0002", "pane_id": "w1:p4"}
SLAVE = {**DEAD, "name": "slave@5ea700-0001", "seat": f"slave@{revive.SLUG}", "pane_id": "w1:p3"}
STAGES = [
    "master and slave seated",
    "master ended",
    "slave woken",
    "master back by its slave",
    "seat held and episode closed",
]


class Scene(revive.Swarm):
    """A swarm on a clock of its own: the slave sits, the master is ended, the tick judges it down and wakes the slave,
    the next master starts, sits in a pane and the episode closes; ``wrong`` names what goes wrong."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> None:
        self.now, self.wrong, self.killed, self.ended = 0.0, wrong, NEVER, list[str]()
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, sleep=self._sleep)
        monkeypatch.setattr(revive, "time", clock)
        monkeypatch.setattr(smoke, "time", clock)

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def up(self) -> None:
        self.now += 20

    def end(self, master: str) -> None:
        self.ended.append(master)
        self.killed = self.now

    def seen(self) -> dict[str, Any]:
        self.now += 1
        wrong = self.wrong
        woke = self.killed + (NEVER if wrong == "the master is never judged down" else JUDGED)
        since_ms, late = int(EPOCH_MS + woke * 1000), LATE_MS.get(wrong, 30_000)
        unasked = wrong == "a master comes with no wake"
        began = self.killed + 20 if unasked else woke + (30.0 if late < 0 else late / 1000)
        back = self.now >= began
        stuck = wrong in ("the next master never sits", "the late master stays starting")
        whole = self.now >= began + WHOLE and not stuck
        closed = whole and self.now >= began + CLOSES
        masters = [{**DEAD, "hive": "", "execution_id": ""} if wrong == BARE else dict(DEAD)]
        if back:
            masters = [{**NEXT, "started_at": since_ms + late, "state": "working" if whole else "starting"}]
        if back and wrong == "the next master gets no pane":
            masters[0]["pane_id"] = ""
        if back and wrong == "the next master holds no execution":
            masters[0]["execution_id"] = ""
        if back and wrong == "a second master comes":
            masters.append({**NEXT, "name": "master@5ea700-0003"})
        slaves = [dict(SLAVE)] if self.now >= SEATED and wrong != "no slave comes" else []
        if closed and wrong == "another slave sits":
            slaves[0]["name"] = "slave@5ea700-0002"
        opened = self.now >= woke and not unasked
        down = {"since_ms": since_ms, "item": ITEM, "alerted": False, "expired": False}
        wakes = {ITEM: "done" if closed and wrong != "the wake item stays open" else "delivered"}
        if wrong == "the wake item never reaches the inbox" or not opened:
            wakes = {}
        if opened and wrong == "a second wake item comes":
            wakes["wake-2"] = "pending"
        if wrong == "an older wake stands done":
            wakes = {"wake-0": "done", **wakes}
        page = {cut.HIVE: len(masters) + len(slaves)}
        if closed and wrong == "the page names another hive":
            page = {cut.HIVE: 1, "worker-9": 1}
        return {
            "locked": False,
            "round": int(self.now // 15),
            "page": page,
            "master": masters,
            "slave": slaves,
            "launching": [DEAD["name"]] if self.now < LAUNCHED or wrong == NEVER_LAUNCHED else [],
            "down": down if opened and not (closed and wrong != "the down record stays open") else {},
            "wakes": wakes,
        }


@pytest.mark.parametrize(
    ("variant", "seconds"),
    [("", 30), ("the start is one millisecond inside", 119), ("an older wake stands done", 30)],
)
@pytest.mark.feature("slave-revives-master-smoke")
def test_the_live_run_passes_every_stage_in_order(monkeypatch: pytest.MonkeyPatch, variant: str, seconds: int) -> None:
    scene = Scene(monkeypatch, variant)
    run = revive.Play(scene, lambda text: None)
    run.run()
    assert list(run.times) == STAGES
    assert list(run.times.values()) == sorted(run.times.values())
    assert scene.ended == [DEAD["name"]]
    assert run.stage == ""
    assert run.last["revived"] == {"dead": DEAD["name"], "back": NEXT["name"], "harness": "codex", "seconds": seconds}


@pytest.mark.parametrize(
    ("wrong", "stage"),
    [
        ("no slave comes", "master and slave seated"),
        (NEVER_LAUNCHED, "master and slave seated"),
        (BARE, "master and slave seated"),
        ("the master is never judged down", "slave woken"),
        ("the wake item never reaches the inbox", "slave woken"),
        ("a second wake item comes", "slave woken"),
        ("a master comes with no wake", "slave woken"),
        ("the tick revives it", "master back by its slave"),
        ("the start is at the two minutes", "master back by its slave"),
        ("the late master stays starting", "master back by its slave"),
        ("the master started before the wake", "master back by its slave"),
        ("the next master never sits", "master back by its slave"),
        ("the next master gets no pane", "master back by its slave"),
        ("the next master holds no execution", "master back by its slave"),
        ("a second master comes", "master back by its slave"),
        ("the down record stays open", "seat held and episode closed"),
        ("the wake item stays open", "seat held and episode closed"),
        ("another slave sits", "seat held and episode closed"),
        ("the page names another hive", "seat held and episode closed"),
    ],
)
@pytest.mark.feature("slave-revives-master-smoke")
def test_the_live_run_is_red_at_the_stage_that_does_not_come(
    monkeypatch: pytest.MonkeyPatch, wrong: str, stage: str
) -> None:
    scene = Scene(monkeypatch, wrong)
    run = revive.Play(scene, lambda text: None)
    with pytest.raises(smoke.Red):
        run.run()
    assert run.stage == stage
    assert scene.ended == ([] if wrong in UNSEATED else [DEAD["name"]])


@pytest.mark.feature("slave-revives-master-smoke")
def test_the_master_is_ended_only_once_its_launch_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(monkeypatch)
    revive.Play(scene, lambda text: None).run()
    assert scene.killed >= LAUNCHED > SEATED


@pytest.mark.parametrize(
    ("still", "named"),
    [
        ("", False),
        ("its launch check waits", True),
        ("its start is pending", True),
        ("its start deadline is one millisecond away", True),
    ],
)
@pytest.mark.feature("slave-revives-master-smoke")
def test_a_look_names_the_master_whose_launch_is_not_over(
    monkeypatch: pytest.MonkeyPatch, still: str, named: bool
) -> None:
    from scripts.swarm import launch_check, master_start
    from tests.store_double import StoreDouble, StoreServer

    monkeypatch.setenv("SWARM_HIVE_ID", cut.HIVE)
    monkeypatch.setattr(revive, "time", SimpleNamespace(time=lambda: EPOCH_MS / 1000))
    store: Any = RedisStore(StoreDouble(StoreServer()))
    store.create(SwarmConfig(revive.SLUG, "/repo", max_eng=0, max_ci=0))
    name: str = store.next_name(revive.SLUG, "master")
    started = EPOCH_MS - master_start.DEADLINE_MS + (1 if still == "its start deadline is one millisecond away" else 0)
    master = AgentRecord(
        name, "master", "master", started_at=started, launched_at=started, state="working", seat=f"master@{revive.SLUG}"
    )
    slave = AgentRecord("slave@5ea700-0001", "slave", "slave", started_at=EPOCH_MS, seat=f"slave@{revive.SLUG}")
    store.put_agent(revive.SLUG, master)
    store.put_agent(revive.SLUG, slave)
    if still == "its launch check waits":
        launch_check.begin(store, revive.SLUG, master, started)
    if still == "its start is pending":
        master_start.begin(store, revive.SLUG, name, {}, started)
    assert revive.look(store, revive.SLUG)["launching"] == ([name] if named else [])


@pytest.mark.parametrize(
    ("wrong", "why", "seconds"),
    [
        ("the tick revives it", f"125 s after the slave was woken, {TICK_DID_IT}", 125),
        ("the start is at the two minutes", f"120 s after the slave was woken, {TICK_DID_IT}", 120),
        ("the late master stays starting", f"125 s after the slave was woken, {TICK_DID_IT}", 125),
        ("the master started before the wake", "5 s before the slave was woken, so the slave did not start it", -5),
    ],
)
@pytest.mark.feature("slave-revives-master-smoke")
def test_a_start_outside_the_slave_s_two_minutes_is_named_for_what_it_is(
    monkeypatch: pytest.MonkeyPatch, wrong: str, why: str, seconds: int
) -> None:
    run = revive.Play(Scene(monkeypatch, wrong), lambda text: None)
    with pytest.raises(smoke.Red, match=why):
        run.run()
    assert run.last["revived"]["seconds"] == seconds


@pytest.mark.feature("slave-revives-master-smoke")
def test_no_other_starter_of_a_master_acts_inside_the_two_minutes() -> None:
    from scripts.swarm import tick_master
    from scripts.swarm.health import night_watch
    from scripts.swarm_v2 import slave_seats

    assert revive.REVIVE_GRACE_MS == slave_seats.REVIVE_GRACE_MS == GRACE_MS
    assert night_watch.SEAT_MS > GRACE_MS
    assert tick_master.down_minutes({}) * 60_000 > GRACE_MS


@pytest.mark.feature("slave-revives-master-smoke")
def test_a_look_reads_the_down_record_and_the_wake_items_of_the_slave(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats
    from tests.store_double import StoreDouble, StoreServer

    monkeypatch.setenv("SWARM_HIVE_ID", cut.HIVE)
    store: Any = RedisStore(StoreDouble(StoreServer()))
    store.create(SwarmConfig(revive.SLUG, "/repo", max_eng=0, max_ci=0))
    front, seat, inbox = f"master@{revive.SLUG}", f"slave@{revive.SLUG}", InboxStore(store.redis)
    quiet = revive.look(store, revive.SLUG)
    assert (quiet["down"], quiet["wakes"]) == ({}, {})
    assert set(cut.look(store, revive.SLUG)) < set(quiet)
    record = {"since_ms": 7, "item": ITEM, "alerted": False, "expired": False}
    store.redis.hset(store.key(revive.SLUG, slave_seats.MASTER_DOWN), front, json.dumps(record))
    slave = store.next_name(revive.SLUG, "slave")
    store.put_agent(revive.SLUG, AgentRecord(slave, "slave", "slave", started_at=1, seat=seat))
    store.seats.occupy(seat, slave, 1)
    inbox.send("swarm", seat, slave_seats.WAKE_ITEM.format(master=front, slug=revive.SLUG), item_id=ITEM)
    inbox.send("swarm", seat, "a word for the slave that wakes nobody", item_id="other")
    inbox.send("operator", front, slave_seats.WAKE_ITEM.format(master=front, slug=revive.SLUG), item_id="his")
    woken = revive.look(store, revive.SLUG)
    assert (woken["down"], woken["wakes"]) == (record, {ITEM: "pending"})
    inbox.settle(ITEM, "swarm", "done", "held")
    assert revive.look(store, revive.SLUG)["wakes"] == {ITEM: "done"}


@pytest.mark.feature("slave-revives-master-smoke")
def test_only_the_processes_of_that_master_on_this_computer_are_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import proc
    from scripts import terminate_agent

    owners = {
        7: ("/h", DEAD["name"]),
        8: ("/h", SLAVE["name"]),
        9: ("/live", DEAD["name"]),
        10: ("/h", ""),
        11: ("/h", DEAD["name"]),
    }
    alive, killed = set(owners), list[tuple[int, int]]()

    def kill(pid: int, sent: int) -> None:
        killed.append((pid, sent))
        alive.discard(pid)
        if pid == 11:
            raise ProcessLookupError

    monkeypatch.setattr(
        proc, "processes", lambda: {pid: proc.Process(pid, 1, pid, pid, 1, "S", "codex", ("codex",)) for pid in alive}
    )
    monkeypatch.setattr(terminate_agent, "agent_environ", lambda pid, keys: owners[pid])
    monkeypatch.setattr(revive.os, "kill", kill)
    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": "/h"}, started=[])
    revive.Live(rig).end(DEAD["name"])
    assert killed == [(7, signal.SIGKILL), (11, signal.SIGKILL)]
    assert alive == {8, 9, 10}


@pytest.mark.feature("slave-revives-master-smoke")
def test_master_up_runs_whole_before_the_ticks_start(tmp_path: Path) -> None:
    calls: list[Any] = []
    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": "/h"}, started=[])
    rig.cli = lambda *words, **named: calls.append((words, named))
    rig.serve = lambda name, *command, **named: calls.append(name)
    revive.Live(rig).up()
    assert calls == [(("swarm", revive.SLUG, "master", "up", "--new"), {"timeout": smoke.SEAT_S}), "tick"]


@pytest.mark.feature("slave-revives-master-smoke")
def test_the_run_is_grounded_and_looked_at_as_its_own_swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[tuple[str, ...]] = []
    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": str(tmp_path / "home")}, started=[])

    def run(*command: str, **_named: Any) -> str:
        done.append(command)
        return '{"round": 1}'

    rig.run = run
    rig.cli = lambda *words, **named: done.append(("cli", *words))
    rig.serve = lambda name, *command, **named: done.append((name, *command))
    monkeypatch.setattr(smoke, "serve_store", lambda rig: None)
    live = revive.Live(rig)
    live.ground()
    look = (sys.executable, "-m", revive.MODULE, "look", revive.SLUG)
    assert done == [
        ("cli", "ledger", "serve", "--ensure"),
        (sys.executable, "-c", smoke.FOUND, revive.SLUG, str(tmp_path / "project")),
        ("cli", "swarm", revive.SLUG, "set", "master-agent=codex", "master-effort=medium", "slave-effort=medium"),
        ("hive", sys.executable, "-m", cut.MODULE, "hive"),
        look,
    ]
    done.clear()
    assert (live.seen(), cut.Live(rig).seen()) == ({"round": 1}, {"round": 1})
    assert done == [look, (sys.executable, "-m", cut.MODULE, "look", cut.SLUG)]


@pytest.mark.feature("slave-revives-master-smoke")
def test_the_throwaway_computer_gets_what_the_cut_run_gets_and_plays_these_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    given: list[dict[str, str]] = []
    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": "/h"}, started=[])

    @contextlib.contextmanager
    def computer(kind: str, base: dict[str, str]) -> Any:
        given.append(base)
        yield rig

    monkeypatch.setattr(smoke, "computer", computer)
    monkeypatch.setattr(revive.Live, "ground", lambda self: given.append({"grounded": self.slug}))
    monkeypatch.setattr(revive.Play, "run", lambda self: given.append({"played": self.stage}))
    withheld = ("SMTP_SERVER", "BRAIN_URL", "OPENBAO_TOKEN", "REDIS_URL", "AH_CC_TOKEN_a", "AWS_PROFILE")
    base = {"PATH": "/bin", "AH_CX_TOKEN_a": "quota", **dict.fromkeys(withheld, "live")}
    record = cut.play(base, lambda text: None, revive.staged)
    assert (record["passed"], record["stage"]) == (True, "master and slave seated")
    assert given == [
        {"PATH": "/bin", "AH_CX_TOKEN_a": "quota"},
        {"grounded": revive.SLUG},
        {"played": "master and slave seated"},
    ]


@pytest.mark.feature("slave-revives-master-smoke")
def test_the_command_plays_these_stages_looks_at_its_swarm_and_ends_with_one_when_red(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import store as stores

    asked: list[Any] = []

    def play(base: Any, say: Any, stages: Any) -> dict[str, Any]:
        asked.append((base is revive.os.environ, stages))
        return {"passed": len(asked) > 1}

    monkeypatch.setattr(cut, "play", play)
    assert (revive.main([]), revive.main(["play"])) == (1, 0)
    assert asked == [(True, revive.staged)] * 2
    printed = capsys.readouterr().out
    assert (printed.count('"passed": false'), printed.count('"passed": true')) == (1, 1)
    monkeypatch.setattr(stores, "connect", lambda: "the store")
    monkeypatch.setattr(revive, "look", lambda store, slug: {"store": store, "slug": slug})
    assert revive.main(["look", "proof-5ea700-other-1"]) == 0
    assert json.loads(capsys.readouterr().out) == {"store": "the store", "slug": "proof-5ea700-other-1"}
