"""The task completion round of a quick swarm: started by the quick tick's checks, judged by a session of its own, poked
into the master's room, held one round later, all in the quick folder."""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.headless import profile_run
from scripts.quick import cli, completion, paths, registry, reviewer, room, tick
from scripts.quick.layout import MASTER
from scripts.swarm import limits
from tests.quick.test_room_tick_launch import FakeHerdr

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
ROUND = timedelta(minutes=30)
SHIPPED = {"task": "ship the login", "state": "proven", "saw": "abc123", "missing": "", "who": "nobody", "moved": True}
HALF = {
    "task": "ship the search",
    "state": "half done",
    "saw": "branch search",
    "missing": "it is on no release",
    "who": "nobody",
    "moved": False,
}


class Judge:
    """The reviewer's answers, one per round, and what each round gave it."""

    def __init__(self, *answers: list[dict[str, Any]] | None) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, list[dict[str, Any]]]] = []

    def __call__(self, swarm: registry.Swarm, listed: str, before: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        self.asked.append((listed, before))
        return self.answers.pop(0)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def refuse(*_: Any, **__: Any) -> None:
        pytest.fail("a quick swarm asked for the scheduler or a swarm store")

    monkeypatch.setattr(limits, "Popen", refuse)
    monkeypatch.setattr("scripts.swarm.store.connect", refuse)
    monkeypatch.setattr("scripts.scheduler.commands.connect", refuse)
    quick = tmp_path / "quick-6d0c893d"
    seats = (
        registry.Seat(1, MASTER, "w1:p1", "claude", "quick-6d0c893d-master", session_id="first"),
        registry.Seat(2, "eng-1", "w1:p2", "codex", "quick-6d0c893d-eng-1"),
    )
    registry.save(quick, registry.Swarm("quick-6d0c893d", str(tmp_path), seats))
    paths.create(quick, [MASTER, "eng-1"])
    return quick


def _listed(folder: Path) -> None:
    paths.task_list(folder).write_text("ship the login\nship the search\n")


def _told(folder: Path) -> list[str]:
    return [str(line["text"]) for line in room.unread(folder, MASTER)]


def _log(folder: Path) -> list[str]:
    return (paths.completion(folder) / "log.md").read_text().splitlines()


@pytest.mark.feature("quick-completion-check")
def test_the_round_names_only_the_half_done_task_and_holds_it_one_round_later(folder: Path) -> None:
    _listed(folder)
    judge = Judge([SHIPPED, HALF], [SHIPPED, HALF], [SHIPPED, HALF])
    assert completion.review(folder, judge, NOW) == "1 of 2 tasks not finished"
    [poke] = _told(folder)
    assert "- ship the search: half done. Missing: it is on no release. On it: nobody." in poke
    assert "ship the login" not in poke and "HELD" not in poke
    assert limits.opened(str(folder)) == [] and limits.refusal(str(folder), NOW) == ""

    assert completion.review(folder, judge, NOW + ROUND) == "1 of 2 tasks not finished"
    [held] = limits.opened(str(folder))
    assert held.words == "Completion check: ship the search"
    [poke] = _told(folder)
    assert f"HELD as {held.id}" in poke and "ship the login" not in poke
    assert held.id in limits.refusal(str(folder), NOW + ROUND)
    assert judge.asked[1][0] == "ship the login\nship the search"
    assert [row["state"] for row in judge.asked[1][1]] == ["proven", "half done"]

    completion.review(folder, judge, NOW + 2 * ROUND)
    assert limits.opened(str(folder)) == [held]
    assert _log(folder)[0] == "2026-12-23 09:00 UTC: 1 of 2 tasks not finished"


@pytest.mark.feature("quick-completion-check")
@pytest.mark.parametrize(
    "change",
    [{"who": "eng-1, branch search"}, {"moved": True}, {"state": "not done"}, {"state": "done"}, None],
    ids=["somebody-on-it", "moved", "state-changed", "finished", "off-the-list"],
)
def test_a_hold_ends_when_the_task_moves_has_somebody_on_it_or_leaves_the_list(
    folder: Path, change: dict[str, Any] | None
) -> None:
    _listed(folder)
    after = [SHIPPED] if change is None else [SHIPPED, {**HALF, **change}]
    judge = Judge([HALF], [HALF], after)
    for number in range(3):
        completion.review(folder, judge, NOW + number * ROUND)
    assert limits.opened(str(folder)) == []
    assert limits.kept(str(folder))[0].state == limits.DROPPED


@pytest.mark.feature("quick-completion-check")
def test_a_task_an_expert_was_started_on_is_held_again_when_it_still_does_not_move(folder: Path) -> None:
    _listed(folder)
    judge = Judge([HALF], [HALF], [HALF])
    completion.review(folder, judge, NOW)
    completion.review(folder, judge, NOW + ROUND)
    [first] = limits.opened(str(folder))
    limits.refusal(str(folder), NOW + ROUND, expert=True)
    assert limits.refusal(str(folder), NOW + ROUND) == ""
    completion.review(folder, judge, NOW + 2 * ROUND)
    [second] = limits.opened(str(folder))
    assert second.id != first.id and second.id in limits.refusal(str(folder), NOW + 2 * ROUND)


@pytest.mark.feature("quick-completion-check")
def test_a_task_the_reviewer_could_not_look_at_is_told_once_and_keeps_its_hold(folder: Path) -> None:
    _listed(folder)
    blind = {**HALF, "state": "not checked", "missing": "the forge did not answer"}
    unread = {**blind, "task": "the plan doc"}
    judge = Judge([HALF], [HALF], [blind, unread], [blind, unread])
    completion.review(folder, judge, NOW)
    completion.review(folder, judge, NOW + ROUND)
    held = limits.opened(str(folder))
    _told(folder)
    completion.review(folder, judge, NOW + 2 * ROUND)
    [poke] = _told(folder)
    assert "- the plan doc: not checked. Missing: the forge did not answer." in poke and "ship the search" not in poke
    completion.review(folder, judge, NOW + 3 * ROUND)
    assert _told(folder) == [] and limits.opened(str(folder)) == held


@pytest.mark.feature("quick-completion-check")
def test_an_empty_list_is_told_once_costs_no_reviewer_and_still_logs_each_round(folder: Path) -> None:
    judge = Judge()
    assert completion.review(folder, judge, NOW) == completion.review(folder, judge, NOW + ROUND) == "no task pending"
    [told] = _told(folder)
    assert str(paths.task_list(folder)) in told
    assert judge.asked == []
    assert _log(folder) == ["2026-12-23 09:00 UTC: no task pending", "2026-12-23 09:30 UTC: no task pending"]


@pytest.mark.feature("quick-completion-check")
def test_a_round_with_every_task_finished_sends_nothing(folder: Path) -> None:
    _listed(folder)
    assert completion.review(folder, Judge([SHIPPED]), NOW) == "no task pending"
    assert _told(folder) == []


@pytest.mark.feature("quick-completion-check")
def test_a_reviewer_that_fails_changes_no_hold_and_is_told_once_until_it_works_again(folder: Path) -> None:
    _listed(folder)
    judge = Judge([HALF], [HALF], None, None, [HALF], None)
    completion.review(folder, judge, NOW)
    completion.review(folder, judge, NOW + ROUND)
    held = limits.opened(str(folder))
    _told(folder)
    assert completion.review(folder, judge, NOW + 2 * ROUND) == "the reviewer failed"
    completion.review(folder, judge, NOW + 3 * ROUND)
    [told] = _told(folder)
    assert "could not run" in told and limits.opened(str(folder)) == held
    completion.review(folder, judge, NOW + 4 * ROUND)
    _told(folder)
    completion.review(folder, judge, NOW + 5 * ROUND)
    assert "could not run" in _told(folder)[0]


@pytest.mark.feature("quick-completion-check")
def test_two_rounds_never_run_on_one_folder_and_a_stopped_swarm_gets_none(folder: Path) -> None:
    _listed(folder)
    inner: list[str] = []

    def judge(*_: Any) -> list[dict[str, Any]]:
        inner.append(completion.review(folder, Judge(), NOW))
        registry.path(folder).unlink()
        return [HALF]

    assert completion.review(folder, judge, NOW) == "no quick swarm"
    assert inner == ["already running"] and room.waiting(folder, MASTER) == 0
    assert completion.review(folder, Judge(), NOW) == "no quick swarm"


@pytest.mark.feature("quick-completion-check")
def test_the_checks_start_a_round_every_thirty_minutes_through_a_handoff_and_tell_the_idle_master(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(completion, "Popen", lambda command, **options: started.append((command, options)))
    environ = {"AGENTIHOOKS_HOME": str(tmp_path / "home"), "HERDR_PANE_ID": "w1:p1"}
    paths.register(environ, "quick-gone0000", tmp_path / "gone")
    paths.register(environ, "quick-6d0c893d", folder)
    herdr = FakeHerdr()
    at = NOW.timestamp()
    room.post(folder, completion.SENDER, MASTER, "one line", 1)
    rows = tick.checks(environ, herdr, at)
    assert rows == [{"folder": str(folder), "seat": MASTER, "check": "started", "outcome": "room"}]
    assert herdr.prompts == [("w1:p1", tick.ROOM.format(count=1))]
    [(command, options)] = started
    assert command == [sys.executable, "-m", "scripts.quick.cli", "review", "--folder", str(folder)]
    assert options["cwd"] == str(tmp_path) and options["start_new_session"] is True
    registry.set_state(folder, MASTER, registry.PENDING)
    assert tick.checks(environ, herdr, at + 1500)[0]["check"] == "waiting"
    assert tick.checks(environ, herdr, at + 1795)[0] == {
        "folder": str(folder),
        "seat": MASTER,
        "check": "started",
        "outcome": registry.PENDING,
    }
    assert len(started) == 2 and len(herdr.prompts) == 1


@pytest.mark.feature("quick-completion-check")
def test_the_commands_run_the_checks_and_one_round_and_tell_the_master(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    herdr = FakeHerdr()
    monkeypatch.setattr(tick, "LiveHerdr", lambda environ: herdr)
    monkeypatch.setattr(tick, "checks", lambda environ: [{"checked": environ["HOME"]}])
    environ = {"HOME": str(tmp_path)}
    assert cli.main(["tick", "--checks"], environ) == 0
    assert capsys.readouterr().out == json.dumps([{"checked": str(tmp_path)}]) + "\n"
    assert cli.main(["review", "--folder", str(folder)], environ) == 0
    assert capsys.readouterr().out == "no task pending\n"
    assert herdr.prompts == [("w1:p1", tick.ROOM.format(count=1))]


@pytest.mark.feature("quick-completion-check")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_reviewer_is_a_read_only_session_of_its_own_on_the_harness_of_the_master(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []
    answer = json.dumps({"tasks": [HALF]})

    def execute(argv: list[str], env: dict[str, str], run_dir: Path, timeout: float) -> int:
        seen.append((argv, env))
        text = json.dumps({"type": "result", "structured_output": json.loads(answer)}) if harness == "claude" else ""
        (run_dir / profile_run.TRANSCRIPT).write_text(text)
        (run_dir / profile_run.CODEX_LAST_MESSAGE).write_text(answer)
        return 0

    monkeypatch.setattr(profile_run, "execute", execute)
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: None)
    swarm = registry.load(folder)
    assert swarm is not None
    swarm = replace(swarm, seats=(replace(swarm.seats[0], harness=harness),))
    environ = {
        "PATH": "/bin",
        "HERDR_PANE_ID": "w1:p1",
        "AGENTIHOOKS_QUICK_DIR": str(folder),
        "AGENTIHOOKS_SWARM": "sw",
    }
    judge = reviewer.judge(folder, environ)
    assert judge(swarm, "ship the search", [HALF]) == [HALF]
    [(argv, env)] = seen
    asked = argv[argv.index("-p") + 1] if harness == "claude" else argv[-1]
    assert argv[:2] == ["agentihooks", harness]
    assert "never take the word of a master" in asked and "ship the search" in asked and str(tmp_path) in asked
    assert "it is on no release" in asked
    assert env == {"PATH": "/bin", "AGENTIHOOKS_WORKER_RUN": "1"}
    if harness == "claude":
        assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Bash" and "--strict-mcp-config" in argv
        [hook] = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PreToolUse"]
        command = str(hook["hooks"][0]["command"])
        assert hook["matcher"] == "Bash" and Path(command.split()[-1]).name == "pre-bash-no_shell_writes.py"
        assert Path(command.split()[-1]).is_file()
    else:
        assert argv[argv.index("--sandbox") + 1] == "workspace-write"
        assert argv[argv.index("--cd") + 1] == str(paths.completion(folder) / "run")


@pytest.mark.feature("quick-completion-check")
@pytest.mark.parametrize(("code", "output"), [(None, ""), (1, ""), (0, "no json"), (0, '{"tasks": [{"task": "x"}]}')])
def test_a_reviewer_that_ran_out_of_time_failed_or_answered_nonsense_gives_no_verdict(
    folder: Path, monkeypatch: pytest.MonkeyPatch, code: int | None, output: str
) -> None:
    def execute(argv: list[str], env: dict[str, str], run_dir: Path, timeout: float) -> int | None:
        (run_dir / profile_run.TRANSCRIPT).write_text(json.dumps({"type": "result", "result": output}))
        return code

    def unreachable(*_: Any, **__: Any) -> None:
        raise OSError("no git here")

    monkeypatch.setattr(profile_run, "execute", execute)
    monkeypatch.setattr(subprocess, "run", unreachable)
    swarm = registry.load(folder)
    assert swarm is not None
    assert reviewer.judge(folder, {})(swarm, "a task", []) is None
