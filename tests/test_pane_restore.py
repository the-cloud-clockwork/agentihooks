import json
import os
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts import install, pane_restore

SOCKET = "/run/herdr/herdr.sock"
PANE = "w6:p5"
LIFE = "4242.1766700000000000"
SAVED = 1766600000.0
OLD = "97f04df2-8214-4ef0-943b-ff8bd10254ca"
NOW = "0b1c2d3e-4f50-4617-8899-aabbccddeeff"
STORED = ("agentihooks", "claude", "--route", "work", "--resume", OLD)

CLAUDE_HELP = """Usage: claude [options] [command] [prompt]

Options:
  --add-dir <directories...>            Additional directories to allow tool access to
  --append-system-prompt <prompt>       Append a system prompt to the default system prompt
  -c, --continue                        Continue the most recent conversation in the current directory
  --dangerously-skip-permissions        Bypass all permission checks
  --effort <level>                      Effort level for the current session
  --fork-session                        When resuming, create a new session ID instead of reusing the original
                                        --resume <session-id>, continues that
  --model <model>                       Model for the current session
  -p, --print                           Print response and exit
  -r, --resume [value]                  Resume a conversation by session ID
  --session-id <uuid>                   Use a specific session ID for the conversation
  -h, --help                            Display help for command

Commands:
  doctor                                Check the health of your Claude Code auto-updater
  mcp                                   Configure and manage MCP servers
  plugin|plugins                        Manage Claude Code plugins
"""

CODEX_HELP = """Codex CLI

Usage: codex [OPTIONS] [PROMPT]
       codex [OPTIONS] <COMMAND> [ARGS]

Commands:
  exec        Run Codex non-interactively [aliases: e]
  resume      Resume a previous interactive session
  fork        Fork a previous interactive session
  help        Print this message or the help of the given subcommand(s)

Arguments:
  [PROMPT]
          Optional user prompt to start the session

Options:
  -c, --config <key=value>
          Override a configuration value
  -m, --model <MODEL>
          Model the agent should use
      --search
          Enable live web search
      --dangerously-bypass-approvals-and-sandbox
          Skip all confirmation prompts
"""

CLAUDE = pane_restore.shapes(CLAUDE_HELP)
CODEX = pane_restore.shapes(CODEX_HELP)


def _socket(home: Path) -> str:
    return str(home / "herdr" / "herdr.sock")


def _environ(home: Path, **more: str) -> dict[str, str]:
    return {
        "HERDR_ENV": "1",
        "HERDR_PANE_ID": PANE,
        "HERDR_SOCKET_PATH": _socket(home),
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_PANE_SHELL": f"{_socket(home)}|{PANE}|{LIFE}",
        "SHELL": "/bin/bash",
        **more,
    }


def _save_session(home: Path, workspace: str = "w6", numbers: tuple[int, ...] = (5,), written: float = SAVED) -> Path:
    """Write herdr's session file beside the socket: one workspace and the public numbers of its panes."""
    path = Path(_socket(home)).with_name("session.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    panes = {str(100 + number): number for number in numbers}
    path.write_text(json.dumps({"version": 3, "workspaces": [{"id": workspace, "public_pane_numbers": panes}]}))
    os.utime(path, (written, written))
    return path


@pytest.fixture(autouse=True)
def saved_session(tmp_path: Path) -> Path:
    return _save_session(tmp_path)


def _start(
    command: str, kind: str = "typed", life: str = "7.7", cwd: str = "/work", alias: str = ""
) -> dict[str, object]:
    return {
        "event": "start",
        "at": 100,
        "shell": life,
        "hist": 4,
        "dup": False,
        "kind": kind,
        "alias": alias,
        "cwd": cwd,
        "command": command,
    }


def _agent(
    conversation: str = OLD, agent: str = "claude", transcript: str = "", resume: tuple[str, ...] = STORED
) -> dict[str, object]:
    return {
        "event": "agent",
        "at": 101,
        "agent": agent,
        "conversation": conversation,
        "transcript": transcript,
        "resume": list(resume),
    }


END = {"event": "end", "at": 102, "status": 0}


def _write(path: Path, *events: Mapping[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    return path


def _journal(home: Path, *events: Mapping[str, object]) -> Path:
    return _write(pane_restore.journal(_environ(home)), *events)


def _run(command: str, agent: str = "claude", alias: str = "", resume: tuple[str, ...] = ()) -> pane_restore.Run:
    return pane_restore.Run(command=command, cwd="/work", kind="typed", alias=alias, agent=agent, resume=resume)


class Help:
    """Stands in for subprocess.run: answers the help text of each harness and records every call."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        text = {"claude": CLAUDE_HELP, "codex": CODEX_HELP}.get(command[0], "")
        return subprocess.CompletedProcess(command, 0 if text else 127, text, "")


class Launch:
    """Stands in for the shell that reruns a command: records the line and the folder, and answers a status."""

    def __init__(self, status: int = 0) -> None:
        self.status = status
        self.ran: list[tuple[str, str]] = []

    def __call__(self, line: str, cwd: str, environ: Mapping[str, str]) -> int:
        self.ran.append((line, cwd))
        return self.status


def _main(args: list[str], environ: Mapping[str, str], status: int = 0) -> tuple[int, Launch]:
    launch = Launch(status)
    return pane_restore.main(args, environ, Help(), launch), launch


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("value", "on"),
    [
        ("", True),
        ("true", True),
        ("1", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("off", False),
        ("FALSE", False),
        (" off ", False),
    ],
)
def test_pane_restore_is_on_unless_the_switch_says_off(value: str, on: bool) -> None:
    assert pane_restore.enabled({"AGENTIHOOKS_PANE_RESTORE": value}) is on
    assert pane_restore.enabled({}) is True


@pytest.mark.feature("pane-restore")
def test_the_journal_of_a_pane_sits_in_the_agentihooks_home_under_its_socket_and_pane(tmp_path: Path) -> None:
    environ = _environ(tmp_path, HERDR_SOCKET_PATH=SOCKET)
    path = pane_restore.journal(environ)
    assert path == tmp_path / "herdr" / "pane-commands" / "_run_herdr_herdr_sock_w6_p5.run"
    assert pane_restore.journal(environ, "w1:p2").name == "_run_herdr_herdr_sock_w1_p2.run"


@pytest.mark.feature("pane-restore")
def test_a_start_without_an_end_reads_as_running(tmp_path: Path) -> None:
    run = pane_restore.read(_journal(tmp_path, _start("ssh box", alias="")))
    assert run is not None
    assert (run.command, run.cwd, run.kind, run.life, run.running, run.status) == (
        "ssh box",
        "/work",
        "typed",
        "7.7",
        True,
        None,
    )
    assert (run.agent, run.conversation, run.resume) == ("", "", ())


@pytest.mark.feature("pane-restore")
def test_an_end_closes_the_run_with_its_status(tmp_path: Path) -> None:
    run = pane_restore.read(_journal(tmp_path, _start("false"), {"event": "end", "at": 102, "status": 1}))
    assert run is not None
    assert (run.running, run.status) == (False, 1)


@pytest.mark.feature("pane-restore")
def test_the_last_agent_line_names_the_conversation(tmp_path: Path) -> None:
    path = _journal(
        tmp_path, _start("agenti", alias="agentihooks claude"), _agent(OLD), _agent(NOW, transcript="/t/now.jsonl")
    )
    run = pane_restore.read(path)
    assert run is not None
    assert (run.agent, run.conversation, run.transcript, run.alias) == (
        "claude",
        NOW,
        "/t/now.jsonl",
        "agentihooks claude",
    )
    assert run.resume == STORED


@pytest.mark.feature("pane-restore")
def test_a_damaged_line_is_skipped_and_a_missing_or_empty_journal_reads_as_none(tmp_path: Path) -> None:
    path = pane_restore.journal(_environ(tmp_path))
    assert pane_restore.read(path) is None
    path.parent.mkdir(parents=True)
    path.write_text("")
    assert pane_restore.read(path) is None
    path.write_text(json.dumps(_start("ssh box")) + "\n{not json\n[1, 2]\n" + json.dumps(END) + "\n")
    run = pane_restore.read(path)
    assert run is not None
    assert (run.command, run.running) == ("ssh box", False)
    path.write_text('{"event":"end","at":1,"status":0}\n')
    assert pane_restore.read(path) is None


@pytest.mark.feature("pane-restore")
def test_the_help_text_of_claude_gives_the_shape_of_each_option() -> None:
    assert CLAUDE.options["--add-dir"] == "many"
    assert CLAUDE.options["--effort"] == CLAUDE.options["--model"] == CLAUDE.options["--session-id"] == "value"
    assert CLAUDE.options["--resume"] == CLAUDE.options["-r"] == "optional"
    assert CLAUDE.options["--continue"] == CLAUDE.options["-c"] == CLAUDE.options["--fork-session"] == "flag"
    assert CLAUDE.options["-p"] == CLAUDE.options["--print"] == "flag"
    assert CLAUDE.commands == {"doctor", "mcp", "plugin", "plugins"}


@pytest.mark.feature("pane-restore")
def test_the_help_text_of_codex_gives_the_shape_of_each_option() -> None:
    assert (
        CODEX.options["--config"] == CODEX.options["-c"] == CODEX.options["-m"] == CODEX.options["--model"] == "value"
    )
    assert CODEX.options["--search"] == CODEX.options["--dangerously-bypass-approvals-and-sandbox"] == "flag"
    assert CODEX.commands == {"exec", "resume", "fork", "help"}


@pytest.mark.feature("pane-restore")
def test_no_help_text_gives_no_shapes() -> None:
    assert pane_restore.shapes("") == pane_restore.Shapes({}, frozenset())


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "alias", "line"),
    [
        ("agenti", "agentihooks claude", f"agenti --resume {NOW}"),
        (
            "agentihooks claude --route work --model opus",
            "",
            f"agentihooks claude --route work --model opus --resume {NOW}",
        ),
        ("claude --model opus 'fix the bug'", "", f"claude --model opus --resume {NOW}"),
        (
            'claude --dangerously-skip-permissions "fix the bug"',
            "",
            f"claude --dangerously-skip-permissions --resume {NOW}",
        ),
        (f"claude --resume {OLD} --fork-session", "", f"claude --resume {NOW}"),
        (f"claude -r {OLD} --effort high", "", f"claude --effort high --resume {NOW}"),
        ("claude --resume", "", f"claude --resume {NOW}"),
        ("claude -c --model opus", "", f"claude --model opus --resume {NOW}"),
        (f"claude --session-id {OLD}", "", f"claude --resume {NOW}"),
        ("FOO=1 BAR=2 agenti --effort high", "agentihooks claude", f"FOO=1 BAR=2 agenti --effort high --resume {NOW}"),
        ("claude --add-dir /a /b --model opus", "", f"claude --add-dir /a /b --model opus --resume {NOW}"),
        (
            'claude --append-system-prompt "be brief" --model=opus',
            "",
            f'claude --append-system-prompt "be brief" --model=opus --resume {NOW}',
        ),
        ("/usr/local/bin/claude --effort high", "", f"/usr/local/bin/claude --effort high --resume {NOW}"),
        ("agenti -- fix the bug", "agentihooks claude", f"agenti --resume {NOW}"),
    ],
)
def test_a_claude_launch_comes_back_as_typed_on_its_conversation(command: str, alias: str, line: str) -> None:
    assert pane_restore.compose(_run(command, alias=alias), NOW, CLAUDE) == pane_restore.Plan(line=line)


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "line"),
    [
        ("agentihooks codex --route team -m gpt-5", f"agentihooks codex --route team -m gpt-5 resume {NOW}"),
        (f"codex resume {OLD}", f"codex resume {NOW}"),
        ("codex --search resume --last", f"codex --search resume {NOW}"),
        ('codex -m gpt-5 "do the thing"', f"codex -m gpt-5 resume {NOW}"),
        (f"codex fork {OLD}", f"codex resume {NOW}"),
    ],
)
def test_a_codex_launch_comes_back_as_typed_on_its_conversation(command: str, line: str) -> None:
    assert pane_restore.compose(_run(command, agent="codex"), NOW, CODEX) == pane_restore.Plan(line=line)


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "alias", "route", "line"),
    [
        ("agenti --route work", "agentihooks claude", "spare", f"agenti --route spare --resume {NOW}"),
        (
            "agenti --route=work --effort high",
            "agentihooks claude",
            "spare",
            f"agenti --effort high --route spare --resume {NOW}",
        ),
        ("agenti", "agentihooks claude", "spare", f"agenti --route spare --resume {NOW}"),
        ("agentihooks codex --route team", "", "other", f"agentihooks codex --route other resume {NOW}"),
    ],
)
def test_a_named_route_replaces_the_typed_one(command: str, alias: str, route: str, line: str) -> None:
    agent = "codex" if "codex" in command else "claude"
    known = CODEX if agent == "codex" else CLAUDE
    plan = pane_restore.compose(_run(command, agent=agent, alias=alias), NOW, known, pane_restore.Changes(route=route))
    assert plan == pane_restore.Plan(line=line)


@pytest.mark.feature("pane-restore")
def test_extra_arguments_go_before_the_conversation() -> None:
    changes = pane_restore.Changes(extra=("--model", "opus plan"))
    plan = pane_restore.compose(_run("agenti", alias="agentihooks claude"), NOW, CLAUDE, changes)
    assert plan == pane_restore.Plan(line=f"agenti --model 'opus plan' --resume {NOW}")
    plan = pane_restore.compose(_run("codex", agent="codex"), NOW, CODEX, pane_restore.Changes(extra=("--search",)))
    assert plan == pane_restore.Plan(line=f"codex --search resume {NOW}")


@pytest.mark.feature("pane-restore")
def test_without_a_conversation_the_launch_starts_fresh_with_no_prompt_and_no_selector() -> None:
    plan = pane_restore.compose(_run(f"claude --resume {OLD} --model opus 'fix the bug'"), "", CLAUDE)
    assert plan == pane_restore.Plan(line="claude --model opus")


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "alone"),
    [
        ("cd /srv && agenti", ""),
        ("agenti | tee log", ""),
        ("agenti; echo done", ""),
        ("agenti --route $SLOT", ""),
        ("agenti --route `pick`", ""),
        ("agenti --route $(pick)", ""),
        ("agenti > out.txt", ""),
        ("claude 'unterminated", ""),
        ("smith claude ultra", f"smith claude ultra --resume {NOW}"),
        ("env -u HOME claude", f"env -u HOME claude --resume {NOW}"),
        ("claude --brand-new-option value", f"claude --resume {NOW}"),
        ("EFFORT=1 agenti --brand-new-option value --effort high", f"EFFORT=1 agenti --resume {NOW}"),
    ],
)
def test_a_line_that_cannot_be_read_safely_falls_back_to_the_stored_command(command: str, alone: str) -> None:
    alias = "agentihooks claude" if "agenti" in command else ""
    plan = pane_restore.compose(_run(command, alias=alias, resume=STORED), NOW, CLAUDE)
    assert plan == pane_restore.Plan(line=f"agentihooks claude --route work --resume {NOW}")
    without = pane_restore.compose(_run(command, alias=alias), NOW, CLAUDE)
    assert without.line == (alone or command)
    assert (NOW in without.reason) is not bool(alone)
    unread = pane_restore.compose(_run("claude 'unterminated", resume=("claude",)), NOW, CLAUDE)
    assert unread == pane_restore.Plan(
        reason="the typed line cannot be read safely and the session stored no command for it"
    )


@pytest.mark.feature("pane-restore")
def test_the_harness_alone_comes_back_when_its_help_text_cannot_be_read() -> None:
    nothing = pane_restore.Shapes({}, frozenset())
    typed = _run("agenti --route work --effort high", alias="agentihooks claude")
    assert pane_restore.compose(typed, NOW, nothing) == pane_restore.Plan(line=f"agenti --resume {NOW}")
    plain = _run("agenti --dangerously-skip-permissions", alias="agentihooks claude")
    line = f"agenti --dangerously-skip-permissions --resume {NOW}"
    assert pane_restore.compose(plain, NOW, nothing) == pane_restore.Plan(line=line)


@pytest.mark.feature("pane-restore")
def test_a_line_herdr_typed_from_the_stored_command_is_read_past_its_env_words() -> None:
    typed = f"env CLAUDE_CONFIG_DIR=/profiles/work agentihooks claude --route work --resume {OLD}"
    line = f"env CLAUDE_CONFIG_DIR=/profiles/work agentihooks claude --route work --resume {NOW}"
    assert pane_restore.compose(_run(typed), NOW, CLAUDE) == pane_restore.Plan(line=line)
    moved = pane_restore.compose(_run(typed), NOW, CLAUDE, pane_restore.Changes(route="spare"))
    assert moved.line == f"env CLAUDE_CONFIG_DIR=/profiles/work agentihooks claude --route spare --resume {NOW}"


@pytest.mark.feature("pane-restore")
def test_the_stored_command_takes_a_named_route_and_a_codex_conversation() -> None:
    stored = ("env", "CODEX_HOME=/home/x/.codex", "agentihooks", "codex", "--route", "team", "resume", OLD)
    run = _run("cd /srv && agentihooks codex", agent="codex", resume=stored)
    plan = pane_restore.compose(run, NOW, CODEX, pane_restore.Changes(route="other"))
    assert plan == pane_restore.Plan(line=f"env CODEX_HOME=/home/x/.codex agentihooks codex --route other resume {NOW}")


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "agent"),
    [
        ("claude -p 'one answer'", "claude"),
        ("claude --print hello", "claude"),
        ("claude mcp list", "claude"),
        ("codex exec 'x'", "codex"),
    ],
)
def test_a_one_shot_or_a_subcommand_is_not_a_session_to_bring_back(command: str, agent: str) -> None:
    known = CODEX if agent == "codex" else CLAUDE
    plan = pane_restore.compose(_run(command, agent=agent, resume=STORED), NOW, known)
    assert plan.line == ""
    assert plan.reason


@pytest.mark.feature("pane-restore")
def test_a_command_that_started_no_agent_is_run_again_as_typed() -> None:
    plan = pane_restore.compose(_run("ssh -t box 'tmux attach'", agent=""), "", pane_restore.Shapes({}, frozenset()))
    assert plan == pane_restore.Plan(line="ssh -t box 'tmux attach'")


@pytest.mark.feature("pane-restore")
def test_after_a_restart_a_running_agent_comes_back_in_its_folder(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("agenti --route work", alias="agentihooks claude"), _agent(NOW))
    status, launch = _main(["restore", "--auto"], _environ(tmp_path), status=3)
    assert status == 3
    assert launch.ran == [(f"agenti --route work --resume {NOW}", "/work")]
    run = pane_restore.read(path)
    assert run is not None
    assert (run.command, run.kind, run.life, run.cwd, run.running) == (
        f"agenti --route work --resume {NOW}",
        "restored",
        LIFE,
        "/work",
        True,
    )
    assert (run.agent, run.conversation, run.resume) == ("claude", NOW, STORED)


@pytest.mark.feature("pane-restore")
def test_a_conversation_whose_transcript_is_gone_starts_fresh_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = str(tmp_path / "gone.jsonl")
    _journal(tmp_path, _start("agenti", alias="agentihooks claude"), _agent(NOW, transcript=gone))
    assert _main(["restore", "--auto"], _environ(tmp_path))[1].ran == [("agenti", "/work")]
    assert NOW in capsys.readouterr().err
    _journal(tmp_path, _start("agenti", alias="agentihooks claude"), _agent(NOW, transcript=gone))
    typed_by_herdr = ["restore", "--agent", "claude", "--conversation", NOW, "--pane", PANE]
    assert _main(typed_by_herdr, _environ(tmp_path))[1].ran == [("agenti", "/work")]
    assert NOW in capsys.readouterr().err
    kept = tmp_path / "kept.jsonl"
    kept.write_text("{}\n")
    _journal(tmp_path, _start("agenti", alias="agentihooks claude"), _agent(NOW, transcript=str(kept)))
    assert _main(["restore", "--auto"], _environ(tmp_path))[1].ran == [(f"agenti --resume {NOW}", "/work")]
    assert capsys.readouterr().err == ""


@pytest.mark.feature("pane-restore")
def test_the_transcript_is_kept_where_the_links_of_a_session_home_point(tmp_path: Path) -> None:
    shared = (tmp_path / "shared" / "projects").resolve()
    shared.mkdir(parents=True)
    (shared / "now.jsonl").write_text("{}\n")
    home = tmp_path / "pid_42"
    home.mkdir()
    (home / "projects").symlink_to(shared)
    path = _journal(tmp_path, _start("agenti", life=LIFE, alias="agentihooks claude"))
    payload = {"session_id": NOW, "transcript_path": str(home / "projects" / "now.jsonl")}
    assert pane_restore.note_agent(payload, _environ(tmp_path), "claude", None) is True
    (home / "projects").unlink()
    home.rmdir()
    run = pane_restore.read(path)
    assert run is not None
    assert run.transcript == str(shared / "now.jsonl")
    later = _environ(tmp_path, AGENTIHOOKS_PANE_SHELL=f"{_socket(tmp_path)}|{PANE}|9.{LIFE.partition('.')[2]}")
    assert _main(["restore", "--auto"], later)[1].ran == [(f"agenti --resume {NOW}", "/work")]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("hostile", ["x;touch /tmp/p", "$(id)", "`id`", "a b", "it's", 'say "hi"', "two\nlines", "*"])
def test_a_word_a_restore_adds_reaches_the_shell_as_one_word(hostile: str) -> None:
    changes = pane_restore.Changes(route=hostile, extra=(hostile,))
    typed = pane_restore.compose(_run("agenti", alias="agentihooks claude"), hostile, CLAUDE, changes)
    assert shlex.split(typed.line) == ["agenti", "--route", hostile, hostile, "--resume", hostile]
    stored = ("agentihooks", "claude", "--route", hostile, "--resume", OLD)
    kept = pane_restore.compose(_run("cd /srv && agenti", resume=stored), hostile, CLAUDE)
    assert shlex.split(kept.line) == ["agentihooks", "claude", "--route", hostile, "--resume", hostile]
    plain = pane_restore.compose(_run("ssh host", agent=""), "", CLAUDE, pane_restore.Changes(extra=(hostile,)))
    assert shlex.split(plain.line) == ["ssh", "host", hostile]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("kind", "why"), [("private", "shell history"), ("managed", "launcher"), ("typed", "no command")]
)
def test_a_command_that_was_never_recorded_runs_nothing_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str, why: str
) -> None:
    _journal(tmp_path, _start("", kind=kind), END)
    status, launch = _main(["restore", "--", "--added"], _environ(tmp_path))
    assert (status, launch.ran) == (1, [])
    assert why in capsys.readouterr().err
    assert _main(["last"], _environ(tmp_path))[0] == 0
    assert "nothing: " in capsys.readouterr().out


@pytest.mark.feature("pane-restore")
def test_every_harness_table_names_the_same_harnesses() -> None:
    assert set(pane_restore.DROPPED) == set(pane_restore.ONE_SHOT) == set(pane_restore.RESUME)


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "alias"),
    [
        ("agentihooks codex --route team --search", ""),
        (f"codex resume {OLD}", ""),
        ("agenti --effort high", "agentihooks claude"),
    ],
)
def test_a_launch_whose_session_reported_nothing_yet_comes_back_as_typed_after_a_restart(
    tmp_path: Path, command: str, alias: str
) -> None:
    _journal(tmp_path, _start(command, alias=alias))
    assert _main(["restore", "--auto"], _environ(tmp_path))[1].ran == [(command, "/work")]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("command", ["claude -p hello", "claude mcp serve", "codex exec fix-it", "smith claude"])
def test_a_one_shot_run_a_subcommand_and_a_wrapper_are_only_named_after_a_restart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    _journal(tmp_path, _start(command))
    assert _main(["restore", "--auto"], _environ(tmp_path))[1].ran == []
    assert command in capsys.readouterr().err


@pytest.mark.feature("pane-restore")
def test_a_route_is_refused_for_a_pane_that_started_no_agent_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _journal(tmp_path, _start("ssh host"), END)
    status, launch = _main(["restore", "--route", "spare"], _environ(tmp_path))
    assert (status, launch.ran) == (1, [])
    assert "route" in capsys.readouterr().err


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    "state", ["no file", "not json", "another pane", "another workspace", "written after the shell"]
)
def test_after_a_restart_nothing_comes_back_in_a_pane_herdr_did_not_bring_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], saved_session: Path, state: str
) -> None:
    if state == "no file":
        saved_session.unlink()
    elif state == "not json":
        saved_session.write_text("{")
        os.utime(saved_session, (SAVED, SAVED))
    elif state == "another pane":
        _save_session(tmp_path, numbers=(4, 6))
    elif state == "another workspace":
        _save_session(tmp_path, workspace="w7")
    else:
        _save_session(tmp_path, written=SAVED + 200000)
    for events in ((_start("ssh box"),), (_start("agenti", alias="agentihooks claude"), _agent(NOW))):
        _journal(tmp_path, *events)
        status, launch = _main(["restore", "--auto"], _environ(tmp_path))
        assert (status, launch.ran) == (0, [])
        said = capsys.readouterr().err
        assert "saved session" in said
        assert "agentihooks pane restore" in said


@pytest.mark.feature("pane-restore")
def test_a_restore_by_hand_and_the_command_herdr_types_do_not_ask_the_saved_session(
    tmp_path: Path, saved_session: Path
) -> None:
    saved_session.unlink()
    _journal(tmp_path, _start("agenti --route work", alias="agentihooks claude"), _agent(OLD))
    typed_by_herdr = ["restore", "--agent", "claude", "--conversation", NOW, "--pane", PANE]
    assert _main(typed_by_herdr, _environ(tmp_path))[1].ran == [(f"agenti --route work --resume {NOW}", "/work")]
    _journal(tmp_path, _start("ssh box"), END)
    assert _main(["restore"], _environ(tmp_path))[1].ran == [("ssh box", "/work")]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(("pane", "number"), [("w6:p9", 9), ("w6:pA", 10), ("w6:p0", 32), ("w6:p11", 33)])
def test_a_pane_address_is_read_with_the_digits_herdr_writes(tmp_path: Path, pane: str, number: int) -> None:
    _save_session(tmp_path, numbers=(number,))
    environ = _environ(tmp_path, HERDR_PANE_ID=pane, AGENTIHOOKS_PANE_SHELL=f"{_socket(tmp_path)}|{pane}|{LIFE}")
    _write(pane_restore.journal(environ), _start("ssh box"))
    assert _main(["restore", "--auto"], environ)[1].ran == [("ssh box", "/work")]
    _save_session(tmp_path, numbers=(number + 1,))
    _write(pane_restore.journal(environ), _start("ssh box"))
    assert _main(["restore", "--auto"], environ)[1].ran == []


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("command", "approved", "runs"),
    [
        ("ssh -t box", None, True),
        ("watch -n5 date", None, True),
        ("tail -f /var/log/syslog", None, True),
        ("python train.py", None, False),
        ("python train.py", "python,make", True),
        ("kubectl logs -f pod", "kubectl logs, kubectl get", True),
        ("kubectl delete pod x", "kubectl logs, kubectl get", False),
        ("ssh -t box", "python", False),
        ("rm -r build", "*", True),
        ("SLOW=1 watch date", None, True),
    ],
)
def test_after_a_restart_only_an_approved_command_runs_by_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, approved: str | None, runs: bool
) -> None:
    _journal(tmp_path, _start(command))
    more = {} if approved is None else {"AGENTIHOOKS_PANE_RESTORE_AUTO": approved}
    status, launch = _main(["restore", "--auto"], _environ(tmp_path, **more))
    assert status == 0
    assert launch.ran == ([(command, "/work")] if runs else [])
    said = capsys.readouterr().err
    assert (command in said and "agentihooks pane restore" in said) is not runs


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    "events",
    [
        (),
        (_start("ssh box"), END),
        (_start("", kind="managed"), _agent(NOW)),
        (_start("", kind="private"),),
        (_start("ssh box", life=LIFE),),
    ],
)
def test_after_a_restart_nothing_runs_that_was_not_typed_and_still_running(
    tmp_path: Path, events: tuple[Mapping[str, object], ...]
) -> None:
    if events:
        _journal(tmp_path, *events)
    status, launch = _main(["restore", "--auto"], _environ(tmp_path))
    assert (status, launch.ran) == (0, [])


@pytest.mark.feature("pane-restore")
def test_with_the_switch_off_nothing_runs_by_itself(tmp_path: Path) -> None:
    _journal(tmp_path, _start("ssh box"))
    status, launch = _main(["restore", "--auto"], _environ(tmp_path, AGENTIHOOKS_PANE_RESTORE="off"))
    assert (status, launch.ran) == (0, [])


@pytest.mark.feature("pane-restore")
def test_last_prints_the_command_its_state_and_what_a_restore_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _journal(tmp_path, _start("agenti --route work", alias="agentihooks claude"), _agent(NOW), END)
    assert _main(["last"], _environ(tmp_path))[0] == 0
    said = capsys.readouterr().out
    assert "agenti --route work" in said
    assert "ended" in said
    assert NOW in said
    assert f"agenti --route work --resume {NOW}" in said
    assert _main(["last", "--json"], _environ(tmp_path))[0] == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["pane"] == PANE
    assert shown["command"] == "agenti --route work"
    assert shown["running"] is False
    assert shown["conversation"] == NOW
    assert shown["restore"] == f"agenti --route work --resume {NOW}"


@pytest.mark.feature("pane-restore")
def test_last_says_so_when_a_pane_has_no_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, launch = _main(["last"], _environ(tmp_path))
    assert (status, launch.ran) == (1, [])
    assert PANE in capsys.readouterr().err


@pytest.mark.feature("pane-restore")
def test_a_restore_by_hand_runs_the_last_command_on_the_named_route(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _journal(tmp_path, _start("agenti --route work", alias="agentihooks claude"), _agent(NOW), END)
    assert _main(["restore", "--dry-run", "--route", "spare"], _environ(tmp_path))[1].ran == []
    assert capsys.readouterr().out.strip() == f"agenti --route spare --resume {NOW}"
    status, launch = _main(["restore", "--route", "spare", "--", "--effort", "high"], _environ(tmp_path), status=5)
    assert status == 5
    assert launch.ran == [(f"agenti --route spare --effort high --resume {NOW}", "/work")]


@pytest.mark.feature("pane-restore")
def test_a_restore_by_hand_prefers_the_last_agent_launch_over_a_later_plain_command(tmp_path: Path) -> None:
    earlier = (_start("agenti", alias="agentihooks claude", cwd="/repo"), _agent(NOW), END)
    path = _journal(tmp_path, _start("agentihooks quota"), END)
    _write(path.with_suffix(".agent"), *earlier)
    assert _main(["restore"], _environ(tmp_path))[1].ran == [(f"agenti --resume {NOW}", "/repo")]
    _journal(tmp_path, _start("agentihooks quota"), END)
    assert _main(["restore", "--command"], _environ(tmp_path))[1].ran == [("agentihooks quota", "/work")]


@pytest.mark.feature("pane-restore")
def test_a_restore_by_hand_runs_a_plain_command_that_is_not_on_the_approved_list(tmp_path: Path) -> None:
    _journal(tmp_path, _start("python train.py"), END)
    assert _main(["restore"], _environ(tmp_path))[1].ran == [("python train.py", "/work")]


@pytest.mark.feature("pane-restore")
def test_a_restore_names_another_pane(tmp_path: Path) -> None:
    _write(pane_restore.journal(_environ(tmp_path), "w1:p2"), _start("ssh other"), END)
    assert _main(["restore", "--pane", "w1:p2"], _environ(tmp_path))[1].ran == [("ssh other", "/work")]


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("agent", "line"),
    [("claude", f"agentihooks claude --resume {NOW}"), ("codex", f"agentihooks codex resume {NOW}")],
)
def test_the_command_herdr_types_works_without_a_journal(tmp_path: Path, agent: str, line: str) -> None:
    status, launch = _main(["restore", "--agent", agent, "--conversation", NOW], _environ(tmp_path))
    assert status == 0
    assert launch.ran == [(line, "")]


@pytest.mark.feature("pane-restore")
def test_the_command_herdr_types_uses_the_journal_and_the_conversation_herdr_kept(tmp_path: Path) -> None:
    _journal(tmp_path, _start("agenti --route work --effort high", alias="agentihooks claude"), _agent(OLD))
    status, launch = _main(["restore", "--agent", "claude", "--conversation", NOW], _environ(tmp_path))
    assert status == 0
    assert launch.ran == [(f"agenti --route work --effort high --resume {NOW}", "/work")]


@pytest.mark.feature("pane-restore")
def test_a_restore_with_nothing_to_run_says_why(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, launch = _main(["restore"], _environ(tmp_path))
    assert (status, launch.ran) == (1, [])
    assert PANE in capsys.readouterr().err
    _journal(tmp_path, _start("", kind="private"), END)
    status, launch = _main(["restore"], _environ(tmp_path))
    assert (status, launch.ran) == (1, [])
    assert capsys.readouterr().err.strip()


@pytest.mark.feature("pane-restore")
def test_the_harness_is_asked_for_its_help_only_when_an_agent_comes_back(tmp_path: Path) -> None:
    _journal(tmp_path, _start("ssh box"))
    asked = Help()
    pane_restore.main(["restore", "--auto"], _environ(tmp_path), asked, Launch())
    assert asked.calls == []
    _journal(tmp_path, _start("agenti", alias="agentihooks claude"), _agent(NOW))
    pane_restore.main(["restore", "--auto"], _environ(tmp_path), asked, Launch())
    assert [call[:2] for call in asked.calls] == [["claude", "--help"]]


@pytest.mark.feature("pane-restore")
def test_a_session_start_adds_its_agent_line_to_the_run_of_its_own_shell(tmp_path: Path) -> None:
    path = _journal(tmp_path, _start("agenti", life=LIFE, alias="agentihooks claude"))
    payload = {"session_id": NOW, "transcript_path": "/t/now.jsonl", "source": "startup"}
    assert pane_restore.note_agent(payload, _environ(tmp_path), "claude", list(STORED)) is True
    run = pane_restore.read(path)
    assert run is not None
    assert (run.agent, run.conversation, run.transcript, run.resume, run.running) == (
        "claude",
        NOW,
        "/t/now.jsonl",
        STORED,
        True,
    )
    assert pane_restore.note_agent(payload, _environ(tmp_path), "claude", ["echo", "agentihooks", "swarm"]) is True
    again = pane_restore.read(path)
    assert again is not None
    assert again.resume == ()


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    "change",
    [
        {"AGENTIHOOKS_PANE_RESTORE": "off"},
        {"AGENTIHOOKS_PANE_SHELL": ""},
        {"AGENTIHOOKS_PANE_SHELL": f"{{socket}}|w9:p9|{LIFE}"},
        {"AGENTIHOOKS_PANE_SHELL": f"{{socket}}|{PANE}|1.1"},
        {"HERDR_PANE_ID": ""},
    ],
)
def test_a_session_start_outside_the_run_of_its_shell_writes_nothing(tmp_path: Path, change: dict[str, str]) -> None:
    change = {name: value.replace("{socket}", _socket(tmp_path)) for name, value in change.items()}
    path = _journal(tmp_path, _start("agenti", life=LIFE))
    before = path.read_text()
    assert pane_restore.note_agent({"session_id": NOW}, _environ(tmp_path, **change), "claude", []) is False
    assert path.read_text() == before
    assert pane_restore.note_agent({"session_id": ""}, _environ(tmp_path), "claude", []) is False
    assert pane_restore.note_agent({"session_id": NOW}, _environ(tmp_path / "empty"), "claude", []) is False


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("change", "typed"),
    [
        ({}, True),
        ({"AGENTIHOOKS_TERMINAL_LAUNCH": "1"}, False),
        ({"AGENTIHOOKS_PANE_RESTORE": "false"}, False),
        ({"AGENTIHOOKS_PANE_SHELL": ""}, False),
        ({"AGENTIHOOKS_PANE_SHELL": f"/other.sock|{PANE}|{LIFE}"}, False),
    ],
)
def test_a_session_is_typed_when_its_pane_shell_runs_the_hook_and_no_launcher_started_it(
    tmp_path: Path, change: dict[str, str], typed: bool
) -> None:
    assert pane_restore.typed_pane(_environ(tmp_path, **change)) is typed


@pytest.mark.feature("pane-restore")
def test_the_hook_file_ships_with_the_package_and_the_shell_block_sources_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pane_restore.HOOK.is_file()
    assert pane_restore.HOOK.name == "pane_restore.bash"
    line = pane_restore.shell_line()
    assert str(pane_restore.HOOK) in line
    assert "HERDR_PANE_ID" in line
    assert line.endswith("\n")
    bashrc = tmp_path / ".bashrc"
    monkeypatch.setattr(install, "_BASHRC", bashrc)
    monkeypatch.setattr(install, "_ENV_FILE_DST", tmp_path / "state" / ".env")
    install._update_bashrc_block()
    install._update_bashrc_block()
    text = bashrc.read_text()
    assert text.count(line) == 1
    assert text.index('alias agenti="agentihooks claude"\n') < text.index(line)


@pytest.mark.feature("pane-restore")
def test_the_pane_command_is_one_of_the_agentihooks_commands() -> None:
    from scripts import cli_delegates, cli_help

    assert cli_delegates.delegated_cli(["pane", "last"]) is pane_restore.main
    assert "agentihooks pane last" in cli_help.USAGE
    assert "agentihooks pane restore" in cli_help.USAGE
