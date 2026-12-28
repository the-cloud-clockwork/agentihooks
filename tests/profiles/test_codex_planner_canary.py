import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import planner_canary_shell
from scripts.profiles import binding
from scripts.swarm import runtime


@pytest.fixture
def mounted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, Any]]:
    home = tmp_path / "planner" / "codex"
    home.mkdir(parents=True)
    (home / binding.PERSONAS["codex"]).write_text(binding.persona("Use the planner persona.\n"))
    (home.parent / "codex.sources.json").write_text("[]")
    binding.write(home, "planner", "codex")
    report = tmp_path / "report.json"
    binding.request(report, "planner", "codex", home)
    launched: dict[str, Any] = {
        "pid": 2345,
        "start": "98765",
        "thread": "thread-planner",
        "profile": "planner",
        "harness": "codex",
        "home": str(home),
        "report": str(report),
        "account": "account-one",
        "model": "gpt-6.1-sol",
        "effort": "high",
    }
    requested = json.loads(report.read_text())
    requested["sandbox_launch"] = launched
    report.write_text(json.dumps(requested))
    monkeypatch.setenv(binding.REPORT, str(report))
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "planner")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-planner")
    monkeypatch.setattr(binding.os, "getppid", lambda: 1)
    return home, report, launched


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_planner_validates_its_recorded_outer_launch(
    mounted: tuple[Path, Path, dict[str, Any]],
) -> None:
    home, report, launched = mounted
    canary = binding.inspect(home, "planner", "codex")["canary"]
    result = binding.validate(canary)
    assert result["state"] == "validated"
    assert result["pid"] == launched["pid"]
    assert result["account"] == launched["account"]
    assert result["model"] == launched["model"]
    assert result["effort"] == launched["effort"]
    assert result["home"] == str(home)
    assert json.loads(report.read_text())["validation"] == result
    assert binding.confirm(report, "planner", "codex", "account-one") == result
    assert binding.validate(canary)["pid"] == launched["pid"]


@pytest.mark.parametrize("loaded", ["anton,brain", "engineer", None])
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_planner_whose_shell_loaded_another_profile_name_validates_its_recorded_launch(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, loaded: str | None
) -> None:
    home, report, _ = mounted
    if loaded is None:
        monkeypatch.delenv("AGENTIHOOKS_PROFILE")
    else:
        monkeypatch.setenv("AGENTIHOOKS_PROFILE", loaded)
    result = binding.validate(binding.inspect(home, "planner", "codex")["canary"])
    assert (result["state"], result["profile"]) == ("validated", "planner")
    assert binding.confirm(report, "planner", "codex", "account-one") == result


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_the_planner_shell_check_fails_once_the_shell_decides_the_role_or_any_thread_passes() -> None:
    from unittest.mock import patch

    from scripts.swarm import fresh_proof

    check = planner_canary_shell.proven
    assert fresh_proof.CHECKS["planner-canary-shell"] is check
    sandboxed = binding._sandbox_process

    def by_shell() -> tuple[int, str, dict[str, str], str]:
        if binding.os.environ.get("AGENTIHOOKS_PROFILE") != "planner":
            raise ValueError("profile canary has no supported live harness ancestor")
        return sandboxed()

    assert check()
    with patch.object(binding, "_sandbox_process", by_shell):
        assert not check()
    with patch.object(binding, "_children", return_value={"thread-other"}):
        assert not check()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CODEX_HOME", "/other/home"),
        ("CODEX_THREAD_ID", "thread-other"),
    ],
)
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_canary_refuses_another_execution(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    home, _, _ = mounted
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.parametrize("field", ["sandbox_launch", "pid", "start", "thread", "profile", "harness", "home", "report"])
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_canary_requires_the_complete_launch_record(
    mounted: tuple[Path, Path, dict[str, Any]], field: str
) -> None:
    home, report, _ = mounted
    requested = json.loads(report.read_text())
    if field == "sandbox_launch":
        requested.pop(field)
    else:
        requested["sandbox_launch"].pop(field)
    report.write_text(json.dumps(requested))
    with pytest.raises(ValueError, match="^sandbox planner launch binding mismatch$"):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.parametrize(
    ("field", "value"), [("harness", "claude"), ("profile", "engineer"), ("report", "/other/report")]
)
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_canary_refuses_a_foreign_launch_record(
    mounted: tuple[Path, Path, dict[str, Any]], field: str, value: str
) -> None:
    home, report, _ = mounted
    requested = json.loads(report.read_text())
    requested["sandbox_launch"][field] = value
    report.write_text(json.dumps(requested))
    with pytest.raises(ValueError):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_canary_requires_native_thread_identity(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, report, _ = mounted
    requested = json.loads(report.read_text())
    requested["sandbox_launch"].pop("thread")
    report.write_text(json.dumps(requested))
    monkeypatch.delenv("CODEX_THREAD_ID")
    with pytest.raises(ValueError, match="^profile canary has no supported live harness ancestor$"):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_unavailable_process_evidence_cannot_use_the_sandbox_record(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    home, _, _ = mounted
    monkeypatch.setattr(binding, "process", Mock(side_effect=ValueError("process filesystem unavailable")))
    with pytest.raises(ValueError, match="process filesystem unavailable"):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.feature("codex-planner-sandbox-canary")
@pytest.mark.parametrize("mismatch", ["harness", "profile", "report", "home"])
def test_recording_refuses_a_different_live_planner(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, mismatch: str
) -> None:
    from unittest.mock import Mock

    home, report, _ = mounted
    env = {binding.REPORT: str(report), "AGENTIHOOKS_PROFILE": "planner", "CODEX_HOME": str(home)}
    live = {**env, "AGENTIHOOKS_RUN_MODEL": "model", "AGENTIHOOKS_RUN_EFFORT": "high"}
    keys = {"profile": "AGENTIHOOKS_PROFILE", "report": binding.REPORT, "home": "CODEX_HOME"}
    if mismatch in keys:
        live[keys[mismatch]] = "other"
    target = "claude" if mismatch == "harness" else "codex"
    monkeypatch.setattr(binding, "process", Mock(return_value=(2345, target, live, "account-one")))
    before = report.read_bytes()
    with pytest.raises(ValueError, match="^Codex planner launch does not match its live process$"):
        binding.bind_sandbox(env, 2345, 98765, "thread-planner")
    assert report.read_bytes() == before


@pytest.mark.feature("codex-planner-sandbox-canary")
@pytest.mark.parametrize("case", ["other-profile", "no-report"])
def test_recording_leaves_other_launches_unchanged(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    from unittest.mock import Mock

    env = {"AGENTIHOOKS_PROFILE": "engineer", binding.REPORT: "report"}
    if case == "no-report":
        env = {"AGENTIHOOKS_PROFILE": "planner"}
    process = Mock(side_effect=AssertionError("must not inspect another launch"))
    monkeypatch.setattr(binding, "process", process)
    binding.bind_sandbox(env, 2345, 98765, "thread-planner")
    process.assert_not_called()


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_sandboxed_planner_keeps_canary_and_revalidation_checks(
    mounted: tuple[Path, Path, dict[str, Any]],
) -> None:
    home, report, _ = mounted
    with pytest.raises(ValueError, match="canary mismatch"):
        binding.validate("other-canary")
    canary = binding.inspect(home, "planner", "codex")["canary"]
    binding.validate(canary)
    with pytest.raises(ValueError, match="account differs"):
        binding.confirm(report, "planner", "codex", "other-account")
    requested = json.loads(report.read_text())
    requested["sandbox_launch"]["pid"] += 1
    report.write_text(json.dumps(requested))
    with pytest.raises(ValueError, match="binding changed"):
        binding.validate(canary)


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_the_supervisor_records_the_launch_before_the_canary_turn(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.codex_session import supervisor

    home, report, launched = mounted
    requested = json.loads(report.read_text())
    requested.pop("sandbox_launch")
    report.write_text(json.dumps(requested))
    env = {
        binding.REPORT: str(report),
        "AGENTIHOOKS_PROFILE": "planner",
        "CODEX_HOME": str(home),
        "AGENTIHOOKS_RUN_MODEL": "gpt-6.1-sol",
        "AGENTIHOOKS_RUN_EFFORT": "high",
    }

    def live_process(proc: Path = Path("/proc"), start: int | None = None) -> tuple[int, str, dict[str, str], str]:
        if start is None:
            raise ValueError("profile canary has no supported live harness ancestor")
        assert start == launched["pid"]
        return start, "codex", env, "account-one"

    monkeypatch.setattr(binding, "process", live_process)
    connection = Mock()
    monkeypatch.setattr(supervisor, "wait_ready", lambda *args: (connection, {}))
    monkeypatch.setattr(supervisor, "check_binding", lambda *args: None)
    monkeypatch.setattr(supervisor, "bind_thread", lambda *args: {"id": "thread-planner"})
    monkeypatch.setattr(supervisor, "name_thread", lambda *args: None)
    opened = []

    def open_turn(*args: Any) -> str:
        snapshot = json.loads(report.read_text())["sandbox_launch"]
        assert snapshot["pid"] == launched["pid"]
        assert snapshot["start"] == 98765
        assert snapshot["thread"] == "thread-planner"
        result = binding.validate(binding.inspect(home, "planner", "codex")["canary"])
        assert result["account"] == "account-one"
        opened.append(result)
        return "turn-planner"

    monkeypatch.setattr(supervisor, "open_turn", open_turn)
    agent = supervisor.AgentRecord("planner-test", "plan", "plan-task", execution_id="execution")
    launch = supervisor.Launch("swarm", agent, str(home), str(home), env, opening="Start.")
    record = supervisor.TransportRecord("execution", 1, "plan-seat", agent.name, agent.task, "unix://endpoint")
    process = Mock(pid=launched["pid"])
    record = supervisor.replace(record, server_start_identity=98765)
    result, _ = supervisor._connect_bound(Mock(), Mock(), launch, agent, record, process, Mock(now_ms=lambda: 1000))
    assert result.active_turn_id == "turn-planner"
    assert len(opened) == 1


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_planner_permissions_keep_the_repository_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    checkout = tmp_path / "dev" / "repo"
    args = runtime.codex_plan_mode(
        {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks")}, str(checkout)
    )
    assert args == [
        "-c",
        'permissions.planner={extends=":read-only", network={enabled=true}, filesystem={'
        f'"{tmp_path}/development-ledger"="write", '
        f'"{tmp_path}/.agentihooks/swarm"="write", "{tmp_path}/scratchpad"="write", '
        f'"{tmp_path}/.agentihooks/ledger-exports"="write", '
        f'"{tmp_path}/.agentihooks/inbox-outbox"="write", "{checkout}/.git"="write", '
        f'"{tmp_path}/dev/worktrees"="write", "{tmp_path}/tmp"="write"}}}}',
        "-c",
        'default_permissions="planner"',
    ]
    assert f'"{checkout}"=' not in args[1]


@pytest.mark.parametrize(("target", "profile"), [("codex", "planner"), ("codex", "engineer"), ("claude", "planner")])
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_only_codex_planner_reports_move_into_the_existing_write_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str, profile: str
) -> None:
    from argparse import Namespace

    from scripts import init_agent

    home = tmp_path / profile / target
    home.mkdir(parents=True)
    (home / binding.PERSONAS[target]).write_text(binding.persona("Use the selected persona.\n"))
    (home.parent / f"{target}.sources.json").write_text("[]")
    binding.write(home, profile, target)
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(init_agent, "_runtime_dir", lambda environ: runtime_dir)
    monkeypatch.setattr(init_agent, "model_effort", lambda *args: ("model", "high"))
    env = {"HOME": str(tmp_path / "user"), binding.HOMES[target]: str(home)}
    init_agent._binding_request(Namespace(profile=profile, defer_canary=False), target, "Start.", env, [])
    report = Path(env[binding.REPORT])
    expected = tmp_path / "user" / ".agentihooks" / "swarm" / "profile-reports"
    assert report.parent == (expected if (target, profile) == ("codex", "planner") else runtime_dir)
    assert report.is_file()
    assert report.stat().st_mode & 0o777 == 0o600
    assert f"profile_report={report}" in capsys.readouterr().out


MISMATCH = "^sandbox planner launch binding mismatch$"


class Watched:
    """An app server connection that streams scripted notifications, answers thread reads, then drops."""

    def __init__(self, frames: list[dict[str, Any]], threads: dict[str, list[dict[str, Any] | None]]) -> None:
        self.frames, self.threads = frames, threads
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.polls: list[float] = []
        self.listener: Callable[[dict[str, Any]], None] = lambda message: None
        self.closed = False

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        from scripts.codex_session import protocol

        given = params or {}
        self.requests.append((method, given))
        if method != "thread/read":
            return {"thread": {"id": given["threadId"]}}
        answer = self.threads[given["threadId"]].pop(0)
        if answer is None:
            raise protocol.Refused("thread/read refused: no rollout found")
        return {"thread": answer}

    def poll(self, timeout_s: float) -> bool:
        from scripts.codex_session import protocol

        self.polls.append(timeout_s)
        if not self.frames:
            raise protocol.ProtocolError("the event stream lost the connection: ConnectionClosedOK")
        self.listener(self.frames.pop(0))
        return True

    def close(self) -> None:
        self.closed = True


def watched_record() -> Any:
    from scripts.codex_session import supervisor

    record = supervisor.TransportRecord("execution", 1, "plan-seat", "planner-test", "plan-task", "unix:///run/cx/s")
    return supervisor.replace(record, thread_id="thread-planner")


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_recorded_sub_agent_of_the_planner_validates(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, report, launched = mounted
    canary = binding.inspect(home, "planner", "codex")["canary"]
    planner = binding.validate(canary)
    binding.bind_child(report, {"id": "thread-scout", "parentThreadId": "thread-planner"})
    recorded = report.read_text()
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-scout")
    result = binding.validate(canary)
    assert (result["pid"], result["home"], result["account"]) == (launched["pid"], str(home), "account-one")
    assert report.read_text() == recorded
    assert json.loads(report.read_text())["sandbox_launch"] == launched
    assert binding.confirm(report, "planner", "codex", "account-one")["persona"] == planner["persona"]


@pytest.mark.parametrize("parent", ["thread-other", None, "thread-deeper", "thread-scout"])
@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_thread_whose_parent_is_not_the_planner_thread_stays_refused(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, parent: str | None
) -> None:
    home, report, _ = mounted
    binding.bind_child(report, {"id": "thread-scout", "parentThreadId": "thread-planner"})
    binding.bind_child(report, {"id": "thread-deeper", "parentThreadId": parent})
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-deeper")
    with pytest.raises(ValueError, match=MISMATCH):
        binding.validate(binding.inspect(home, "planner", "codex")["canary"])


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_refused_thread_leaves_the_planner_record_validated(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, report, _ = mounted
    canary = binding.inspect(home, "planner", "codex")["canary"]
    planner = binding.validate(canary)
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-other")
    with pytest.raises(ValueError, match=MISMATCH):
        binding.validate(canary)
    assert json.loads(report.read_text())["state"] == "validated"
    assert binding.confirm(report, "planner", "codex", "account-one") == planner


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_failing_recorded_sub_agent_leaves_the_planner_record_validated(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, report, _ = mounted
    planner = binding.validate(binding.inspect(home, "planner", "codex")["canary"])
    binding.bind_child(report, {"id": "thread-scout", "parentThreadId": "thread-planner"})
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-scout")
    with pytest.raises(ValueError, match="canary mismatch"):
        binding.validate("other-canary")
    assert json.loads(report.read_text())["state"] == "validated"
    assert binding.confirm(report, "planner", "codex", "account-one") == planner


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
@pytest.mark.parametrize("recorded", [True, False])
def test_a_check_failing_in_another_thread_leaves_the_planner_launch_pending(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    _, report, _ = mounted
    if recorded:
        binding.bind_child(report, {"id": "thread-scout", "parentThreadId": "thread-planner"})
    before = report.read_text()
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-scout")
    assert binding.main("other-canary") == 2
    assert report.read_text() == before


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
def test_a_check_failing_in_the_planner_thread_fails_its_launch(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, report, _ = mounted
    monkeypatch.setenv("CODEX_HOME", "/other/home")
    assert binding.main(binding.inspect(home, "planner", "codex")["canary"]) == 2
    with pytest.raises(ValueError, match=MISMATCH):
        binding.wait(report, 1)


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_the_binding_record_reads_the_sandboxed_planner_report(mounted: tuple[Path, Path, dict[str, Any]]) -> None:
    home, _, _ = mounted
    binding.validate(binding.inspect(home, "planner", "codex")["canary"])
    shown = binding.record()
    assert (shown["profile"], shown["harness"], shown["state"], shown["account"]) == (
        "planner",
        "codex",
        "validated",
        "account-one",
    )


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_the_supervisor_records_the_sub_agents_of_the_bound_planner_thread(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.codex_session import supervisor

    home, report, launched = mounted
    frames = [
        {"method": "turn/started", "params": {"threadId": "thread-planner"}},
        {"method": "thread/status/changed", "params": {"threadId": "thread-scout"}},
        {"method": "item/started", "params": {"threadId": "thread-scout"}},
        {"method": "turn/started", "params": {"threadId": "thread-foreign"}},
        {"method": "item/started", "params": {"threadId": "thread-scout"}},
        {"method": "account/rateLimits/updated", "params": {}},
    ]
    threads: dict[str, list[dict[str, Any] | None]] = {
        "thread-scout": [None, {"id": "thread-scout", "parentThreadId": "thread-planner"}],
        "thread-foreign": [{"id": "thread-foreign", "parentThreadId": "thread-elsewhere"}],
    }
    connection = Watched(frames, threads)
    opened = []

    def connect(endpoint: str, timeout_s: float) -> tuple[Watched, dict[str, Any]]:
        opened.append((endpoint, timeout_s))
        return connection, {}

    supervisor.record_children(watched_record(), report, connect)
    assert opened == [("/run/cx/s", supervisor.STARTUP_TIMEOUT_S)]
    assert connection.polls == [supervisor.POLL_S] * 7
    read = {"includeTurns": False}
    assert connection.requests == [
        ("thread/resume", {"threadId": "thread-planner"}),
        ("thread/read", {"threadId": "thread-scout", **read}),
        ("thread/read", {"threadId": "thread-scout", **read}),
        ("thread/read", {"threadId": "thread-foreign", **read}),
    ]
    assert connection.closed
    assert "lost the connection" in capsys.readouterr().err
    canary = binding.inspect(home, "planner", "codex")["canary"]
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-scout")
    assert binding.validate(canary)["pid"] == launched["pid"]
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-foreign")
    with pytest.raises(ValueError, match=MISMATCH):
        binding.validate(canary)


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_only_a_sandboxed_planner_launch_watches_its_sub_agents(
    mounted: tuple[Path, Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.codex_session import protocol, supervisor

    _, report, _ = mounted
    opened = []

    def refuse(endpoint: str, timeout_s: float) -> tuple[Watched, dict[str, Any]]:
        opened.append(endpoint)
        raise protocol.ProtocolError("cannot open the app-server socket: FileNotFoundError")

    monkeypatch.setattr(supervisor.protocol, "connect", refuse)
    record = watched_record()
    assert supervisor.watch_children({"AGENTIHOOKS_PROFILE": "engineer", binding.REPORT: str(report)}, record) is None
    assert supervisor.watch_children({"AGENTIHOOKS_PROFILE": "planner"}, record) is None
    assert opened == []
    watch = supervisor.watch_children({"AGENTIHOOKS_PROFILE": "planner", binding.REPORT: str(report)}, record)
    assert watch is not None
    assert watch.daemon
    watch.join(30)
    assert not watch.is_alive()
    assert supervisor.record_children(record, report) is None
    assert opened == ["/run/cx/s", "/run/cx/s"]
    assert capsys.readouterr().err.count("cannot open the app-server socket") == 2


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_a_new_sub_agent_of_a_recorded_planner_is_written_once_to_a_private_file(
    mounted: tuple[Path, Path, dict[str, Any]],
) -> None:
    _, report, _ = mounted
    threads = report.with_name(report.name + binding.CHILDREN)
    binding.bind_child(report, {"parentThreadId": "thread-planner"})
    binding.bind_child(report, {"id": "thread-planner", "parentThreadId": "thread-planner"})
    assert not threads.exists()
    scout = {"id": "thread-scout", "parentThreadId": "thread-planner"}
    binding.bind_child(report, scout)
    binding.bind_child(report, scout)
    assert threads.read_text() == "thread-scout\n"
    assert threads.stat().st_mode & 0o777 == 0o600
    unlaunched = json.loads(report.read_text())
    del unlaunched["sandbox_launch"]
    report.write_text(json.dumps(unlaunched))
    threads.unlink()
    binding.bind_child(report, {"id": "thread-scout"})
    assert not threads.exists()


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_the_threads_file_is_never_written_through_a_planted_link(
    mounted: tuple[Path, Path, dict[str, Any]], tmp_path: Path
) -> None:
    _, report, _ = mounted
    target = tmp_path / "elsewhere"
    target.write_text("")
    report.with_name(report.name + binding.CHILDREN).symlink_to(target)
    with pytest.raises(OSError):
        binding.bind_child(report, {"id": "thread-scout", "parentThreadId": "thread-planner"})
    assert target.read_text() == ""


@pytest.mark.feature("codex-planner-sandbox-canary")
def test_an_unreadable_report_ends_the_sub_agent_watch(
    mounted: tuple[Path, Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.codex_session import supervisor

    _, report, _ = mounted
    report.write_text("{")
    frames = [{"method": "turn/started", "params": {"threadId": "thread-scout"}}]
    connection = Watched(frames, {"thread-scout": [{"id": "thread-scout", "parentThreadId": "thread-planner"}]})
    supervisor.record_children(watched_record(), report, lambda endpoint, timeout_s: (connection, {}))
    err = capsys.readouterr().err
    assert connection.closed
    assert connection.polls == [supervisor.POLL_S]
    assert "the planner sub agent watch ended" in err
    assert "lost the connection" not in err
