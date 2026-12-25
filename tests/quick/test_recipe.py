import contextlib
import json
import os
import shlex
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from hooks import proc
from scripts.quick import launch, member, paths, recipe, registry, seeds, tick
from scripts.quick.guard import QuickError

pytestmark = pytest.mark.unit

TOOL = "/usr/bin/env"


def _runner_line(text: str) -> str:
    return next(line for line in text.splitlines() if "run_program" in line)


def _swarm(folder: Path, command: tuple[str, ...], harness: str = "program") -> registry.Swarm:
    seats = (
        registry.Seat(1, "master", "w1:p1", "claude", "quick-abc-master", session_id="s-master"),
        registry.Seat(2, "eng-1", "w1:p2", harness, "quick-abc-eng-1", command=command),
    )
    swarm = registry.Swarm("quick-abc", "/work dir", seats)
    paths.create(folder, [seat.seat for seat in seats])
    registry.save(folder, swarm)
    return swarm


def _seat(folder: Path) -> registry.Seat:
    swarm = registry.load(folder)
    assert swarm is not None
    return swarm.seats[1]


class Panes:
    def __init__(self, write_pid: bool = True) -> None:
        self.runs: list[tuple[str, Path]] = []
        self.write_pid = write_pid
        self.environ: dict[str, str] = {}

    def __call__(self, environ: dict[str, str]) -> "Panes":
        self.environ = dict(environ)
        return self

    def run(self, pane_id: str, launcher: Path) -> bool:
        self.runs.append((pane_id, launcher))
        if self.write_pid:
            recipe.record(launcher.parent / recipe.PID, os.getpid())
        return True


class Herdr:
    def __init__(self, bare: bool | None = False) -> None:
        self.prompts: list[tuple[str, str]] = []
        self.shell = bare

    def status(self, pane_id: str) -> str:
        return "idle"

    def typed(self, pane_id: str) -> str:
        return ""

    def bare(self, pane_id: str) -> bool | None:
        return self.shell

    def screen(self, pane_id: str) -> str:
        return "Not logged in · Run /login"

    def prompt(self, pane_id: str, text: str) -> bool:
        self.prompts.append((pane_id, text))
        return True


@pytest.mark.feature("quick-local-command")
def test_a_json_argument_list_parses_to_its_literal_arguments() -> None:
    assert recipe.parse('["my wrapper", "--flag=$HOME", "a;b|c", "*"]') == ("my wrapper", "--flag=$HOME", "a;b|c", "*")


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("text", ["", "my-tool --flag", "[]", '"tool"', '[""]', "[1]", '["a\\nb"]', '["a\\u0000b"]'])
def test_anything_but_a_list_of_plain_arguments_is_refused(text: str) -> None:
    with pytest.raises(QuickError):
        recipe.parse(text)


@pytest.mark.feature("quick-local-command")
def test_a_common_command_applies_to_every_engineer_and_an_override_replaces_one() -> None:
    found = recipe.recipes(f'["{TOOL}", "a"]', [f'2=["{TOOL}", "b"]'], ["claude", "codex", "program"], {})
    assert found == [(TOOL, "a"), (TOOL, "b"), (TOOL, "a")]


@pytest.mark.feature("quick-local-command")
def test_no_command_keeps_every_engineer_on_its_built_in_launch() -> None:
    assert recipe.recipes("", [], ["claude", "codex"], {}) == [(), ()]


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("override", ['3=["/usr/bin/env"]', '0=["/usr/bin/env"]', 'x=["/usr/bin/env"]', "1"])
def test_an_override_for_an_engineer_that_does_not_exist_is_refused(override: str) -> None:
    with pytest.raises(QuickError, match="--engineer-command"):
        recipe.recipes("", [override], ["claude", "codex"], {})


@pytest.mark.feature("quick-local-command")
def test_a_program_engineer_without_a_command_is_refused() -> None:
    with pytest.raises(QuickError, match="program engineer needs a command"):
        recipe.recipes("", [], ["claude", "program"], {})


@pytest.mark.feature("quick-local-command")
def test_a_missing_executable_is_refused_naming_only_its_file_name(tmp_path: Path) -> None:
    with pytest.raises(QuickError) as refused:
        recipe.recipes(f'["{tmp_path}/nowhere/tool", "--opaque-value"]', [], ["program"], {})
    assert (
        "tool" in str(refused.value) and "opaque" not in str(refused.value) and str(tmp_path) not in str(refused.value)
    )


@pytest.mark.feature("quick-local-command")
def test_an_executable_is_found_on_the_callers_path_or_refused(tmp_path: Path) -> None:
    tool = tmp_path / "my tool"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    assert recipe.recipes('["my tool"]', [], ["program"], {"PATH": str(tmp_path)}) == [(str(tool),)]
    with pytest.raises(QuickError):
        recipe.recipes('["my tool"]', [], ["program"], {"PATH": str(tmp_path / "empty")})


@pytest.mark.feature("quick-local-command")
def test_an_argument_that_looks_like_a_credential_is_refused() -> None:
    token = "ghp_" + "a1" * 18
    with pytest.raises(QuickError, match="credential") as refused:
        recipe.recipes(f'["{TOOL}", "--token", "{token}"]', [], ["program"], {})
    assert token not in str(refused.value)
    assert str(refused.value) == (
        "a command argument looks like a credential; let the program read it from its own environment"
    )


@pytest.mark.feature("quick-local-command")
def test_a_seat_kind_follows_its_harness_and_command() -> None:
    native = registry.Seat(2, "eng-1", "w1:p2", "claude", "n")
    wrapper = registry.Seat(2, "eng-1", "w1:p2", "codex", "n", command=("my-codex",))
    program = registry.Seat(2, "eng-1", "w1:p2", "program", "n", command=("/opt/tools/watcher", "--once"))
    assert [recipe.kind(seat) for seat in (native, wrapper, program)] == ["native", "wrapper", "program"]
    assert (
        recipe.capabilities(native)
        == recipe.capabilities(wrapper)
        == {
            "agent_hooks": True,
            "automatic_handoff": True,
            "prompt_typing": True,
        }
    )
    assert recipe.capabilities(program) == {"agent_hooks": False, "automatic_handoff": False, "prompt_typing": False}
    assert recipe.identity(program) == {"kind": "program", "program": "watcher", "arguments": 1}
    assert recipe.identity(native) == {"kind": "native", "program": "claude", "arguments": 0}


@pytest.mark.feature("quick-local-command")
def test_the_launcher_keeps_every_argument_literal_and_records_its_process(tmp_path: Path) -> None:
    argv = ("my wrapper", "$HOME", "a;b", "'q'")
    text = recipe.script(argv, {"AGENTIHOOKS_QUICK_SEAT": "eng 1"}, tmp_path / "pid file", "/work dir")
    lines = text.splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[1] == "set -euo pipefail"
    assert "export AGENTIHOOKS_QUICK_SEAT='eng 1'" in lines
    assert f"if cd -- {shlex.quote('/work dir')}; then" in lines
    assert any("run_program" in line and shlex.quote(str(tmp_path / "pid file")) in line for line in lines)
    assert lines[-1] == "exec /bin/bash -l"
    assert shlex.split(_runner_line(text).removesuffix(" || true"))[-len(argv) :] == list(argv)


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_the_fallback_shell_after_a_command_seat_drops_the_profile_report_and_profile(tmp_path: Path) -> None:
    text = recipe.script((TOOL,), {}, tmp_path / "pid file", "/work dir")
    lines = text.splitlines()
    assert lines.index("unset AGENTIHOOKS_PROFILE_REPORT") < lines.index("exec /bin/bash -l")
    assert lines.index("unset AGENTIHOOKS_PROFILE") < lines.index("exec /bin/bash -l")


@pytest.mark.feature("quick-local-command")
def test_a_command_seat_runs_its_launcher_in_its_own_pane_without_init_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm = _swarm(tmp_path, (TOOL, "two words"), harness="program")
    panes = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", panes)

    def refuse(arguments: list[str], env: dict[str, str]) -> int:
        pytest.fail("a command seat called init-agent")

    assert launch.start_seat(tmp_path, swarm, swarm.seats[1], {"PATH": "/bin"}, refuse) == 0
    [(pane, launcher)] = panes.runs
    text = launcher.read_text()
    assert pane == "w1:p2" and stat.S_IMODE(launcher.stat().st_mode) == 0o700
    assert panes.environ == launch.environ({"PATH": "/bin"}, tmp_path, swarm, swarm.seats[1])
    assert "export PATH=/bin" in text
    assert f"if cd -- {shlex.quote(swarm.directory)}; then" in text
    assert shlex.quote(str(paths.seat_dir(tmp_path, "eng-1") / recipe.PID)) in text
    assert recipe.PROMPT_ENV not in text
    assert "export AGENTIHOOKS_QUICK_SEAT=eng-1" in text and f"export AGENTIHOOKS_QUICK_DIR={tmp_path}" in text
    assert shlex.split(_runner_line(text).removesuffix(" || true"))[-2:] == [TOOL, "two words"]


@pytest.mark.feature("quick-local-command")
def test_a_plain_program_never_receives_the_prompt_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    swarm = _swarm(tmp_path, (TOOL,))
    panes = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", panes)
    assert launch.start_seat(tmp_path, swarm, swarm.seats[1], {}, launch.init_agent) == 0
    assert recipe.PROMPT_ENV not in panes.runs[0][1].read_text()


@pytest.mark.feature("quick-local-command")
def test_a_pane_herdr_refuses_fails_the_command_seat_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    swarm = _swarm(tmp_path, (TOOL,))

    class Refusing(Panes):
        def run(self, pane_id: str, launcher: Path) -> bool:
            return False

    monkeypatch.setattr(tick, "LiveHerdr", Refusing())
    assert launch.start_seat(tmp_path, swarm, swarm.seats[1], {}, launch.init_agent) == 1


@pytest.mark.feature("quick-local-command")
def test_start_all_starts_command_and_native_engineers_each_their_own_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm = _swarm(tmp_path, (TOOL,))
    native = registry.Seat(3, "eng-2", "w1:p3", "codex", "quick-abc-eng-2")
    swarm = registry.Swarm(swarm.quick_id, swarm.directory, (*swarm.seats, native))
    registry.save(tmp_path, swarm)
    paths.create(tmp_path, ["eng-2"])
    panes = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", panes)
    started: list[list[str]] = []

    class Process:
        def wait(self) -> int:
            return 0

    def popen(command: list[str], env: dict[str, str]) -> Process:
        started.append(command)
        return Process()

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    monkeypatch.setattr(launch.time, "sleep", lambda seconds: None)
    assert launch.start_all(tmp_path, swarm, {}) == {"eng-1": 0, "eng-2": 0}
    assert [pane for pane, _ in panes.runs] == ["w1:p2"]
    assert [command[:3] for command in started] == [[sys.executable, "-m", "scripts.init_agent"]]
    assert "--pane" in started[0] and started[0][started[0].index("--pane") + 1] == "w1:p3"


@pytest.mark.feature("quick-local-command")
def test_a_relaunched_plain_program_is_ready_on_its_live_process_without_a_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _swarm(tmp_path, (TOOL,))
    registry.set_state(tmp_path, "eng-1", registry.PENDING)
    panes = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", panes)
    shells = iter([True])
    outcome = launch.relaunch(
        tmp_path, "eng-1", {}, bare=lambda pane: next(shells, False), sleep=lambda seconds: None, wait_s=0.0
    )
    seat = _seat(tmp_path)
    assert outcome == "started" and seat.state == registry.READY and seat.session_id == ""
    assert recipe.alive(paths.seat_dir(tmp_path, "eng-1"))


@pytest.mark.feature("quick-local-command")
def test_a_plain_program_whose_process_is_gone_leaves_the_seat_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _swarm(tmp_path, (TOOL,))
    registry.set_state(tmp_path, "eng-1", registry.PENDING)
    monkeypatch.setattr(tick, "LiveHerdr", Panes(write_pid=False))
    shells = iter([True])
    outcome = launch.relaunch(
        tmp_path, "eng-1", {}, bare=lambda pane: next(shells, False), sleep=lambda seconds: None, wait_s=0.0
    )
    assert outcome == "unbound" and _seat(tmp_path).state == registry.PENDING


@pytest.mark.feature("quick-local-command")
def test_a_relaunched_wrapper_still_waits_for_its_native_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _swarm(tmp_path, (TOOL,), harness="claude")
    registry.set_state(tmp_path, "eng-1", registry.PENDING)
    calls: list[list[str]] = []

    def start(arguments: list[str], environ: dict[str, str]) -> int:
        calls.append(arguments)
        return 0

    shells = iter([True])
    outcome = launch.relaunch(
        tmp_path,
        "eng-1",
        {},
        bare=lambda pane: next(shells, False),
        start=start,
        sleep=lambda seconds: None,
        wait_s=0.0,
    )
    assert outcome == "unbound" and len(calls) == 1
    assert calls[0][calls[0].index("--agent") + 1] == "claude"


@pytest.mark.feature("quick-local-command")
def test_force_and_relaunch_reuse_the_saved_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _swarm(tmp_path, (TOOL, "keep me"))
    monkeypatch.setattr(recipe, "stop", lambda folder: True)
    panes = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", panes)
    outcome = launch.force(
        tmp_path, "eng-1", {}, bare=lambda pane: True, end=lambda name: None, sleep=lambda seconds: None
    )
    assert outcome == "exited"
    registry.set_state(tmp_path, "eng-1", registry.PENDING)
    launch.relaunch(tmp_path, "eng-1", {}, bare=lambda pane: True, sleep=lambda seconds: None, wait_s=0.0)
    assert [
        shlex.split(_runner_line(launcher.read_text()).removesuffix(" || true"))[-2:] for _, launcher in panes.runs
    ] == [[TOOL, "keep me"]] * 2


@pytest.mark.feature("quick-local-command")
def test_the_tick_never_types_into_a_plain_program_seat(tmp_path: Path) -> None:
    _swarm(tmp_path, (TOOL,))
    herdr = Herdr()
    rows = tick.round_for(tmp_path, herdr, lambda folder, seat: "relaunched", 10_000.0, lambda folder, seat: "forced")
    assert rows[1] == {"seat": "eng-1", "outcome": "skipped-program"}
    assert herdr.prompts == []
    assert tick.tell(tmp_path, _seat(tmp_path), herdr) == "skipped-program"
    assert herdr.prompts == []


@pytest.mark.feature("quick-swarm")
def test_a_registry_saved_before_newer_seat_fields_loads_with_their_defaults(tmp_path: Path) -> None:
    seat = {"position": 2, "seat": "eng-1", "pane_id": "w1:p2", "harness": "codex", "name": "quick-abc-eng-1"}
    registry.path(tmp_path).write_text(
        f'{{"quick_id": "quick-abc", "directory": "/work", "seats": [{json.dumps(seat)}]}}'
    )
    swarm = registry.load(tmp_path)
    assert swarm is not None
    assert swarm.seats == (registry.Seat(2, "eng-1", "w1:p2", "codex", "quick-abc-eng-1"),)
    assert swarm.seats[0].command == () and swarm.seats[0].auth == "routed"


@pytest.mark.feature("quick-local-command")
def test_a_saved_command_round_trips_through_the_registry_as_literal_arguments(tmp_path: Path) -> None:
    saved = _swarm(tmp_path, ("my tool", "a;b", "$HOME"))
    assert registry.load(tmp_path) == saved
    assert _seat(tmp_path).command == ("my tool", "a;b", "$HOME")


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("auth", ["routed", "default", "named"])
def test_native_wrappers_use_the_saved_authentication_launcher(tmp_path: Path, harness: str, auth: str) -> None:
    import dataclasses

    swarm = _swarm(tmp_path, (TOOL, "literal;$HOME"), harness)
    seat = dataclasses.replace(swarm.seats[1], auth=auth, account="alpha" if auth == "named" else "")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def start(arguments: list[str], environ: dict[str, str]) -> int:
        calls.append((arguments, environ))
        return 0

    base = {"AGENTIHOOKS_ROUTE_ACCOUNT": "other", "AH_CC_TOKEN_alpha": "unused", "AH_CX_TOKEN_alpha": "unused"}
    assert launch.start_seat(tmp_path, swarm, seat, base, start) == 0
    [(arguments, environ)] = calls
    assert arguments == launch.argv(swarm, seat, paths.opening(tmp_path, seat.seat), base)
    if auth == "routed":
        assert "--routed-only" in arguments
    else:
        assert arguments[-2:] == ["--auth", "named:alpha" if auth == "named" else "default"]
        assert "--routed-only" not in arguments
    assert environ[member.SEAT_ENV] == seat.seat


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_native_exec_preserves_routed_environment_and_literal_wrapper_prefix(tmp_path: Path, harness: str) -> None:
    command = (TOOL, "two words", "$HOME;literal")
    swarm = _swarm(tmp_path, command, harness)
    environ = launch.environ(
        {
            "AGENTIHOOKS_ROUTE_ACCOUNT": "alpha",
            "AGENTIHOOKS_PROFILE_REPORT": "/profile/report",
            "CLAUDE_CONFIG_DIR": "/native/claude",
            "CODEX_HOME": "/native/codex",
        },
        tmp_path,
        swarm,
        swarm.seats[1],
    )
    received: list[tuple[str, list[str], dict[str, str]]] = []

    def execute(binary: str, argv: list[str], child: Mapping[str, str]) -> None:
        received.append((binary, argv, dict(child)))

    native = ["native", "--model", "chosen", "opening prompt"]
    recipe.execute_native(harness, native, environ, execvpe=execute)
    [(binary, argv, child)] = received
    assert binary == TOOL and argv == [*command, *native[1:]]
    assert child[recipe.PROMPT_ENV] == str(paths.opening(tmp_path, "eng-1"))
    for name, value in environ.items():
        assert child[name] == value
    assert swarm.seats[1].command == command


@pytest.mark.feature("claude-ai-slot-links-home")
@pytest.mark.parametrize(
    "folder",
    [
        "claude-ai/quick_master/claude",
        "master-login/claude",
        "master-login-3/claude",
        "master-token/master_1/claude",
        "profiles/.homes/native-default-claude/a-1/claude",
    ],
)
def test_a_seat_started_by_a_slot_master_never_inherits_its_login_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")
    swarm = _swarm(tmp_path, (TOOL,), "claude")
    login = str(tmp_path / "ah" / folder)
    base = {"CLAUDE_CONFIG_DIR": login, "CLAUDE_SECURESTORAGE_CONFIG_DIR": login, "PATH": "/bin"}
    environ = launch.environ(base, tmp_path, swarm, swarm.seats[1])
    assert "CLAUDE_CONFIG_DIR" not in environ and "CLAUDE_SECURESTORAGE_CONFIG_DIR" not in environ
    assert environ["PATH"] == "/bin"


@pytest.mark.feature("custom-launch-command")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_custom_launch_command_wins_over_the_wrapper_seat(tmp_path: Path, harness: str) -> None:
    command = (TOOL, "two words", "$HOME;literal")
    swarm = _swarm(tmp_path, command, harness)
    environ = launch.environ(
        {"AGENTIHOOKS_ROUTE_ACCOUNT": "alpha"},
        tmp_path,
        swarm,
        swarm.seats[1],
    )
    override_env = {
        "claude": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC",
        "codex": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX",
    }[harness]
    other_env = {
        "claude": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX",
        "codex": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC",
    }[harness]
    environ = {**environ, override_env: "custom-alias", other_env: "ignored-alias", "SHELL": "/bin/sh"}
    received: list[tuple[str, list[str], dict[str, str]]] = []

    def execute(binary: str, argv: list[str], child: Mapping[str, str]) -> None:
        received.append((binary, argv, dict(child)))

    native = ["native", "--model", "chosen", "opening prompt"]
    recipe.execute_native(harness, native, environ, execvpe=execute)
    [(binary, argv, child)] = received
    assert binary == "/bin/sh"
    assert argv == ["/bin/sh", "-lic", 'custom-alias "$@"', "agentihooks-custom", "--model", "chosen", "opening prompt"]
    assert recipe.PROMPT_ENV not in child
    assert child["AGENTIHOOKS_ROUTE_ACCOUNT"] == "alpha"


@pytest.mark.feature("custom-launch-command")
def test_a_blank_custom_launch_command_is_treated_as_unset(tmp_path: Path) -> None:
    command = (TOOL, "two words")
    swarm = _swarm(tmp_path, command, "claude")
    environ = launch.environ({}, tmp_path, swarm, swarm.seats[1])
    environ = {**environ, "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC": "   "}
    received: list[tuple[str, list[str], dict[str, str]]] = []

    def execute(binary: str, argv: list[str], child: Mapping[str, str]) -> None:
        received.append((binary, argv, dict(child)))

    native = ["native", "--model", "chosen"]
    recipe.execute_native("claude", native, environ, execvpe=execute)
    [(binary, argv, _)] = received
    assert binary == TOOL and argv == [*command, *native[1:]]


@pytest.mark.feature("quick-local-command")
def test_the_program_launcher_stops_when_its_directory_is_missing(tmp_path: Path) -> None:
    import subprocess

    result = tmp_path / "must not run"
    launcher = tmp_path / "launcher.sh"
    command = (sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(result))
    launcher.write_text(recipe.script(command, {}, tmp_path / recipe.PID, str(tmp_path / "missing")))
    completed = subprocess.run(
        ["bash", str(launcher)],
        input="printf 'shell-restored\\n'\nexit\n",
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert completed.returncode == 0
    assert "shell-restored" in completed.stdout
    assert "missing" in completed.stderr
    assert not result.exists() and not (tmp_path / recipe.PID).exists()


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("state", ["Z", "X"])
def test_a_dead_program_process_is_never_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    (tmp_path / recipe.PID).write_text("7")
    (tmp_path / recipe.SEEN).write_text("7 123")
    process = proc.Process(pid=7, ppid=1, pgid=7, sid=7, start_time=123, state=state, comm="tool", argv=("tool",))
    monkeypatch.setattr(recipe.proc, "processes", lambda root: {7: process})
    assert not recipe.alive(tmp_path)


@pytest.mark.feature("quick-local-command")
def test_a_program_cannot_claim_a_reused_pid_on_its_first_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / recipe.PID).write_text("7")
    process = proc.Process(pid=7, ppid=1, pgid=7, sid=7, start_time=123, state="S", comm="tool", argv=("tool",))
    monkeypatch.setattr(recipe.proc, "processes", lambda root: {7: process})
    assert not recipe.alive(tmp_path)
    assert not (tmp_path / recipe.SEEN).exists()


@pytest.mark.feature("quick-local-command")
def test_a_program_identity_is_recorded_before_the_first_observer(tmp_path: Path) -> None:
    recipe.record(tmp_path / recipe.PID, os.getpid())
    assert (tmp_path / recipe.PID).read_text() == str(os.getpid())
    seen = (tmp_path / recipe.SEEN).read_text()
    assert seen.startswith(f"{os.getpid()} ")
    assert recipe.alive(tmp_path)
    (tmp_path / recipe.SEEN).write_text(f"{os.getpid()} 0")
    assert not recipe.alive(tmp_path)


@pytest.mark.feature("quick-local-command")
def test_command_lookup_is_saved_from_the_selected_directory_and_path(tmp_path: Path) -> None:
    target = tmp_path / "target folder"
    target.mkdir()
    executable = target / "wrapper"
    executable.write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    executable.chmod(0o700)
    environ = {"PWD": str(target), "PATH": "."}
    assert recipe.recipes('["./wrapper","two words"]', [], ["claude"], environ) == [(str(executable), "two words")]
    assert recipe.recipes('["wrapper"]', [], ["claude"], environ) == [(str(executable),)]


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize(
    ("harness", "expected"),
    [
        (
            "program",
            "default, outside automatic tiers; program env; agent hooks unavailable, automatic handoff unavailable, prompt typing unavailable",
        ),
        (
            "claude",
            "routed, automatic tiers; wrapper env; agent hooks available, automatic handoff available, prompt typing available",
        ),
        (
            "codex",
            "routed, automatic tiers; wrapper env; agent hooks available, automatic handoff available, prompt typing available",
        ),
    ],
)
def test_master_context_reports_command_identity_and_capabilities(tmp_path: Path, harness: str, expected: str) -> None:
    swarm = _swarm(tmp_path, (TOOL, "--private-argument"), harness)
    text = seeds.opening(member.Member(tmp_path, swarm, swarm.seats[0]))
    assert "--private-argument" not in text
    assert f"authentication {expected}" in text


@pytest.mark.feature("quick-local-command")
def test_the_real_launcher_delivers_literal_arguments_and_its_directory(tmp_path: Path) -> None:
    import subprocess

    directory = tmp_path / "work folder"
    directory.mkdir()
    result = tmp_path / "received.json"
    code = "import json, os, sys; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps([sys.argv[2:], os.getcwd(), os.getenv('AGENTIHOOKS_QUICK_SEAT')]))"
    arguments = ("two words", "$HOME;literal", "'quoted'", "*")
    launcher = tmp_path / "command.sh"
    launcher.write_text(
        recipe.script(
            (sys.executable, "-c", code, str(result), *arguments),
            {member.SEAT_ENV: "eng-1"},
            tmp_path / recipe.PID,
            str(directory),
        )
    )
    completed = subprocess.run(["bash", str(launcher)], capture_output=True, check=False, timeout=15)
    assert completed.returncode == 0, completed.stderr.decode()
    assert json.loads(result.read_text()) == [list(arguments), str(directory), "eng-1"]
    assert (tmp_path / recipe.SEEN).read_text().startswith((tmp_path / recipe.PID).read_text() + " ")
    assert not recipe.alive(tmp_path)


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("seen", ["7 1", None])
def test_a_forced_program_stop_targets_only_its_verified_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seen: str | None
) -> None:
    (tmp_path / recipe.PID).write_text("7")
    if seen is not None:
        (tmp_path / recipe.SEEN).write_text(seen)
    reused = proc.Process(pid=7, ppid=1, pgid=7, sid=7, start_time=2, state="S", comm="reused", argv=("reused",))

    def refuse(*arguments: object) -> None:
        pytest.fail("a process whose identity was not verified was signalled")

    monkeypatch.setattr(recipe.proc, "processes", lambda root: {7: reused})
    monkeypatch.setattr(recipe.os, "killpg", refuse)
    monkeypatch.setattr(recipe.os, "pidfd_open", refuse)
    assert recipe.stop(tmp_path) is False


@pytest.mark.feature("quick-local-command")
def test_a_program_with_a_common_named_choice_needs_no_native_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.quick import authentication

    monkeypatch.setattr("scripts.operator_env.fill", lambda env: None)
    assert authentication.selections("named:external", ["program"], {}) == [("default", "")]


@pytest.mark.feature("quick-local-command")
def test_a_command_option_keeps_the_up_subcommand() -> None:
    from scripts.quick import cli

    found = cli.parser().parse_args(["up", "--command", '["/usr/bin/env"]'])
    assert found.command == "up"
    assert found.command_argv == '["/usr/bin/env"]'


@pytest.mark.feature("quick-local-command")
def test_a_saved_executable_symlink_keeps_its_invocation_identity(tmp_path: Path) -> None:
    import subprocess

    executable = tmp_path / "selected python"
    executable.symlink_to(sys.executable)
    command = recipe.recipes(
        json.dumps([str(executable), "-c", "import sys; print(sys.executable)"]), [], ["program"], {}
    )[0]
    assert command[0] == str(executable)
    assert subprocess.check_output(command, text=True).strip() == str(executable)


@pytest.mark.feature("quick-local-command")
def test_program_exit_restores_a_shell_even_in_a_project_with_its_own_scripts_package(tmp_path: Path) -> None:
    import subprocess

    package = tmp_path / "scripts"
    package.mkdir()
    (package / "__init__.py").write_text("raise RuntimeError('project code must not run')")
    launcher = tmp_path / "command.sh"
    command = (sys.executable, "-c", "print('program-finished')")
    launcher.write_text(recipe.script(command, {}, tmp_path / recipe.PID, str(tmp_path)))
    completed = subprocess.run(
        ["bash", str(launcher)],
        input="printf 'shell-restored\\n'\nexit\n",
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert "program-finished" in completed.stdout
    assert "shell-restored" in completed.stdout
    assert not recipe.alive(tmp_path)
    swarm = _swarm(tmp_path, command)
    calls: list[str] = []

    class Shell(Herdr):
        def bare(self, pane_id: str) -> bool:
            return True

    def retry(folder: Path, seat: str) -> str:
        calls.append(seat)
        return "started"

    def refuse_force(folder: Path, seat: str) -> str:
        pytest.fail("an exited program used forced relaunch")

    rows = tick.round_for(tmp_path, Shell(), retry, 10_000.0, refuse_force)
    assert rows[1] == {"seat": "eng-1", "outcome": "revived-started"}
    assert calls == ["eng-1"] and swarm.seats[1].command == command


@pytest.mark.feature("quick-local-command")
def test_the_program_runner_records_and_reaps_its_child(tmp_path: Path) -> None:
    code = recipe.run_program(tmp_path / recipe.PID, [sys.executable, "-c", "raise SystemExit(7)"], dict(os.environ))
    assert code == 7
    pid = (tmp_path / recipe.PID).read_text()
    assert (tmp_path / recipe.SEEN).read_text().startswith(pid + " ")
    assert not recipe.alive(tmp_path)


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{", "a command must be a JSON list of arguments"),
        ("[]", "a command must be a non empty JSON list of non empty strings"),
        (json.dumps([chr(0)]), "a command argument may not hold a NUL or a newline"),
        (json.dumps([chr(10)]), "a command argument may not hold a NUL or a newline"),
    ],
)
def test_invalid_command_diagnostics_are_stable(text: str, message: str) -> None:
    with pytest.raises(QuickError) as refused:
        recipe.parse(text)
    assert str(refused.value) == message


@pytest.mark.feature("quick-local-command")
def test_override_boundaries_and_literal_equals_are_preserved() -> None:
    assert recipe.recipes(
        "", [f'1=["{TOOL}", "--tag=two words"]', f'3=["{TOOL}"]'], ["claude", "codex", "program"], {}
    ) == [(TOOL, "--tag=two words"), (), (TOOL,)]
    with pytest.raises(QuickError) as refused:
        recipe.recipes("", [f'3=["{TOOL}"]'], ["claude", "codex"], {})
    assert str(refused.value) == "--engineer-command needs N=<JSON list> with N from 1 to 2"
    with pytest.raises(QuickError) as refused:
        recipe.recipes("", [], ["program"], {})
    assert str(refused.value) == "a program engineer needs a command"


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("default_path", [True, False])
def test_executable_lookup_uses_each_path_entry_and_the_system_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default_path: bool
) -> None:
    directory = tmp_path / "tools with spaces"
    directory.mkdir()
    tool = directory / "local-tool"
    tool.write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    tool.chmod(0o700)
    search = f"{tmp_path / 'missing'}{os.pathsep}{directory}"
    monkeypatch.setattr(recipe.os, "defpath", search)
    environ = {} if default_path else {"PATH": search}
    assert recipe.recipes('["local-tool"]', [], ["program"], environ) == [(str(tool),)]


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("directory", [True, False])
def test_a_directory_or_nonexecutable_file_is_not_a_command(tmp_path: Path, directory: bool) -> None:
    tool = tmp_path / "cannot-run"
    if directory:
        tool.mkdir()
    else:
        tool.write_text("data")
        tool.chmod(0o600)
    with pytest.raises(QuickError):
        recipe.recipes(json.dumps([str(tool)]), [], ["program"], {})


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize(("saved_harness", "command"), [("claude", ()), ("codex", (TOOL,)), ("program", (TOOL,))])
def test_native_execution_never_adopts_another_kind_or_harness(
    tmp_path: Path, saved_harness: str, command: tuple[str, ...]
) -> None:
    swarm = _swarm(tmp_path, command, saved_harness)
    environ = launch.environ({}, tmp_path, swarm, swarm.seats[1])
    calls: list[tuple[str, list[str]]] = []

    def execute(binary: str, argv: list[str], child: Mapping[str, str]) -> None:
        calls.append((binary, argv))

    native = ["native-claude", "--model", "chosen"]
    recipe.execute_native("claude", native, environ, execvpe=execute)
    assert calls == [("native-claude", native)]


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize(
    ("pid_text", "error", "outcome"),
    [
        (None, None, False),
        ("bad", None, False),
        ("7", None, True),
        ("8", PermissionError, False),
        ("8", ProcessLookupError, True),
    ],
)
def test_an_unavailable_process_handle_cannot_be_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid_text: str | None, error: type[OSError] | None, outcome: bool
) -> None:
    if pid_text is not None:
        (tmp_path / recipe.PID).write_text(pid_text)
        (tmp_path / recipe.SEEN).write_text(f"{pid_text} 1")
    legacy = proc.Process(pid=8, ppid=1, pgid=1, sid=1, start_time=1, state="S", comm="legacy", argv=("legacy",))

    def unavailable(pid: int) -> int:
        assert error is not None
        raise error

    monkeypatch.setattr(recipe.proc, "processes", lambda root: {8: legacy})
    monkeypatch.setattr(recipe.os, "pidfd_open", unavailable)
    assert recipe.stop(tmp_path) is outcome


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("available_at", [0, 2, 4, None])
def test_program_readiness_observes_the_process_within_its_poll_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, available_at: int | None
) -> None:
    swarm = _swarm(tmp_path, (TOOL,))
    calls: list[Path] = []
    waits: list[float] = []

    def alive(folder: Path) -> bool:
        calls.append(folder)
        return available_at is not None and len(calls) > available_at

    monkeypatch.setattr(launch, "SETTLE_S", 2.0)
    monkeypatch.setattr(launch, "POLL_S", 0.5)
    monkeypatch.setattr(recipe, "alive", alive)
    assert launch.program_ready(tmp_path, swarm.seats[1], sleep=waits.append) is (available_at is not None)
    waited = 4 if available_at is None else available_at
    assert waits == [0.5] * waited
    assert calls == [paths.seat_dir(tmp_path, "eng-1")] * (waited + 1)


@pytest.mark.feature("quick-local-command")
def test_program_readiness_rejects_a_native_seat(tmp_path: Path) -> None:
    seat = registry.Seat(2, "eng-1", "w1:p2", "claude", "native")
    with pytest.raises(AssertionError):
        launch.program_ready(tmp_path, seat, sleep=lambda seconds: pytest.fail("native process wait"))


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("harness", ["program", "claude"])
def test_force_selects_only_the_saved_occupant_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    swarm = _swarm(tmp_path, (TOOL,), harness)
    stopped: list[Path] = []
    ended: list[str] = []
    monkeypatch.setattr(recipe, "stop", lambda folder: stopped.append(folder) or True)
    monkeypatch.setattr(launch, "relaunch", lambda *args, **kwargs: "started")
    assert launch.force(tmp_path, "eng-1", {}, bare=lambda pane: False, end=ended.append) == "started"
    assert stopped == ([paths.seat_dir(tmp_path, "eng-1")] if harness == "program" else [])
    assert ended == ([] if harness == "program" else [swarm.seats[1].name])


@pytest.mark.feature("quick-local-command")
def test_force_refuses_a_busy_program_without_verified_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _swarm(tmp_path, (TOOL,))
    monkeypatch.setattr(recipe, "stop", lambda folder: False)
    assert (
        launch.force(
            tmp_path, "eng-1", {}, bare=lambda pane: False, end=lambda name: pytest.fail("program used native end")
        )
        == "unbound"
    )
    assert _seat(tmp_path).state == registry.PENDING


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("failure", [None, "herdr", "timeout"])
def test_live_herdr_runs_the_program_launcher_with_its_exact_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    import subprocess

    from scripts import herdr_host

    env = {"PATH": "/caller/tools", member.SEAT_ENV: "eng-1"}
    launcher = tmp_path / "command.sh"
    calls: list[tuple[str, Path, Mapping[str, str]]] = []

    def run(pane: str, script: Path, environ: Mapping[str, str]) -> None:
        calls.append((pane, script, environ))
        if failure == "herdr":
            raise herdr_host.HerdrError("unavailable")
        if failure == "timeout":
            raise subprocess.TimeoutExpired("herdr", 1)

    monkeypatch.setattr(herdr_host, "run", run)
    assert tick.LiveHerdr(env).run("w1:p2", launcher) is (failure is None)
    assert calls == [("w1:p2", launcher, env)]


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize("route", ["claude-routed", "claude-bare", "claude-default", "codex-routed", "codex-default"])
def test_native_routing_executes_the_saved_wrapper_after_account_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from contextlib import ExitStack
    from types import SimpleNamespace

    from scripts import claude_quota_balancer, codex_router, deps_preflight, install, master_claude_login
    from scripts.hive import account_slots
    from scripts.routing import native_default

    harness = route.split("-")[0]
    swarm = _swarm(tmp_path, (TOOL, "two words"), harness)
    active = launch.environ(
        {
            "HOME": str(tmp_path),
            "AGENTIHOOKS_PROFILE_REPORT": "/private/profile",
            "AGENTIHOOKS_ROUTE_ACCOUNT": "stale-parent",
        },
        tmp_path,
        swarm,
        swarm.seats[1],
    )
    for name, value in active.items():
        monkeypatch.setenv(name, value)
    received: list[tuple[str, list[str], dict[str, str]]] = []
    admitted: list[tuple[str, str]] = []

    def execute(binary: str, arguments: list[str], environ: Mapping[str, str]) -> None:
        received.append((binary, arguments, dict(environ)))
        raise SystemExit(0)

    def admit(kind: str, account: str, environ: Mapping[str, str], run: Callable[[Mapping[str, str]], object]) -> None:
        admitted.append((kind, account))
        run(environ)

    native_execute = recipe.execute_native

    def delegate(
        kind: str,
        command: list[str],
        environ: Mapping[str, str],
        *,
        execvpe: Callable[[str, list[str], Mapping[str, str]], object],
    ) -> None:
        assert execvpe is execute
        native_execute(kind, command, environ, execvpe=execvpe)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise claude_quota_balancer.RoutingError("unavailable")

    monkeypatch.setattr(recipe, "execute_native", delegate)
    monkeypatch.setattr(account_slots, "execute", admit)
    monkeypatch.setattr(install.os, "execvpe", execute)
    monkeypatch.setattr(install.shutil, "which", lambda name: f"native-{name}")
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install, "_write_route_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(master_claude_login, "_token_lock", lambda env: ExitStack())
    monkeypatch.setattr(deps_preflight, "ensure", lambda: None)
    monkeypatch.setattr(deps_preflight, "refresh_codex_wrapper", lambda name: None)
    monkeypatch.setattr(claude_quota_balancer, "route_requires_fable", lambda *args: False)
    monkeypatch.setattr(claude_quota_balancer, "forced", lambda env, account: SimpleNamespace(account="alpha"))
    monkeypatch.setattr(claude_quota_balancer, "select_launch_credential", unavailable)
    monkeypatch.setattr(
        claude_quota_balancer,
        "launch_environment",
        lambda decision, env: {**env, "AGENTIHOOKS_ROUTE_ACCOUNT": decision.account},
    )
    monkeypatch.setattr(native_default, "prepare", lambda kind, env: {**env, "AGENTIHOOKS_ROUTE_ACCOUNT": "default"})
    monkeypatch.setattr(native_default.native_login, "check", lambda *args: None)
    monkeypatch.setattr(codex_router, "_own_command", lambda *args: None)
    monkeypatch.setattr(codex_router.codex_sessions, "resolve", lambda args, env: args)
    monkeypatch.setattr(codex_router, "identity_warnings", lambda env: [])
    monkeypatch.setattr(codex_router, "_route", lambda *args: (codex_router.CodexAccount("alpha"), "forced", 0, "?"))
    monkeypatch.setattr(codex_router, "credential", lambda account, env: account)
    monkeypatch.setattr(codex_router, "default_signed_in", lambda *args: True)
    monkeypatch.setattr(codex_router, "_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        codex_router, "child_environment", lambda account, env: {**env, "AGENTIHOOKS_ROUTE_ACCOUNT": account.name}
    )
    monkeypatch.setattr(codex_router, "command", lambda account, binary, args: [binary, *args])
    arguments = ["--model", "chosen", "opening prompt"]
    with pytest.raises(SystemExit) as stopped:
        if route == "claude-default":
            native_default.launch_claude("native-claude", arguments, active, "")
        elif route.startswith("codex"):
            selected = "native-default" if route == "codex-default" else "alpha"
            codex_router.main(["--route", selected, *arguments], active, execvpe=execute)
        else:
            flags = ["--agentihooks-fallback-bare"] if route == "claude-bare" else ["--route", "alpha"]
            install.cmd_claude([*flags, *arguments])
    assert stopped.value.code == 0
    [(binary, forwarded, child)] = received
    permission = ["--dangerously-skip-permissions"] if harness == "claude" else []
    assert binary == TOOL and forwarded == [TOOL, "two words", *permission, *arguments]
    assert admitted == [
        (harness, "default" if route.endswith("default") else "unrouted" if route.endswith("bare") else "alpha")
    ]
    assert child[recipe.PROMPT_ENV] == str(paths.opening(tmp_path, "eng-1"))
    assert child["AGENTIHOOKS_PROFILE_REPORT"] == "/private/profile"
    assert child[member.SEAT_ENV] == "eng-1"
    assert child.get("AGENTIHOOKS_ROUTE_ACCOUNT") == (
        "default" if route.endswith("default") else None if route.endswith("bare") else "alpha"
    )


@pytest.mark.feature("quick-local-command")
def test_initial_program_readiness_waits_for_its_process_without_native_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    swarm = _swarm(tmp_path, (TOOL,))
    checks: list[Path] = []
    waits: list[float] = []
    monkeypatch.setattr(tick, "LiveHerdr", Panes(write_pid=False))
    monkeypatch.setattr(launch, "time", SimpleNamespace(sleep=waits.append, monotonic=lambda: 0.0))
    monkeypatch.setattr(launch, "_recorded", lambda *args: pytest.fail("program waited for native binding"))

    def alive(folder: Path) -> bool:
        checks.append(folder)
        return len(checks) >= 3

    monkeypatch.setattr(recipe, "alive", alive)
    assert launch.start_all(tmp_path, swarm, {}) == {"eng-1": 0}
    assert _seat(tmp_path).state == registry.READY
    assert waits == [launch.POLL_S, launch.POLL_S]
    assert checks == [paths.seat_dir(tmp_path, "eng-1")] * 3


def _running(started: Mapping[int, int]) -> list[int]:
    table = proc.processes()
    return [
        pid
        for pid, start in started.items()
        if pid in table and table[pid].start_time == start and table[pid].state not in ("Z", "X")
    ]


def _launched(launcher: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        ["bash", str(launcher)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _end_session(session: int) -> None:
    for found in proc.processes().values():
        if found.sid == session:
            with contextlib.suppress(ProcessLookupError):
                os.kill(found.pid, signal.SIGKILL)


def _ignores_term(pid: int) -> bool:
    status = Path(f"/proc/{pid}/status").read_text()
    mask = next(line.split()[1] for line in status.splitlines() if line.startswith("SigIgn:"))
    return bool(int(mask, 16) >> (signal.SIGTERM - 1) & 1)


def _until(ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 15
    while not ready():
        assert time.monotonic() < deadline, "the program never started"
        time.sleep(0.05)


@pytest.mark.feature("quick-program-launcher-environment")
def test_the_program_gets_only_the_launcher_environment_never_the_agentihooks_env_files(tmp_path: Path) -> None:
    home = tmp_path / "agentihooks home"
    home.mkdir()
    (home / ".env").write_text("QUICK_PLANTED_MAIN=from-main-file\n")
    (home / "companion.env").write_text("QUICK_PLANTED_COMPANION=from-companion-file\n")
    environ = {**os.environ, "AGENTIHOOKS_HOME": str(home)}
    imported = "import os; from scripts.quick import recipe; print(os.environ.get('QUICK_PLANTED_MAIN'))"
    loaded = subprocess.run(
        [sys.executable, "-I", "-c", imported], capture_output=True, text=True, env=environ, check=True, timeout=30
    )
    assert loaded.stdout.strip() == "from-main-file"
    result = tmp_path / "received.json"
    names = ("QUICK_PLANTED_MAIN", "QUICK_PLANTED_COMPANION", member.SEAT_ENV, "AGENTIHOOKS_HOME")
    code = "import json, os, sys; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps({name: os.getenv(name) for name in sys.argv[2:]}))"
    launcher = tmp_path / "command.sh"
    launcher.write_text(
        recipe.script(
            (sys.executable, "-c", code, str(result), *names),
            {member.SEAT_ENV: "eng-1"},
            tmp_path / recipe.PID,
            str(tmp_path),
        )
    )
    completed = subprocess.run(
        ["bash", str(launcher)], stdin=subprocess.DEVNULL, capture_output=True, env=environ, check=False, timeout=30
    )
    assert completed.returncode == 0, completed.stderr.decode()
    assert json.loads(result.read_text()) == {
        "QUICK_PLANTED_MAIN": None,
        "QUICK_PLANTED_COMPANION": None,
        member.SEAT_ENV: "eng-1",
        "AGENTIHOOKS_HOME": str(home),
    }


@pytest.mark.feature("quick-program-forced-stop")
def test_a_forced_stop_kills_a_program_that_ignores_the_stop_signal_and_the_child_it_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 0.5)
    child = tmp_path / "child.pid"
    program = ("/bin/sh", "-c", 'trap "" TERM; sleep 300 & echo "$!" > "$1"; wait', "program", str(child))
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, tmp_path / recipe.PID, str(tmp_path)))
    pane = _launched(launcher)
    try:
        _until(lambda: recipe.alive(tmp_path) and child.is_file() and child.read_text().endswith("\n"))
        pids = (int((tmp_path / recipe.PID).read_text()), int(child.read_text()))
        table = proc.processes()
        started = {pid: table[pid].start_time for pid in pids}
        assert all(_ignores_term(pid) for pid in pids)
        assert recipe.stop(tmp_path) is True
        assert _running(started) == []
        assert pane.wait(timeout=15) == 0
    finally:
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("force", [False, True], ids=["stop", "relaunch"])
def test_a_forced_stop_ends_children_that_change_process_group_in_the_pane_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 0.5)
    child = tmp_path / "child.pid"
    program = (
        sys.executable,
        "-c",
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "if os.fork() == 0:\n"
        "    os.setpgid(0, 0)\n"
        "    Path(sys.argv[1]).write_text(str(os.getpid()) + '\\n')\n"
        "while True:\n"
        "    signal.pause()\n",
        str(child),
    )
    _swarm(tmp_path, program)
    seat_dir = paths.seat_dir(tmp_path, "eng-1")
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, seat_dir / recipe.PID, str(tmp_path)))
    pane = subprocess.Popen(
        ["bash", str(launcher)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _until(lambda: recipe.alive(seat_dir) and child.is_file() and child.read_text().endswith("\n"))
        pids = (int((seat_dir / recipe.PID).read_text()), int(child.read_text()))
        table = proc.processes()
        assert table[pids[1]].pgid != table[pids[0]].pgid
        assert table[pids[1]].sid == table[pids[0]].sid == pane.pid
        started = {pid: table[pid].start_time for pid in pids}
        shell = {pane.pid: table[pane.pid].start_time}

        def relaunch(*args: object, **kwargs: object) -> str:
            assert _running(started) == []
            assert _running(shell) == [pane.pid]
            return "started"

        if force:
            monkeypatch.setattr(launch, "relaunch", relaunch)
            assert launch.force(tmp_path, "eng-1", {}, bare=lambda value: True) == "started"
        else:
            assert recipe.stop(seat_dir) is True
        assert _running(started) == []
        assert _running(shell) == [pane.pid]
        output, _ = pane.communicate(b"printf 'pane survived\\n'\nexit\n", timeout=15)
        assert output == b"pane survived\n"
        assert pane.returncode == 0
    finally:
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("force", [False, True], ids=["stop", "relaunch"])
def test_a_forced_stop_finds_a_pane_child_after_its_parent_detaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 0.5)
    child = tmp_path / "child.pid"
    detached = tmp_path / "detached.pid"
    program = (
        sys.executable,
        "-c",
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "if os.fork() == 0:\n"
        "    if os.fork() == 0:\n"
        "        Path(sys.argv[1]).write_text(str(os.getpid()) + '\\n')\n"
        "    else:\n"
        "        os.setsid()\n"
        "        Path(sys.argv[2]).write_text(str(os.getpid()) + '\\n')\n"
        "while True:\n"
        "    signal.pause()\n",
        str(child),
        str(detached),
    )
    _swarm(tmp_path, program)
    seat_dir = paths.seat_dir(tmp_path, "eng-1")
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, seat_dir / recipe.PID, str(tmp_path)))
    pane = subprocess.Popen(
        ["bash", str(launcher)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _until(
            lambda: (
                recipe.alive(seat_dir)
                and all(path.is_file() and path.read_text().endswith("\n") for path in (child, detached))
            )
        )
        leader_pid = int((seat_dir / recipe.PID).read_text())
        child_pid, detached_pid = int(child.read_text()), int(detached.read_text())
        table = proc.processes()
        assert table[child_pid].ppid == detached_pid
        assert table[detached_pid].ppid == leader_pid
        assert table[child_pid].sid == table[leader_pid].sid == pane.pid
        assert table[detached_pid].sid == detached_pid != pane.pid
        started = {pid: table[pid].start_time for pid in (leader_pid, child_pid)}
        preserved = {pid: table[pid].start_time for pid in (pane.pid, detached_pid)}

        def relaunch(*args: object, **kwargs: object) -> str:
            assert _running(started) == []
            assert _running(preserved) == list(preserved)
            return "started"

        if force:
            monkeypatch.setattr(launch, "relaunch", relaunch)
            assert launch.force(tmp_path, "eng-1", {}, bare=lambda value: True) == "started"
        else:
            assert recipe.stop(seat_dir) is True
        assert _running(started) == []
        assert _running(preserved) == list(preserved)
        _end_session(detached_pid)
        output, _ = pane.communicate(b"printf 'pane survived\\n'\nexit\n", timeout=15)
        assert output == b"pane survived\n"
        assert pane.returncode == 0
    finally:
        if detached.is_file():
            _end_session(int(detached.read_text()))
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.feature("quick-program-forced-stop")
def test_a_forced_stop_lets_a_program_end_on_the_stop_signal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 15.0)
    ready = tmp_path / "ready"
    ended = tmp_path / "ended"
    code = (
        "import signal, sys, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, lambda number, frame: Path(sys.argv[2]).write_text('stopped') and sys.exit(0)); "
        "Path(sys.argv[1]).write_text('ready'); time.sleep(300)"
    )
    launcher = tmp_path / "command.sh"
    launcher.write_text(
        recipe.script((sys.executable, "-c", code, str(ready), str(ended)), {}, tmp_path / recipe.PID, str(tmp_path))
    )
    pane = _launched(launcher)
    try:
        _until(lambda: recipe.alive(tmp_path) and ready.is_file())
        pid = int((tmp_path / recipe.PID).read_text())
        started = {pid: proc.processes()[pid].start_time}
        assert recipe.stop(tmp_path) is True
        assert _running(started) == []
        assert ended.read_text() == "stopped"
        assert pane.wait(timeout=15) == 0
    finally:
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.feature("quick-program-forced-stop")
def test_a_forced_stop_ends_a_program_started_before_it_led_its_own_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 0.5)
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(300)"
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as program:
        try:
            assert program.stdout is not None and program.stdout.readline() == "ready\n"
            recipe.record(tmp_path / recipe.PID, program.pid)
            assert proc.processes()[program.pid].pgid != program.pid
            assert recipe.stop(tmp_path) is True
            assert program.wait(timeout=15) == -signal.SIGKILL
        finally:
            program.kill()


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize(("state", "outcome"), [("D", False), ("Z", True), ("X", True)])
def test_a_stop_after_the_program_was_reaped_reports_what_still_runs_in_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, outcome: bool
) -> None:
    (tmp_path / recipe.PID).write_text("7")
    (tmp_path / recipe.SEEN).write_text("7 1")
    left = proc.Process(pid=9, ppid=1, pgid=7, sid=5, start_time=3, state=state, comm="left", argv=("left",))

    def refuse(*arguments: object) -> None:
        pytest.fail("a stop after the program was reaped signalled a process")

    monkeypatch.setattr(recipe.proc, "processes", lambda root: {9: left})
    monkeypatch.setattr(recipe.os, "killpg", refuse)
    monkeypatch.setattr(recipe.os, "pidfd_open", refuse)
    assert recipe.stop(tmp_path) is outcome


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _row(pid: int, pgid: int, state: str = "S") -> proc.Process:
    return proc.Process(pid=pid, ppid=1, pgid=pgid, sid=1, start_time=1, state=state, comm="p", argv=("p",))


def _pane_rows() -> dict[int, proc.Process]:
    return {
        pid: proc.Process(pid, parent, group, session, start, state, "program", ())
        for pid, parent, group, session, start, state in (
            (1, 0, 1, 1, 10, "S"),
            (3, 1, 3, 1, 30, "S"),
            (4, 1, 4, 1, 40, "S"),
            (7, 3, 7, 1, 70, "S"),
            (8, 7, 8, 1, 80, "S"),
            (9, 3, 9, 1, 90, "S"),
            (10, 7, 10, 10, 100, "S"),
            (11, 7, 11, 1, 110, "Z"),
            (12, 7, 12, 1, 120, "X"),
            (13, 7, 13, 1, 130, "D"),
            (20, 0, 20, 20, 200, "S"),
        )
    }


def _saved_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: dict[int, proc.Process]) -> None:
    def inventory(root: Path = Path("/proc")) -> dict[int, proc.Process]:
        assert root == Path("/proc")
        return dict(table)

    monkeypatch.setattr(recipe.proc, "processes", inventory)
    protected = [table[1], table[3], table[4], table[20]]
    recipe._record_pane(tmp_path / recipe.PID, 7, protected)
    recipe.record(tmp_path / recipe.PID, 7)


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("dies_on", [signal.SIGTERM, signal.SIGKILL, None], ids=["term", "kill", "survives"])
def test_a_pane_stop_ends_all_live_owned_groups_and_preserves_protected_and_detached_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dies_on: signal.Signals | None
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    assert (tmp_path / recipe.PANE).read_text() == "7 70\n1 10\n3 30\n1 10\n3 30\n4 40\n\n"
    sent: list[tuple[int, signal.Signals]] = []
    closed: list[int] = []
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pid + 1000)
    monkeypatch.setattr(recipe.os, "close", closed.append)

    def send(descriptor: int, number: signal.Signals) -> None:
        pid = descriptor - 1000
        sent.append((pid, number))
        if number == dies_on:
            table[pid] = dataclasses.replace(table[pid], state="Z")

    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", send)
    assert recipe.stop(tmp_path) is (dies_on is not None)
    numbers = [signal.SIGTERM] if dies_on == signal.SIGTERM else [signal.SIGTERM, signal.SIGKILL]
    assert sent == [(pid, number) for number in numbers for pid in (7, 8, 9, 13)]
    assert closed == [pid + 1000 for pid, _ in sent]
    assert {pid: table[pid].state for pid in (1, 3, 4, 10, 20)} == {1: "S", 3: "S", 4: "S", 10: "S", 20: "S"}


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("parent", [1, 3], ids=["session", "runner"])
def test_a_pane_stop_never_targets_later_children_of_preexisting_protected_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent: int
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    table = _pane_rows()
    table[4] = dataclasses.replace(table[4], ppid=parent)
    _saved_pane(tmp_path, monkeypatch, table)
    table[21] = proc.Process(21, 4, 21, 1, 210, "S", "unrelated", ())
    table[22] = proc.Process(22, 21, 22, 1, 220, "S", "unrelated", ())
    sent: list[int] = []
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pid)
    monkeypatch.setattr(recipe.os, "close", lambda descriptor: None)

    def send(descriptor: int, number: signal.Signals) -> None:
        assert descriptor not in (21, 22)
        sent.append(descriptor)
        table[descriptor] = dataclasses.replace(table[descriptor], state="Z")

    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", send)
    assert recipe.stop(tmp_path) is True
    assert sent == [7, 8, 9, 13]
    assert table[21].state == table[22].state == "S"


@pytest.mark.feature("quick-program-forced-stop")
def test_a_pane_stop_follows_nested_descendants_across_process_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    table[14] = proc.Process(14, 8, 14, 1, 140, "S", "grandchild", ())
    table[15] = proc.Process(15, 14, 15, 1, 150, "S", "great-grandchild", ())
    sent: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pid)
    monkeypatch.setattr(recipe.os, "close", lambda descriptor: None)

    def send(descriptor: int, number: signal.Signals) -> None:
        sent.append((descriptor, number))
        table[descriptor] = dataclasses.replace(table[descriptor], state="Z")

    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", send)
    assert recipe.stop(tmp_path) is True
    expected = {7, 8, 9, 13, 14, 15}
    assert set(sent) == {(pid, signal.SIGTERM) for pid in expected}
    assert len(sent) == len(expected)
    assert all(table[pid].state == "Z" for pid in expected)


@pytest.mark.feature("quick-program-forced-stop")
def test_a_pane_stop_follows_descendants_below_a_parent_that_left_its_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    table[14] = proc.Process(14, 10, 14, 1, 140, "S", "grandchild", ())
    table[15] = proc.Process(15, 14, 15, 1, 150, "S", "great-grandchild", ())
    sent: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pid)
    monkeypatch.setattr(recipe.os, "close", lambda descriptor: None)

    def send(descriptor: int, number: signal.Signals) -> None:
        sent.append((descriptor, number))
        table[descriptor] = dataclasses.replace(table[descriptor], state="Z")

    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", send)
    assert recipe.stop(tmp_path) is True
    expected = {7, 8, 9, 13, 14, 15}
    assert set(sent) == {(pid, signal.SIGTERM) for pid in expected}
    assert len(sent) == len(expected)
    assert all(table[pid].state == "Z" for pid in expected)
    assert table[10].state == "S"


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("missing", ["session", "runner", "leader-protected"])
def test_a_pane_stop_refuses_each_invalid_protected_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    import dataclasses

    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    pane = recipe._read_pane(tmp_path)
    assert pane is not None
    protected = set(pane.protected)
    if missing == "session":
        protected.remove(pane.session)
    elif missing == "runner":
        protected.remove(pane.runner)
    else:
        protected.add(pane.leader)
    recipe._write_pane(dataclasses.replace(pane, protected=frozenset(protected)))
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("protected identities are invalid"))
    assert recipe.stop(tmp_path) is False


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("changed", ["pid", "seen"])
def test_a_reaped_program_with_no_survivors_still_needs_consistent_saved_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    import dataclasses

    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    table.pop(7)
    table.pop(8)
    for pid in (9, 13):
        table[pid] = dataclasses.replace(table[pid], state="Z")
    if changed == "pid":
        (tmp_path / recipe.PID).write_text("8")
    else:
        (tmp_path / recipe.SEEN).write_text("7 71")
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("saved identity is inconsistent"))
    assert recipe.stop(tmp_path) is False


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("live", [False, True])
def test_a_reaped_pane_program_cannot_allow_replacement_while_another_owned_group_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live: bool
) -> None:
    import dataclasses

    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    table.pop(7)
    for pid in (8, 9, 13):
        table[pid] = dataclasses.replace(table[pid], ppid=3, state="S" if live else "Z")
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("an absent leader must not authorize signals"))
    assert recipe.stop(tmp_path) is (not live)


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize(
    "changed", ["leader", "session", "runner", "pid", "seen", "metadata", "leader-session", "truncated"]
)
def test_a_pane_stop_refuses_changed_or_unreadable_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    import dataclasses

    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    if changed in ("leader", "session", "runner"):
        pid = {"leader": 7, "session": 1, "runner": 3}[changed]
        table[pid] = dataclasses.replace(table[pid], start_time=999)
    elif changed == "pid":
        (tmp_path / recipe.PID).write_text("8")
        (tmp_path / recipe.SEEN).write_text("8 80")
    elif changed == "seen":
        (tmp_path / recipe.PANE).write_text("7 71\n1 10\n3 30\n1 10\n3 30\n4 40\n\n")
    elif changed == "metadata":
        (tmp_path / recipe.PANE).write_text("unreadable")
    elif changed == "truncated":
        (tmp_path / recipe.PANE).write_text("7 70\n1 10\n3 30\n\n")
    else:
        table[7] = dataclasses.replace(table[7], sid=20)
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("ownership was not verified"))
    assert recipe.stop(tmp_path) is False


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("change", ["gone", "reused", "detached", "lost", "denied"])
def test_a_pane_stop_verifies_each_identity_after_opening_its_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    sent: list[tuple[int, signal.Signals]] = []
    closed: list[int] = []

    def opened(pid: int) -> int:
        if pid == 7:
            if change in ("gone", "lost"):
                table.pop(pid, None)
            elif change == "reused":
                table[pid] = dataclasses.replace(table[pid], start_time=999)
            elif change == "detached":
                table[pid] = dataclasses.replace(table[pid], sid=20)
            if change == "lost":
                raise ProcessLookupError
            if change == "denied":
                raise PermissionError
        return pid

    def send(descriptor: int, number: signal.Signals) -> None:
        sent.append((descriptor, number))
        table[descriptor] = dataclasses.replace(table[descriptor], state="Z")

    monkeypatch.setattr(recipe.os, "pidfd_open", opened)
    monkeypatch.setattr(recipe.os, "close", closed.append)
    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", send)
    assert recipe.stop(tmp_path) is (change not in ("reused", "denied"))
    assert all(pid != 7 for pid, _ in sent)
    assert 7 in closed if change not in ("lost", "denied") else 7 not in closed


@pytest.mark.feature("quick-program-forced-stop")
def test_a_fresh_program_launch_discards_the_previous_pane_ownership(tmp_path: Path) -> None:
    (tmp_path / recipe.PANE).write_text("previous pane")
    argv = [sys.executable, "-c", "raise SystemExit(0)"]
    assert recipe.run_program(tmp_path / recipe.PID, argv, dict(os.environ)) == 0
    assert not (tmp_path / recipe.PANE).exists()


@pytest.mark.feature("quick-program-forced-stop")
def test_a_runner_preserves_unfinished_descendant_identities_before_it_reaps_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    table = _pane_rows()
    monkeypatch.setattr(recipe.proc, "processes", lambda root=Path("/proc"): dict(table))
    monkeypatch.setattr(recipe, "time", _Clock())
    monkeypatch.setattr(recipe, "REAP_ROUNDS", 1)
    calls: list[str] = []
    monkeypatch.setattr(recipe, "subreaper", lambda: calls.append("subreaper"))
    monkeypatch.setattr(recipe.os, "isatty", lambda descriptor: False)
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pid)
    monkeypatch.setattr(recipe.os, "close", lambda descriptor: None)
    monkeypatch.setattr(recipe.signal, "pidfd_send_signal", lambda descriptor, number: None)

    exits = iter((31, 32, 7))
    reaped_helpers = []

    def exited(kind: int, identifier: int, options: int) -> os.waitid_result:
        assert kind == os.P_ALL
        assert isinstance(identifier, int)
        assert options & os.WEXITED
        assert options & os.WNOWAIT
        pid = next(exits)
        if pid == 7:
            table[7] = dataclasses.replace(table[7], state="Z")
        else:
            table[pid] = dataclasses.replace(table[8], pid=pid, ppid=3, state="Z")
        return os.waitid_result((pid, 0, signal.SIGCHLD, 7, os.CLD_EXITED))

    def reap_helper(pid: int, options: int) -> tuple[int, int]:
        assert options in (0, os.WNOHANG)
        assert pid in (31, 32)
        assert table.pop(pid).state == "Z"
        reaped_helpers.append(pid)
        return pid, 0

    class Program:
        def __init__(self, argv: list[str], *, env: Mapping[str, str], process_group: int) -> None:
            assert calls == ["subreaper"]
            assert (argv, env, process_group) == (["program"], {"CAPTURED": "value"}, 0)
            self.pid = 7

        def __enter__(self) -> "Program":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            pass

        def wait(self) -> int:
            assert set(reaped_helpers) == {31, 32}
            assert all(pid not in table for pid in (31, 32))
            assert (tmp_path / recipe.PANE).read_text().endswith("\n\n8 80\n9 90\n13 130")
            calls.append("reaped")
            table.pop(7)
            table.pop(3)
            for pid in (8, 9, 13):
                table[pid] = dataclasses.replace(table[pid], ppid=1)
            return 7

    monkeypatch.setattr(recipe.os, "waitid", exited)
    monkeypatch.setattr(recipe.os, "waitpid", reap_helper)
    monkeypatch.setattr(recipe.subprocess, "Popen", Program)
    protected = [table[1], table[3], table[4], table[20]]
    assert recipe.run_program(tmp_path / recipe.PID, ["program"], {"CAPTURED": "value"}, protected) == 7
    assert calls == ["subreaper", "reaped"]
    table[21] = proc.Process(21, 4, 21, 1, 210, "S", "unrelated", ())
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("a reaped leader must not authorize signals"))
    assert recipe.stop(tmp_path) is False
    for pid in (8, 9, 13):
        table[pid] = dataclasses.replace(table[pid], state="Z")
    assert recipe.stop(tmp_path) is True
    assert table[21].state == "S"


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize("transition", ["survivors", "replaced", "missing"])
def test_a_stop_observes_the_runners_final_ownership_write_before_allowing_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transition: str
) -> None:
    import dataclasses

    table = _pane_rows()
    _saved_pane(tmp_path, monkeypatch, table)
    transitioned = False

    def inventory(root: Path) -> dict[int, proc.Process]:
        nonlocal transitioned
        if not transitioned:
            transitioned = True
            pane = recipe._read_pane(tmp_path)
            assert pane is not None
            pane.known.update((table[pid].pid, table[pid].start_time) for pid in (8, 9, 13))
            recipe._write_pane(pane)
            if transition == "replaced":
                recipe._write_pane(dataclasses.replace(pane, leader=(70, 700)))
            elif transition == "missing":
                (tmp_path / recipe.PANE).unlink()
            table.pop(7)
            table.pop(3)
            for pid in (8, 9, 13):
                table[pid] = dataclasses.replace(table[pid], ppid=1)
        return dict(table)

    monkeypatch.setattr(recipe.proc, "processes", inventory)
    monkeypatch.setattr(recipe.os, "pidfd_open", lambda pid: pytest.fail("the leader was already reaped"))
    assert recipe.stop(tmp_path) is False
    assert transitioned is True


@pytest.mark.feature("quick-program-forced-stop")
def test_the_runner_ends_adopted_orphans_in_other_groups_before_the_shell_returns(tmp_path: Path) -> None:
    child = tmp_path / "orphan.pid"
    program = (
        sys.executable,
        "-c",
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "ready = Path(sys.argv[1])\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "if os.fork() == 0:\n"
        "    os.setpgid(0, 0)\n"
        "    ready.write_text(str(os.getpid()))\n"
        "    while True:\n"
        "        signal.pause()\n"
        "while not ready.exists():\n"
        "    time.sleep(0.01)\n",
        str(child),
    )
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, tmp_path / recipe.PID, str(tmp_path)))
    pane = _launched(launcher)
    try:
        assert pane.wait(timeout=30) == 0
        found = proc.processes().get(int(child.read_text()))
        assert found is None or found.state in ("Z", "X")
    finally:
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.wall_clock
@pytest.mark.feature("quick-program-runner-reap-helpers")
def test_the_runner_reaps_adopted_helpers_while_the_program_stays_alive(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    helpers_exit = tmp_path / "helpers.exit"
    leader_exit = tmp_path / "leader.exit"
    helper_files = [tmp_path / f"helper{index}.pid" for index in range(2)]
    program = (
        sys.executable,
        "-c",
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "root = Path(sys.argv[1])\n"
        "intermediary = os.fork()\n"
        "if intermediary == 0:\n"
        "    for index in range(2):\n"
        "        if os.fork() == 0:\n"
        "            (root / f'helper{index}.pid').write_text(str(os.getpid()))\n"
        "            while not (root / 'helpers.exit').exists():\n"
        "                time.sleep(0.01)\n"
        "            os._exit(0)\n"
        "    os._exit(0)\n"
        "os.waitpid(intermediary, 0)\n"
        "(root / 'ready').touch()\n"
        "while not (root / 'leader.exit').exists():\n"
        "    time.sleep(0.01)\n",
        str(tmp_path),
    )
    pid_file = tmp_path / recipe.PID
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, pid_file, str(tmp_path)))
    pane = _launched(launcher)
    try:
        _until(lambda: ready.exists() and all(path.exists() for path in helper_files))
        processes = proc.processes()
        leader = processes[int(pid_file.read_text())]
        helpers = [processes[int(path.read_text())] for path in helper_files]

        _until(
            lambda: all(
                (found := proc.processes().get(helper.pid)) is not None
                and found.start_time == helper.start_time
                and found.ppid == leader.ppid
                for helper in helpers
            )
        )
        helpers_exit.touch()
        deadline = time.monotonic() + 15
        remaining = helpers
        while remaining:
            processes = proc.processes()
            current_leader = processes.get(leader.pid)
            assert current_leader is not None
            assert current_leader.start_time == leader.start_time
            assert current_leader.state not in ("Z", "X")
            assert pane.poll() is None
            remaining = [
                found
                for helper in helpers
                if (found := processes.get(helper.pid)) is not None and found.start_time == helper.start_time
            ]
            if remaining:
                assert time.monotonic() < deadline, (
                    f"adopted helpers remain while the program lives: {[(p.pid, p.ppid, p.state) for p in remaining]}"
                )
                time.sleep(0.05)
    finally:
        helpers_exit.touch()
        leader_exit.touch()
        try:
            pane.wait(timeout=30)
        finally:
            _end_session(pane.pid)
            pane.wait(timeout=30)


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize(
    ("dies_on", "lost", "sent", "most_reads"),
    [
        (signal.SIGTERM, False, [signal.SIGTERM], 6),
        (signal.SIGKILL, False, [signal.SIGTERM, signal.SIGKILL], None),
        (None, False, [signal.SIGTERM, signal.SIGKILL], None),
        (signal.SIGTERM, True, [signal.SIGTERM], 6),
    ],
)
def test_a_group_stop_signals_the_group_until_its_live_members_are_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dies_on: signal.Signals | None,
    lost: bool,
    sent: list[signal.Signals],
    most_reads: int | None,
) -> None:
    import dataclasses

    monkeypatch.setattr(recipe, "time", _Clock())
    (tmp_path / recipe.PID).write_text("7")
    (tmp_path / recipe.SEEN).write_text("7 1")
    table = {
        7: _row(7, 7),
        8: _row(8, 7),
        9: _row(9, 7, "Z"),
        10: _row(10, 7, "X"),
        11: _row(11, 3),
    }
    reads: list[int] = []
    death: list[int] = []
    signals: list[tuple[int, int]] = []

    def processes(root: Path) -> dict[int, proc.Process]:
        reads.append(1)
        if death and len(reads) >= death[0]:
            for pid in (7, 8):
                table[pid] = dataclasses.replace(table[pid], state="Z")
        return dict(table)

    def killpg(group: int, number: int) -> None:
        signals.append((group, number))
        if number == dies_on:
            death.append(len(reads) + 3)
        if lost:
            raise ProcessLookupError

    monkeypatch.setattr(recipe.proc, "processes", processes)
    monkeypatch.setattr(recipe.os, "killpg", killpg)
    assert recipe.stop(tmp_path) is (dies_on is not None)
    assert signals == [(7, number) for number in sent]
    assert most_reads is None or len(reads) <= most_reads


@pytest.mark.feature("quick-program-forced-stop")
def test_a_group_stop_still_sees_a_member_after_its_leader_is_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "time", _Clock())
    (tmp_path / recipe.PID).write_text("7")
    (tmp_path / recipe.SEEN).write_text("7 1")
    table = {7: _row(7, 7), 8: _row(8, 7, "D")}
    signals: list[int] = []

    def killpg(group: int, number: int) -> None:
        signals.append(number)
        table.pop(7, None)

    monkeypatch.setattr(recipe.proc, "processes", lambda root: dict(table))
    monkeypatch.setattr(recipe.os, "killpg", killpg)
    assert recipe.stop(tmp_path) is False
    assert signals == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.feature("quick-program-forced-stop")
def test_a_group_stop_never_counts_a_process_that_reused_the_leader_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "time", _Clock())
    (tmp_path / recipe.PID).write_text("7")
    (tmp_path / recipe.SEEN).write_text("7 1")
    table = {7: _row(7, 7)}
    signals: list[int] = []

    def killpg(group: int, number: int) -> None:
        signals.append(number)
        table[7] = proc.Process(pid=7, ppid=1, pgid=7, sid=2, start_time=2, state="S", comm="new", argv=("new",))

    monkeypatch.setattr(recipe.proc, "processes", lambda root: dict(table))
    monkeypatch.setattr(recipe.os, "killpg", killpg)
    assert recipe.stop(tmp_path) is True
    assert signals == [signal.SIGTERM]


@pytest.mark.feature("quick-program-forced-stop")
def test_the_runner_hands_the_terminal_to_the_program_group_and_takes_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed: list[tuple[int, int, object]] = []
    continued: list[int] = []
    real_killpg = os.killpg

    def tcsetpgrp(fd: int, group: int) -> None:
        handed.append((fd, group, signal.getsignal(signal.SIGTTOU)))
        raise OSError("not a terminal")

    def killpg(group: int, number: int) -> None:
        if number == signal.SIGCONT:
            continued.append(group)
            raise ProcessLookupError
        real_killpg(group, number)

    monkeypatch.setattr(recipe.os, "isatty", lambda fd: fd == 0)
    monkeypatch.setattr(recipe.os, "tcsetpgrp", tcsetpgrp)
    monkeypatch.setattr(recipe.os, "killpg", killpg)
    before = signal.getsignal(signal.SIGTTOU)
    result = tmp_path / "leads"
    code = (
        "import os, sys; from pathlib import Path; "
        "Path(sys.argv[1]).write_text(f\"{os.getpgrp() == os.getpid()} {os.environ.get('QUICK_GIVEN')}\")"
    )
    argv = [sys.executable, "-c", code, str(result)]
    assert recipe.run_program(tmp_path / recipe.PID, argv, {**os.environ, "QUICK_GIVEN": "given"}) == 0
    pid = int((tmp_path / recipe.PID).read_text())
    assert result.read_text() == "True given"
    assert handed == [(0, pid, signal.SIG_IGN), (0, os.getpgrp(), signal.SIG_IGN)]
    assert continued == [pid]
    assert signal.getsignal(signal.SIGTTOU) == before


@pytest.mark.feature("quick-program-forced-stop")
def test_the_runner_ends_what_its_program_left_in_its_group_before_returning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "STOP_GRACE_S", 5.0)
    child = tmp_path / "child.pid"
    argv = ["/bin/sh", "-c", 'sleep 300 & echo "$!" > "$1"', "program", str(child)]
    started: dict[int, int] = {}
    try:
        assert recipe.run_program(tmp_path / recipe.PID, argv, dict(os.environ)) == 0
        pid = int(child.read_text())
        found = proc.processes().get(pid)
        started = {pid: found.start_time} if found is not None else {}
        assert _running(started) == []
    finally:
        for pid in _running(started):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.feature("quick-program-forced-stop")
@pytest.mark.parametrize(("emptied", "calls"), [([False, False, True], 3), ([False] * 100, 100)])
def test_the_runner_reaps_its_program_only_after_its_group_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, emptied: list[bool], calls: int
) -> None:
    states: list[str] = []

    def end_group(group: int, start: int) -> bool:
        states.append(proc.processes()[group].state)
        return emptied[len(states) - 1]

    monkeypatch.setattr(recipe, "_end_group", end_group)
    argv = [sys.executable, "-c", "raise SystemExit(3)"]
    assert recipe.run_program(tmp_path / recipe.PID, argv, dict(os.environ)) == 3
    assert states == ["Z"] * calls


@pytest.mark.feature("quick-program-forced-stop")
def test_the_runner_ends_what_the_program_left_running_before_the_shell_returns(tmp_path: Path) -> None:
    child = tmp_path / "child.pid"
    program = ("/bin/sh", "-c", 'sleep 300 & echo "$!" > "$1"', "program", str(child))
    launcher = tmp_path / "command.sh"
    launcher.write_text(recipe.script(program, {}, tmp_path / recipe.PID, str(tmp_path)))
    pane = _launched(launcher)
    try:
        assert pane.wait(timeout=30) == 0
        found = proc.processes().get(int(child.read_text()))
        assert found is None or found.state in ("Z", "X") or found.sid != pane.pid
    finally:
        _end_session(pane.pid)
        pane.wait()


@pytest.mark.feature("quick-program-forced-stop")
def test_the_program_holds_the_pane_terminal_and_the_shell_gets_it_back(tmp_path: Path) -> None:
    code = (
        "import os, sys; line = sys.stdin.readline().strip(); "
        "print('foreground', os.tcgetpgrp(0) == os.getpgrp(), flush=True); "
        "print('read', line, flush=True)"
    )
    handoff = (
        "import os, signal\n"
        "from scripts.quick import recipe\n"
        "hand_terminal = recipe._hand_terminal\n"
        "def wait_for_read(group: int) -> None:\n"
        "    if group != os.getpgrp():\n"
        "        stopped = os.waitid(os.P_PID, group, os.WSTOPPED | os.WNOWAIT)\n"
        "        assert stopped is not None and stopped.si_status == signal.SIGTTIN\n"
        "        print('handoff SIGTTIN', flush=True)\n"
        "    hand_terminal(group)\n"
        "recipe._hand_terminal = wait_for_read\n"
    )
    lines = recipe.script((sys.executable, "-c", code), {}, tmp_path / recipe.PID, str(tmp_path)).splitlines()
    index = next(i for i, line in enumerate(lines) if "run_program" in line)
    command = shlex.split(lines[index])[:-2]
    runner = command.index("-c") + 1
    command[runner] = f"exec({handoff!r}); {command[runner]}"
    lines[index] = f"    {shlex.join(command)} || true"
    launcher = tmp_path / "command.sh"
    launcher.write_text("\n".join(lines) + "\n")
    completed = subprocess.run(
        [sys.executable, "-c", "import pty, sys; pty.spawn(sys.argv[1:])", "bash", str(launcher)],
        input="typed-line\necho shell-$((20+22))\nexit\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert "handoff SIGTTIN" in completed.stdout
    assert "foreground True" in completed.stdout
    assert "read typed-line" in completed.stdout
    assert "shell-42" in completed.stdout


@pytest.mark.feature("quick-wrapper-no-reentry")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_launch_from_inside_a_wrapped_seat_never_runs_the_wrapper_again(tmp_path: Path, harness: str) -> None:
    command = (TOOL, "wrapper argument")
    swarm = _swarm(tmp_path, command, harness)
    environ = launch.environ({}, tmp_path, swarm, swarm.seats[1])
    received: list[tuple[str, list[str], dict[str, str]]] = []

    def execute(binary: str, argv: list[str], child: Mapping[str, str]) -> None:
        received.append((binary, argv, dict(child)))

    native = ["native", "--model", "chosen"]
    recipe.execute_native(harness, native, environ, execvpe=execute)
    wrapped = received[0][2]
    assert wrapped[recipe.WRAPPED_ENV] == "eng-1"
    recipe.execute_native(harness, native, wrapped, execvpe=execute)
    assert [(binary, argv) for binary, argv, _ in received] == [(TOOL, [*command, *native[1:]]), ("native", native)]
    assert recipe.WRAPPED_ENV not in environ
    assert recipe.WRAPPED_ENV not in launch.environ(wrapped, tmp_path, swarm, swarm.seats[1])


@pytest.mark.feature("quick-program-default-auth")
@pytest.mark.parametrize("choice", ["routed", "default", "named:external"])
def test_every_program_seat_saves_default_authentication(monkeypatch: pytest.MonkeyPatch, choice: str) -> None:
    from scripts.quick import authentication

    monkeypatch.setattr("scripts.operator_env.fill", lambda env: None)
    assert authentication.selections(choice, ["program", "program"], {}) == [("default", "")] * 2


@pytest.mark.feature("quick-program-default-auth")
@pytest.mark.parametrize(("saved", "account"), [("routed", ""), ("named", "alpha")])
def test_status_shows_default_for_an_older_program_seat_saved_as_routed(
    tmp_path: Path, saved: str, account: str
) -> None:
    import dataclasses

    from scripts.quick import cli

    swarm = _swarm(tmp_path, (TOOL,))
    seat = dataclasses.replace(swarm.seats[1], auth=saved, account=account)
    row = cli._status_row(seat)
    assert (row["auth"], row["account"], row["automatic_tiers"]) == ("default", "", False)
    older = registry.Swarm(swarm.quick_id, swarm.directory, (swarm.seats[0], seat))
    text = seeds.opening(member.Member(tmp_path, older, older.seats[0]))
    assert "authentication default, outside automatic tiers; program env;" in text
