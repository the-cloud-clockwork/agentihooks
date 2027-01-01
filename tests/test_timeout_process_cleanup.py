import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_suite(project: Path, limit: int) -> tuple[subprocess.Popen[str], float]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))}
    env["PYTHONPATH"] = str(ROOT)
    env["CI_LEG_EVIDENCE"] = str(project / "evidence")
    env.pop("CI_LEG_CAPTURE_DEADLINE", None)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "/dev/null",
            "-p",
            "scripts.ci_leg_evidence",
            "-n",
            "1",
            "--max-worker-restart=0",
            "--timeout=60",
            "--timeout-method=thread",
            "-s",
            "-v",
            f"--basetemp={project / 'base'}",
            "test_cases.py",
        ],
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    return process, time.monotonic() + limit


def still_running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


def rescue(process: subprocess.Popen[str], project: Path) -> None:
    for record in project.glob("*.pid"):
        try:
            os.kill(int(record.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
    process.communicate(timeout=10)


@pytest.mark.feature("timed-out-test-ends-owned-processes")
@pytest.mark.timeout(180)
def test_the_sixty_second_timeout_ends_children_and_releases_the_output_pipe(tmp_path: Path) -> None:
    (tmp_path / "test_cases.py").write_text(
        "import os, signal, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "def test_slow():\n"
        "    child = subprocess.Popen([sys.executable, '-c', "
        '"import os, signal, subprocess, sys, time; from pathlib import Path; '
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True); "
        "Path('grandchild.pid').write_text(str(grandchild.pid)); time.sleep(600)\"])\n"
        "    Path('child.pid').write_text(str(child.pid))\n"
        "    time.sleep(600)\n"
    )
    process, deadline = run_suite(tmp_path, 90)
    try:
        try:
            output = process.communicate(timeout=90)[0]
        except subprocess.TimeoutExpired as error:
            snapshot = subprocess.run(
                ["ps", "-eo", "pid,ppid,pgid,sid,stat,comm"], capture_output=True, text=True, timeout=10
            )
            pytest.fail(
                f"The minute limit held output or the controller for thirty more seconds: {error.output!r}\n{snapshot.stdout}"
            )
        assert process.returncode == 1, output
        assert time.monotonic() < deadline, output
        assert "60 second limit" in output, output
        assert "test_slow" in output, output
        for name in ("child", "grandchild"):
            pid = int((tmp_path / f"{name}.pid").read_text())
            assert not still_running(pid), f"{name} pid {pid} survived the timeout\n{output}"
        print(
            json.dumps(
                {"timeout": 60, "seconds_after_limit": time.monotonic() - deadline + 30, "result": process.returncode}
            )
        )
    finally:
        rescue(process, tmp_path)


@pytest.mark.feature("timed-out-test-ends-owned-processes")
@pytest.mark.timeout(60)
def test_normal_tests_keep_their_shared_fixture_process(tmp_path: Path) -> None:
    (tmp_path / "test_cases.py").write_text(
        "import subprocess, sys\n"
        "import pytest\n"
        "@pytest.fixture(scope='module')\n"
        "def server():\n"
        "    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "    yield process\n"
        "    process.terminate()\n"
        "    process.wait(timeout=10)\n"
        "def test_first(server):\n"
        "    assert server.poll() is None\n"
        "def test_second(server):\n"
        "    assert server.poll() is None\n"
    )
    process, _ = run_suite(tmp_path, 30)
    try:
        output = process.communicate(timeout=30)[0]
        assert process.returncode == 0, output
        assert "2 passed" in output, output
    finally:
        rescue(process, tmp_path)
