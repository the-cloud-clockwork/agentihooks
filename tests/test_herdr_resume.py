import subprocess

import pytest

from hooks.lifecycle import herdr_resume

SESSION = "97f04df2-8214-4ef0-943b-ff8bd10254ca"
PANE = {"HERDR_ENV": "1", "HERDR_PANE_ID": "w6:p5", "HERDR_BIN_PATH": "/opt/herdr"}
ROUTED = {**PANE, "AH_CC_TOKEN_work": "token-value"}
NAME = "engineer@a1b2c3-0001"
SWARM = {**PANE, "AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_AGENT_NAME": NAME}
PLACEHOLDER = ["echo", "agentihooks", "swarm", "rig", "reopens", NAME]


class Recorder:
    def __init__(self, returncode=0, stdout="", raises=None):
        self.calls = []
        self.returncode, self.stdout, self.raises = returncode, stdout, raises

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, "")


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
        "--agentihooks-fallback-bare",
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
@pytest.mark.parametrize("marker", ["AH_ROUTE_API", "AH_ROUTE_INTERACTIVE_work"])
def test_a_session_the_router_sent_to_the_api_or_a_login_resumes_through_it(marker):
    assert (herdr_resume.resume_argv({**PANE, marker: "1"}, SESSION, "claude") or [""])[0] == "agentihooks"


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
    assert command[10:] == ["--", "agentihooks", "claude", "--agentihooks-fallback-bare", "--resume", SESSION]
    assert kwargs == {"capture_output": True, "text": True, "timeout": herdr_resume.TIMEOUT_S}


@pytest.mark.feature("herdr-native-resume")
def test_a_codex_session_reports_as_codex():
    run = Recorder()
    environ = {**PANE, "AH_CX_TOKEN_work": "x", "AGENTIHOOKS_TARGET": "codex"}
    assert herdr_resume.report({"session_id": SESSION}, environ, run) is True
    assert run.calls[0][0][7] == "codex"
    assert run.calls[0][0][-4:] == ["agentihooks", "codex", "resume", SESSION]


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
            Recorder(returncode=1, stdout=' {"error":{"code":"resume_not_accepted"}} '),
            '{"error":{"code":"resume_not_accepted"}}',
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
    run = Recorder(returncode=1, stdout='{"error":{"code":"resume_not_accepted"}}')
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
    assert kwargs == {"timeout_sec": 10, "task_name": "herdr-resume-report"}


@pytest.mark.feature("herdr-native-resume")
def test_the_kick_forks_nothing_when_herdr_keeps_its_own_resume(monkeypatch):
    jobs = []
    monkeypatch.setattr("hooks._async.fork_and_call", lambda *args, **kwargs: jobs.append(args))
    assert herdr_resume.kick({"session_id": SESSION}, PANE) is False
    assert jobs == []
