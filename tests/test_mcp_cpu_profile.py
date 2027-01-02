from pathlib import Path

import pytest


@pytest.mark.feature("mcp-cpu-attribution-proof")
def test_exclusive_cpu_accounting_preserves_thread_work_and_session_totals() -> None:
    from tests.mcp_cpu_profile import CpuLedger

    ledger = CpuLedger()
    ledger.add(11, "worker", "source_poll", "background", "watchfiles.watch", 0.25)
    ledger.add(11, "worker", "request:tools/list", "session-one", "fastmcp.list", 0.5)
    report = ledger.report()
    assert sum(row["cpu_s"] for row in report) == 0.75
    assert {row["thread"] for row in report} == {11}
    assert {row["session"] for row in report} == {"background", "session-one"}
    assert {row["work"] for row in report} == {"source_poll", "request:tools/list"}


@pytest.mark.feature("mcp-cpu-attribution-proof")
def test_profile_excludes_callback_cpu_and_keeps_contexts_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from tests.mcp_cpu_profile import REQUEST, Profile

    ticks = iter([1.0, 1.1, 2.1, 2.2, 2.5, 2.6])
    monkeypatch.setattr("tests.mcp_cpu_profile.time.thread_time", lambda: next(ticks))
    profile = Profile()
    frame = sys._getframe()
    token = REQUEST.set(("one", "tools/call"))
    try:
        profile.event(frame, "call", None)
        REQUEST.set(("two", "tools/list"))
        profile.event(frame, "call", None)
        REQUEST.set(("background", ""))
        profile.event(frame, "call", None)
    finally:
        REQUEST.reset(token)
    by_session = {row["session"]: row["cpu_s"] for row in profile.ledger.report()}
    assert by_session == pytest.approx({"two": 1.0, "background": 0.3})


def test_profile_allows_a_worker_thread_to_finish(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = "\n".join(
        [
            "import faulthandler, sys, threading",
            "from tests.mcp_cpu_profile import Profile",
            "faulthandler.dump_traceback_later(2)",
            "profile = Profile()",
            "threading.setprofile(profile.event)",
            "sys.setprofile(profile.event)",
            "worker = threading.Thread(target=lambda: None)",
            "worker.start()",
            "worker.join(timeout=10)",
            "threading.setprofile(None)",
            "sys.setprofile(None)",
            "assert not worker.is_alive()",
        ]
    )
    log = tmp_path / "thread-teardown.log"
    with log.open("w") as output:
        process = subprocess.Popen([sys.executable, "-c", script], stdout=output, stderr=output)
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
    assert process.returncode == 0, log.read_text()


@pytest.mark.feature("mcp-cpu-attribution-proof")
def test_timeout_stops_the_batch_and_its_forked_caller(tmp_path: Path) -> None:
    import os
    import signal
    import subprocess
    import sys

    from tests.mcp_cpu_profile import _callers, _environment

    record = tmp_path / "caller.pid"
    script = "import os, sys, time; from pathlib import Path; child = os.fork(); Path(sys.argv[1]).write_text(str(os.getpid())) if child == 0 else None; time.sleep(60)"
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            _callers([sys.executable, "-c", script, str(record)], _environment(tmp_path), 10)
        pid = int(record.read_text())
        status = Path(f"/proc/{pid}/stat")
        assert not status.exists() or status.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    finally:
        if record.exists():
            try:
                os.kill(int(record.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.timeout(420)
def test_measured_server_cpu_idle_then_ten_sessions(tmp_path: Path) -> None:
    import os

    if os.environ.get(
        "GITHUB_EVENT_NAME"
    ) != "workflow_dispatch" or "tests/test_mcp_cpu_profile.py" not in os.environ.get("TEST_PATHS", ""):
        pytest.skip("Explicit GitHub focused proof only")
    from tests.mcp_cpu_profile import measure

    report = measure(tmp_path)
    assert report["clients"] == 10
    assert len(report["runs"]) == 2
    for run in report["runs"]:
        assert run["calls"] == {f"session-{index}": 60 for index in range(10)}
        assert all(phase["wall_s"] >= 59 for phase in run["phases"])
    assert report["runs"][1]["phases"][1]["attribution"]
