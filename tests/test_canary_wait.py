import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import init_agent
from scripts.profiles import binding


def _launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    extra: list[str],
    canary: Callable[[Path, float], dict[str, Any]] | None = None,
    code: int = 0,
) -> list[float]:
    from scripts import select_profile

    home = tmp_path / "engineer" / target
    home.mkdir(parents=True)
    monkeypatch.setattr(
        select_profile,
        "prepare",
        lambda *a: ({"AGENTIHOOKS_PROFILE": "engineer", binding.HOMES[target]: str(home)}, a[4]),
    )
    monkeypatch.setattr(init_agent.agent_choice, "choose", lambda *a: (target, "explicit"))
    monkeypatch.setattr(init_agent.claude_trust, "ensure_trusted", lambda *a: ("trusted", ""))
    monkeypatch.setattr(init_agent.herdr_host, "rename_agent", lambda *a: True)
    request = binding.request
    monkeypatch.setattr(binding, "request", lambda report, profile, agent, home: request(report, profile, agent))

    def launch(launcher, directory, name, args, agent, environ):
        init_agent._started_marker(launcher).touch()
        init_agent._route_report(launcher).write_text("status=routed\naccount=routed-account\n")
        return []

    waited = []

    def wait(report, timeout):
        waited.append(timeout)
        return {"account": "routed-account"}

    monkeypatch.setattr(init_agent, "_start_herdr", launch)
    monkeypatch.setattr(binding, "wait", canary or wait)
    monkeypatch.setattr(init_agent, "_detach", lambda: False)
    argv = ["--host", "herdr", "--agent", target, "--profile", "engineer", "--dir", str(tmp_path)]
    result = init_agent.main([*argv, "--route-timeout", "30", *extra], {"XDG_RUNTIME_DIR": str(tmp_path / "rt")})
    assert result == code
    return waited


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_the_canary_wait_gets_the_rest_of_the_launch_deadline(tmp_path, monkeypatch, target):
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: 0.0)
    assert _launch(tmp_path, monkeypatch, target, []) == [270.0]


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_agent_reporting_its_canary_late_inside_the_launch_deadline_passes(tmp_path, monkeypatch, target):
    now = [0.0]
    waited = []
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: now[0])

    def late(report, timeout):
        waited.append(timeout)
        if timeout < 150.0:
            now[0] += timeout
            raise ValueError(f"the {target} agent reported no canary within {timeout:g}s")
        now[0] += 150.0
        return {"account": "routed-account"}

    _launch(tmp_path, monkeypatch, target, [], late)
    assert waited == [270.0]


@pytest.mark.parametrize(("until", "seconds"), [("1100000", 100.0), ("2000000", 270.0), ("900000", 0.0)])
def test_a_launch_until_bounds_the_canary_wait_by_the_order_lifetime(tmp_path, monkeypatch, until, seconds):
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(init_agent.time, "time", lambda: 1000.0)
    assert _launch(tmp_path, monkeypatch, "claude", ["--launch-until", until]) == [seconds]


def test_the_route_wait_ends_with_the_launch_deadline(tmp_path, monkeypatch):
    from scripts import select_profile

    home = tmp_path / "engineer" / "claude"
    home.mkdir(parents=True)
    monkeypatch.setattr(
        select_profile,
        "prepare",
        lambda *a: ({"AGENTIHOOKS_PROFILE": "engineer", binding.HOMES["claude"]: str(home)}, a[4]),
    )
    monkeypatch.setattr(init_agent.agent_choice, "choose", lambda *a: ("claude", "explicit"))
    monkeypatch.setattr(init_agent.claude_trust, "ensure_trusted", lambda *a: ("trusted", ""))
    request = binding.request
    monkeypatch.setattr(binding, "request", lambda report, profile, agent, home: request(report, profile, agent))
    now = [0.0]
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(init_agent.time, "time", lambda: 1000.0)
    monkeypatch.setattr(init_agent.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def start(launcher, *args):
        init_agent._started_marker(launcher).touch()
        return []

    monkeypatch.setattr(init_agent, "_start_herdr", start)
    argv = ["--host", "herdr", "--agent", "claude", "--profile", "engineer", "--dir", str(tmp_path)]
    argv += ["--route-timeout", "90", "--launch-until", "1005000"]
    assert init_agent.main(argv, {"XDG_RUNTIME_DIR": str(tmp_path / "rt")}) == 3
    assert now[0] == 5.0


def test_the_launch_until_help_names_its_unit():
    (action,) = [a for a in init_agent._parser()._actions if "--launch-until" in a.option_strings]
    assert action.help == "Epoch milliseconds by which the launch must return; bounds the launch deadline"
    assert action.default is None
    assert action.type is int


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_canary_timeout_flag_overrides_the_harness_deadline(tmp_path, monkeypatch, target):
    assert _launch(tmp_path, monkeypatch, target, ["--canary-timeout", "7"]) == [7.0]


def test_the_canary_timeout_help_names_both_harness_defaults():
    (action,) = [a for a in init_agent._parser()._actions if "--canary-timeout" in a.option_strings]
    assert action.help == (
        "Seconds to wait for the new session to run its profile canary; default the rest of the launch deadline"
    )


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_canary_timeout_names_the_harness_and_the_seconds_waited(tmp_path, monkeypatch, target):
    report = tmp_path / "report.json"
    binding.request(report, "engineer", target)
    clock = iter([0, 91])
    monkeypatch.setattr(binding.time, "monotonic", lambda: next(clock))
    expected = (
        f"^mounted profile canary did not validate before timeout: the {target} agent reported no canary within 90s$"
    )
    with pytest.raises(ValueError, match=expected):
        binding.wait(report, 90.0)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_deferred_canary_prints_the_pending_request_without_waiting(tmp_path, monkeypatch, capsys, target):
    assert _launch(tmp_path, monkeypatch, target, ["--defer-canary"]) == []
    lines = capsys.readouterr().out.splitlines()
    assert "profile_validation=pending" in lines
    (report,) = [line.removeprefix("profile_report=") for line in lines if line.startswith("profile_report=")]
    assert json.loads(Path(report).read_text()) == {"profile": "engineer", "harness": target, "state": "pending"}


def test_the_defer_canary_help_says_the_caller_confirms_later():
    (action,) = [a for a in init_agent._parser()._actions if "--defer-canary" in a.option_strings]
    assert action.help == (
        "Return once the session is routed and print its pending profile validation request for the caller "
        "to confirm later"
    )
    assert action.default is False


def test_a_deferred_canary_without_a_profile_request_still_waits():
    assert init_agent._binding_deferred({}) == []
    assert init_agent._binding_deferred({binding.REPORT: "/run/r.json"}) == [
        "profile_validation=pending",
        "profile_report=/run/r.json",
    ]


VALIDATED = {
    "state": "validated",
    "profile": "master",
    "harness": "claude",
    "pid": 77,
    "home": "/h",
    "persona": "p",
    "sources": "s",
    "account": "acct",
}


def _report(tmp_path, **data):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"profile": "master", "harness": "claude", **data}))
    return report


def test_confirm_reads_a_pending_request_as_not_yet_validated(tmp_path):
    assert binding.confirm(_report(tmp_path, state="pending"), "master", "claude", "acct") == {}


def test_confirm_raises_the_refusal_of_a_failed_canary(tmp_path):
    report = _report(tmp_path, state="failed", reason="mounted instruction canary mismatch")
    with pytest.raises(ValueError, match="^mounted instruction canary mismatch$"):
        binding.confirm(report, "master", "claude", "acct")


def test_confirm_returns_the_validated_binding(tmp_path):
    report = _report(tmp_path, state="validated", validation=VALIDATED)
    assert binding.confirm(report, "master", "claude", "acct") == VALIDATED
    assert binding.confirm(report, "master", "claude", "") == VALIDATED


def test_confirm_refuses_another_account(tmp_path):
    report = _report(tmp_path, state="validated", validation=VALIDATED)
    with pytest.raises(ValueError, match="^live process account differs from requested route$"):
        binding.confirm(report, "master", "claude", "other")


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"profile": "engineer"}, "validated live profile differs from requested choice"),
        ({"harness": "codex"}, "validated live profile differs from requested choice"),
        ({"pid": None}, "validated profile lacks process or rendered source evidence"),
        ({"state": "failed"}, "mounted profile validation is missing or failed"),
    ],
)
def test_confirm_refuses_a_binding_that_differs_from_the_launch(tmp_path, changed, message):
    report = _report(tmp_path, state="validated", validation={**VALIDATED, **changed})
    with pytest.raises(ValueError, match=f"^{message}$"):
        binding.confirm(report, "master", "claude", "acct")


def _agent_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, harness: str, *flags: str
) -> dict[str, Any]:
    from scripts import session_exit

    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    record = tmp_path / "exit.json"
    assert session_exit.main([*flags, str(record), status, harness, "eng-1"]) == 0
    return json.loads(record.read_text())


@pytest.mark.feature("launch-canary-fails-on-agent-exit")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_agent_that_exits_before_its_canary_fails_the_wait_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    report = tmp_path / "report.json"
    binding.request(report, "engineer", target)
    monkeypatch.setenv(binding.REPORT, str(report))
    assert _agent_exit(tmp_path, monkeypatch, "3", target)["exit_status"] == 3
    clock = iter([0.0, 0.0, 271.0])
    monkeypatch.setattr(binding.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(binding.time, "sleep", lambda seconds: None)
    expected = f"^the {target} agent exited with status 3 before it reported its canary$"
    with pytest.raises(ValueError, match=expected):
        binding.wait(report, 270.0)


@pytest.mark.feature("launch-canary-fails-on-agent-exit")
def test_a_viewer_exit_leaves_the_canary_to_its_app_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = tmp_path / "report.json"
    binding.request(report, "engineer", "codex")
    monkeypatch.setenv(binding.REPORT, str(report))
    assert _agent_exit(tmp_path, monkeypatch, "0", "codex", "--viewer")["exit_status"] == 0
    assert json.loads(report.read_text()) == {"profile": "engineer", "harness": "codex", "state": "pending"}


@pytest.mark.feature("launch-canary-fails-on-agent-exit")
def test_an_exit_after_the_canary_keeps_the_validated_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = _report(tmp_path, state="validated", validation=VALIDATED)
    before = report.read_text()
    monkeypatch.setenv(binding.REPORT, str(report))
    assert _agent_exit(tmp_path, monkeypatch, "0", "claude")["exit_status"] == 0
    assert report.read_text() == before


@pytest.mark.feature("launch-canary-fails-on-agent-exit")
@pytest.mark.parametrize("report", ["", "gone.json"])
def test_an_exit_without_a_canary_report_records_only_the_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, report: str
) -> None:
    launch = tmp_path / "launch"
    launch.mkdir()
    monkeypatch.setenv(binding.REPORT, str(launch / report) if report else "")
    assert _agent_exit(launch, monkeypatch, "1", "claude")["exit_status"] == 1
    assert sorted(path.name for path in launch.iterdir()) == ["exit.json"]


@pytest.mark.feature("launch-canary-fails-on-agent-exit")
@pytest.mark.parametrize(
    ("spec", "viewer"),
    [
        (init_agent.AgentSpec(), False),
        (init_agent.AgentSpec(agent="codex"), False),
        (init_agent.AgentSpec(agent="codex", profile="engineer", transport=init_agent.APP_SERVER), True),
    ],
)
def test_only_an_app_server_launcher_records_its_exit_as_the_viewer(
    tmp_path: Path, spec: init_agent.AgentSpec, viewer: bool
) -> None:
    environ = {"XDG_RUNTIME_DIR": str(tmp_path), "AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SLOT_HIVE": "hive-a"}
    launcher, _ = init_agent._write_launcher(tmp_path, "eng", "Open the task.", [], environ, spec)
    (line,) = [line for line in launcher.read_text().splitlines() if "scripts.session_exit" in line]
    assert ("--viewer" in shlex.split(line)) is viewer


NO_HARNESS = "profile canary has no supported live harness ancestor"


def _failing_check(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def process(proc: Path = Path("/proc"), start: int | None = None) -> tuple[int, str, dict[str, str], str]:
        raise error

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setattr(binding, "process", process)


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_check_failing_after_two_seconds_ends_the_launch_within_one_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    _failing_check(monkeypatch, ValueError(NO_HARNESS))
    now, checks, wait = [0.0], list[int](), binding.wait
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: now[0])

    def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] >= 2.0 and not checks:
            checks.append(binding.main("canary"))

    def canary(report: Path, timeout: float) -> dict[str, Any]:
        monkeypatch.setenv(binding.REPORT, str(report))
        monkeypatch.setattr(init_agent.time, "sleep", sleep)
        return wait(report, timeout)

    _launch(tmp_path, monkeypatch, target, [], canary, code=3)
    assert checks == [2]
    assert now[0] <= 2.25
    said = capsys.readouterr()
    assert "profile_validation=failed" in said.out.splitlines()
    assert said.err.splitlines()[-1] == f"agentihooks init-agent: {NO_HARNESS}"


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
@pytest.mark.parametrize("error", [ValueError(NO_HARNESS), PermissionError(13, "denied"), KeyError("PPid")])
def test_every_failed_check_leaves_its_reason_in_the_pending_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    report = _report(tmp_path, state="pending")
    monkeypatch.setenv(binding.REPORT, str(report))
    _failing_check(monkeypatch, error)
    assert binding.main("canary") == 2
    failed = {"profile": "master", "harness": "claude", "state": "failed", "reason": str(error)}
    assert json.loads(report.read_text()) == failed
    assert capsys.readouterr().err == (
        f"profile validation failed: {error}; read the binding record with {binding.SHOW}\n"
    )


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
@pytest.mark.parametrize("text", [json.dumps({"state": "validated", "validation": VALIDATED}), "{", "{}", None])
def test_a_failed_check_keeps_its_answer_when_no_pending_report_can_take_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], text: str | None
) -> None:
    report = tmp_path / "report.json"
    if text is not None:
        report.write_text(text)
    monkeypatch.setenv(binding.REPORT, str(report))
    _failing_check(monkeypatch, ValueError("process filesystem unavailable"))
    assert binding.main("canary") == 2
    assert (report.read_text() if report.exists() else None) == text
    assert capsys.readouterr().err == (
        f"profile validation failed: process filesystem unavailable; read the binding record with {binding.SHOW}\n"
    )


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
def test_a_failed_check_keeps_its_answer_when_the_report_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def read_only(report: Path, data: dict[str, Any]) -> None:
        raise OSError(30, "Read-only file system")

    report = _report(tmp_path, state="pending")
    monkeypatch.setenv(binding.REPORT, str(report))
    monkeypatch.setattr(binding, "_report", read_only)
    _failing_check(monkeypatch, ValueError(NO_HARNESS))
    assert binding.main("canary") == 2
    assert json.loads(report.read_text())["state"] == "pending"
    assert capsys.readouterr().err == (
        f"profile validation failed: {NO_HARNESS}; read the binding record with {binding.SHOW}\n"
    )
