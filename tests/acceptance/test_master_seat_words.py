"""When a master may leave its seat: every combination of its state, keep going, the 300 second hold, the reason for the
end and the kind of swarm, played with the operator's typed words through the real hooks and the real functions."""

import itertools
import os
import subprocess
from argparse import Namespace
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import context_recycle, context_usage, keep_going, scheduled_prompts
from hooks.lifecycle import handoff_close
from scripts import terminate_agent
from scripts.quick import handoff, member, registry
from scripts.swarm import idle, master_retire, operator_grace, tick_master, typed_time
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import master_fence
from scripts.tick.steps import agents as agent_steps
from scripts.tick.steps import observe
from tests.quick.test_master_grace import Clock, Seat, clock, seat
from tests.quick.test_no_redis import _elsewhere, host

pytestmark = pytest.mark.unit
_fixture = host, clock, seat

SESSION, SLUG, NAME = "sid-1", "sw", "master@a1b2c3-0001"
WORK = ("Bash", {"command": "git commit -m x"})
STAYS, GOES = "stays", "goes"
STATES = ("starting", "working", "finished")
HOLDS = ("running", "due", "none")
KINDS = ("normal", "quick")
QUIET_S = {"running": 10, "due": 301, "none": 7200}
HANDED = ("handoff", "context limit", "dead")

TABLE: dict[tuple[str, str], tuple[str, str, str]] = {
    ("handoff", "off"): (STAYS, GOES, GOES),
    ("handoff", "on"): (STAYS, STAYS, STAYS),
    ("context limit", "off"): (STAYS, GOES, GOES),
    ("context limit", "on"): (STAYS, STAYS, STAYS),
    ("account move", "off"): (STAYS, GOES, GOES),
    ("account move", "on"): (STAYS, GOES, GOES),
    ("scale down", "off"): (STAYS, GOES, GOES),
    ("scale down", "on"): (STAYS, GOES, GOES),
    ("recycle", "off"): (STAYS, GOES, GOES),
    ("recycle", "on"): (STAYS, GOES, GOES),
    ("pane stop", "off"): (STAYS, GOES, GOES),
    ("pane stop", "on"): (STAYS, GOES, GOES),
    ("stop word", "off"): (STAYS, STAYS, STAYS),
    ("stop word", "on"): (STAYS, STAYS, STAYS),
    ("dead", "off"): (GOES, GOES, GOES),
    ("dead", "on"): (GOES, GOES, GOES),
}
ROWS = [
    pytest.param(kind, state, going, hold, reason, expected[HOLDS.index(hold)], id=f"{kind}-{state}-{going}-{hold}-{reason}")
    for (reason, going), expected in TABLE.items()
    for kind, state, hold in itertools.product(KINDS, STATES, HOLDS)
    if not (reason == "stop word" and state == "finished")
]  # fmt: skip
RULE = "─" * 40
LINES = {
    "written": ("Keep going", True, STAYS),
    "suggested": ("\x1b[2mKeep going\x1b[22m", True, GOES),
    "unreadable": ("", False, STAYS),
}
ENDINGS = ("handoff", "account move", "scale down", "recycle", "pane stop", "dead")
UNSENT = [
    pytest.param(kind, line, readable, reason, GOES if reason == "dead" else expected, id=f"{kind}-{name}-{reason}")
    for name, (line, readable, expected) in LINES.items()
    for kind, reason in itertools.product(KINDS, ENDINGS)
]


def _ended_pid() -> int:
    ended = subprocess.Popen(["true"])
    ended.wait()
    return ended.pid


class Pane:
    """One live master session: what he types into it goes through the hooks, and ``leaves`` asks the real path."""

    environ: dict[str, str]

    def __init__(self, clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.clock, self.patch, self.tmp_path = clock, monkeypatch, tmp_path
        self.jobs: list[Callable[[], None]] = []
        self.ran: list[tuple[str, float]] = []
        self.told: list[str] = []
        monkeypatch.setattr("hooks.common.inject_context", lambda text, **_: self.told.append(text))
        monkeypatch.setattr("hooks._async.fork_and_call", self._fork)
        monkeypatch.setattr(handoff_close, "_ran", self._ran)
        monkeypatch.setattr(handoff_close, "_home", lambda: tmp_path)
        monkeypatch.setattr(handoff_close, "_closing_marker", lambda pid, environ: tmp_path / "closing")
        monkeypatch.setattr("hooks.context.account_sessions.agent_pid", os.getpid)
        for module in (context_recycle, context_usage):
            monkeypatch.setattr(module, "AGENTIHOOKS_HOME", tmp_path / "recycle")
        monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)
        monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
        monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 700_000)
        monkeypatch.setattr(terminate_agent, "agent_environ", self._environ_of)
        self.line, self.readable, self.reads = "", True, 0
        self._run = subprocess.run
        monkeypatch.setattr(subprocess, "run", self._herdr)

    def _herdr(self, argv: Any, **options: Any) -> Any:
        if list(argv[1:3]) not in (["pane", "read"], ["pane", "get"]):
            return self._run(argv, **options)
        self.reads += 1
        if not self.readable:
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 0, f"● Done.\n{RULE}\n❯ {self.line}\n{RULE}\n", "")

    def shows(self, line: str, readable: bool = True) -> None:
        """What stands in the input line from now on; the hooks of the session know the pane."""
        self.line, self.readable = line, readable
        self.patch.setattr("scripts.herdr_host.binary", lambda: "/bin/herdr")
        self.patch.setenv("HERDR_PANE_ID", "w1:p1")

    def _fork(self, func: Callable[..., Any], *args: Any, **_options: Any) -> None:
        self.jobs.append(lambda: func(*args))

    def _ran(self, argv: list[str], _timeout: int, step: str) -> bool:
        self.ran.append((step, self.clock.seconds))
        return True

    def _environ_of(self, _pid: int, keys: tuple[str, ...], _proc: Path = Path("/proc")) -> tuple[str, ...]:
        return tuple(self.environ.get(key, "") for key in keys)

    def types(self, words: str) -> None:
        self.clock.seconds += 1
        payload = {"session_id": SESSION, "prompt": words}
        hook_manager._keep_typed_time(payload)
        hook_manager._quick_grace("typed", payload)
        keep_going.tell(payload, True)
        hook_manager._swarm_heartbeat("working", words)

    def answers(self) -> None:
        self.clock.seconds += 1
        hook_manager._swarm_heartbeat("idle", payload={"session_id": SESSION})

    def stop_hook(self) -> str:
        """Whether this stop ends the session at once, or later or never."""
        asked = self.clock.seconds
        handoff_close.on_stop({"session_id": SESSION})
        for job in self.jobs:
            job()
        return GOES if self.ran and self.ran[0][1] == asked else STAYS

    def limited(self) -> str:
        return STAYS if context_recycle.gate(*WORK, SESSION, self.environ) is None else GOES

    def pane_stop(self, now: bool = False) -> str:
        found = terminate_agent.Session(SESSION, "claude", NAME, SimpleNamespace(pid=1), "/repo", "")  # type: ignore[arg-type]
        try:
            terminate_agent._ask_hold(found, Namespace(now=now, selector=NAME))
        except ValueError:
            return STAYS
        return GOES

    def sessions(self, status: str) -> None:
        self.patch.setattr("hooks.context.broadcast._load_sessions", lambda: {SESSION: {"status": status}})

    def enter(self, state: str) -> None:
        raise NotImplementedError

    def hand_off(self) -> None:
        raise NotImplementedError

    def leaves(self, reason: str) -> str:
        raise NotImplementedError


class Normal(Pane):
    """The front door master of a ledger swarm."""

    def __init__(self, clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(clock, monkeypatch, tmp_path)
        from tests.store_double import StoreDouble, StoreServer
        from tests.swarm.test_tick import FakeRuntime

        self.store: Any = RedisStore(StoreDouble(StoreServer()))
        self.store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
        self.runtime: Any = FakeRuntime()
        self.runtime.live.add(NAME)
        self.runtime.name_pane = lambda agent: None
        self.ends: list[str] = []
        self.environ = {
            "AGENTIHOOKS_SWARM": SLUG,
            "AGENTIHOOKS_AGENT_NAME": NAME,
            "AGENTIHOOKS_SWARM_TASK": "master",
            "AGENTIHOOKS_SWARM_LANE": "master",
        }
        for key in (member.DIR_ENV, member.SEAT_ENV, "HERDR_PANE_ID", handoff_close.CLOSE_ENV):
            monkeypatch.delenv(key, raising=False)
        for key, value in self.environ.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: self.store.redis)
        monkeypatch.setattr("scripts.swarm.hook_redis.client", lambda environ=None: self.store.redis)
        monkeypatch.setattr("scripts.swarm.safety_nudge.record", lambda environ: None)
        monkeypatch.setattr(agent_steps, "_stop_ended", self._end)
        monkeypatch.setattr(agent_steps.tick, "_retire_ended", self._end)
        monkeypatch.setattr(agent_steps.tick, "_watch_agent", lambda *_: [])

    def _end(self, *arguments: Any) -> list[str]:
        self.ends.append(next(one.name for one in arguments if isinstance(one, AgentRecord)))
        return []

    @property
    def now_ms(self) -> int:
        return self.clock.ns() // 1_000_000

    @property
    def master(self) -> AgentRecord:
        return self.store.agents(SLUG)[0]

    def enter(self, state: str) -> None:
        seated = AgentRecord(NAME, MASTER, MASTER, pane_id="w1:p1", seat="master@sw", harness="claude", started_at=1)
        self.store.put_agent(SLUG, replace(seated, state="working" if state == "finished" else state))
        self.store.seats.occupy(seated.seat, NAME, 1)

    def hand_off(self) -> None:
        self.clock.seconds += 1
        operator_grace.hand_off(self.store, SLUG, self.master, self.now_ms)

    def reap(self, judge: Any = agent_steps._reap_agent) -> str:
        from tests.swarm.test_tick import tasks

        live = self.runtime.live_names()
        judge(agent_steps._Reaping(SLUG, self.store, tasks(), self.runtime, {}, live, self.now_ms), self.master)
        return GOES if self.ends else STAYS

    def leaves(self, reason: str) -> str:
        if reason == "dead":
            self.runtime.live.clear()
        if reason in ("handoff", "stop word", "dead"):
            return self.reap()
        if reason == "account move":
            self.sessions("handed_off")
            return self.stop_hook()
        if reason == "scale down":
            said = master_retire.hold(self.store, SLUG, self.master, "the swarm is stopping", True, self.now_ms)
            return STAYS if operator_grace.TALKING in said else GOES
        if reason == "recycle":
            retired = observe._retire_launch(SLUG, self.store, self.runtime, self.master, self.now_ms)
            return GOES if retired else STAYS
        return {"context limit": self.limited, "pane stop": self.pane_stop}[reason]()


class Quick(Pane):
    """The master of a quick swarm, on a computer without a store."""

    def __init__(self, clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seat: Seat) -> None:
        super().__init__(clock, monkeypatch, tmp_path)
        self.seat, self.environ = seat, seat.host.environ
        self.folder = seat.host.folder

    def enter(self, state: str) -> None:
        registry.set_state(self.folder, MASTER, registry.LAUNCHING if state == "starting" else registry.READY)

    def hand_off(self) -> None:
        self.clock.seconds += 1
        found = member.find(self.environ)
        assert found is not None
        assert handoff.accept(found, None) == []

    def _refused(self, *argv: str, environ: dict[str, str]) -> str:
        from scripts.quick import cli

        try:
            cli._run(cli.parser().parse_args(argv), environ)
        except cli.QuickError as error:
            return STAYS if operator_grace.TALKING in str(error) else GOES
        return GOES

    def leaves(self, reason: str) -> str:
        self.sessions("handed_off" if reason == "account move" else "alive")
        if reason == "dead":
            pid = _ended_pid()
            self.patch.setattr("hooks.context.account_sessions.agent_pid", lambda: pid)
            handoff_close.close_master(["end"], ["start"], self.tmp_path / "claim", self.folder, pid)
            return GOES if self.ran == [("relaunch", self.clock.seconds)] else STAYS
        if reason in ("handoff", "stop word", "account move"):
            return self.stop_hook()
        if reason == "scale down":
            return self._refused("stop", environ=self.environ)
        if reason == "recycle":
            again = ("relaunch", MASTER, "--folder", str(self.folder), "--force")
            return self._refused(*again, environ=_elsewhere(self.seat.host))
        return {"context limit": self.limited, "pane stop": self.pane_stop}[reason]()


@pytest.fixture
def pane(request: pytest.FixtureRequest, clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Pane:
    if request.param == "normal":
        return Normal(clock, monkeypatch, tmp_path)
    return Quick(clock, monkeypatch, tmp_path, request.getfixturevalue("seat"))


BOTH = pytest.mark.parametrize("pane", KINDS, indirect=True)


@pytest.mark.parametrize(("pane", "state", "going", "hold", "reason", "expected"), ROWS, indirect=["pane"])
@pytest.mark.feature("master-seat-words")
def test_a_master_leaves_only_when_his_words_and_the_hold_let_it_go(
    pane: Pane, state: str, going: str, hold: str, reason: str, expected: str
) -> None:
    pane.enter(state)
    talks = hold != "none" and state != "finished"
    if talks:
        pane.types("where are we?")
    if state == "finished" or reason in HANDED:
        pane.hand_off()
    if going == "on":
        pane.types("keep going")
    if reason == "stop word":
        pane.types("stop")
    elif hold != "none":
        pane.types("and the tests?")
    pane.answers()
    pane.clock.seconds += QUIET_S[hold]
    assert pane.leaves(reason) == expected


@BOTH
@pytest.mark.feature("master-seat-words")
def test_a_handoff_word_after_keep_going_makes_the_same_handoff_count_again(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.hand_off()
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 900
    assert pane.leaves("handoff") == STAYS
    pane.types("handoff now")
    assert "HANDOFF ORDERED" in pane.told[-1]
    assert not keep_going.held(SESSION)
    pane.answers()
    pane.clock.seconds += 290
    assert pane.leaves("handoff") == STAYS
    pane.jobs.clear()
    pane.ran.clear()
    for claim in pane.tmp_path.glob("handoff-close-*.claim"):
        claim.unlink()
    pane.clock.seconds += 11
    assert pane.leaves("handoff") == GOES


@BOTH
@pytest.mark.feature("master-seat-words")
def test_a_handoff_given_after_keep_going_counts(pane: Pane) -> None:
    pane.enter("working")
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 900
    pane.hand_off()
    assert pane.leaves("handoff") == GOES


@BOTH
@pytest.mark.feature("master-seat-words")
def test_keep_going_typed_to_the_old_master_lifts_nothing_for_its_successor(pane: Pane) -> None:
    pane.enter("working")
    pane.types("keep going")
    pane.answers()
    assert pane.limited() == STAYS
    pane.clock.seconds += 900
    new = pane.environ | ({"AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0002"} if isinstance(pane, Normal) else {})
    assert not keep_going.held("sid-2")
    assert context_recycle.gate(*WORK, "sid-2", new) is not None


@BOTH
@pytest.mark.feature("master-seat-words")
def test_keep_going_ends_at_the_first_compaction_and_never_by_the_hold(pane: Pane) -> None:
    pane.enter("working")
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 7200
    assert keep_going.held(SESSION)
    assert pane.limited() == STAYS
    keep_going.compacted({"session_id": SESSION, "source": "compact"})
    context_recycle.directive(SESSION, pane.environ)
    assert not keep_going.held(SESSION)
    assert pane.limited() == GOES


@pytest.mark.parametrize(
    "words",
    [
        "check the queue",
        "<task-notification>done</task-notification>",
        '<channel source="inbox">keep going</channel>',
        "[swarm delivery] handoff now",
    ],
)
@BOTH
@pytest.mark.feature("master-seat-words")
def test_a_cron_a_delivery_and_a_notification_never_restart_the_hold(pane: Pane, words: str) -> None:
    order = {"tool_name": "CronCreate", "session_id": SESSION, "tool_input": {"prompt": "check the queue"}}
    assert scheduled_prompts.record(order)
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.clock.seconds += 250
    payload = {"session_id": SESSION, "prompt": words}
    hook_manager._quick_grace("typed", payload)
    his = hook_manager._keep_typed_time(payload)
    keep_going.tell(payload, hook_manager._operator_words(payload))
    hook_manager._swarm_heartbeat("working", words, None, SESSION, his)
    assert (keep_going.held(SESSION), pane.told) == (False, [])
    pane.answers()
    pane.clock.seconds += 50
    assert pane.pane_stop() == GOES


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_the_opening_of_a_launched_master_is_not_his_word(pane: Normal, monkeypatch: pytest.MonkeyPatch) -> None:
    pane.enter("starting")
    opening = {"session_id": "sid-new", "prompt": "You are the master of this swarm. Keep going from the handoff."}
    assert hook_manager._keep_typed_time(opening) is False
    hook_manager._operator_words(opening)
    assert hook_manager._keep_typed_time({"session_id": "sid-new", "prompt": "where are we?"}) is True


@BOTH
@pytest.mark.feature("master-seat-words")
def test_an_end_ordered_with_now_acts_at_once(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    assert (pane.pane_stop(), pane.pane_stop(now=True)) == (STAYS, GOES)


@pytest.fixture
def phone(pane: Pane, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The session of the master is a process that was started with Remote Control."""
    running = subprocess.Popen(["sh", "-c", "read -r line", "claude", "--remote-control", "master 1"], stdin=-1)
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: running.pid)
    yield
    running.kill()
    running.communicate()


def _leaves_after(pane: Pane, quiet: int) -> None:
    """The master stays one second short of ``quiet`` seconds after its answer and may go once they are over."""
    pane.clock.seconds += quiet - 1
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 1
    assert pane.pane_stop() == GOES


def _long(pane: Pane) -> int:
    """The seconds of the hold with Remote Control, which no quick swarm starts its master with."""
    return 900 if isinstance(pane, Normal) else 300


@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_the_five_minutes_count_from_its_answer_to_him(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.clock.seconds += 400
    assert pane.pane_stop() == STAYS
    pane.answers()
    _leaves_after(pane, 300)


@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_the_end_of_a_later_turn_he_did_not_start_never_counts_as_its_answer(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.clock.seconds += 200
    hook_manager._swarm_heartbeat(
        "working", "[swarm delivery] check the queue", {"session_id": SESSION}, SESSION, False
    )
    pane.answers()
    _leaves_after(pane, 99)


@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_second_message_waits_for_an_answer_of_its_own(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.types("and the tests?")
    pane.clock.seconds += 400
    assert pane.pane_stop() == STAYS
    pane.answers()
    _leaves_after(pane, 300)


@pytest.mark.parametrize("words", ["where are we?", "stop", "keep going"])
@pytest.mark.usefixtures("phone")
@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_with_remote_control_the_hold_lasts_fifteen_minutes_from_its_answer(pane: Pane, words: str) -> None:
    pane.enter("working")
    pane.types(words)
    pane.clock.seconds += 400
    pane.answers()
    _leaves_after(pane, _long(pane))


@pytest.mark.usefixtures("phone")
@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_after_his_handoff_word_the_hold_is_five_minutes_from_that_word(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.types("handoff now")
    typed = pane.clock.seconds
    pane.answers()
    _leaves_after(pane, 299)
    assert pane.clock.seconds == typed + 300
    pane.types("wait, one question")
    pane.answers()
    _leaves_after(pane, _long(pane))


@pytest.mark.usefixtures("phone")
@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_late_answer_to_his_handoff_word_ends_the_hold(pane: Pane) -> None:
    pane.enter("working")
    pane.types("handoff now")
    pane.clock.seconds += 400
    assert pane.pane_stop() == STAYS
    pane.answers()
    assert pane.pane_stop() == GOES


@pytest.mark.usefixtures("phone")
@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_dead_master_with_remote_control_is_replaced_at_once(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.hand_off()
    pane.answers()
    assert pane.leaves("dead") == GOES


@pytest.mark.usefixtures("phone")
@BOTH
@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_master_that_handed_off_keeps_its_tools_as_long_as_the_hold(pane: Pane) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.hand_off()
    pane.answers()
    pane.clock.seconds += _long(pane) - 1
    assert pane.limited() == STAYS
    pane.clock.seconds += 1
    assert pane.limited() == GOES


def _launched(pane: Normal, monkeypatch: pytest.MonkeyPatch) -> AgentRecord:
    """The master as a launch records it, with an execution of its own, in the front door seat."""
    name = pane.store.next_name(SLUG, MASTER, 1)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    pane.runtime.live = {name}
    record = AgentRecord(name, MASTER, MASTER, pane_id="w1:p1", seat="master@sw", harness="claude", started_at=1)
    pane.store.start_execution(SLUG, record)
    pane.store.seats.occupy(record.seat, name, 1)
    return record


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.parametrize("judge", [agent_steps._reap_agent, agent_steps._reap_admitted])
@pytest.mark.feature("master-seat-words")
def test_keep_going_after_a_finished_handoff_takes_the_master_back_unless_its_successor_sits(
    pane: Normal, judge: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched = _launched(pane, monkeypatch)
    name = launched.name
    pane.hand_off()
    assert pane.master.state == "finished"
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 900
    assert pane.reap(judge) == STAYS
    assert pane.master.state == "working"
    assert pane.store.seats.left(name, launched.seat) is False
    bound = tick_master._bound(pane.store, SLUG, pane.runtime, {}, pane.now_ms)
    assert bound is not None and bound.name == name
    pane.types("handoff now")
    pane.answers()
    pane.clock.seconds += 301
    assert pane.reap(judge) == GOES


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_a_master_his_keep_going_took_back_is_the_master_for_every_command_at_once(
    pane: Normal, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched = _launched(pane, monkeypatch)
    pane.hand_off()
    assert master_fence.Seats(SLUG, pane.store, {}).live == []
    pane.types("keep going")
    assert pane.master.state == "working"
    seats = master_fence.Seats(SLUG, pane.store, {})
    assert (seats.live, seats.lead) == ([launched.seat], launched.seat)
    assert seats.writer(launched.name) == launched.seat


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_an_old_finished_copy_never_puts_out_a_master_his_keep_going_took_back(
    pane: Normal, monkeypatch: pytest.MonkeyPatch
) -> None:
    _launched(pane, monkeypatch)
    pane.hand_off()
    old = pane.master
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 900
    pane.store.put_agent(SLUG, old)
    assert pane.reap() == STAYS
    assert pane.master.state == "working"


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_keep_going_never_takes_back_a_seat_its_successor_already_holds(pane: Normal) -> None:
    pane.enter("finished")
    pane.hand_off()
    pane.types("keep going")
    pane.answers()
    pane.clock.seconds += 301
    live = {NAME}
    assert operator_grace.seats(pane.store, SLUG, live, pane.now_ms) == {"master@sw": NAME}
    successor = replace(pane.master, name="master@a1b2c3-0002", state="working", started_at=2)
    pane.store.put_agent(SLUG, successor)
    assert operator_grace.seats(pane.store, SLUG, live, pane.now_ms) == {}


def _full(*_arguments: Any) -> None:
    raise OSError("no space left on device")


@BOTH
@pytest.mark.feature("master-seat-words")
def test_a_handoff_word_that_could_not_be_kept_leaves_keep_going_open(
    pane: Pane, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane.enter("working")
    pane.types("keep going")
    monkeypatch.setattr(keep_going, "_keep_word", _full)
    pane.types("handoff now")
    assert keep_going.held(SESSION)


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_a_handoff_whose_time_could_not_be_kept_still_counts(pane: Normal, monkeypatch: pytest.MonkeyPatch) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    monkeypatch.setattr(typed_time, "keep_handed", _full)
    with pytest.raises(OSError, match="no space"):
        pane.hand_off()
    pane.clock.seconds += 301
    assert pane.leaves("handoff") == GOES


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_with_no_store_the_hold_lasts_until_his_message_is_answered(
    pane: Normal, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unset() -> None:
        raise SwarmError("no store is set")

    pane.enter("working")
    pane.types("where are we?")
    monkeypatch.setattr("scripts.swarm.store.connect", unset)
    pane.clock.seconds += 301
    assert pane.pane_stop() == STAYS
    typed_time.keep_answered(SLUG, NAME, pane.now_ms)
    _leaves_after(pane, 300)


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_his_word_reaches_the_store_once_it_answers_and_the_newer_one_counts(pane: Normal) -> None:
    pane.enter("working")
    pane.types("keep going")
    said = pane.now_ms
    assert idle.last_order(pane.store.redis, SLUG, NAME) == (said, idle.KEEP)
    typed_time.keep_word(SLUG, NAME, (said + 5, idle.HANDOFF))
    assert operator_grace.lifted_at(pane.store.redis, SLUG, NAME) == 0
    typed_time.resend(pane.store.redis)
    assert idle.last_order(pane.store.redis, SLUG, NAME) == (said + 5, idle.HANDOFF)
    idle.order(pane.store.redis, SLUG, NAME, (said + 9, idle.KEEP))
    assert operator_grace.lifted_at(pane.store.redis, SLUG, NAME) == said + 9


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_a_master_seated_by_hand_is_held_by_the_same_rule(pane: Normal, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import master_coding

    pane.enter("working")
    for key in pane.environ:
        monkeypatch.delenv(key, raising=False)
    pane.environ = {}
    master_coding.record_seat(SESSION, SLUG, NAME)
    pane.types("where are we?")
    pane.answers()
    pane.clock.seconds += 10
    assert (pane.leaves("pane stop"), pane.leaves("account move")) == (STAYS, STAYS)
    assert pane.ran[0][1] >= 300


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-seat-words")
def test_a_stray_master_he_talks_to_is_held_and_reaped_once_he_is_quiet(pane: Normal) -> None:
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    config = SimpleNamespace(code="a1b2c3")
    names = SimpleNamespace(entry=lambda name: {"retired_at": 1})
    store = SimpleNamespace(agents=lambda slug: [], names=names, redis=pane.store.redis)
    pane.clock.seconds += 10
    (said,) = agent_steps._strays(SLUG, config, store, pane.runtime)
    assert said == f"holding stray {NAME}: {operator_grace.TALKING}"
    assert pane.runtime.reaped == []
    pane.clock.seconds += 300
    assert agent_steps._strays(SLUG, config, store, pane.runtime) == [f"reaped stray {NAME}"]


@pytest.mark.parametrize(("pane", "line", "readable", "reason", "expected"), UNSENT, indirect=["pane"])
@pytest.mark.feature("master-unsent-text-holds")
def test_a_live_master_never_leaves_while_his_unsent_text_stands_in_its_input_line(
    pane: Pane, line: str, readable: bool, reason: str, expected: str
) -> None:
    pane.shows("")
    pane.enter("working")
    pane.types("where are we?")
    if reason in HANDED:
        pane.hand_off()
    pane.answers()
    pane.clock.seconds += QUIET_S["none"]
    pane.shows(line, readable)
    until = pane.clock.seconds + 400

    def cleared() -> None:
        if pane.clock.seconds >= until:
            pane.shows("")

    pane.clock.watch = cleared
    assert pane.leaves(reason) == expected


@BOTH
@pytest.mark.feature("master-unsent-text-holds")
def test_the_300_seconds_start_again_when_his_text_goes_away_unsent(pane: Pane) -> None:
    pane.shows("")
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.clock.seconds += QUIET_S["none"]
    pane.shows("Keep going")
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 600
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 39
    pane.shows("")
    pane.clock.seconds += 1
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 299
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 2
    assert pane.pane_stop() == GOES


@BOTH
@pytest.mark.feature("master-unsent-text-holds")
def test_text_he_writes_before_his_first_message_holds_too(pane: Pane) -> None:
    pane.shows("Keep going")
    pane.enter("working")
    pane.answers()
    assert pane.pane_stop() == STAYS
    pane.shows("")
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 301
    assert pane.pane_stop() == GOES


@BOTH
@pytest.mark.feature("master-unsent-text-holds")
def test_a_handoff_word_seen_before_he_sent_it_still_counts_from_when_he_sent_it(pane: Pane) -> None:
    pane.enter("working")
    pane.shows("handoff now")
    pane.answers()
    assert pane.pane_stop() == STAYS
    pane.types("handoff now")
    pane.shows("")
    pane.answers()
    pane.clock.seconds += 60
    assert pane.pane_stop() == STAYS
    pane.clock.seconds += 241
    assert pane.pane_stop() == GOES


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-unsent-text-holds")
def test_text_in_the_pane_of_a_master_whose_process_ended_holds_nothing(
    pane: Normal, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _ended_pid()
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: pid)
    pane.shows("Keep going")
    pane.enter("working")
    pane.types("where are we?")
    pane.answers()
    pane.clock.seconds += QUIET_S["none"]
    assert not operator_grace.talks(SLUG, NAME, pane.store.redis)


@pytest.mark.parametrize("pane", ["normal"], indirect=True)
@pytest.mark.feature("master-unsent-text-holds")
def test_no_hook_and_no_gate_before_a_tool_call_reads_the_pane(pane: Normal) -> None:
    pane.shows("Keep going")
    pane.enter("working")
    pane.types("where are we?")
    pane.hand_off()
    before = pane.reads
    pane.limited()
    pane.answers()
    hook_manager._swarm_heartbeat("working", payload={"session_id": SESSION})
    assert pane.reads == before
