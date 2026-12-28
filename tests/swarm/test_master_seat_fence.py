"""A forced start takes the front door seat from the silent master first, so a workstation that returns finds its
master refused at every door and told to end, while a master that still reports keeps its seat."""

import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from hooks.context import inbox_delivery, swarm_gates
from scripts.inbox import channel, receive, seen
from scripts.inbox import cli as inbox_cli
from scripts.inbox.dispatch import Dispatcher
from scripts.inbox.store import InboxError, InboxStore
from scripts.storage.errors import StoreGone
from scripts.storage.errors import StoreGone as RedisGone
from scripts.swarm import cli, hook_redis, idle, master_critical, master_fallback, master_launch, master_move
from scripts.swarm.store import MASTER, RedisStore, SwarmError
from scripts.swarm_v2 import master_fence
from tests.swarm.test_cli import env  # noqa: F401
from tests.swarm.test_master_critical import Forced, watch
from tests.swarm.test_master_hive_failover import hive, seated
from tests.swarm.test_master_launch import ResumingRuntime, direct, gone_master, stored_master_login, up  # noqa: F401
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401

pytestmark = pytest.mark.unit

MINUTE = 60_000
START = 10_000_000
RETURN = START + 21 * MINUTE
SEAT = f"{MASTER}@sw"
WATCHED = {master_fallback.SWARMS: "sw", master_fallback.MINUTES: "20"}
END = "End this session now"


def never_asked(question: str) -> str:
    """Fail a launch that asks the operator."""
    raise AssertionError(f"master up asked {question!r}")


def launcher(held: RedisStore, runtime: FakeRuntime, started: list[str]) -> Callable[[str], int]:
    """The launch the fallback's detached process runs, in this process, keeping each master it started."""

    def launch(slug: str) -> int:
        """Run master up --new for ``slug``."""
        started.append(master_launch.up(held, slug, runtime, RETURN, master_launch.NEW, never_asked, print).master)
        return 0

    return launch


def silent_for(held: RedisStore, runtime: FakeRuntime, minutes: int, beat: str = "") -> list[str]:
    """Run one fallback pass a minute with no live report of any master and return the masters it started; ``beat``
    names a master whose own hooks report in every one of those minutes."""
    started: list[str] = []
    down: dict[str, int] = {}
    for minute in range(minutes + 1):
        at = START + minute * MINUTE
        if beat:
            idle.beat(held.redis, "sw", beat, idle.WORKING, at)
        master_fallback.check(held, WATCHED, runtime.live_names, at, down, launcher(held, runtime, started))
    return started


@pytest.fixture
def returned(store: RedisStore) -> SimpleNamespace:  # noqa: F811
    """A workstation whose master went silent for twenty minutes, was replaced by the fallback and is back."""
    hive(store, "workstation", START - MINUTE)
    old = seated(store, on="workstation")
    runtime = FakeRuntime()
    [new] = silent_for(store, runtime, 20)
    return SimpleNamespace(store=store, runtime=runtime, old=old, new=new)


def write(held: RedisStore, by: str, op: dict[str, Any]) -> tuple[bool, list[str]]:
    """Send one ledger op through the server's master fence; whether it was applied and why not."""
    ctx = SimpleNamespace(author=lambda name: name, refused=[], stamps={}, meta={}, rev=1, at=1)
    fence = master_fence.Fence("sw", connect=lambda: held.redis)
    return fence.apply({}, {**op, "id": "op-1", "by": by}, ctx, lambda doc, done, seen: True), ctx.refused


def act_as(monkeypatch: pytest.MonkeyPatch, held: RedisStore, name: str, runtime: FakeRuntime) -> InboxStore:
    """Make this process the session of ``name`` for the swarm command, the inbox command and the hooks."""
    inbox = InboxStore(held.redis)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_LANE", MASTER)
    monkeypatch.setattr(cli, "connect", lambda: held)
    monkeypatch.setattr(cli, "HerdrRuntime", lambda: runtime)
    monkeypatch.setattr(inbox_cli, "connect", lambda: inbox)
    monkeypatch.setattr(inbox_delivery, "connect", lambda environ: inbox)
    monkeypatch.setattr(hook_redis, "client", lambda environ=None: held.redis)
    return inbox


@pytest.mark.feature("master-fence-before-fallback")
def test_the_fallback_takes_the_seat_from_the_silent_master_before_it_starts_another(returned: SimpleNamespace) -> None:
    states = {agent.name: agent.state for agent in returned.store.agents("sw")}

    assert returned.store.seats.occupant(SEAT).occupant == returned.new
    assert states[returned.new] != "finished"
    assert states.get(returned.old.name, "finished") == "finished"
    assert master_move.superseded(returned.store, "sw", returned.old.name)
    assert not master_move.superseded(returned.store, "sw", returned.new)


@pytest.mark.feature("master-fence-before-tick")
def test_the_tick_fences_the_silent_master_before_its_successor_starts(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.swarm import tick as tick_module
    from scripts.swarm import tick_master
    from scripts.swarm.tick import Placed
    from tests.swarm.test_tick import tasks

    hive(store, "workstation", RETURN)
    old = seated(store, on="workstation")
    store.put_agent("sw", replace(old, state="suspect"))
    before_spawn: list[tuple[bool, tuple[bool, list[str]]]] = []

    class Runtime(FakeRuntime):
        def spawn(self, config: Any, lane: str, name: str, task: dict[str, Any]) -> Placed:
            if lane == MASTER:
                before_spawn.append(
                    (master_move.superseded(store, "sw", old.name), write(store, old.name, {"op": "join"}))
                )
            return super().spawn(config, lane, name, task)

    runtime = Runtime()
    runtime.live.add(old.name)
    ledger = tasks()

    def launch() -> list[str]:
        return tick_module._master("sw", store.config("sw"), store, runtime, RETURN)

    tick_master.run("sw", store, ledger, runtime, START, lambda: [], ledger.state("sw"))
    actions = tick_master.run("sw", store, ledger, runtime, RETURN, launch, ledger.state("sw"))

    assert len(runtime.masters) == 1, actions
    assert len(before_spawn) == 1
    marked, (applied, refused) = before_spawn[0]
    assert marked
    assert applied is False and END in refused[0]
    assert old.name in runtime.killed
    new = runtime.masters[0][0]
    assert store.seats.occupant(SEAT).occupant == new
    assert master_move.superseded(store, "sw", old.name)
    assert not master_move.superseded(store, "sw", new)

    act_as(monkeypatch, store, old.name, runtime)
    assert inbox_cli.main(["inbox"]) == 1
    assert END in capsys.readouterr().err
    assert cli.main(["sw", "master", "up", "--new"]) == 1
    assert END in capsys.readouterr().err
    assert len(runtime.masters) == 1


@pytest.mark.feature("master-fence-before-tick")
def test_the_tick_keeps_a_master_whose_own_hooks_still_beat(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm.tick import tick
    from tests.swarm.test_master_start import DEADLINE, StartupRuntime
    from tests.swarm.test_tick import tasks

    runtime = StartupRuntime()
    ledger = tasks()
    tick("sw", store, ledger, runtime, 1)
    [old] = [agent for agent in store.agents("sw") if agent.lane == MASTER]

    for at in (DEADLINE + 1, 3 * DEADLINE, RETURN):
        idle.beat(store.redis, "sw", old.name, idle.WORKING, at)
        tick("sw", store, ledger, runtime, at)

    assert len(runtime.masters) == 1
    assert store.seats.occupant(SEAT).occupant == old.name
    assert old.name not in runtime.killed
    assert not master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-tick")
def test_an_unreadable_holder_list_waits_without_fencing_and_the_next_pass_retries(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import tick as tick_module

    old = seated(store, on="workstation")
    store.put_agent("sw", replace(old, state="finished"))

    class Runtime(FakeRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.reads = 0

        def live_names(self) -> set[str]:
            self.reads += 1
            if self.reads == 2:
                raise SwarmError("probe")
            return super().live_names()

    runtime = Runtime()
    actions = tick_module._master("sw", store.config("sw"), store, runtime, RETURN)

    assert any("probe" in action for action in actions)
    assert runtime.masters == []
    assert store.seats.occupant(SEAT).occupant == old.name
    assert any(agent.name == old.name for agent in store.agents("sw"))
    assert not master_move.superseded(store, "sw", old.name)

    actions = tick_module._master("sw", store.config("sw"), store, runtime, RETURN + MINUTE)

    assert len(runtime.masters) == 1, actions
    assert store.seats.occupant(SEAT).occupant == runtime.masters[0][0]
    assert master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-fallback")
@pytest.mark.parametrize(
    "op",
    [
        {"op": "add", "thread": "notes", "text": "The old plan"},
        {"op": "task_update", "item": "tasks/t1", "fields": {"state": "open"}},
        {"op": "set", "path": "phases/p1/done", "value": True},
        {"op": "join", "role": "orchestrator"},
    ],
)
def test_every_ledger_write_of_the_returned_master_is_refused(returned: SimpleNamespace, op: dict[str, Any]) -> None:
    applied, refused = write(returned.store, returned.old.name, op)

    assert applied is False
    assert len(refused) == 1 and returned.old.name in refused[0] and END in refused[0]
    assert master_fence.measurements(returned.store.redis, "sw") == {"master_write_refusals_total": 1}


@pytest.mark.feature("master-fence-before-fallback")
def test_the_new_master_writes_the_ledger_reads_its_inbox_and_calls_tools(
    returned: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox = act_as(monkeypatch, returned.store, returned.new, returned.runtime)
    inbox.send("swarm", SEAT, "Take the queue")

    assert write(returned.store, returned.new, {"op": "add", "thread": "notes", "text": "Mine"}) == (True, [])
    assert inbox_cli.main(["inbox"]) == 0
    assert "Take the queue" in capsys.readouterr().out
    assert swarm_gates.pretool("Bash", {"command": "ls"}, "") is None


@pytest.mark.feature("master-fence-before-fallback")
def test_the_returned_master_reads_no_inbox(
    returned: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox = act_as(monkeypatch, returned.store, returned.old.name, returned.runtime)
    item = inbox.send("swarm", returned.old.name, "Merge the release")

    for argv in (["inbox"], ["read", item.id], ["reply", item.id, "Done"], ["send", SEAT, "Mine"]):
        assert inbox_cli.main(argv) == 1
        printed = capsys.readouterr()
        assert "Merge the release" not in printed.out
        assert END in printed.err
    assert seen.claim(inbox, returned.old.name) == []
    assert Dispatcher(inbox).reserve(returned.old.name, "pump") == []
    assert END in channel.answer(inbox, returned.old.name, item.id, "Done")
    with pytest.raises(InboxError, match=END):
        receive.receive(inbox, returned.old.name, 0)
    assert inbox.get(item.id).state == "pending"


@pytest.mark.feature("master-fence-before-fallback")
def test_the_hooks_tell_the_returned_master_to_end(returned: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = act_as(monkeypatch, returned.store, returned.old.name, returned.runtime)
    inbox.send("swarm", returned.old.name, "Merge the release")

    denied = swarm_gates.pretool("Agent", {"prompt": "Build it"}, "")
    shown = inbox_delivery.pending_context("session-1")

    assert denied and returned.old.name in denied and END in denied
    assert END in shown and "Merge the release" not in shown


@pytest.mark.feature("master-fence-before-fallback")
@pytest.mark.parametrize("argv", [("master", "up", "--new"), ("agent-up", "planner"), ("take-master", "--replace")])
def test_the_returned_master_launches_nothing(
    returned: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
) -> None:
    act_as(monkeypatch, returned.store, returned.old.name, returned.runtime)
    before = [agent.name for agent in returned.store.agents("sw")]

    assert cli.main(["sw", *argv]) == 1

    assert END in capsys.readouterr().err
    assert len(returned.runtime.masters) == 1
    assert [agent.name for agent in returned.store.agents("sw")] == before


@pytest.mark.feature("master-fence-before-fallback")
def test_the_fence_switch_and_a_lost_store_let_the_returned_master_through(
    returned: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    act_as(monkeypatch, returned.store, returned.old.name, returned.runtime)

    def gone(environ: object = None) -> None:
        """Fail as a store that cannot be reached."""
        raise StoreGone("refused")

    def dropped(key: str, name: str) -> bool:
        """Fail as a Redis client whose connection dropped after its first ping."""
        raise RedisGone("dropped")

    with monkeypatch.context() as patched:
        patched.setattr(hook_redis, "client", gone)
        assert swarm_gates.pretool("Bash", {"command": "ls"}, "") is None
    with monkeypatch.context() as patched:
        patched.setattr(returned.store.redis, "hexists", dropped)
        assert swarm_gates.pretool("Bash", {"command": "ls"}, "") is None
    assert swarm_gates.pretool("Bash", {"command": "ls"}, "")
    monkeypatch.setenv(master_fence.SWITCH, master_fence.OFF)
    assert swarm_gates.pretool("Bash", {"command": "ls"}, "") is None
    assert write(returned.store, returned.old.name, {"op": "add", "thread": "notes", "text": "Mine"}) == (True, [])


@pytest.mark.feature("master-fence-before-fallback")
def test_a_master_that_still_reports_keeps_its_seat(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")

    assert silent_for(store, FakeRuntime(), 45, beat=old.name) == []

    assert store.seats.occupant(SEAT).occupant == old.name
    assert not master_move.superseded(store, "sw", old.name)
    assert write(store, old.name, {"op": "add", "thread": "notes", "text": "Slow"}) == (True, [])


@pytest.mark.feature("master-fence-before-fallback")
def test_the_twenty_minutes_run_from_the_last_report_of_the_masters_own_hooks(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")
    started: list[str] = []
    down: dict[str, int] = {}
    launch = launcher(store, FakeRuntime(), started)

    for minute in range(31):
        if minute == 11:
            idle.beat(store.redis, "sw", old.name, idle.WORKING, START + 10 * MINUTE)
        if minute == 30:
            assert started == []
        master_fallback.check(store, WATCHED, set, START + minute * MINUTE, down, launch)

    assert len(started) == 1


@pytest.mark.feature("master-fence-before-fallback")
def test_a_master_that_still_reports_is_never_forced_out_as_critical(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")
    forced = Forced()

    for minute in range(61):
        at = START + minute * MINUTE
        if minute <= 30:
            idle.beat(store.redis, "sw", old.name, idle.WORKING, at)
        watch(store, at, forced)
        assert bool(forced.calls) == (minute >= 60), minute
    assert master_critical.active(store, "sw")


@pytest.mark.feature("master-fence-before-fallback")
def test_a_beat_holds_a_critical_swarms_forced_start_for_one_retry_window(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")
    forced = Forced()
    watch(store, START, forced)
    idle.beat(store.redis, "sw", old.name, idle.WORKING, START + 30 * MINUTE)
    store.redis.set(
        store.key("sw", master_critical.KEY), json.dumps({"since": START, "critical_at": START + 30 * MINUTE})
    )

    watch(store, START + 34 * MINUTE, forced)
    assert forced.calls == []
    watch(store, START + 35 * MINUTE, forced)

    assert forced.calls == [("sw", START + 35 * MINUTE)]


@pytest.mark.feature("master-fence-before-fallback")
def test_a_front_door_suspect_for_the_whole_window_gives_its_seat_to_the_new_master(
    store: RedisStore,  # noqa: F811
) -> None:
    old = seated(store, on="")
    store.put_agent("sw", replace(old, state="suspect"))
    idle.beat(store.redis, "sw", old.name, idle.WORKING, START - MINUTE)

    [new] = silent_for(store, FakeRuntime(), 20)

    assert store.seats.occupant(SEAT).occupant == new
    assert master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-fallback")
def test_a_master_whose_record_the_tick_dropped_is_fenced_by_its_seat(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")
    store.drop_agent("sw", old.name)

    silent_for(store, FakeRuntime(), 20)

    assert master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-fallback")
def test_a_master_that_handed_off_its_seat_is_not_fenced(store: RedisStore) -> None:  # noqa: F811
    old = seated(store, on="")
    store.drop_agent("sw", old.name)
    store.seats.record_exit(old.name, SEAT, "handed off its seat")

    assert len(silent_for(store, FakeRuntime(), 20)) == 1

    assert not master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-fallback")
@pytest.mark.parametrize(("beat", "ordered"), [(START - MINUTE, True), (RETURN, False)])
def test_only_a_silent_hive_is_ordered_to_end_the_old_master(
    store: RedisStore,  # noqa: F811
    beat: int,
    ordered: bool,
) -> None:
    hive(store, "workstation", beat)
    old = seated(store, on="workstation")

    silent_for(store, FakeRuntime(), 20)

    assert store.redis.hexists(master_move.fenced("workstation"), old.execution_id) is ordered
    assert master_move.superseded(store, "sw", old.name)


@pytest.mark.feature("master-fence-before-fallback")
def test_a_hive_order_the_store_refuses_leaves_the_master_fenced(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hive(store, "workstation", START - MINUTE)
    old = seated(store, on="workstation")
    write_hash = store.redis.hset

    def refusing(name: str, *args: Any, **options: Any) -> int:
        """Refuse the order key as a member's own login does."""
        if name == master_move.fenced("workstation"):
            raise StoreGone("no permission")
        return write_hash(name, *args, **options)

    monkeypatch.setattr(store.redis, "hset", refusing)

    assert len(silent_for(store, FakeRuntime(), 20)) == 1

    assert master_move.superseded(store, "sw", old.name)
    assert "no permission" in capsys.readouterr().err


@pytest.mark.feature("master-fence-before-fallback")
@pytest.mark.parametrize("fails", [False, True])
def test_the_operators_master_up_last_lifts_the_fence_only_when_that_master_is_back(
    up: tuple[Any, Any, ResumingRuntime],  # noqa: F811
    fails: bool,
) -> None:
    held, _, runtime = up
    name = gone_master(held)
    held.redis.hset(held.key("sw", master_move.SUPERSEDED), name, 1)
    runtime.resume_fail = "herdr down" if fails else ""

    if fails:
        with pytest.raises(SwarmError, match="herdr down"):
            direct(held, runtime, master_launch.LAST)
    else:
        assert direct(held, runtime, master_launch.LAST)[0].master == name

    assert master_move.superseded(held, "sw", name) is fails


@pytest.mark.feature("master-fence-before-fallback")
def test_a_queued_ledger_write_replays_with_no_store_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    replayed: list[tuple[object, str]] = []

    def ledger(held: object, by: str, record: dict[str, Any]) -> dict[str, Any]:
        """Keep what the replay hands the ledger command."""
        replayed.append((held, by))
        return record

    monkeypatch.setitem(inbox_cli.APPLY, "ledger", ledger)
    record = {"op": "ledger", "by": "master@a1b2c3-0001"}

    assert cast(Any, inbox_cli).apply(None, record) == record
    assert replayed == [(None, "master@a1b2c3-0001")]


def test_an_engineer_reads_no_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_LANE", "eng")
    monkeypatch.setattr(hook_redis, "client", lambda environ=None: pytest.fail("read the store"))

    assert swarm_gates.pretool("Bash", {"command": "ls"}, "") is None
