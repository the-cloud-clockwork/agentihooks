import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import pane_restore

PROMPT = "READY> "
SOCKET = "/run/herdr/herdr.sock"
PANE = "w6:p5"
RELAY = "import pty, sys; pty.spawn(sys.argv[1:])"

STAND_IN = """#!/usr/bin/env bash
echo "$*" >> "$PANE_CALLS"
if [[ "$*" == "pane restore --auto" ]]; then
  echo "$AGENTIHOOKS_PANE_AGE" > "$PANE_CALLS.age"
  cat "$AGENTIHOOKS_HOME"/herdr/pane-commands/*.saved > "$PANE_CALLS.saved" 2> /dev/null
  for run in "$AGENTIHOOKS_HOME"/herdr/pane-commands/*.run; do
    printf '{"event":"start","at":1,"shell":"%s","hist":0,"dup":false,"kind":"restored","cwd":"/","command":"sleep 0"}\\n' \\
      "${AGENTIHOOKS_PANE_SHELL##*|}" > "$run"
  done
  exit 7
fi
"""


class Shell:
    """An interactive bash on a pseudo terminal, as a herdr pane runs one, with the hook file sourced from its rc."""

    def __init__(
        self,
        folder: Path,
        before: str = "",
        switch: str = "",
        pane: str = PANE,
        typed_ahead: str = "",
        socket: str = SOCKET,
        after: str = "",
    ) -> None:
        self.folder = folder
        self.calls = folder / "calls"
        self.rc = folder / "rc"
        self.screen = ""
        bin_dir = folder / "bin"
        bin_dir.mkdir(exist_ok=True)
        stand_in = bin_dir / "agentihooks"
        stand_in.write_text(STAND_IN)
        stand_in.chmod(0o755)
        self.rc.write_text(
            f"PS1='{PROMPT}'\nHISTFILE={folder}/history\nHISTCONTROL=ignoreboth\n"
            f"alias agenti='agentihooks claude'\n{before}\nsource {pane_restore.HOOK}\n{after}\n"
        )
        self.environ = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(folder),
            "TERM": "dumb",
            "HERDR_ENV": "1",
            "HERDR_SOCKET_PATH": socket,
            "AGENTIHOOKS_HOME": str(folder / "home"),
            "PANE_CALLS": str(self.calls),
        }
        if pane:
            self.environ["HERDR_PANE_ID"] = pane
        if switch:
            self.environ["AGENTIHOOKS_PANE_RESTORE"] = switch
        self.journal = pane_restore.journal({**self.environ, "HERDR_PANE_ID": PANE})
        command = [sys.executable, "-c", RELAY, "bash", "--noprofile", "--rcfile", str(self.rc), "-i"]
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=self.environ,
            cwd=folder,
            bufsize=0,
        )
        assert self.process.stdin is not None and self.process.stdout is not None
        self.keys, self.terminal = self.process.stdin, self.process.stdout.fileno()
        if typed_ahead:
            self.keys.write(typed_ahead.encode())
        self.prompts = 0
        self.ready()

    def ready(self, seconds: float = 20.0) -> None:
        until = time.monotonic() + seconds
        while self.screen.count(PROMPT) <= self.prompts:
            left = until - time.monotonic()
            assert left > 0, f"no prompt after {seconds}s: {self.screen[-400:]!r}"
            if select.select([self.terminal], [], [], left)[0]:
                self.screen += os.read(self.terminal, 4096).decode(errors="replace")
        self.prompts += 1

    def send(self, line: str) -> None:
        self.keys.write((line + "\n").encode())

    def type(self, line: str) -> None:
        self.send(line)
        self.ready()

    def lines(self) -> list[dict[str, object]]:
        return [json.loads(line) for line in self.journal.read_text().splitlines()]

    def wait_for(self, command: str, seconds: float = 20.0) -> None:
        until = time.monotonic() + seconds
        while not (self.journal.exists() and command in self.journal.read_text()):
            assert time.monotonic() < until, f"{command!r} never reached the journal"
            time.sleep(0.02)

    def asked(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def cut_off(self) -> None:
        self.process.kill()
        self.process.wait(timeout=10)


@pytest.fixture
def shell(tmp_path: Path):
    opened: list[Shell] = []

    def open_shell(**options: str) -> Shell:
        opened.append(Shell(tmp_path, **options))
        return opened[-1]

    yield open_shell
    for one in opened:
        try:
            one.cut_off()
        except OSError:
            continue


def _seed(folder: Path, *events: dict[str, object], socket: str = SOCKET) -> Path:
    path = pane_restore.journal(
        {"HERDR_SOCKET_PATH": socket, "HERDR_PANE_ID": PANE, "AGENTIHOOKS_HOME": str(folder / "home")}
    )
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(event, separators=(",", ":")) + "\n" for event in events))
    return path


RUNNING = {
    "event": "start",
    "at": 1,
    "shell": "old.1",
    "hist": 3,
    "dup": False,
    "kind": "typed",
    "cwd": "/",
    "command": "sleep 99",
}


@pytest.mark.feature("pane-restore")
def test_a_typed_command_is_recorded_while_it_runs_and_closed_with_its_status(shell, tmp_path: Path) -> None:
    pane = shell()
    pane.type("true")
    start, end = pane.lines()
    assert (start["event"], start["kind"], start["command"], start["cwd"]) == ("start", "typed", "true", str(tmp_path))
    assert start["shell"]
    assert (end["event"], end["status"]) == ("end", 0)
    pane.type("false")
    assert pane.lines()[1]["status"] == 1
    pane.send("sleep 30")
    pane.wait_for("sleep 30")
    pane.cut_off()
    (only,) = pane.lines()
    assert (only["event"], only["command"]) == ("start", "sleep 30")
    run = pane_restore.read(pane.journal)
    assert run is not None
    assert (run.command, run.kind, run.cwd, run.running) == ("sleep 30", "typed", str(tmp_path), True)
    assert (pane.journal.stat().st_mode & 0o777, pane.journal.parent.stat().st_mode & 0o777) == (0o600, 0o700)


@pytest.mark.feature("pane-restore")
def test_a_repeated_line_is_recorded_each_time_and_history_keeps_one_entry(shell, tmp_path: Path) -> None:
    pane = shell()
    pane.type("echo one")
    assert pane.lines()[0]["dup"] is False
    pane.type("echo one")
    again = pane.lines()[0]
    assert (again["command"], again["dup"]) == ("echo one", True)
    pane.type("echo two")
    pane.type(f"history -w {tmp_path}/written")
    pane.type(f'printf %s "$HISTCONTROL" > {tmp_path}/control')
    written = (tmp_path / "written").read_text().splitlines()
    assert written.count("echo one") == 1
    assert written[:2] == ["echo one", "echo two"]
    assert (tmp_path / "control").read_text() == "ignorespace"


@pytest.mark.feature("pane-restore")
def test_a_line_kept_out_of_history_is_never_stored(shell) -> None:
    pane = shell()
    pane.type("echo shown")
    pane.type(" echo hidden-word")
    start, end = pane.lines()
    assert (start["kind"], start["command"], end["event"]) == ("private", "", "end")
    assert "hidden-word" not in pane.journal.read_text()
    pane.type("echo shown")
    assert pane.lines()[0]["dup"] is True


@pytest.mark.feature("pane-restore")
def test_a_line_that_erases_its_older_copies_from_history_is_still_recorded(shell, tmp_path: Path) -> None:
    pane = shell(before="HISTCONTROL=ignoreboth:erasedups")
    pane.type("echo one")
    pane.type("echo two")
    pane.type("echo one")
    assert (pane.lines()[0]["kind"], pane.lines()[0]["command"]) == ("typed", "echo one")
    pane.type(" echo hidden-word")
    assert (pane.lines()[0]["kind"], pane.lines()[0]["command"]) == ("private", "")
    time.sleep(1.1)
    pane.type("echo one")
    assert (pane.lines()[0]["kind"], pane.lines()[0]["command"]) == ("typed", "echo one")
    pane.type(f"history -w {tmp_path}/written")
    pane.type(f'printf %s "$HISTCONTROL" > {tmp_path}/control')
    assert (tmp_path / "written").read_text().splitlines()[:2] == ["echo two", "echo one"]
    assert (tmp_path / "control").read_text() == "ignorespace:erasedups"


@pytest.mark.feature("pane-restore")
def test_exit_a_pane_command_and_a_launcher_line_are_never_stored_as_the_command(shell, tmp_path: Path) -> None:
    launcher = tmp_path / "agentihooks-claude-terminal" / "launch.sh"
    launcher.parent.mkdir()
    launcher.write_text("#!/usr/bin/env bash\ntrue\n")
    launcher.chmod(0o755)
    pane = shell()
    pane.type("true")
    pane.type("agentihooks pane last --json")
    assert pane.asked() == ["pane last --json"]
    assert [line["command"] for line in pane.lines() if line["event"] == "start"] == ["true"]
    pane.type(f"TOKEN=value-1 {launcher}")
    start, end = pane.lines()
    assert (start["kind"], start["command"], end["event"]) == ("managed", "", "end")
    assert "value-1" not in pane.journal.read_text()
    pane.send("exit")
    pane.process.wait(timeout=20)
    assert [line["kind"] for line in pane.lines() if line["event"] == "start"] == ["managed"]


@pytest.mark.feature("pane-restore")
def test_the_alias_behind_the_first_word_is_recorded(shell) -> None:
    pane = shell()
    pane.type("agenti --route work")
    start = pane.lines()[0]
    assert (start["command"], start["alias"]) == ("agenti --route work", "agentihooks claude")
    pane.type("EFFORT=high agenti")
    assert pane.lines()[0]["alias"] == "agentihooks claude"
    pane.type("true")
    assert not pane.lines()[0].get("alias")


@pytest.mark.feature("pane-restore")
def test_quotes_and_backslashes_reach_the_journal_as_valid_json(shell) -> None:
    pane = shell()
    typed = """printf '%s' "a \\"b\\" \\\\ c" 'd e' > /dev/null"""
    pane.type(typed)
    assert pane.lines()[0]["command"] == typed


@pytest.mark.feature("pane-restore")
def test_the_first_prompt_asks_for_a_restore_of_a_command_that_was_still_running(shell, tmp_path: Path) -> None:
    _seed(tmp_path, RUNNING)
    pane = shell()
    assert pane.asked() == ["pane restore --auto"]
    start, end = pane.lines()
    assert (start["kind"], end["event"], end["status"]) == ("restored", "end", 7)
    pane.type("true")
    assert pane.asked() == ["pane restore --auto"]
    assert pane.lines()[0]["command"] == "true"


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("events", [(), ({**RUNNING}, {"event": "end", "at": 2, "status": 0})])
def test_the_first_prompt_asks_for_nothing_when_no_command_was_running(
    shell, tmp_path: Path, events: tuple[dict[str, object], ...]
) -> None:
    if events:
        _seed(tmp_path, *events)
    pane = shell()
    pane.type("true")
    assert pane.asked() == []


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("event", ["agent", "launch"])
def test_the_first_prompt_asks_for_a_restore_when_the_last_command_had_started_an_agent(
    shell, tmp_path: Path, event: str
) -> None:
    _seed(tmp_path, RUNNING, {"event": event, "at": 1, "agent": "claude"}, {"event": "end", "at": 2, "status": 143})
    assert shell().asked() == ["pane restore --auto"]


@pytest.mark.feature("pane-restore")
def test_a_starting_shell_hands_the_restore_a_copy_of_the_session_herdr_had_saved(shell, tmp_path: Path) -> None:
    session = tmp_path / "herdr" / "session.json"
    session.parent.mkdir()
    session.write_text('{"workspaces":[]}')
    socket = str(session.with_name("herdr.sock"))
    path = _seed(tmp_path, RUNNING, socket=socket)
    pane = shell(socket=socket, after=f"echo rewritten > {session}")
    assert pane.asked() == ["pane restore --auto"]
    assert (tmp_path / "calls.saved").read_text() == '{"workspaces":[]}'
    assert (tmp_path / "calls.age").read_text().strip().isdecimal()
    assert not path.with_suffix(".saved").exists()


@pytest.mark.feature("pane-restore")
def test_text_typed_before_the_first_prompt_stops_the_restore(shell, tmp_path: Path) -> None:
    _seed(tmp_path, RUNNING)
    pane = shell(typed_ahead="echo typed-ahead\n")
    pane.ready()
    assert pane.asked() == []
    start, end = pane.lines()
    assert (start["command"], end["event"]) == ("echo typed-ahead", "end")


@pytest.mark.feature("pane-restore")
def test_a_nested_shell_neither_records_nor_restores(shell) -> None:
    pane = shell()
    nested = f"bash --noprofile --rcfile {pane.rc} -i"
    pane.type(nested)
    pane.type("echo inner")
    (only,) = pane.lines()
    assert (only["event"], only["command"]) == ("start", nested)
    assert pane.asked() == []
    pane.type("exit")
    start, end = pane.lines()
    assert (start["command"], end["event"]) == (nested, "end")


@pytest.mark.feature("pane-restore")
def test_a_shell_that_replaces_the_pane_shell_closes_the_old_run_and_records_again(shell) -> None:
    pane = shell()
    pane.type("true")
    first = pane.lines()[0]["shell"]
    pane.type(f"exec bash --noprofile --rcfile {pane.rc} -i")
    start, end = pane.lines()
    assert (start["shell"], end["event"]) == (first, "end")
    assert pane.asked() == []
    pane.type("false")
    start, end = pane.lines()
    assert (start["command"], end["status"]) == ("false", 1)
    assert start["shell"] != first


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("form", ["PROMPT_COMMAND='{seen}'", "PROMPT_COMMAND=('{seen}')"])
def test_the_status_of_the_last_command_reaches_the_rest_of_the_prompt_command(
    shell, tmp_path: Path, form: str
) -> None:
    pane = shell(before=form.format(seen=f'echo "status $?" >> {tmp_path}/seen'))
    pane.type("false")
    pane.type("true")
    assert (tmp_path / "seen").read_text().splitlines()[-2:] == ["status 1", "status 0"]
    assert [line["status"] for line in pane.lines() if line["event"] == "end"] == [0]
    pane.type(f"declare -p PROMPT_COMMAND > {tmp_path}/declared")
    assert (tmp_path / "declared").read_text().count("__ahp_prompt") == 1


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("options", [{"switch": "false"}, {"switch": "OFF"}, {"switch": " 0 "}, {"pane": ""}])
def test_switched_off_or_outside_a_pane_the_hook_installs_nothing(
    shell, tmp_path: Path, options: dict[str, str]
) -> None:
    _seed(tmp_path, RUNNING)
    pane = shell(**options)
    pane.type("true")
    pane.type(f'printf %s "$HISTCONTROL${{PS0-}}" > {tmp_path}/state')
    assert pane.asked() == []
    assert pane.lines() == [RUNNING]
    assert (tmp_path / "state").read_text() == "ignoreboth"
