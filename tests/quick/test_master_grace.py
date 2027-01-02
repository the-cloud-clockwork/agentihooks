"""The operator's 300 second grace for a quick swarm master: every path that ends or replaces it waits for him, a handoff
given meanwhile completes itself, and only words he typed restart the counter. No Redis runs on this computer."""

import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import hooks.context.context_recycle as recycle
from hooks import hook_manager
from hooks.context import scheduled_prompts
from hooks.lifecycle import handoff_close, refresh
from scripts.profiles import binding
from scripts.quick import cli, launch, paths, registry, tick
from scripts.swarm import operator_grace
from tests.quick.test_no_redis import SEATS, Host, _default, _elsewhere, host

pytestmark = pytest.mark.unit
_fixture = host

SESSION = "sid-1"
AGES = pytest.mark.parametrize(("age", "held"), [(10, True), (301, False)])
OPENING = "You are the master of this quick swarm. Continue from the handoff."


class Clock:
    """The time every reader sees; a sleep moves it and first runs what is due at that second."""

    def __init__(self) -> None:
        self.seconds = 0.0
        self.sleeps = 0
        self.watch: Callable[[], None] = lambda: None

    def ns(self) -> int:
        return 1_800_000_000_000_000_000 + int(self.seconds * 1_000_000_000)

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.seconds += seconds
        self.watch()


class Seat:
    """The seat of the ``host`` fixture with the hooks of its session and the jobs its stops start."""

    def __init__(self, host: Host, clock: Clock) -> None:
        self.host, self.clock = host, clock
        self.jobs: list[Callable[[], None]] = []
        self.started: list[Callable[..., Any]] = []

    def types(self, words: str = "where are we?") -> None:
        hook_manager._quick_grace("typed", {"session_id": SESSION, "prompt": words})

    def works(self) -> None:
        hook_manager._quick_grace("worked", {"session_id": SESSION})

    def answers(self) -> None:
        hook_manager._quick_grace("answered", {"session_id": SESSION})

    def talked(self, age: float) -> None:
        self.types()
        self.answers()
        self.clock.seconds += age

    def stops(self) -> bool:
        self.answers()
        return handoff_close.on_stop({"session_id": SESSION})

    def fork(self, func: Callable[..., Any], *args: Any, **options: Any) -> None:
        self.started.append(func)
        self.jobs.append(lambda: func(*args))

    def run(self, *argv: str) -> int:
        return cli.main(list(argv), self.host.environ)

    def force(self) -> int:
        return cli.main(["relaunch", "master", "--folder", str(self.host.folder), "--force"], _elsewhere(self.host))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(time, "time_ns", found.ns)
    monkeypatch.setattr(time, "sleep", found.sleep)
    return found


@pytest.fixture
def seat(host: Host, clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Seat:
    found = Seat(host, clock)
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_AGENT_NAME", handoff_close.CLOSE_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in host.environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(handoff_close, "_home", lambda: tmp_path)
    monkeypatch.setattr(handoff_close, "_closing_marker", lambda pid, environ: tmp_path / "closing")
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", os.getpid)
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {})
    monkeypatch.setattr("hooks._async.fork_and_call", found.fork)
    _default(monkeypatch, launch.force, "end", lambda name: setattr(host, "alive", False))
    _default(monkeypatch, launch.force, "sleep", lambda seconds: None)
    return found


@AGES
@pytest.mark.feature("quick-master-operator-grace")
def test_a_handoff_is_accepted_and_held_while_the_operator_talks(
    seat: Seat, capsys: pytest.CaptureFixture[str], age: int, held: bool
) -> None:
    seat.talked(age)
    assert seat.run("handoff") == 0
    said = capsys.readouterr().out
    assert (operator_grace.HELD[1] in said, "ends at its next stop" in said) == (held, not held)
    assert seat.host.record().state == registry.PENDING


@AGES
@pytest.mark.feature("quick-master-operator-grace")
def test_an_accepted_handoff_completes_itself_once_he_has_been_quiet(seat: Seat, age: int, held: bool) -> None:
    seat.talked(age)
    assert seat.run("handoff") == 0
    assert seat.stops() is True
    running: list[bool | None] = []
    seat.clock.watch = lambda: running.append(seat.host.alive)
    seat.jobs[0]()
    assert all(running) and bool(running) is held
    assert 300 <= seat.clock.seconds < 310
    assert len(seat.host.openings) == 1
    assert (seat.host.record().state, seat.host.record().session_id) == (registry.READY, "successor-session")


@pytest.mark.feature("quick-master-operator-grace")
def test_a_message_typed_while_the_handoff_waits_restarts_the_counter(seat: Seat) -> None:
    seat.talked(10)
    assert seat.run("handoff") == 0
    assert seat.stops() is True
    typed: list[float] = []

    def talk() -> None:
        if seat.clock.seconds >= 200 and not typed:
            typed.append(seat.clock.seconds)
            seat.types("one more thing")
            assert seat.stops() is False

    seat.clock.watch = talk
    seat.jobs[0]()
    assert typed[0] + 300 <= seat.clock.seconds < typed[0] + 310
    assert len(seat.jobs) == 1 and len(seat.host.openings) == 1


@pytest.mark.parametrize(
    "words",
    [
        "check the queue",
        "<task-notification>done</task-notification>",
        '<channel source="inbox">a message</channel>',
        tick.NUDGE,
        tick.ROOM.format(count=2),
        OPENING,
        f"{binding.PROMPT}\n\n{OPENING}",
    ],
)
@pytest.mark.feature("quick-master-operator-grace")
def test_a_cron_a_delivery_a_tick_text_and_an_opening_never_restart_the_counter(seat: Seat, words: str) -> None:
    order = {"tool_name": "CronCreate", "session_id": SESSION, "tool_input": {"prompt": "check the queue"}}
    assert scheduled_prompts.record(order)
    paths.opening(seat.host.folder, "master").write_text(OPENING)
    seat.talked(250)
    seat.types(words)
    seat.answers()
    seat.clock.seconds += 51
    assert seat.run("stop") == 0


@pytest.mark.feature("quick-master-operator-grace")
def test_an_answer_that_still_runs_holds_until_it_ends_or_the_session_hangs(seat: Seat) -> None:
    seat.types()
    seat.clock.seconds = 290
    seat.works()
    for second in (400, 889):
        seat.clock.seconds = second
        assert seat.run("stop") == 2
    seat.answers()
    seat.types()
    seat.clock.seconds += 601
    assert seat.run("stop") == 0


@AGES
@pytest.mark.feature("quick-master-operator-grace")
def test_a_forced_relaunch_is_refused_while_the_operator_talks(
    seat: Seat, capsys: pytest.CaptureFixture[str], age: int, held: bool
) -> None:
    seat.talked(age)
    assert seat.force() == (2 if held else 0)
    assert (f"master stays in its seat: {operator_grace.TALKING}" in capsys.readouterr().err) is held
    assert (seat.host.record().session_id, seat.host.alive) == ("first-master" if held else "successor-session", True)


@AGES
@pytest.mark.feature("quick-master-operator-grace")
def test_a_stop_is_refused_while_the_operator_talks_and_now_acts_at_once(
    seat: Seat, capsys: pytest.CaptureFixture[str], age: int, held: bool
) -> None:
    seat.talked(age)
    assert seat.run("stop") == (2 if held else 0)
    assert ("agentihooks quick stop --now" in capsys.readouterr().err) is held
    assert (registry.load(seat.host.folder) is not None) is held
    if held:
        assert seat.run("stop", "--now") == 0
        assert registry.load(seat.host.folder) is None


@AGES
@pytest.mark.feature("quick-master-operator-grace")
def test_the_close_after_a_quota_handoff_waits_for_the_operator(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, age: int, held: bool
) -> None:
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {SESSION: {"status": "handed_off"}})
    seat.talked(age)
    assert seat.stops() is True
    seat.jobs[0]()
    assert (seat.clock.sleeps > 0) is held
    assert seat.clock.seconds >= 300 and seat.host.alive is False


@AGES
@pytest.mark.feature("session-refresh-never-loses-a-session")
def test_a_session_refresh_never_restarts_a_quick_seat(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, age: int, held: bool
) -> None:
    monkeypatch.setattr(refresh, "latest_affecting_change", lambda home: 2.0)
    monkeypatch.setattr(refresh, "process_started_at", lambda pid: 1.0)
    seat.talked(age)
    environ = {**seat.host.environ, refresh.LAUNCH_ENV: "1"}
    assert refresh.due({"session_id": SESSION}, environ, tmp_path, 1) is False
    assert refresh.due({"session_id": SESSION}, {refresh.LAUNCH_ENV: "1"}, tmp_path, 1) is True


@pytest.mark.feature("quick-master-operator-grace")
def test_past_the_context_limit_only_a_held_master_that_handed_off_keeps_its_tools(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(recycle, "AGENTIHOOKS_HOME", tmp_path / "recycle")
    monkeypatch.setattr(recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(recycle, "used_tokens", lambda session_id: 700_000)

    def refused() -> bool:
        return recycle.gate("Bash", {"command": "git fetch"}, SESSION, seat.host.environ) is not None

    seat.talked(10)
    assert refused()
    assert seat.run("handoff") == 0
    assert not refused()
    seat.clock.seconds = 301
    assert refused()


@pytest.mark.feature("quick-master-operator-grace")
def test_a_dead_master_is_replaced_at_once(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    ended = subprocess.Popen(["true"])
    ended.wait()
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: ended.pid)
    seat.talked(10)
    assert seat.run("handoff") == 0
    assert seat.stops() is True
    seat.host.alive = False
    seat.jobs[0]()
    assert seat.clock.sleeps == 0 and seat.host.record().session_id == "successor-session"


@pytest.mark.feature("quick-master-operator-grace")
def test_a_forced_relaunch_of_a_dead_master_is_never_held(seat: Seat) -> None:
    seat.talked(10)
    seat.host.alive = False
    assert seat.force() == 0
    assert seat.host.record().session_id == "successor-session"


@pytest.mark.parametrize("taken_back", ["adopted", "stopped"])
@pytest.mark.feature("quick-master-operator-grace")
def test_a_handoff_taken_back_while_it_waits_ends_nothing(seat: Seat, tmp_path: Path, taken_back: str) -> None:
    seat.talked(10)
    assert seat.run("handoff") == 0
    assert seat.stops() is True
    if taken_back == "adopted":
        registry.adopt(seat.host.folder, "master", SEATS["master"], "first-master")
    else:
        assert seat.run("stop", "--now") == 0
    seat.jobs[0]()
    assert seat.host.alive is True and seat.host.openings == []
    assert list(tmp_path.glob("handoff-close-*.claim")) == []


@pytest.mark.parametrize("host", ["eng-1"], indirect=True)
@pytest.mark.feature("quick-master-operator-grace")
def test_an_engineers_handoff_is_never_held(seat: Seat, capsys: pytest.CaptureFixture[str]) -> None:
    seat.talked(10)
    assert seat.run("handoff") == 0
    assert "ends at its next stop" in capsys.readouterr().out
    assert seat.stops() is True
    assert seat.started == [handoff_close.close_and_relaunch]


@pytest.mark.feature("quick-master-operator-grace")
def test_the_grace_is_the_one_of_a_ledger_swarm(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_grace, "GRACE_MS", 5_000)
    seat.talked(10)
    assert seat.run("stop") == 0
    assert registry.load(seat.host.folder) is None


@pytest.mark.parametrize("second", [299, 300, 301])
@pytest.mark.feature("quick-master-operator-grace")
def test_accepted_handoff_releases_from_typing_despite_an_old_answer(seat: Seat, second: int) -> None:
    from scripts.quick import grace

    seat.answers()
    seat.clock.seconds = 1
    seat.types()
    seat.clock.seconds = 11
    assert seat.run("handoff") == 0
    seat.clock.seconds = second + 1
    seat.works()
    assert grace.held(seat.host.folder) is (second < 300)


@pytest.mark.feature("quick-master-operator-grace")
def test_a_late_answer_after_an_accepted_handoff_gives_him_five_minutes_and_no_later_stop_adds_any(seat: Seat) -> None:
    from scripts.quick import grace

    seat.types()
    seat.clock.seconds = 10
    assert seat.run("handoff") == 0
    seat.clock.seconds = 290
    seat.answers()
    seat.clock.seconds = 400
    seat.answers()
    seat.clock.seconds = 589
    assert grace.held(seat.host.folder)
    seat.clock.seconds = 590
    assert not grace.held(seat.host.folder)


@pytest.mark.parametrize("fault", [FileNotFoundError("herdr"), subprocess.TimeoutExpired("herdr", 30)])
@pytest.mark.feature("quick-master-operator-grace")
def test_a_pane_that_cannot_be_told_changes_nothing_of_the_hold(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, fault: Exception
) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    asked = Mock(side_effect=fault)
    monkeypatch.setattr(herdr_host, "prompt", asked)
    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Explain the remaining work")
    seat.clock.seconds = 320
    seat.works()
    assert grace.held(seat.host.folder)
    asked.assert_called_once()
    seat.answers()
    seat.clock.seconds = 620
    assert not grace.held(seat.host.folder)


@pytest.mark.feature("quick-master-operator-grace")
def test_a_new_unanswered_message_is_named_once_and_keeps_its_grace(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or True)
    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Please explain why the crew has no master")
    for second in (319, 320, 321):
        seat.clock.seconds = second
        seat.works()
        assert grace.held(seat.host.folder)
    assert len(notices) == 1
    assert "Please explain why the crew has no master" in notices[0]
    seat.answers()
    assert grace.held(seat.host.folder)
    seat.clock.seconds = 621
    assert not grace.held(seat.host.folder)


@pytest.mark.feature("quick-master-operator-grace")
def test_a_hold_past_fifteen_minutes_explains_its_reason_once(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or True)
    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Please finish the answer before handing off")
    seat.clock.seconds = 899
    seat.works()
    assert grace.held(seat.host.folder)
    notices.clear()
    for second in (911, 921):
        seat.clock.seconds = second
        seat.works()
        assert grace.held(seat.host.folder)
    assert len(notices) == 1
    assert "15 minutes" in notices[0]
    assert "unanswered" in notices[0]
    assert "Please finish the answer before handing off" in notices[0]


@pytest.mark.feature("quick-master-operator-grace")
def test_a_failed_hold_notice_is_retried_without_repeating_a_successful_notice(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or len(notices) > 1)
    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Explain the remaining work")
    seat.clock.seconds = 320
    seat.works()
    for _ in range(3):
        assert grace.held(seat.host.folder)
    assert len(notices) == 2


@pytest.mark.feature("quick-master-operator-grace")
def test_a_hold_notice_omits_a_message_the_secret_scanner_refuses(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or True)
    seat.talked(10)
    assert seat.run("handoff") == 0
    monkeypatch.setattr("hooks.secrets.scan", lambda text, mode: ["refused"])
    seat.clock.seconds = 20
    seat.types("private words that must not be repeated")
    seat.clock.seconds = 320
    seat.works()
    assert grace.held(seat.host.folder)
    assert "[message omitted]" in notices[0]
    assert "private words" not in notices[0]
    assert "private words" not in (paths.seat_dir(seat.host.folder, "master") / "message.at").read_text()


@pytest.mark.parametrize("withdrawal", ["adopt", "keep going"])
@pytest.mark.feature("quick-master-operator-grace")
def test_a_withdrawn_handoff_never_shortens_a_later_answers_grace(seat: Seat, withdrawal: str) -> None:
    from scripts.quick import grace
    from scripts.swarm import idle

    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Explain the remaining work")
    if withdrawal == "adopt":
        registry.set_state(seat.host.folder, "master", registry.READY)
    else:
        grace.keep_word(seat.host.folder, idle.KEEP)
    seat.clock.seconds = 200
    seat.answers()
    seat.clock.seconds = 320
    assert grace.held(seat.host.folder)
    seat.clock.seconds = 500
    assert not grace.held(seat.host.folder)


@pytest.mark.feature("quick-master-operator-grace")
def test_each_new_hold_reports_the_same_unanswered_words_once(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or True)
    for start in (0, 1000):
        seat.clock.seconds = start
        seat.types()
        seat.answers()
        seat.clock.seconds += 10
        assert seat.run("handoff") == 0
        seat.clock.seconds += 10
        seat.types("Explain the remaining work")
        seat.clock.seconds += 300
        seat.works()
        assert grace.held(seat.host.folder)
        assert grace.held(seat.host.folder)
    assert len(notices) == 2
    assert notices[0] == notices[1]


@pytest.mark.parametrize(
    ("alive", "status", "typed"),
    [(False, "idle", ""), (None, "idle", ""), (True, "working", ""), (True, "idle", "draft")],
)
@pytest.mark.feature("quick-master-operator-grace")
def test_a_hold_notice_never_types_into_a_bare_busy_or_typed_pane(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, alive: bool | None, status: str, typed: str
) -> None:
    from scripts import herdr_host
    from scripts.quick import grace

    notices: list[str] = []
    monkeypatch.setattr(herdr_host, "prompt", lambda pane, text, environ: notices.append(text) or True)
    seat.talked(10)
    assert seat.run("handoff") == 0
    seat.clock.seconds = 20
    seat.types("Explain the remaining work")
    seat.clock.seconds = 920
    seat.works()
    seat.host.alive = alive
    monkeypatch.setattr(seat.host, "status", lambda pane: status)
    monkeypatch.setattr(seat.host, "typed", lambda pane: typed)
    assert grace.held(seat.host.folder)
    assert not notices


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_real_compaction_withdraws_a_quick_handoff_asked_for_the_context_limit(tmp_path: Path) -> None:
    from scripts.quick import grace, paths
    from scripts.quick.layout import MASTER

    paths.seat_dir(tmp_path, MASTER).mkdir(parents=True)
    grace.keep(tmp_path, grace.HANDED)
    grace.keep_reason(tmp_path, "recycle")
    notice = grace.note_compaction(tmp_path)
    assert notice is not None and "stay" in notice and "limit counts again" in notice
    assert grace.withdrawn(tmp_path) is True


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_compaction_never_withdraws_a_quick_handoff_the_operator_ordered(tmp_path: Path) -> None:
    from scripts.quick import grace, paths
    from scripts.quick.layout import MASTER

    paths.seat_dir(tmp_path, MASTER).mkdir(parents=True)
    grace.keep(tmp_path, grace.HANDED)
    grace.keep_reason(tmp_path, "operator")
    assert grace.note_compaction(tmp_path) is None
    assert grace.withdrawn(tmp_path) is False


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_compaction_never_withdraws_a_quick_handoff_with_no_reason_given(tmp_path: Path) -> None:
    from scripts.quick import grace, paths
    from scripts.quick.layout import MASTER

    paths.seat_dir(tmp_path, MASTER).mkdir(parents=True)
    grace.keep(tmp_path, grace.HANDED)
    assert grace.note_compaction(tmp_path) is None
    assert grace.withdrawn(tmp_path) is False


@pytest.mark.feature("master-grace-compaction-word-wins")
def test_a_quick_master_at_the_limit_stays_after_a_compaction(tmp_path: Path) -> None:
    from scripts.quick import grace, paths
    from scripts.quick.layout import MASTER

    paths.seat_dir(tmp_path, MASTER).mkdir(parents=True)
    grace.keep(tmp_path, grace.HANDED)
    grace.keep_reason(tmp_path, "recycle")
    assert grace.note_compaction(tmp_path) is not None
    assert grace.withdrawn(tmp_path) is True


@pytest.mark.feature("master-grace-compaction-word-wins")
def test_an_ordered_quick_handoff_goes_after_a_compaction(tmp_path: Path) -> None:
    from scripts.quick import grace, paths
    from scripts.quick.layout import MASTER
    from scripts.swarm import idle

    paths.seat_dir(tmp_path, MASTER).mkdir(parents=True)
    grace.keep(tmp_path, grace.HANDED)
    grace.keep_reason(tmp_path, "recycle")
    grace.keep_word(tmp_path, idle.HANDOFF)
    assert grace.note_compaction(tmp_path) is None
    assert grace.withdrawn(tmp_path) is False
