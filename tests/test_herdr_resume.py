import json
import subprocess
from pathlib import Path

import pytest

from hooks.lifecycle import herdr_resume
from scripts import pane_restore

SESSION = "97f04df2-8214-4ef0-943b-ff8bd10254ca"
PANE = {"HERDR_ENV": "1", "HERDR_PANE_ID": "w6:p5", "HERDR_BIN_PATH": "/opt/herdr"}
ROUTED = {**PANE, "AH_CC_TOKEN_work": "token-value"}
NAME = "engineer@a1b2c3-0001"
SWARM = {**PANE, "AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_AGENT_NAME": NAME}
PLACEHOLDER = ["echo", "agentihooks", "swarm", "rig", "reopens", NAME]


class Recorder:
    def __init__(self, returncode=0, stdout="", raises=None, server='{"version":"0.9.5"}'):
        self.calls = []
        self.asked = []
        self.returncode, self.stdout, self.raises, self.server = returncode, stdout, raises, server

    def __call__(self, command, **kwargs):
        if command[1] == "status":
            self.asked.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, self.server, "")
        self.calls.append((command, kwargs))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, "")


class Herdr095:
    """Answers as a herdr 0.9.5 client does: refuses a command until its server detected the agent, wants a rising
    sequence, and gets an ok that keeps nothing from a server older than 0.9.2."""

    REFUSAL = '{"error":{"code":"resume_not_accepted","message":"resume_argv requires the reporter to hold the pane"}}'

    def __init__(self, server: str = "0.9.5", undetected: int = 0) -> None:
        self.server, self.undetected = server, undetected
        self.sequences: list[int] = []
        self.commands: list[list[str]] = []
        self.sessions: list[str] = []
        self.pauses: list[float] = []

    def __call__(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[1:] == ["status", "server", "--json"]:
            return subprocess.CompletedProcess(command, 0, f'{{"running":true,"version":"{self.server}"}}', "")
        self.sequences.append(int(command[command.index("--seq") + 1]))
        if "--" not in command:
            self.sessions.append(command[command.index("--agent-session-id") + 1])
        elif self.server == "0.9.5":
            if len(self.sequences) <= self.undetected:
                return subprocess.CompletedProcess(command, 1, self.REFUSAL, "")
            self.commands.append(command[command.index("--") + 1 :])
        return subprocess.CompletedProcess(command, 0, "", "")


class Herdr091:
    """Answers report-agent-session as herdr 0.9.1 does: refuses every option it does not know, two dashes included,
    and keeps a session only under its own source."""

    KNOWN = {"--source", "--agent", "--seq", "--agent-session-id", "--agent-session-path", "--session-start-source"}

    def __init__(self) -> None:
        self.reports: list[list[str]] = []
        self.kept: list[dict[str, str]] = []

    def __call__(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.reports.append(command)
        given: dict[str, str] = {}
        args = iter(command[3:])
        for arg in args:
            if not arg.startswith("-"):
                given["pane"] = arg
            elif arg in self.KNOWN:
                given[arg] = next(args)
            else:
                return subprocess.CompletedProcess(command, 2, "", f"unknown option: {arg}\n")
        if given["--source"] == f"herdr:{given['--agent']}" and given.get("--agent-session-id"):
            self.kept.append(given)
        return subprocess.CompletedProcess(command, 0, "", "")


@pytest.mark.feature("herdr-native-resume")
def test_a_routed_claude_pane_resumes_through_the_router():
    assert herdr_resume.resume_argv(ROUTED, SESSION, "claude") == [
        "agentihooks",
        "claude",
        "--route",
        "work",
        "--resume",
        SESSION,
    ]


@pytest.mark.feature("herdr-native-resume")
def test_a_routed_pane_keeps_its_profile_home():
    environ = {**ROUTED, "CLAUDE_CONFIG_DIR": "/home/u/.agentihooks/profiles/smith/claude"}
    assert (herdr_resume.resume_argv(environ, SESSION, "claude") or [])[:3] == [
        "env",
        "CLAUDE_CONFIG_DIR=/home/u/.agentihooks/profiles/smith/claude",
        "agentihooks",
    ]


@pytest.mark.feature("herdr-native-resume")
def test_a_routed_codex_pane_resumes_through_the_router():
    environ = {**PANE, "AH_CX_TOKEN_work": "token-value", "CODEX_HOME": "/home/u/.codex"}
    assert herdr_resume.resume_argv(environ, SESSION, "codex") == [
        "env",
        "CODEX_HOME=/home/u/.codex",
        "agentihooks",
        "codex",
        "--route",
        "work",
        "resume",
        SESSION,
    ]


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    "environ, target",
    [
        (PANE, "claude"),
        ({**PANE, "AH_CC_TOKEN_a": "x", "AH_CC_TOKEN_b": "y"}, "claude"),
        (PANE, "codex"),
        ({**ROUTED, "AGENTIHOOKS_HERDR_RESUME": "off"}, "claude"),
        ({**SWARM, "AGENTIHOOKS_HERDR_RESUME": "off"}, "claude"),
        ({**PANE, herdr_resume.LAUNCHER: "smith claude", "AGENTIHOOKS_HERDR_RESUME": "off"}, "claude"),
        ({**PANE, herdr_resume.LAUNCHER: "  "}, "claude"),
        ({**PANE, herdr_resume.LAUNCHER: "smith claude"}, "copilot"),
        (SWARM, "copilot"),
        ({**SWARM, "HERDR_ENV": ""}, "claude"),
        ({**ROUTED, "HERDR_ENV": ""}, "claude"),
        ({key: value for key, value in ROUTED.items() if key != "HERDR_PANE_ID"}, "claude"),
        ({key: value for key, value in ROUTED.items() if key != "HERDR_BIN_PATH"}, "claude"),
        (ROUTED, "copilot"),
        ({**ROUTED, "CLAUDE_CONFIG_DIR": "/home/o'neil/.claude"}, "claude"),
    ],
)
def test_herdr_keeps_its_own_resume_when_agentihooks_has_nothing_to_add(environ, target):
    assert herdr_resume.resume_argv(environ, SESSION, target) is None


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("environ", [SWARM, {**SWARM, "AH_CC_TOKEN_work": "token-value"}])
def test_a_swarm_pane_leaves_its_reopen_to_the_swarm(environ):
    assert herdr_resume.resume_argv(environ, SESSION, "claude") == PLACEHOLDER


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("name", [None, ""])
def test_a_swarm_pane_without_an_agent_name_names_its_session(name):
    environ = {key: value for key, value in SWARM.items() if key != "AGENTIHOOKS_AGENT_NAME"}
    if name is not None:
        environ["AGENTIHOOKS_AGENT_NAME"] = name
    assert herdr_resume.resume_argv(environ, SESSION, "claude") == [*PLACEHOLDER[:-1], SESSION]


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("key", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"])
def test_a_swarm_name_herdr_cannot_type_reports_nothing(key):
    assert herdr_resume.resume_argv({**SWARM, key: "o'neil"}, SESSION, "claude") is None


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    ("target", "resume"),
    [
        ("claude", ["smith", "claude", "ultra", "--resume", SESSION]),
        ("codex", ["smith", "claude", "ultra", "resume", SESSION]),
    ],
)
def test_a_pane_its_launcher_named_resumes_through_that_launcher(target, resume):
    environ = {**PANE, herdr_resume.LAUNCHER: " smith  claude ultra "}
    assert herdr_resume.resume_argv(environ, SESSION, target) == resume


@pytest.mark.feature("herdr-native-resume")
def test_a_launcher_comes_before_the_router_and_after_the_swarm():
    assert (herdr_resume.resume_argv({**ROUTED, herdr_resume.LAUNCHER: "smith claude"}, SESSION, "claude") or [""])[
        0
    ] == "smith"
    assert herdr_resume.resume_argv({**SWARM, herdr_resume.LAUNCHER: "smith claude"}, SESSION, "claude") == PLACEHOLDER


@pytest.mark.feature("herdr-native-resume")
def test_a_launcher_herdr_cannot_type_reports_nothing():
    assert herdr_resume.resume_argv({**PANE, herdr_resume.LAUNCHER: "o'neil claude"}, SESSION, "claude") is None


@pytest.mark.feature("herdr-native-resume")
def test_an_empty_swarm_value_resumes_through_the_router():
    assert (herdr_resume.resume_argv({**ROUTED, "AGENTIHOOKS_SWARM": ""}, SESSION, "claude") or [""])[
        0
    ] == "agentihooks"


@pytest.mark.feature("herdr-native-resume")
def test_a_swarm_codex_pane_reports_its_placeholder_as_codex():
    run = Recorder()
    assert herdr_resume.report({"session_id": SESSION}, {**SWARM, "AGENTIHOOKS_TARGET": "codex"}, run) is True
    assert run.calls[0][0][7] == "codex"
    assert run.calls[0][0][-7:] == ["--", *PLACEHOLDER]


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    ("marker", "route"),
    [
        ("AH_ROUTE_API", "api"),
        ("AH_ROUTE_INTERACTIVE_work", "interactive"),
        ("AH_ROUTE_INTERACTIVE_default", "interactive"),
    ],
)
@pytest.mark.parametrize(("target", "resume"), [("claude", "--resume"), ("codex", "resume")])
def test_a_pane_on_an_api_key_or_an_interactive_login_names_that_login(
    marker: str, route: str, target: str, resume: str
) -> None:
    named = ["agentihooks", target, "--route", route, resume, SESSION]
    assert herdr_resume.resume_argv({**PANE, marker: "1"}, SESSION, target) == named


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(("target", "prefix"), [("claude", "AH_CC_TOKEN_"), ("codex", "AH_CX_TOKEN_")])
def test_a_pool_token_of_the_same_name_never_replaces_an_interactive_login(target: str, prefix: str) -> None:
    environ = {**PANE, "AH_ROUTE_INTERACTIVE_work": "1", f"{prefix}work": "x"}
    argv = herdr_resume.resume_argv(environ, SESSION, target) or []
    assert argv[2:4] == ["--route", "interactive"]


@pytest.mark.feature("herdr-native-resume")
def test_an_interactive_pane_keeps_its_profile_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(tmp_path))
    home = str(tmp_path / "profiles" / ".homes" / "engineer" / "a1" / "claude")
    environ = {**PANE, "AH_ROUTE_INTERACTIVE_work": "1", "CLAUDE_CONFIG_DIR": home}
    kept = ["env", f"CLAUDE_CONFIG_DIR={home}", "agentihooks", "claude", "--route", "interactive"]
    assert (herdr_resume.resume_argv(environ, SESSION, "claude") or [])[:6] == kept


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    "folders",
    [
        {"CLAUDE_CONFIG_DIR": "master-login/claude", "CLAUDE_SECURESTORAGE_CONFIG_DIR": "master-login/claude"},
        {"CLAUDE_CONFIG_DIR": "master-login-3/claude"},
        {"CLAUDE_CONFIG_DIR": "claude-ai/pid-7/claude", "CLAUDE_SECURESTORAGE_CONFIG_DIR": "master-token/claude"},
        {"CLAUDE_SECURESTORAGE_CONFIG_DIR": "master-login/claude"},
    ],
)
def test_a_pane_on_a_stored_master_login_comes_back_without_an_agent_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folders: dict[str, str]
) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append(data))
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(tmp_path))
    stored = {name: str(tmp_path / folder) for name, folder in folders.items()}
    environ = {**PANE, "AH_ROUTE_INTERACTIVE_work": "1", "AH_CC_TOKEN_work": "x", **stored}
    argv = herdr_resume.resume_argv(environ, SESSION, "claude") or [""]
    said = " ".join(argv[1:])
    assert argv[0] == "echo"
    assert "no agent" in said and "master" in said and SESSION in said and str(tmp_path) not in said
    old = Herdr091()
    assert herdr_resume.report({"session_id": SESSION}, environ, old) is False
    assert old.kept == []
    assert logged == [{"error": "unknown option: --"}]


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    ("folder", "slot"), [("master-login", "1"), ("master-login-2", "2"), ("master-login-12", "12")]
)
def test_a_pane_on_the_claude_ai_route_comes_back_on_the_slot_it_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str, slot: str
) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(tmp_path))
    environ = {
        **PANE,
        "AH_ROUTE_INTERACTIVE_work": "1",
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-ai" / "pid_7" / "claude"),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(tmp_path / folder / "claude"),
    }
    argv = ["agentihooks", "claude", "--route", "claude-ai", "--slot", slot, "--resume", SESSION]
    assert herdr_resume.resume_argv(environ, SESSION, "claude") == argv


@pytest.mark.feature("herdr-native-resume")
def test_an_empty_session_id_reports_nothing():
    assert herdr_resume.resume_argv(ROUTED, "", "claude") is None


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("payload", [{}, {"session_id": ""}, {"session_id": None}, {"session_id": 7}])
def test_a_start_without_a_session_id_never_calls_herdr(payload):
    run = Recorder()
    assert herdr_resume.report(payload, ROUTED, run) is False
    assert run.calls == []


@pytest.mark.feature("herdr-native-resume")
def test_an_empty_profile_home_is_left_out():
    environ = {**ROUTED, "CLAUDE_CONFIG_DIR": ""}
    assert (herdr_resume.resume_argv(environ, SESSION, "claude") or [""])[0] == "agentihooks"


@pytest.mark.feature("herdr-native-resume")
def test_the_report_hands_herdr_the_routed_command_for_this_pane():
    run = Recorder()
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is True
    ((command, kwargs),) = run.calls
    assert command[:5] == ["/opt/herdr", "pane", "report-agent-session", "w6:p5", "--source"]
    assert command[5:8] == ["agentihooks", "--agent", "claude"]
    assert command[8] == "--seq" and command[9].isdigit()
    assert command[10:] == ["--", "agentihooks", "claude", "--route", "work", "--resume", SESSION]
    options = {"capture_output": True, "text": True, "timeout": herdr_resume.TIMEOUT_S}
    assert kwargs == options
    assert run.asked == [(["/opt/herdr", "status", "server", "--json"], options)]


@pytest.mark.feature("herdr-native-resume")
def test_a_codex_session_reports_as_codex():
    run = Recorder()
    environ = {**PANE, "AH_CX_TOKEN_work": "x", "AGENTIHOOKS_TARGET": "codex"}
    assert herdr_resume.report({"session_id": SESSION}, environ, run) is True
    assert run.calls[0][0][7] == "codex"
    assert run.calls[0][0][-6:] == ["agentihooks", "codex", "--route", "work", "resume", SESSION]


@pytest.mark.feature("herdr-native-resume")
def test_an_unrouted_session_never_calls_herdr():
    run = Recorder()
    assert herdr_resume.report({"session_id": SESSION}, PANE, run) is False
    assert run.calls == []


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    "run, error",
    [
        (
            Recorder(returncode=1, stdout=' {"error":{"code":"pane_not_found"}} '),
            '{"error":{"code":"pane_not_found"}}',
        ),
        (Recorder(returncode=1, stdout="x" * 300), "x" * 200),
        (Recorder(raises=OSError("gone")), "OSError"),
        (Recorder(raises=subprocess.TimeoutExpired("herdr", herdr_resume.TIMEOUT_S)), "TimeoutExpired"),
    ],
)
def test_a_refused_or_failed_report_is_logged_and_dropped(monkeypatch, run, error):
    logged = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append((message, data)))
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is False
    assert logged == [(herdr_resume.FAILED, {"error": error})]
    assert len(run.calls) == 1
    assert run.asked == []


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("environ", [ROUTED, SWARM])
def test_a_command_is_offered_again_until_herdr_sees_the_agent(environ: dict[str, str]) -> None:
    herdr = Herdr095(undetected=2)
    assert herdr_resume.report({"session_id": SESSION}, environ, herdr, herdr.pauses.append) is True
    assert herdr.commands == [herdr_resume.resume_argv(environ, SESSION, "claude")]
    assert herdr.sequences == sorted(set(herdr.sequences)) and len(herdr.sequences) == 3
    assert herdr.pauses == [herdr_resume.RETRY_S] * 2
    assert herdr.sessions == []


@pytest.mark.feature("herdr-native-resume")
def test_a_pane_herdr_never_sees_an_agent_in_is_given_up_and_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append((message, data)))
    herdr = Herdr095(undetected=1000)
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, herdr, herdr.pauses.append) is False
    assert len(herdr.sequences) == herdr_resume.TRIES
    assert logged == [(herdr_resume.FAILED, {"error": Herdr095.REFUSAL})]


@pytest.mark.feature("herdr-native-resume")
def test_an_old_server_under_a_new_client_keeps_the_session_id() -> None:
    herdr = Herdr095(server="0.9.1")
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, herdr) is True
    assert herdr.commands == []
    assert herdr.sessions == [SESSION]


@pytest.mark.feature("herdr-native-resume")
def test_an_old_server_under_a_new_client_never_gets_a_swarm_session(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append(data))
    herdr = Herdr095(server="0.9.1")
    assert herdr_resume.report({"session_id": SESSION}, SWARM, herdr) is False
    assert herdr.sessions == []
    assert logged == [{"error": herdr_resume.NO_COMMAND}]


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("server", ["", "null", "{}", '{"version":null}', '{"version":"next"}', '{"version":"0.9.2"}'])
def test_a_server_that_names_no_older_version_keeps_the_command(server: str) -> None:
    run = Recorder(server=server)
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is True
    assert len(run.calls) == 1


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("error", [OSError("gone"), subprocess.TimeoutExpired("herdr", 3)])
def test_a_server_that_cannot_be_asked_keeps_the_command(error: Exception) -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[1] == "status":
            raise error
        return subprocess.CompletedProcess(command, 0, "", "")

    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is True


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize(
    ("environ", "target"),
    [
        (ROUTED, "claude"),
        ({**PANE, "AH_CX_TOKEN_work": "x", "AGENTIHOOKS_TARGET": "codex"}, "codex"),
    ],
)
def test_a_herdr_that_takes_no_command_keeps_the_session_id(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], target: str
) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append(data))
    herdr = Herdr091()
    assert herdr_resume.report({"session_id": SESSION, "source": "clear"}, environ, herdr) is True
    (kept,) = herdr.kept
    assert kept.pop("--seq").isdigit()
    assert kept == {
        "pane": "w6:p5",
        "--source": f"herdr:{target}",
        "--agent": target,
        "--agent-session-id": SESSION,
        "--session-start-source": "clear",
    }
    assert logged == []


@pytest.mark.feature("herdr-native-resume")
@pytest.mark.parametrize("payload", [{}, {"source": ""}, {"source": 7}])
def test_a_start_without_a_source_names_none(payload: dict[str, object]) -> None:
    herdr = Herdr091()
    assert herdr_resume.report({"session_id": SESSION, **payload}, ROUTED, herdr) is True
    assert "--session-start-source" not in herdr.reports[-1]


@pytest.mark.feature("herdr-native-resume")
def test_a_swarm_pane_never_leaves_its_session_id_with_herdr(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append(data))
    herdr = Herdr091()
    assert herdr_resume.report({"session_id": SESSION}, {**SWARM, "AH_CC_TOKEN_work": "x"}, herdr) is False
    assert len(herdr.reports) == 1
    assert herdr.kept == []
    assert logged == [{"error": "unknown option: --"}]


@pytest.mark.feature("herdr-native-resume")
def test_a_command_herdr_refuses_for_another_reason_is_not_reported_again() -> None:
    run = Recorder(returncode=1, stdout='{"error":{"code":"invalid_resume_argv"}}')
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is False
    assert len(run.calls) == 1


@pytest.mark.feature("herdr-native-resume")
def test_a_session_id_herdr_refuses_too_is_logged_once(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[object] = []
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append((message, data)))
    run = Recorder(returncode=2, stdout="unknown option: --")
    assert herdr_resume.report({"session_id": SESSION}, ROUTED, run) is False
    assert len(run.calls) == 2
    assert all(kwargs["timeout"] == herdr_resume.TIMEOUT_S for _, kwargs in run.calls)
    assert logged == [(herdr_resume.FAILED, {"error": "unknown option: --"})]


@pytest.mark.feature("herdr-native-resume")
def test_failures_reach_the_agentihooks_log():
    from hooks import common

    assert herdr_resume.log is common.log


@pytest.mark.feature("herdr-native-resume")
def test_the_kick_detaches_the_report(monkeypatch):
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append((func, args, kwargs)))
    assert herdr_resume.kick({"session_id": SESSION}, ROUTED) is True
    ((func, args, kwargs),) = jobs
    assert func is herdr_resume.report
    assert args == ({"session_id": SESSION}, ROUTED)
    assert kwargs == {"timeout_sec": 90, "task_name": "herdr-resume-report"}
    slowest = herdr_resume.TRIES * (herdr_resume.RETRY_S + herdr_resume.TIMEOUT_S) + 2 * herdr_resume.TIMEOUT_S
    assert slowest < kwargs["timeout_sec"]


@pytest.mark.feature("herdr-native-resume")
def test_the_kick_forks_nothing_when_herdr_keeps_its_own_resume(monkeypatch):
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda *args, **kwargs: jobs.append(args))
    assert herdr_resume.kick({"session_id": SESSION}, PANE) is False
    assert jobs == []


SOCKET = "/run/herdr/herdr.sock"
LIFE = "4242.1766700000000000"
HERE = ["--pane", PANE["HERDR_PANE_ID"]]
RESTORE = ["agentihooks", "pane", "restore", "--agent", "claude", "--conversation", SESSION, *HERE]


@pytest.fixture(autouse=True)
def started_by_the_pane_shell(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The session under test is the pane's own agent: the pane shell started it. A test empties the list to say
    that another process did."""
    shells: list[int] = [4242]
    monkeypatch.setattr(herdr_resume, "started_by", lambda pid: pid in shells)
    monkeypatch.setattr(herdr_resume, "agent_command", lambda: ["claude", "--effort", "high"])
    return shells


def _typed(home: Path, **more: str) -> dict[str, str]:
    return {
        **PANE,
        "HERDR_SOCKET_PATH": SOCKET,
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_PANE_SHELL": f"{SOCKET}|{PANE['HERDR_PANE_ID']}|{LIFE}",
        **more,
    }


def _typed_run(home: Path) -> Path:
    path = pane_restore.journal(_typed(home))
    path.parent.mkdir(parents=True)
    start = {"event": "start", "at": 1, "shell": LIFE, "hist": 2, "dup": False, "kind": "typed", "cwd": "/work"}
    path.write_text(json.dumps({**start, "command": "agenti --route work"}) + "\n")
    return path


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize("more", [{}, {"AH_CC_TOKEN_work": "token-value"}, {"AH_ROUTE_API": "1"}])
def test_a_session_a_typed_command_started_reports_the_pane_restore_command(
    tmp_path: Path, more: dict[str, str]
) -> None:
    assert herdr_resume.resume_argv(_typed(tmp_path, **more), SESSION, "claude") == RESTORE


@pytest.mark.feature("pane-restore")
def test_a_typed_codex_session_reports_the_pane_restore_command_as_codex(tmp_path: Path) -> None:
    environ = _typed(tmp_path, AGENTIHOOKS_TARGET="codex", AH_CX_TOKEN_team="token-value")
    kept = ["agentihooks", "pane", "restore", "--agent", "codex", "--conversation", SESSION, *HERE]
    assert herdr_resume.resume_argv(environ, SESSION, "codex") == kept
    command = herdr_resume.report_command({"session_id": SESSION}, environ)
    assert command is not None
    assert command[-len(kept) :] == kept


@pytest.mark.feature("pane-restore")
def test_a_typed_session_on_a_stored_login_reports_the_pane_restore_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(tmp_path))
    stored = {"AH_ROUTE_INTERACTIVE_work": "1", "CLAUDE_CONFIG_DIR": str(tmp_path / "master-login-3" / "claude")}
    assert (herdr_resume.resume_argv({**PANE, **stored}, SESSION, "claude") or [""])[0] == "echo"
    assert herdr_resume.resume_argv(_typed(tmp_path, **stored), SESSION, "claude") == RESTORE


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("more", "first"),
    [
        ({"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_AGENT_NAME": NAME}, "echo"),
        ({herdr_resume.LAUNCHER: "smith claude"}, "smith"),
        ({"AGENTIHOOKS_TERMINAL_LAUNCH": "1", "AH_CC_TOKEN_work": "token-value"}, "agentihooks"),
        ({"AGENTIHOOKS_PANE_RESTORE": "false", "AH_CC_TOKEN_work": "token-value"}, "agentihooks"),
        ({"AGENTIHOOKS_PANE_SHELL": "", "AH_CC_TOKEN_work": "token-value"}, "agentihooks"),
    ],
)
def test_a_swarm_a_launcher_and_a_pane_without_the_hook_report_what_they_reported_before(
    tmp_path: Path, more: dict[str, str], first: str
) -> None:
    argv = herdr_resume.resume_argv(_typed(tmp_path, **more), SESSION, "claude") or [""]
    assert argv[0] == first
    assert argv[:3] != RESTORE[:3]


@pytest.mark.feature("pane-restore")
def test_a_typed_pane_without_a_route_and_without_the_hook_still_reports_nothing(tmp_path: Path) -> None:
    assert herdr_resume.resume_argv(_typed(tmp_path, AGENTIHOOKS_PANE_RESTORE="off"), SESSION, "claude") is None
    assert herdr_resume.resume_argv(_typed(tmp_path, AGENTIHOOKS_HERDR_RESUME="off"), SESSION, "claude") is None


@pytest.mark.feature("pane-restore")
def test_the_kick_writes_the_agent_line_with_the_command_reported_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append(args))
    path = _typed_run(tmp_path)
    environ = _typed(tmp_path, AH_CC_TOKEN_work="token-value", CLAUDE_CONFIG_DIR="/profiles/work")
    payload = {"session_id": SESSION, "transcript_path": "/t/session.jsonl", "source": "startup"}
    assert herdr_resume.kick(payload, environ) is True
    assert len(jobs) == 1
    run = pane_restore.read(path)
    assert run is not None
    assert (run.agent, run.conversation, run.transcript, run.running) == ("claude", SESSION, "/t/session.jsonl", True)
    assert run.resume == (
        "env",
        "CLAUDE_CONFIG_DIR=/profiles/work",
        "agentihooks",
        "claude",
        "--route",
        "work",
        "--resume",
        SESSION,
    )
    assert "token-value" not in path.read_text()


@pytest.mark.feature("pane-restore")
def test_the_kick_writes_the_agent_line_even_when_nothing_is_reported_to_herdr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append(args))
    path = _typed_run(tmp_path)
    assert herdr_resume.kick({"session_id": SESSION}, _typed(tmp_path, AGENTIHOOKS_HERDR_RESUME="off")) is False
    assert jobs == []
    run = pane_restore.read(path)
    assert run is not None
    assert (run.agent, run.conversation, run.resume) == ("claude", SESSION, ())


@pytest.mark.feature("pane-restore")
@pytest.mark.parametrize(
    ("target", "words"), [("claude", ["claude", "-p", "one answer"]), ("claude", ["/opt/claude", "--print"])]
)
def test_a_run_that_gives_one_answer_leaves_no_agent_in_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, words: list[str]
) -> None:
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: None)
    monkeypatch.setattr(herdr_resume, "agent_command", lambda: words)
    path = _typed_run(tmp_path)
    herdr_resume.kick({"session_id": SESSION}, _typed(tmp_path, AGENTIHOOKS_TARGET=target))
    run = pane_restore.read(path)
    assert run is not None
    assert run.agent == ""


@pytest.mark.feature("pane-restore")
def test_a_journal_that_cannot_be_written_never_stops_the_kick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = []
    logged: list[object] = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append(args))
    monkeypatch.setattr(herdr_resume, "log", lambda message, data: logged.append(message))

    def refuse(*args: object) -> bool:
        raise OSError("read only")

    monkeypatch.setattr(pane_restore, "note_agent", refuse)
    assert herdr_resume.kick({"session_id": SESSION}, _typed(tmp_path, AH_CC_TOKEN_work="token-value")) is True
    assert len(jobs) == 1
    assert logged == ["pane restore journal failed"]


@pytest.mark.feature("pane-restore")
def test_a_session_another_agent_started_in_the_pane_neither_writes_nor_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started_by_the_pane_shell: list[int]
) -> None:
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append(args))
    path = _typed_run(tmp_path)
    environ = _typed(tmp_path, AH_CC_TOKEN_work="token-value")
    assert herdr_resume.kick({"session_id": SESSION, "source": "startup"}, environ) is True
    before = path.read_text()
    started_by_the_pane_shell.clear()
    assert herdr_resume.holds_pane(environ) is False
    assert herdr_resume.resume_argv(environ, "another-session", "claude") is None
    assert herdr_resume.kick({"session_id": "another-session", "source": "resume"}, environ) is False
    assert (path.read_text(), len(jobs)) == (before, 1)


@pytest.mark.feature("pane-restore")
def test_a_session_outside_a_recording_pane_shell_holds_no_pane(started_by_the_pane_shell: list[int]) -> None:
    assert herdr_resume.holds_pane(PANE) is False
    assert herdr_resume.holds_pane({**PANE, "AGENTIHOOKS_PANE_SHELL": "garbage"}) is False


@pytest.mark.feature("pane-restore")
def test_the_hook_settles_who_holds_the_pane_for_the_detached_reporter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started_by_the_pane_shell: list[int]
) -> None:
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *args, **kwargs: jobs.append(args))
    _typed_run(tmp_path)
    inherited = {herdr_resume.HELD: "0"}
    assert herdr_resume.kick({"session_id": SESSION}, _typed(tmp_path, AH_CC_TOKEN_work="token-value", **inherited))
    handed = jobs[0][1]
    assert handed[herdr_resume.HELD] == "1"
    started_by_the_pane_shell.clear()
    command = herdr_resume.report_command({"session_id": SESSION}, handed)
    assert command is not None
    assert command[-len(RESTORE) :] == RESTORE
