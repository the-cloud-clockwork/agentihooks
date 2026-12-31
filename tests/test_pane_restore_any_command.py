"""A pane whose last command started an agent runs that same command again, whatever it is."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts import codex_router, install, pane_restore
from tests.test_pane_restore import (
    CLAUDE,
    CODEX,
    END,
    LIFE,
    NOW,
    OLD,
    Help,
    _agent,
    _environ,
    _journal,
    _run,
    _save_session,
    _start,
)

ANY = [
    "agentup -r",
    "agentup",
    "up2 --slot 3 'fix the bug'",
    "cd /srv && agenti --effort high",
    "agenti --route $(pick)",
    "agenti | tee log",
    "./start.sh work",
    "python3 start_agent.py",
    "for one in a; do agentup; done",
]


class Launch:
    """Stands in for the shell that reruns a command: records the line, the folder and what the launcher reads."""

    def __init__(self) -> None:
        self.ran: list[tuple[str, str]] = []
        self.carried: list[dict[str, object]] = []

    def __call__(self, line: str, cwd: str, environ: Mapping[str, str]) -> int:
        self.ran.append((line, cwd))
        if pane_restore.CARRIED in environ:
            self.carried.append(json.loads(environ[pane_restore.CARRIED]))
        return 0


def _launch(agent: str = "claude", *args: str) -> dict[str, object]:
    return {"event": "launch", "at": 100, "agent": agent, "args": list(args)}


def _main(home: Path, *args: str) -> tuple[int, Launch]:
    launch = Launch()
    return pane_restore.main(list(args), _environ(home), Help(), launch), launch


@pytest.fixture(autouse=True)
def saved_session(tmp_path: Path) -> Path:
    return _save_session(tmp_path)


@pytest.fixture(autouse=True)
def started_by_the_pane_shell(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    answer = [True]
    monkeypatch.setattr("hooks.context.account_sessions.started_by", lambda shell, start=None: answer[0])
    return answer


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("command", ANY)
def test_any_command_that_started_an_agent_runs_again_exactly_as_typed(
    tmp_path: Path, command: str, ended: bool
) -> None:
    events = [_start(command), _launch("claude", "--route", "claude-ai", "--slot", "1", "-r"), _agent(NOW, resume=())]
    _journal(tmp_path, *events, *([END] if ended else []))
    _, launch = _main(tmp_path, "restore", "--auto")
    assert launch.ran == [(command, "/work")]
    assert launch.carried == [{"conversation": NOW, "route": "", "extra": []}]


@pytest.mark.feature("pane-restore")
def test_the_command_stays_the_same_over_many_restarts(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("cd /srv && agentup"), _launch("claude", "--slot", "1"), _agent(NOW, resume=()))
    for _ in range(3):
        _, launch = _main(tmp_path, "restore", "--auto")
        assert launch.ran == [("cd /srv && agentup", "/work")]
        assert launch.carried[0]["conversation"] == NOW
        path.write_text(path.read_text().replace(LIFE, "9.9"))


@pytest.mark.feature("pane-restore")
def test_a_codex_launch_on_a_slot_runs_again_as_typed_and_keeps_its_slot(tmp_path: Path) -> None:
    typed = "agentup --codex --slot 2 -r"
    _journal(tmp_path, _start(typed), _launch("codex", "--slot", "", "resume"), _agent(NOW, resume=(), agent="codex"))
    _, launch = _main(tmp_path, "restore", "--auto")
    assert launch.ran == [(typed, "/work")]
    environ = _environ(tmp_path, AGENTIHOOKS_PANE_RESUME=json.dumps(launch.carried[0]))
    again = pane_restore.launching("codex", ["--slot", "2", "resume"], environ, Help())
    assert again == ["--slot", "2", "resume", NOW]


@pytest.mark.feature("pane-restore")
def test_a_codex_launch_brought_back_on_a_route_leaves_its_slot(tmp_path: Path) -> None:
    carried = json.dumps({"conversation": NOW, "route": "spare"})
    environ = _environ(tmp_path, AGENTIHOOKS_PANE_RESUME=carried)
    again = pane_restore.launching("codex", ["--slot=2", "resume"], environ, Help())
    assert again == ["--route", "spare", "resume", NOW]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("numbers", "age", "written", "back"),
    [((5,), "0", 0.0, True), ((5,), "4", 60.0, True), ((4,), "0", 0.0, False), ((5,), "9", 60.0, False)],
)
def test_the_copy_the_pane_shell_took_while_it_started_decides_after_herdr_wrote_its_session_again(
    tmp_path: Path, saved_session: Path, numbers: tuple[int, ...], age: str, written: float, back: bool
) -> None:
    started = int(LIFE.partition(".")[2]) / 1_000_000
    path = _journal(tmp_path, _start("agentup"), _launch(), _agent(NOW, resume=()))
    at_start = _save_session(tmp_path, numbers=numbers, written=started - 1000 + (1000 + written if written else 0))
    at_start.rename(path.with_suffix(".saved"))
    _save_session(tmp_path, written=started + 6)
    launch = Launch()
    pane_restore.main(["restore", "--auto"], _environ(tmp_path, AGENTIHOOKS_PANE_AGE=age), Help(), launch)
    assert bool(launch.ran) is back


@pytest.mark.feature("pane-restore")
def test_the_command_herdr_types_runs_the_typed_command_on_the_conversation_herdr_kept(tmp_path: Path) -> None:
    _journal(tmp_path, _start("agentup -r"), _launch("claude", "-r"), _agent(OLD, resume=()))
    _, launch = _main(tmp_path, "restore", "--agent", "claude", "--conversation", NOW)
    assert launch.ran == [("agentup -r", "/work")]
    assert launch.carried[0]["conversation"] == NOW


@pytest.mark.feature("pane-restore")
def test_a_named_route_and_more_arguments_reach_the_launcher_inside_any_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _journal(tmp_path, _start("agentup -r"), _launch("claude", "-r"), _agent(NOW, resume=()))
    _, launch = _main(tmp_path, "restore", "--route", "spare", "--", "--effort", "high")
    assert launch.ran == [("agentup -r", "/work")]
    assert launch.carried == [{"conversation": NOW, "route": "spare", "extra": ["--effort", "high"]}]
    capsys.readouterr()
    _journal(tmp_path, _start("agentup -r"), _launch("claude", "-r"), _agent(NOW, resume=()))
    assert _main(tmp_path, "restore", "--dry-run")[1].ran == []
    said = capsys.readouterr()
    assert said.out.strip() == "agentup -r"
    assert NOW in said.err


@pytest.mark.feature("pane-restore")
def test_a_command_whose_agent_reported_no_conversation_yet_runs_again_and_carries_none(tmp_path: Path) -> None:
    _journal(tmp_path, _start("codexup"), _launch("codex", "--route", "team"))
    _, launch = _main(tmp_path, "restore", "--auto")
    assert (launch.ran, launch.carried) == ([("codexup", "/work")], [])


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("args", [("-p", "one answer"), ("mcp", "list")])
@pytest.mark.parametrize("ended", [False, True])
def test_a_command_whose_launcher_ran_one_answer_or_a_subcommand_does_not_run_again(
    tmp_path: Path, args: tuple[str, ...], ended: bool
) -> None:
    _journal(tmp_path, _start("summary"), _launch("claude", *args), *([END] if ended else []))
    assert _main(tmp_path, "restore", "--auto")[1].ran == []


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "agent", "line"),
    [
        ("agentup", "claude", f"agentup --resume {NOW}"),
        ("agentup -r", "claude", f"agentup --resume {NOW}"),
        (f"up --slot 2 --resume {OLD}", "claude", f"up --slot 2 --resume {NOW}"),
        ("cd /srv && claude --effort high", "claude", f"cd /srv && claude --effort high --resume {NOW}"),
        ('cd /srv && claude --effort high "a; b"', "claude", f"cd /srv && claude --effort high --resume {NOW}"),
        ("codexup -m gpt-5 resume --last", "codex", f"codexup -m gpt-5 resume {NOW}"),
    ],
)
def test_a_command_that_starts_the_harness_itself_gets_the_conversation_behind_it(
    command: str, agent: str, line: str
) -> None:
    known = CODEX if agent == "codex" else CLAUDE
    assert pane_restore.compose(_run(command, agent=agent), NOW, known) == pane_restore.Plan(line=line)


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("agent", "args", "asked", "goes_on"),
    [
        ("claude", ["--route", "claude-ai", "--slot", "2", "-r"], {}, ["--route", "claude-ai", "--slot", "2"]),
        ("claude", ["--slot=2", "--effort", "high", "fix the bug"], {}, ["--slot=2", "--effort", "high"]),
        ("claude", ["--brand-new-option", "value", "-c"], {}, ["--brand-new-option", "value"]),
        ("claude", ["--brand-new-option", "fix the build"], {}, ["--brand-new-option"]),
        ("claude", ["--resume", OLD, "--model", "opus"], {}, ["--model", "opus"]),
        (
            "claude",
            ["--route", "claude-ai", "--slot", "2", "--effort", "high"],
            {"route": "spare", "extra": ["--model", "opus"]},
            ["--effort", "high", "--route", "spare", "--model", "opus"],
        ),
        ("codex", ["--route", "team", "-m", "gpt-5", "resume", "--last"], {}, ["--route", "team", "-m", "gpt-5"]),
    ],
)
def test_the_launcher_goes_on_with_the_carried_conversation(
    tmp_path: Path, agent: str, args: list[str], asked: dict[str, object], goes_on: list[str]
) -> None:
    environ = _environ(tmp_path, AGENTIHOOKS_PANE_RESUME=json.dumps({"conversation": NOW, **asked}))
    behind = ["resume", NOW] if agent == "codex" else ["--resume", NOW]
    assert pane_restore.launching(agent, args, environ, Help()) == [*goes_on, *behind]
    assert pane_restore.CARRIED not in environ


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("carried", ["", "{", "[1]"])
def test_a_launch_that_carries_nothing_keeps_its_arguments(tmp_path: Path, carried: str) -> None:
    ask = Help()
    args = ["-r", "fix the bug"]
    assert pane_restore.launching("claude", args, _environ(tmp_path, AGENTIHOOKS_PANE_RESUME=carried), ask) == args
    assert ask.calls == []


@pytest.mark.feature("pane-restore")
def test_the_launcher_tells_the_journal_of_its_pane_what_it_started(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("agentup -r", life=LIFE))
    pane_restore.launching("claude", ["--slot", "1", "-r"], _environ(tmp_path), Help())
    run = pane_restore.read(path)
    assert run is not None
    assert (run.command, run.launcher, run.launched) == ("agentup -r", "claude", ("--slot", "", "-r"))


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("args", "outline"),
    [
        (["--header", "Authorization: Bearer abc"], ("--header", "")),
        (["--api-key=abcdef", "--key", "abcdef"], ("--api-key=", "--key", "")),
        (["tok3nVALUE", "-p", "fix"], ("", "-p", "")),
        (["mcp", "list"], ("mcp", "list")),
    ],
)
def test_no_value_of_a_launch_reaches_the_journal(tmp_path: Path, args: list[str], outline: tuple[str, ...]) -> None:
    path = _journal(tmp_path, _start("mine", life=LIFE))
    pane_restore.launching("claude", args, _environ(tmp_path), Help())
    run = pane_restore.read(path)
    assert run is not None
    assert run.launched == outline
    assert "abc" not in path.read_text() and "tok3n" not in path.read_text()


@pytest.mark.feature("pane-restore")
def test_only_the_first_launch_of_a_restored_line_goes_on_with_the_conversation(tmp_path: Path) -> None:
    _journal(tmp_path, _start("agentup; agentup", kind="restored", life=LIFE), _launch(), _agent(NOW, resume=()))
    carried = {"AGENTIHOOKS_PANE_RESUME": json.dumps({"conversation": NOW})}
    first = pane_restore.launching("claude", ["-r"], _environ(tmp_path, **carried), Help())
    second = pane_restore.launching("claude", ["-r"], _environ(tmp_path, **carried), Help())
    assert (first, second) == (["--resume", NOW], ["-r"])


@pytest.mark.feature("pane-restore")
def test_the_arguments_of_a_command_kept_out_of_history_stay_out_of_the_journal(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("", kind="private", life=LIFE))
    pane_restore.launching("claude", ["a private word"], _environ(tmp_path), Help())
    assert "a private word" not in path.read_text()


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("why", ["another agent", "a launcher pane", "another shell", "switched off"])
def test_a_launch_that_is_not_the_last_command_of_the_pane_writes_nothing(
    tmp_path: Path, started_by_the_pane_shell: list[bool], why: str
) -> None:
    path = _journal(tmp_path, _start("agentup", life="7.7" if why == "another shell" else LIFE))
    before = path.read_text()
    started_by_the_pane_shell[0] = why != "another agent"
    more = {
        "a launcher pane": {"AGENTIHOOKS_TERMINAL_LAUNCH": "1"},
        "switched off": {"AGENTIHOOKS_PANE_RESTORE": "off"},
    }.get(why, {})
    pane_restore.launching("claude", [], _environ(tmp_path, **more), Help())
    assert path.read_text() == before


@pytest.mark.feature("pane-restore")
def test_a_journal_that_cannot_be_written_never_stops_a_launch(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("agentup", life=LIFE))
    path.chmod(0o400)
    path.parent.chmod(0o500)
    try:
        assert pane_restore.launching("claude", ["-r"], _environ(tmp_path), Help()) == ["-r"]
    finally:
        path.parent.chmod(0o700)


@pytest.mark.feature("pane-restore")
def test_both_launchers_go_through_the_same_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, list[str]]] = []

    class Stop(Exception):
        pass

    def step(agent: str, args: list[str], environ: Mapping[str, str]) -> list[str]:
        seen.append((agent, args))
        raise Stop

    monkeypatch.setattr(pane_restore, "launching", step)
    monkeypatch.setattr("sys.argv", ["agentihooks", "claude", "--slot", "2"])
    with pytest.raises(Stop):
        install.main()
    with pytest.raises(Stop):
        codex_router.main(["--search"], {"HOME": str(tmp_path)})
    assert seen == [("claude", ["--slot", "2"]), ("codex", ["--search"])]
