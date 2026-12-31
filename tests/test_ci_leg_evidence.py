import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.feature("queue-leg-live-evidence")
@pytest.mark.parametrize("workers", ["0", "2"])
@pytest.mark.parametrize("hold_gil", [False, True])
def test_deadline_captures_every_pytest_process_before_kill(tmp_path: Path, workers: str, hold_gil: bool) -> None:
    root = Path(__file__).resolve().parents[1]
    wait = "while True: __import__('ctypes').PyDLL(None).sleep(90)" if hold_gil else "__import__('time').sleep(90)"
    (tmp_path / "test_wait.py").write_text(f"def test_wait():\n    {wait}\ndef test_wait_again():\n    {wait}\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_"))}
    env.update(
        PYTHONPATH=str(root),
        CI_LEG_CAPTURE_DEADLINE=str(time.monotonic() + 6),
        CI_LEG_EVIDENCE=str(tmp_path / "evidence"),
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.ci_leg_evidence", "-n", workers, "test_wait.py"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    expected = 1 if workers == "0" else 3
    stacks: list[Path] = []
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            stacks = list((tmp_path / "evidence").glob("stacks-*.txt"))
            if len(stacks) == expected and all(
                "Thread" in path.read_text() or "thread" in path.read_text() for path in stacks
            ):
                break
            time.sleep(0.05)
        assert len(stacks) == expected
        assert all("Thread" in path.read_text() or "thread" in path.read_text() for path in stacks)
        assert any("test_wait" in path.read_text() for path in stacks)
        assert process.poll() is None
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    snapshots = [json.loads(path.read_text()) for path in (tmp_path / "evidence").glob("snapshot-*.json")]
    assert len(snapshots) == expected
    assert len(list((tmp_path / "evidence").glob("native-timeout-*.txt"))) == expected
    assert {row["role"] for row in snapshots} == ({"controller"} if workers == "0" else {"controller", "gw0", "gw1"})
    assert len({row["deadline"] for row in snapshots}) == 1
    assert all(row["elapsed"] >= 0 and "cpu.stat" in row["cgroup"] for row in snapshots)


@pytest.mark.feature("queue-leg-live-evidence")
def test_completed_records_append_without_replacing_prior_attempts(tmp_path: Path) -> None:
    from scripts.ci_leg_evidence import append_completed

    path = tmp_path / "attempts.jsonl"
    append_completed(path, "a", 0.2, 0.1, 60.0)
    append_completed(path, "a", 0.4, 0.3, None)
    assert path.read_text().endswith("\n")
    assert [json.loads(line) for line in path.read_text().splitlines()] == [
        {"nodeid": "a", "seconds": 0.2, "cpu_seconds": 0.1, "limit": 60.0},
        {"nodeid": "a", "seconds": 0.4, "cpu_seconds": 0.3, "limit": None},
    ]


@pytest.mark.feature("queue-leg-live-evidence")
def test_capture_records_counters_signals_threads_and_releases_timer(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts.ci_leg_evidence import STATE, LegEvidence, pytest_configure_node

    with (
        patch("scripts.ci_leg_evidence.subprocess.Popen") as process,
        patch("scripts.ci_leg_evidence.faulthandler.register") as register,
        patch("scripts.ci_leg_evidence.faulthandler.unregister") as unregister,
        patch("scripts.ci_leg_evidence.os.kill") as kill,
        patch("scripts.ci_leg_evidence.time.monotonic", return_value=100.0),
        patch("scripts.ci_leg_evidence.time.sleep") as sleep,
    ):
        evidence = LegEvidence(tmp_path / "nested" / "evidence", 110.0, "gw0")
        process.assert_called_once_with(
            [
                sys.executable,
                "-m",
                "scripts.ci_leg_evidence",
                str(evidence.directory),
                "110.0",
                "gw0",
                str(os.getpid()),
                "100.0",
            ]
        )
        register.assert_called_once_with(signal.SIGUSR2, file=evidence.stack, all_threads=True)
        node = SimpleNamespace(workerinput={}, config=SimpleNamespace(stash={STATE: evidence}))
        pytest_configure_node(node)
        assert node.workerinput == {"ci_leg_deadline": 110.0}
        evidence.capture(evidence.directory, 110.0, "gw0", os.getpid(), 100.0)
        sleep.assert_called_once_with(10.0)
        snapshot = json.loads((evidence.directory / f"snapshot-{os.getpid()}.json").read_text())
        assert snapshot["pid"] == os.getpid()
        assert snapshot["role"] == "gw0"
        assert snapshot["deadline"] == 110.0
        assert snapshot["elapsed"] == 0.0
        assert snapshot["captured_at"] == 100.0
        assert "usage_usec" in snapshot["cgroup"]["cpu.stat"]
        present = {
            name
            for name in ("cpu.stat", "cpu.pressure", "memory.pressure", "io.pressure")
            if (Path("/sys/fs/cgroup") / name).is_file()
        }
        assert "cpu.stat" in present
        assert set(snapshot["cgroup"]) == present
        assert all("some" in snapshot["cgroup"][name] for name in present - {"cpu.stat"})
        kill.assert_called_once_with(os.getpid(), signal.SIGUSR2)
        sleep.reset_mock()
        evidence.capture(evidence.directory, 90.0, "gw0", os.getpid(), 100.0)
        sleep.assert_called_once_with(0.0)
        evidence.close()
        process.return_value.terminate.assert_called_once_with()
        process.return_value.wait.assert_called_once_with(timeout=10)
        unregister.assert_called_once_with(signal.SIGUSR2)
        assert evidence.stack.closed
        again = LegEvidence(evidence.directory, 110.0, "gw0")
        again.close()


@pytest.mark.feature("queue-leg-live-evidence")
def test_configuration_shares_controller_deadline_and_stays_disabled_without_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.ci_leg_evidence import STATE, pytest_configure, pytest_configure_node

    config = Mock(spec=["stash", "add_cleanup"])
    config.stash = {}
    monkeypatch.delenv("CI_LEG_CAPTURE_DEADLINE", raising=False)
    pytest_configure(config)
    config.add_cleanup.assert_not_called()
    node = SimpleNamespace(config=config, workerinput={})
    pytest_configure_node(node)
    assert node.workerinput == {}
    monkeypatch.setenv("CI_LEG_CAPTURE_DEADLINE", "120.0")
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    with (
        patch("scripts.ci_leg_evidence.LegEvidence") as evidence,
        patch("scripts.ci_leg_evidence.time.monotonic", return_value=100.0),
    ):
        pytest_configure(config)
        evidence.assert_called_once_with(tmp_path, 120.0, "controller")
        assert config.stash[STATE] is evidence.return_value
        config.add_cleanup.assert_called_once_with(evidence.return_value.close)
        evidence.reset_mock()
        config.workerinput = {"workerid": "gw1", "ci_leg_deadline": 115.0}
        pytest_configure(config)
        evidence.assert_called_once_with(tmp_path, 115.0, "gw1")


@pytest.mark.feature("queue-leg-capture-step-deadline")
def test_delayed_configuration_keeps_step_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.ci_leg_evidence import STATE, pytest_configure, pytest_configure_node

    config = Mock(spec=["stash", "add_cleanup"])
    config.stash = {}
    monkeypatch.setenv("CI_LEG_CAPTURE_DEADLINE", "660.0")
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    with (
        patch("scripts.ci_leg_evidence.LegEvidence") as evidence,
        patch("scripts.ci_leg_evidence.time.monotonic", return_value=70.0),
    ):
        pytest_configure(config)
        evidence.assert_called_once_with(tmp_path, 660.0, "controller")
        evidence.return_value.deadline = 660.0
        node = SimpleNamespace(config=config, workerinput={})
        pytest_configure_node(node)
        assert node.workerinput == {"ci_leg_deadline": 660.0}
        config.workerinput = {**node.workerinput, "workerid": "gw0"}
        monkeypatch.setenv("CI_LEG_CAPTURE_DEADLINE", "999.0")
        evidence.reset_mock()
        pytest_configure(config)
        evidence.assert_called_once_with(tmp_path, 660.0, "gw0")
        assert config.stash[STATE] is evidence.return_value


@pytest.mark.feature("queue-leg-capture-step-deadline")
def test_run_tests_records_deadline_before_preamble() -> None:
    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["unit"]["steps"]
    step = next(step for step in steps if step.get("name") == "Run tests")
    assert step["timeout-minutes"] == 30
    first = step["run"].splitlines()[0]
    assert first.startswith("export CI_LEG_CAPTURE_DEADLINE=")
    assert "time.monotonic() + 1740" in first


@pytest.mark.feature("pytest-native-timeout-regular-file")
@pytest.mark.parametrize("failure", ["communicate", "thread"])
@pytest.mark.parametrize("plugin", ["scripts.ci_leg_evidence", "tests.ci_leg_evidence"])
def test_native_timeout_finishes_with_a_full_captured_pipe(tmp_path: Path, failure: str, plugin: str) -> None:
    root = Path(__file__).resolve().parents[1]
    source = (
        "import pathlib, subprocess, sys, time\n"
        "def test_wait():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    try:\n"
        "        child.communicate(timeout=0.3)\n"
        "    finally:\n"
        "        child.kill()\n"
        "        child.wait(timeout=2)\n"
        "        pathlib.Path('reaped').write_text(str(child.returncode))\n"
    )
    if failure == "thread":
        source = "import time\ndef test_wait():\n    time.sleep(30)\n"
    (tmp_path / "test_wait.py").write_text(source)
    (tmp_path / "conftest.py").write_text(
        "import os\n"
        "def pytest_sessionstart(session):\n"
        "    with open(os.devnull, 'w') as stream:\n"
        "        os.dup2(stream.fileno(), 2)\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_LEG_"))
    }
    env.update(PYTHONPATH=str(root), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", CI_LEG_EVIDENCE=str(tmp_path / "evidence"))
    read_fd, write_fd = os.pipe()
    process = None
    try:
        os.set_blocking(write_fd, False)
        while True:
            try:
                os.write(write_fd, b"x" * 4096)
            except BlockingIOError:
                break
        os.set_blocking(write_fd, True)
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-s",
                "-p",
                plugin,
                "-p",
                "pytest_timeout",
                "-o",
                "faulthandler_timeout=0.1",
                "--timeout=1",
                "--timeout-method=thread",
                "test_wait.py",
            ],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=write_fd,
            start_new_session=True,
        )
        assert process.wait(timeout=10) == 1
        dump = tmp_path / "evidence" / f"native-timeout-{process.pid}.txt"
        assert dump.is_file()
        assert "test_wait" in dump.read_text()
        assert "Timeout" in dump.read_text()
        if failure == "communicate":
            assert int((tmp_path / "reaped").read_text()) < 0
    finally:
        if process is not None:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
        os.close(write_fd)
        os.close(read_fd)


@pytest.mark.feature("pytest-native-timeout-regular-file")
def test_native_dump_descriptor_is_a_distinct_regular_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import stat
    from unittest.mock import Mock, patch

    from _pytest.faulthandler import fault_handler_stderr_fd_key

    from scripts.ci_leg_evidence import pytest_configure

    monkeypatch.delenv("CI_LEG_CAPTURE_DEADLINE", raising=False)
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path / "nested" / "evidence"))
    paths = []
    for pid in (111, 222):
        read_fd, write_fd = os.pipe()
        config = Mock(spec=["stash", "add_cleanup"])
        config.stash = {fault_handler_stderr_fd_key: write_fd}
        try:
            with patch("scripts.ci_leg_evidence.os.getpid", return_value=pid):
                pytest_configure(config)
            assert stat.S_ISREG(os.fstat(write_fd).st_mode)
            os.write(write_fd, str(pid).encode())
            path = tmp_path / "nested" / "evidence" / f"native-timeout-{pid}.txt"
            assert path.read_text() == str(pid)
            paths.append(path)
            config.add_cleanup.assert_not_called()
        finally:
            os.close(write_fd)
            os.close(read_fd)
    assert paths[0] != paths[1]


@pytest.mark.feature("pytest-native-timeout-regular-file")
def test_every_native_timeout_caller_routes_and_uploads_regular_dumps() -> None:
    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    callers = [
        (job, step)
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "--timeout-method=thread" in step.get("run", "")
    ]
    assert {step["name"] for _, step in callers} == {"Run tests"}
    for job, step in callers:
        assert "-p tests.ci_leg_evidence" in step["run"]
        assert step["env"]["CI_LEG_EVIDENCE"] == "${{ github.workspace }}/leg-evidence"
        uploads = [
            candidate for candidate in job["steps"] if "leg-evidence/" in str(candidate.get("with", {}).get("path", ""))
        ]
        assert uploads
        assert any("always()" in str(upload.get("if", "")) for upload in uploads)


WORKER = {"testrunuid": "run", "workerid": "gw3"}


@pytest.mark.feature("hung-test-stacks-in-job-log")
@pytest.mark.parametrize("broken", [False, True])
def test_a_timed_out_worker_always_ends_and_writes_its_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.ci_leg_evidence import end_timed_out_worker

    report = tmp_path / "nested" / "evidence" / "timeout.txt"
    if broken:
        report.mkdir(parents=True)
    copied: list[tuple[str, int]] = []
    ended = Mock()
    capture = Mock()
    item = Mock()
    item.nodeid = "t.py::test_slow"
    item.config.pluginmanager.get_plugin.side_effect = {"capturemanager": capture}.get
    settings = SimpleNamespace(timeout=60, method="thread")

    def copy(source: int, target: int) -> None:
        copied.append((os.readlink(f"/proc/self/fd/{source}"), target))

    monkeypatch.setattr("pytest_timeout.timeout_timer", ended)
    monkeypatch.setattr("scripts.ci_leg_evidence.os.dup2", copy)
    if broken:
        with pytest.raises(IsADirectoryError):
            end_timed_out_worker(item, settings, report)
        assert copied == []
    else:
        end_timed_out_worker(item, settings, report)
        assert copied == [(str(report), 1)]
        assert report.read_text() == "Timeout: t.py::test_slow ran past its 60 second limit\n"
    capture.suspend_global_capture.assert_called_once_with()
    ended.assert_called_once_with(item, settings)


@pytest.mark.feature("test-timeout-reported-by-name")
def test_the_limit_ends_the_worker_with_the_real_exit_when_a_test_replaced_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.ci_leg_evidence import end_timed_out_worker

    real = vars(os)["_exit"]
    replaced = Mock()
    used: list[object] = []

    def end(item: object, settings: object) -> None:
        used.append(vars(os)["_exit"])

    monkeypatch.setattr("os._exit", replaced)
    monkeypatch.setattr("scripts.ci_leg_evidence.os.dup2", Mock())
    monkeypatch.setattr("pytest_timeout.timeout_timer", end)
    end_timed_out_worker(Mock(nodeid="t.py::test_slow"), SimpleNamespace(timeout=60), tmp_path / "timeout.txt")
    assert used == [real]
    assert vars(os)["_exit"] is replaced


@pytest.mark.feature("hung-test-stacks-in-job-log")
def test_only_a_parallel_worker_with_the_thread_method_takes_the_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from types import SimpleNamespace
    from typing import Any

    from scripts.ci_leg_evidence import pytest_timeout_set_timer

    calls: list[tuple[object, object, Path]] = []
    fired = threading.Event()

    def end(item: object, settings: object, report: Path) -> None:
        calls.append((item, settings, report))
        fired.set()

    monkeypatch.setattr("scripts.ci_leg_evidence.end_timed_out_worker", end)
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    thread = SimpleNamespace(timeout=0.01, method="thread")
    serial: Any = SimpleNamespace(config=SimpleNamespace())
    worker: Any = SimpleNamespace(config=SimpleNamespace(workerinput=WORKER))
    assert pytest_timeout_set_timer(serial, thread) is None
    assert pytest_timeout_set_timer(worker, SimpleNamespace(timeout=0.01, method="signal")) is None
    assert pytest_timeout_set_timer(worker, thread) is True
    assert fired.wait(10)
    worker.cancel_timeout()
    assert calls == [(worker, thread, tmp_path / "timeout-run-gw3.txt")]
    fired.clear()
    assert pytest_timeout_set_timer(worker, SimpleNamespace(timeout=60, method="thread")) is True
    worker.cancel_timeout()
    assert not [timer for timer in threading.enumerate() if getattr(timer, "function", None) is end]
    assert not fired.is_set()
    monkeypatch.delenv("CI_LEG_EVIDENCE")
    assert pytest_timeout_set_timer(worker, thread) is None


@pytest.mark.feature("hung-test-stacks-in-job-log")
def test_the_report_of_a_worker_that_went_down_is_shown_once_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.ci_leg_evidence import pytest_testnodedown

    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    terminal = Mock()
    plugins = {"terminalreporter": terminal}
    config = SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=plugins.get))
    node = SimpleNamespace(workerinput=WORKER, config=config)
    pytest_testnodedown(node, "Not properly terminated")
    terminal.write_line.assert_not_called()
    (tmp_path / "timeout-run-gw3.txt").write_bytes(b"Timeout \xff stack")
    pytest_testnodedown(node, None)
    terminal.write_line.assert_not_called()
    pytest_testnodedown(node, "Not properly terminated")
    terminal.write_line.assert_called_once_with("Timeout \ufffd stack")
    plugins.clear()
    pytest_testnodedown(node, "Not properly terminated")
    monkeypatch.delenv("CI_LEG_EVIDENCE")
    pytest_testnodedown(node, "Not properly terminated")
    terminal.write_line.assert_called_once()


@pytest.mark.feature("test-timeout-reported-by-name")
@pytest.mark.parametrize(
    ("written", "named"),
    [
        ("Timeout: t.py::test_slow ran past its 60 second limit\n+++ Timeout +++\nstack \udcff\n", True),
        ("Timeout: t.py::test_slow ran past its 60 second limit\n", False),
        ("Timeout: t.py::test_other ran past its 60 second limit\n+++ Timeout +++\n", False),
        (None, False),
    ],
    ids=["timed-out", "no-banner", "other-test", "no-report"],
)
def test_only_the_test_that_ran_out_of_its_limit_is_reported_as_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str | None, named: bool
) -> None:
    from types import SimpleNamespace

    from scripts.ci_leg_evidence import pytest_handlecrashitem

    crash = "worker 'gw3' crashed while running 't.py::test_slow'"
    report = SimpleNamespace(node=SimpleNamespace(workerinput=WORKER), longrepr=crash)
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    if written is not None:
        (tmp_path / "timeout-run-gw3.txt").write_text(written, errors="surrogateescape")
    sched = SimpleNamespace(
        config=SimpleNamespace(failures_db=SimpleNamespace(set_test_reruns=lambda test, count: None))
    )
    pytest_handlecrashitem("t.py::test_slow", report, sched)
    assert report.longrepr == ("Timeout: t.py::test_slow ran past its 60 second limit" if named else crash)
    report.longrepr = crash
    monkeypatch.delenv("CI_LEG_EVIDENCE")
    pytest_handlecrashitem("t.py::test_slow", report, sched)
    assert report.longrepr == crash


@pytest.mark.feature("lab-ends-a-native-hang")
@pytest.mark.parametrize(
    ("banner", "reruns", "left"),
    [
        ("+++ Timeout +++\n", 0, {"next": {"t.py::test_next": False}, "slow": {"t.py::test_after": False}}),
        ("+++ Timeout +++\n", 2, {"next": {"t.py::test_next": False}, "slow": {"t.py::test_after": False}}),
        ("", 0, None),
    ],
    ids=["no-retries", "retries", "crash"],
)
def test_a_timed_out_test_leaves_the_queue_even_when_it_has_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, banner: str, reruns: int, left: dict[str, dict[str, bool]] | None
) -> None:
    from types import SimpleNamespace

    from scripts.ci_leg_evidence import pytest_handlecrashitem

    slow = "t.py::test_slow"
    queue = {
        "next": {"t.py::test_next": False},
        "slow": {slow: False, "t.py::test_after": False},
        "alone": {"t.py::test_done": True, slow: False},
    }
    kept = {scope: dict(unit) for scope, unit in queue.items()}
    monkeypatch.setenv("CI_LEG_EVIDENCE", str(tmp_path))
    (tmp_path / "timeout-run-gw3.txt").write_text(f"Timeout: {slow} ran past its 60 second limit\n{banner}")
    budget = {slow: reruns}
    config = SimpleNamespace(
        failures_db=SimpleNamespace(
            get_test_reruns=lambda test: budget[test],
            set_test_reruns=lambda test, count: budget.__setitem__(test, count),
        )
    )
    report = SimpleNamespace(node=SimpleNamespace(workerinput=WORKER), longrepr="crash", outcome="rerun")
    pytest_handlecrashitem(slow, report, SimpleNamespace(config=config, workqueue=queue))
    assert queue == (kept if left is None else left)
    assert budget[slow] == (0 if banner else reruns)
    assert report.outcome == ("failed" if banner else "rerun")
