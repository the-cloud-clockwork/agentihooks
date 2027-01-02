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
        profile.event(frame, "return", None)
        REQUEST.set(("background", ""))
        profile.event(frame, "call", None)
    finally:
        REQUEST.reset(token)
    by_session = {row["session"]: row["cpu_s"] for row in profile.ledger.report()}
    assert by_session == pytest.approx({"one": 1.0, "two": 0.3})


@pytest.mark.timeout(420)
@pytest.mark.feature("mcp-cpu-attribution-proof")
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
