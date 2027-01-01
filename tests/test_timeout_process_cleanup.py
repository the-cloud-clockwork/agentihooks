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
        "import pytest\n"
        "@pytest.fixture(scope='module')\n"
        "def server():\n"
        "    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "    Path('shared.pid').write_text(str(process.pid))\n"
        "    yield process\n"
        "    process.terminate()\n"
        "    process.wait(timeout=10)\n"
        "@pytest.fixture\n"
        "def child():\n"
        "    child = subprocess.Popen([sys.executable, '-c', "
        '"import os, signal, subprocess, sys, time; from pathlib import Path; '
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True); "
        "Path('grandchild.pid').write_text(str(grandchild.pid)); time.sleep(600)\"])\n"
        "    Path('child.pid').write_text(str(child.pid))\n"
        "    yield child\n"
        "def test_slow(child, request):\n"
        "    request.getfixturevalue('server')\n"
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
        assert still_running(int((tmp_path / "shared.pid").read_text())), output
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


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_selection_keeps_shared_descendants_and_uses_owned_groups_and_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_test_processes import Process, TestProcesses

    before = {
        100: Process(100, 1, 10, 10, 1),
        101: Process(101, 100, 101, 101, 2),
        110: Process(110, 1, 10, 10, 3),
    }
    monkeypatch.setattr("scripts.ci_test_processes.os.getpid", lambda: 100)
    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: before)
    scope = TestProcesses()
    after = before | {
        102: Process(102, 101, 101, 101, 4),
        201: Process(201, 100, 10, 10, 5),
        202: Process(202, 201, 202, 202, 6),
        203: Process(203, 1, 202, 202, 7),
        204: Process(204, 110, 10, 10, 8),
    }
    assert {process.pid for process in scope.targets(after)} == {201, 202, 203}
    scope.protected.clear()
    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: after)
    scope.protect_shared()
    assert scope.targets(after) == set()


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_a_later_shared_fixture_does_not_protect_an_earlier_function_child(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_test_processes import Process, TestProcesses

    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: {})
    scope = TestProcesses()
    owned = Process(200, scope.worker, 200, 200, 1)
    shared = Process(201, scope.worker, 201, 201, 2)
    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: {200: owned})
    before = scope.children()
    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: {200: owned, 201: shared})
    scope.protect_shared(before)
    assert scope.targets({200: owned, 201: shared}) == {owned}


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_a_reparented_shared_server_stays_protected(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_test_processes import Process, TestProcesses

    monkeypatch.setattr("scripts.ci_test_processes.os.getpid", lambda: 100)
    launcher = Process(200, 100, 200, 200, 1)
    server = Process(201, 200, 201, 201, 2)
    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: {200: launcher, 201: server})
    scope = TestProcesses()
    reparented = Process(201, 100, 201, 201, 2)
    child = Process(202, 201, 201, 201, 3)
    assert scope.targets({201: reparented, 202: child}) == set()
    reused = Process(201, 100, 201, 201, 4)
    assert scope.targets({201: reused}) == {reused}


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_pid_reuse_is_checked_after_opening_the_kernel_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_test_processes import Process, TestProcesses

    monkeypatch.setattr("scripts.ci_test_processes.snapshot", lambda: {})
    scope = TestProcesses()
    target = Process(200, scope.worker, 200, 200, 1)
    monkeypatch.setattr(scope, "targets", lambda processes: {target})
    monkeypatch.setattr("scripts.ci_test_processes.os.pidfd_open", lambda pid: 123)
    sent: list[tuple[int, int]] = []
    closed: list[int] = []
    monkeypatch.setattr("scripts.ci_test_processes.os.close", closed.append)
    monkeypatch.setattr("scripts.ci_test_processes.signal.pidfd_send_signal", lambda fd, sig: sent.append((fd, sig)))
    monkeypatch.setattr("scripts.ci_test_processes.read_process", lambda pid: Process(200, scope.worker, 200, 200, 2))
    scope.end()
    assert not sent
    assert closed == [123, 123, 123]
    monkeypatch.setattr("scripts.ci_test_processes.read_process", lambda pid: target)
    scope.end()
    assert sent == [(123, signal.SIGKILL)] * 3


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_ending_a_recorded_child_keeps_its_owner_record(tmp_path: Path) -> None:
    from scripts.ci_test_processes import TestProcesses
    from scripts.owned_launches import POLICIES, record_path, record_process

    scope = TestProcesses()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
    try:
        kind = next(name for name, policy in POLICIES.items() if policy.resource == "process")
        record_id = record_process(kind, child.pid, owner_pid=os.getpid(), home=tmp_path)
        path = record_path(tmp_path, record_id)
        before = path.read_bytes()
        scope.end()
        assert child.wait(timeout=10) == -signal.SIGKILL
        assert path.read_bytes() == before
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)


@pytest.mark.feature("timed-out-test-ends-owned-processes")
def test_an_orphan_in_a_new_session_is_still_owned_by_the_test(tmp_path: Path) -> None:
    import select

    from scripts.ci_test_processes import TestProcesses, adopt_orphans

    restore = adopt_orphans()
    scope = TestProcesses()
    pidfile = tmp_path / "orphan.pid"
    child = None
    try:
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import subprocess, sys; from pathlib import Path; "
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], "
                "start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                "Path(sys.argv[1]).write_text(str(child.pid))",
                str(pidfile),
            ],
            check=True,
            timeout=10,
        )
        child = int(pidfile.read_text())
        descriptor = os.pidfd_open(child)
        try:
            scope.end()
            ready = select.poll()
            ready.register(descriptor, select.POLLIN)
            assert ready.poll(10_000)
            assert not still_running(child)
        finally:
            os.close(descriptor)
    finally:
        if child is not None:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(child, 0)
        restore()
