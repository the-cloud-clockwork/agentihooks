from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from threading import Thread
from typing import Any, cast

import pytest

from hooks.proc import _process
from scripts import install, local_secret, mcp_daemon, owned_launches
from scripts.feature_checks import http_daemon_lifecycle as check
from scripts.feature_checks import mcp_template_resources as runner
from scripts.targets._common import MCP_SERVER_NAME


@pytest.fixture
def children() -> Iterator[list[subprocess.Popen[bytes]]]:
    launched: list[subprocess.Popen[bytes]] = []
    try:
        yield launched
    finally:
        for child in launched:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)


def spawn(children: list[subprocess.Popen[bytes]], *, start_new_session: bool = True) -> int:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=start_new_session)
    children.append(child)
    return child.pid


def dead(pid: int) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        row = _process(pid, Path("/proc"))
        if row is None or row.state == "Z":
            return True
        time.sleep(0.02)
    return False


@pytest.mark.feature("http-daemon-proof-cleanup")
@pytest.mark.parametrize("mode", ["normal", "replacement", "interrupted_start"])
def test_probe_ends_every_server_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children: list[subprocess.Popen[bytes]], mode: str
) -> None:
    monkeypatch.setattr(mcp_daemon, "state_dir", lambda: tmp_path / "daemon")
    monkeypatch.setattr(mcp_daemon, "_spawn_detached", lambda *args, **kwargs: spawn(children, **kwargs))
    monkeypatch.setattr(mcp_daemon, "pid_alive", lambda pid: any(c.pid == pid and c.poll() is None for c in children))
    monkeypatch.setattr(mcp_daemon, "_start_age", lambda backend: 999.0)
    monkeypatch.setattr(mcp_daemon, "PORT_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(mcp_daemon, "LATE_ANSWER_SECONDS", 0)
    monkeypatch.setattr(local_secret, "refusal", lambda port: "")
    calls = 0

    def healthy(*args: object) -> bool:
        nonlocal calls
        calls += 1
        return bool(children) and (mode == "normal" or calls == 2)

    async def connected(url: str, root: Path) -> bool:
        return True

    monkeypatch.setattr(mcp_daemon, "healthy", healthy)
    monkeypatch.setattr(check, "connect", connected)
    monkeypatch.setattr(
        install,
        "_build_mcp_config",
        lambda: {"mcpServers": {MCP_SERVER_NAME: {"url": f"http://127.0.0.1:{os.environ['MCP_PORT']}/mcp"}}},
    )
    if mode == "interrupted_start":
        record_start = mcp_daemon._record_start

        def interrupted(record: dict[str, Any]) -> None:
            record_start(record)
            raise TimeoutError("planted timeout after launch before ensure returns")

        monkeypatch.setattr(mcp_daemon, "_record_start", interrupted)
        with pytest.raises(TimeoutError):
            check.probe(tmp_path / "profile")
    else:
        assert check.probe(tmp_path / "profile") is (mode == "normal")
    assert len(children) == (2 if mode == "replacement" else 1)
    assert all(dead(child.pid) for child in children), "proof left its own server alive"


@pytest.mark.feature("http-daemon-proof-cleanup")
@pytest.mark.parametrize(
    ("before", "end", "passes"),
    [
        pytest.param("time.sleep(6)", None, True, id="late"),
        pytest.param("time.sleep(60)", 1, False, id="silent"),
        pytest.param("time.sleep(5); os._exit(3)", None, False, id="dies"),
    ],
)
def test_probe_waits_for_a_start_that_outlasts_the_port_wait(
    tmp_path: Path, before: str, end: int | None, passes: bool
) -> None:
    delay = tmp_path / "delay"
    delay.mkdir()
    (delay / "sitecustomize.py").write_text(
        f"import os, sys, time\nif sys.orig_argv[-2:] == ['-m', 'hooks.mcp']:\n    {before}\n"
    )
    bound = "" if end is None else f"check.START_SECONDS = {end}; "
    source = (
        f"from scripts.feature_checks import http_daemon_lifecycle as check; {bound}"
        "import sys; from pathlib import Path; sys.exit(0 if check.probe(Path(sys.argv[1])) else 1)"
    )
    done = subprocess.run(
        [str(runner.tool_deps.command_python() or sys.executable), "-c", source, str(tmp_path / "profile")],
        cwd=runner.ROOT,
        env={
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path),
            "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home()),
            "PATH": os.defpath,
            "PYTHONPATH": str(delay),
        },
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert done.returncode == (0 if passes else 1), done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    assert passes or "did not answer" in done.stderr
    (launched,) = (tmp_path / "profile" / "owned-daemons.jsonl").read_text().splitlines()
    assert dead(json.loads(launched)["pid"]), "proof left its own server alive"


@pytest.mark.feature("http-daemon-proof-cleanup")
@pytest.mark.parametrize("record", ["missing", "wrong_start", "wrong_boot", "unreadable"])
def test_cleanup_preserves_processes_without_matching_launch_identity(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], record: str
) -> None:
    pid = spawn(children)
    row = _process(pid, Path("/proc"))
    assert row is not None
    saved = {
        "pid": pid,
        "start_time": row.start_time + (record == "wrong_start"),
        "boot_id": "different boot"
        if record == "wrong_boot"
        else Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    }
    if record != "missing":
        (tmp_path / "owned-daemons.jsonl").write_text("{" if record == "unreadable" else json.dumps(saved) + "\n")
    check.cleanup_owned(tmp_path, "proof ended")
    assert children[0].poll() is None


@pytest.mark.feature("http-daemon-proof-cleanup")
def test_unavailable_identity_is_kept_without_an_unbounded_context_wait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    children: list[subprocess.Popen[bytes]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "fixture_idle.py").write_text("import time; time.sleep(60)")
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "SECONDS", 0.1)
    monkeypatch.setattr(runner, "_process", lambda *args: None)
    monkeypatch.setattr(runner.tool_deps, "command_python", lambda: sys.executable)
    popen = subprocess.Popen

    def observed(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = cast("subprocess.Popen[bytes]", popen(*args, **kwargs))
        children.append(child)
        return child

    monkeypatch.setattr(runner.subprocess, "Popen", observed)
    outcomes: list[bool | BaseException] = []

    def exercise() -> None:
        try:
            outcomes.append(runner.run("fixture_idle", cleanup=lambda root, reason: None))
        except BaseException as exc:
            outcomes.append(exc)

    worker = Thread(target=exercise, daemon=True)
    worker.start()
    try:
        worker.join(timeout=10)
        assert not worker.is_alive(), "uncertain identity entered an unbounded subprocess context wait"
        assert outcomes == [False]
        assert len(children) == 1 and children[0].poll() is None
        assert "kept" in capsys.readouterr().err.lower()
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
        worker.join(timeout=10)


@pytest.mark.feature("http-daemon-proof-cleanup")
@pytest.mark.parametrize("stage", ["before_record", "after_record", "early_exit"])
def test_runner_ends_servers_before_removing_launch_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    observed = tmp_path / "observed.json"
    source = f"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, {str(runner.ROOT)!r})
from hooks.proc import _process
from scripts import mcp_daemon
from scripts.feature_checks import http_daemon_lifecycle as check
def spawn(*args, **kwargs):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=kwargs.get('start_new_session', True), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    row = _process(child.pid, Path('/proc'))
    Path({str(observed)!r}).write_text(json.dumps({{'pid': child.pid, 'start_time': row.start_time}}))
    if {stage!r} == 'early_exit':
        os._exit(1)
    if {stage!r} == 'before_record':
        time.sleep(60)
    return child.pid
def ensure(*args, **kwargs):
    mcp_daemon._spawn_detached(*args)
    time.sleep(60)
mcp_daemon._spawn_detached = spawn
mcp_daemon.ensure_running = ensure
check.probe(Path(sys.argv[1]))
"""
    (tmp_path / "fixture_probe.py").write_text(source)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "SECONDS", 10)
    monkeypatch.setattr(runner.tool_deps, "command_python", lambda: sys.executable)

    def isolated(module: str, **kwargs: Any) -> bool:
        return runner.run("fixture_probe", **kwargs)

    monkeypatch.setattr(check, "run", isolated)
    assert check.read() is False
    identity = json.loads(observed.read_text())
    pid = identity["pid"]
    handle: int | None = None
    try:
        handle = os.pidfd_open(pid)
    except ProcessLookupError:
        pass
    try:
        assert dead(pid), "timed out proof discarded its only launch record while leaving the server alive"
    finally:
        row = _process(pid, Path("/proc"))
        if handle is not None and row is not None and row.start_time == identity["start_time"]:
            try:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if handle is not None:
            os.close(handle)


def one_start(folder: Path, cold: bool) -> tuple[float, float]:
    import socket
    import urllib.error
    import urllib.request

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    env = {
        "HOME": str(folder),
        "AGENTIHOOKS_HOME": str(folder),
        "PATH": os.defpath,
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
        "MCP_TRANSPORT": "http",
        "MCP_CATEGORIES": "doctrine,disclosure",
    }
    if cold:
        env["PYTHONPYCACHEPREFIX"] = str(folder / "cache")
    begun = time.monotonic()
    child = subprocess.Popen(
        [sys.executable, "-m", "hooks.mcp"],
        cwd=runner.ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        while time.monotonic() - begun < 50:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1):
                    break
            except (urllib.error.URLError, OSError):
                time.sleep(0.02)
        wall = time.monotonic() - begun
        fields = Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()
        return wall, (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    finally:
        child.kill()
        child.wait(timeout=10)


@pytest.mark.timeout(400)
def test_measured_starts(tmp_path: Path) -> None:
    rows = []
    for busy in (0, 4, 8):
        burners = [subprocess.Popen([sys.executable, "-S", "-c", "while True: pass"]) for _ in range(busy)]
        try:
            for cold in (False, False, False, True):
                folder = tmp_path / f"{busy}-{len(rows)}"
                folder.mkdir()
                wall, cpu = one_start(folder, cold)
                rows.append(f"busy={busy} cold={cold} wall={wall:.2f} cpu={cpu:.2f}")
        finally:
            for burner in burners:
                burner.kill()
                burner.wait(timeout=10)
    Path(os.environ["MEASURED"]).write_text("\n".join(rows) + "\n")


@pytest.mark.timeout(800)
def test_measure_both_option_sets(tmp_path: Path) -> None:
    config = runner.ROOT / ".github" / "coverage" / "coverage.ini"
    gate = [
        "--cov=hooks",
        "--cov=scripts",
        "--cov-report=",
        f"--cov-config={config}",
        "--cov-context=test",
        *("-p", "tests.browser_coverage", "-p", "tests.dep_inputs"),
    ]
    told = []
    for name, options in (("plain", []), ("gate", gate)):
        found = tmp_path / name
        env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "COV"))}
        env |= {"MEASURED": str(found), "COVERAGE_FILE": str(tmp_path / f"{name}.coverage")}
        if options:
            env |= {"DEP_INPUTS_DIR": str(tmp_path / "dep"), "JS_COVERAGE_DIR": str(tmp_path / "js")}
        target = "tests/test_http_daemon_lifecycle_check.py::test_measured_starts"
        done = subprocess.run(
            [sys.executable, "-m", "pytest", target, *options, "-n", "1", "-q"],
            cwd=runner.ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=390,
        )
        rows = found.read_text() if found.exists() else done.stdout[-3000:] + done.stderr[-2000:]
        told.append(f"== {name} exit {done.returncode}\n{rows}")
    pytest.fail("MEASURED\n" + "\n".join(told))
