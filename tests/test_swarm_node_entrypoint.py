import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("arguments", "route"),
    [
        (["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], "supervisor"),
        (["python", "/opt/swarm-node/worker_image.py", "report"], "tini"),
        (["python"], "tini"),
        (["cat", "/opt/swarm-node/supervisor.py"], "tini"),
    ],
)
def test_entrypoint_executes_supervisor_directly_and_keeps_tini_for_other_commands(
    tmp_path: Path, arguments: list[str], route: str
) -> None:
    root = Path(__file__).resolve().parents[1]
    tini = tmp_path / "tini"
    tini.write_text('#!/usr/bin/env bash\nprintf "tini\\n"\n')
    tini.chmod(0o700)
    interpreter = tmp_path / "python"
    interpreter.write_text('#!/usr/bin/env bash\nprintf "supervisor\\n"\n')
    interpreter.chmod(0o700)
    client = tmp_path / "agentihooks"
    client.write_text("#!/usr/bin/env bash\n")
    client.chmod(0o700)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        (root / "docker/swarm-node/entrypoint.sh")
        .read_text()
        .replace("/opt/swarm-node/ssh/start.sh", "true")
        .replace("supervise_mcp &", "true &")
        .replace("/usr/bin/tini", str(tini))
    )
    result = subprocess.run(
        ["bash", str(entrypoint), *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == route


@pytest.mark.feature("herdr-host-policy")
def test_entrypoint_refuses_work_when_the_shared_herdr_policy_drifts(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 7, ["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], trace)
    assert result.returncode == 7
    assert trace.read_text().splitlines() == ["herdr apply", "herdr check"]
    assert result.stdout == ""
    assert "herdr report" in result.stderr


def _entrypoint(tmp_path: Path, check: int, arguments: list[str], trace: Path) -> subprocess.CompletedProcess[str]:
    root = Path(__file__).resolve().parents[1]
    client = tmp_path / "agentihooks"
    client.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" "$*" >> "$HERDR_TRACE"\n'
        'printf "herdr report\\n"\n'
        f'if [[ "$*" == "herdr check" ]]; then exit {check}; fi\n'
    )
    client.chmod(0o700)
    for name, output in (("python", "supervisor"), ("tini", "tini")):
        fake = tmp_path / name
        fake.write_text(f'#!/usr/bin/env bash\nprintf "{output}\\n"\n')
        fake.chmod(0o700)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        (root / "docker/swarm-node/entrypoint.sh")
        .read_text()
        .replace("/opt/swarm-node/ssh/start.sh", "true")
        .replace("supervise_mcp &", "true &")
        .replace("/usr/bin/tini", str(tmp_path / "tini"))
    )
    return subprocess.run(
        ["bash", str(entrypoint), *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HERDR_TRACE": str(trace)},
        capture_output=True,
        text=True,
    )


@pytest.mark.feature("herdr-worker-entrypoint")
def test_the_worker_supervisor_starts_after_the_shared_herdr_policy_applies_and_checks(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 0, ["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], trace)
    assert result.returncode == 0
    assert trace.read_text().splitlines() == ["herdr apply", "herdr check"]
    assert result.stdout == "supervisor\n"


@pytest.mark.feature("herdr-worker-entrypoint")
@pytest.mark.parametrize(
    "arguments",
    [
        ["python", "-m", "scripts.swarm_v2.image_probe"],
        ["python", "/opt/swarm-node/worker_image.py", "report"],
        ["bash", "-c", "true"],
    ],
)
def test_probes_and_reports_run_on_a_drifted_image_with_clean_output(tmp_path: Path, arguments: list[str]) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 7, arguments, trace)
    assert result.returncode == 0
    assert not trace.exists()
    assert result.stdout == "tini\n"


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_the_container_restarts_a_crashed_mcp_child_and_reaps_it_on_termination(tmp_path: Path) -> None:
    import sys
    import time

    starts = tmp_path / "starts"
    supervisor_pid = tmp_path / "supervisor-pid"
    supervisor = tmp_path / "supervisor.py"
    supervisor.write_text(
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "from scripts.swarm_v2 import supervision_processes as trees\n"
        "def observe() -> None:\n"
        "    try:\n"
        "        while os.waitpid(-1, os.WNOHANG)[0]:\n"
        "            pass\n"
        "    except ChildProcessError:\n"
        "        pass\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "Path(os.environ['SUPERVISOR_PID']).write_text(str(os.getpid()))\n"
        "try:\n"
        "    while True:\n"
        "        time.sleep(0.05)\n"
        "finally:\n"
        "    trees.cleanup(os.getpid(), 2, observe)\n"
        "    observe()\n"
    )
    interpreter = tmp_path / "python"
    interpreter.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "$*" != "-m hooks.mcp" ]]; then exec "$REAL_PYTHON" "$SUPERVISOR_STUB"; fi\n'
        'printf "%s\\n" "$$" >> "$MCP_STARTS"\n'
        'if [[ "$(wc -l < "$MCP_STARTS")" == 1 ]]; then exit 9; fi\n'
        "trap 'exit 0' TERM INT\n"
        "while true; do sleep 0.05; done\n"
    )
    interpreter.chmod(0o700)
    client = tmp_path / "agentihooks"
    client.write_text("#!/usr/bin/env bash\nexit 0\n")
    client.chmod(0o700)
    script = tmp_path / "entrypoint.sh"
    script.write_text(
        (Path(__file__).resolve().parents[1] / "docker/swarm-node/entrypoint.sh")
        .read_text()
        .replace("/opt/swarm-node/ssh/start.sh", "true")
    )
    process = subprocess.Popen(
        ["bash", str(script), "python", "/opt/swarm-node/supervisor.py"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "MCP_STARTS": str(starts),
            "REAL_PYTHON": sys.executable,
            "SUPERVISOR_STUB": str(supervisor),
            "SUPERVISOR_PID": str(supervisor_pid),
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while not supervisor_pid.exists() or not starts.exists() or len(starts.read_text().splitlines()) < 2:
            assert process.poll() is None
            assert time.monotonic() < deadline, "MCP child did not restart"
            time.sleep(0.05)
        pids = [int(value) for value in starts.read_text().splitlines()]
        assert int(supervisor_pid.read_text()) == process.pid, "supervisor did not replace the entrypoint"
        process.terminate()
        assert process.wait(timeout=15) in (0, 143)
        for pid in pids:
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)
