import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts import deps_preflight


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "journal-proof")
    monkeypatch.setattr(deps_preflight.socket, "gethostname", lambda: "first-host")
    manifest = tmp_path / "deps.json"
    tool = tmp_path / "tool"
    tool.write_text("first tool")
    tool.chmod(0o755)
    manifest.write_text(json.dumps({"deps": [{"id": "probe", "kind": "system", "check": [str(tool)]}]}))
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [manifest])
    calls: list[str] = []

    def satisfied(dep: deps_preflight.Dep) -> bool:
        calls.append(dep.id)
        return True

    now = [100_000.0]
    monkeypatch.setattr(deps_preflight, "satisfied", satisfied)
    monkeypatch.setattr(deps_preflight.time, "time", lambda: now[0])
    return {"manifest": manifest, "tool": tool, "calls": calls, "now": now}


@pytest.mark.feature("hive-deps-check-reuse")
def test_exit_one_can_satisfy_an_absent_dependency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    manifest = tmp_path / "deps.json"
    manifest.write_text(
        json.dumps(
            {
                "deps": [
                    {
                        "id": "removed-plugin",
                        "kind": "claude-plugin",
                        "install": [sys.executable, "-c", "pass"],
                        "state": "absent",
                        "check": [sys.executable, "-c", "raise SystemExit(1)"],
                    }
                ]
            }
        )
    )
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [manifest])
    assert deps_preflight._checked() == []
    records = events()
    assert any(event.get("reason") == "exit" and event.get("exit_code") == 1 for event in records)
    outcome = next(event for event in records if event.get("event") == "dependency")
    assert outcome["id"] == "removed-plugin"
    assert outcome["present"] is False
    assert outcome["satisfied"] is True
    assert records[-1]["failed"] == []


@pytest.mark.feature("hive-deps-check-reuse")
def test_interleaved_unsatisfied_failures_keep_dependency_and_run_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import skill_links

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    manifest = tmp_path / "deps.json"
    manifest.write_text(json.dumps({"deps": [{"id": "probe", "kind": "system", "check": ["python3"]}]}))
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [manifest])
    monkeypatch.setattr(deps_preflight.tool_deps, "missing_here", lambda: [])
    monkeypatch.setattr(skill_links, "dangling", lambda: [])
    barrier = threading.Barrier(2)

    def fail(argv: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        barrier.wait(timeout=10)
        return subprocess.CompletedProcess(argv, 1, stderr=b"private output")

    monkeypatch.setattr(deps_preflight.subprocess, "run", fail)
    with ThreadPoolExecutor(max_workers=2) as executor:
        full = executor.submit(deps_preflight._checked)
        outside = executor.submit(deps_preflight.unsatisfied)
        assert [dep.id for dep in full.result(timeout=15)] == ["probe"]
        assert [dep.id for dep in outside.result(timeout=15)] == ["probe"]
    records = events()
    failures = [event for event in records if event.get("reason") == "exit"]
    assert len(failures) == 2
    assert all(event["id"] == "probe" and event["pid"] == os.getpid() for event in failures)
    run = next(event["run_id"] for event in records if event.get("event") == "start")
    assert sum(event.get("run_id") == run for event in failures) == 1
    assert sum("run_id" not in event for event in failures) == 1
    assert "private output" not in deps_preflight.checks_log().read_text()
    assert deps_preflight._CHECK_CONTEXT.get() == {}


def events() -> list[dict[str, Any]]:
    return [json.loads(line) for line in deps_preflight.checks_log().read_text().splitlines()]


@pytest.mark.feature("hive-deps-check-reuse")
@pytest.mark.parametrize(
    "reason", ["missing", "invalid", "hostname", "manifest", "tools", "interpreter", "expired", "clock", "forced"]
)
def test_full_run_records_why_a_saved_result_was_not_reused(
    cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    deps_preflight.checked()
    if reason == "missing":
        deps_preflight._stamp().unlink()
    elif reason == "invalid":
        deps_preflight._stamp().write_text("{")
    elif reason == "hostname":
        monkeypatch.setattr(deps_preflight.socket, "gethostname", lambda: "second-host")
    elif reason == "manifest":
        cache["manifest"].write_text(cache["manifest"].read_text() + "\n")
    elif reason == "tools":
        cache["tool"].write_text("changed tool")
    elif reason == "interpreter":
        monkeypatch.setattr(deps_preflight.sys, "executable", str(cache["tool"]))
    elif reason == "expired":
        cache["now"][0] += deps_preflight.STAMP_TTL_SECONDS
    elif reason == "clock":
        cache["now"][0] -= 1
    if reason == "forced":
        deps_preflight._checked(force=True)
    else:
        deps_preflight.checked()
    starts = [event for event in events() if event.get("event") == "start"]
    finishes = [event for event in events() if event.get("event") == "finish"]
    assert len(starts) == len(finishes) == 2
    assert starts[-1]["reason"] == reason
    assert starts[0]["reason"] == "missing"
    assert starts[0]["run_id"] != starts[1]["run_id"]
    for start, finish in zip(starts, finishes, strict=True):
        assert finish["run_id"] == start["run_id"]
        assert finish["pid"] == start["pid"] == os.getpid()
        assert finish["started_at"] == start["ts"]
        assert finish["ts"] >= start["ts"]
        assert finish["checked"] == 1
        assert finish["failed"] == []
        assert start["caller"] == "checked"
        assert start["force"] is (reason == "forced" and start is starts[-1])
        assert finish["digest_before"] == start["digest_before"]
        assert finish["digest_after"]
        assert start["digest_after"]
        assert set(start["inputs"]) == {"manifest", "tools", "interpreter"}
        assert all(len(value) == 64 for value in start["inputs"].values())
    assert cache["calls"] == ["probe", "probe"]
    assert str(cache["tool"]) not in deps_preflight.checks_log().read_text()


@pytest.mark.feature("hive-deps-check-reuse")
def test_fresh_results_record_reuse_without_running_checks(cache: dict[str, Any]) -> None:
    deps_preflight.checked()
    for _ in range(60):
        deps_preflight.checked()
    assert cache["calls"] == ["probe"]
    reused = [event for event in events() if event.get("event") == "reuse"]
    assert len(reused) == 60
    for event in reused:
        assert event["caller"] == "checked"
        assert event["force"] is False
        assert event["pid"] == os.getpid()
        assert event["digest_before"] == event["digest_after"]
        assert event["reason"] == "fresh"


@pytest.mark.feature("hive-deps-check-reuse")
def test_separate_and_overlapping_callers_share_the_saved_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    calls = tmp_path / "calls"
    tool = tmp_path / "probe.py"
    tool.write_text(
        "import sys,time\nfrom pathlib import Path\nwith Path(sys.argv[1]).open('a') as f: f.write('check\\n')\ntime.sleep(0.2)\n"
    )
    manifest = tmp_path / "deps.json"
    manifest.write_text(
        json.dumps({"deps": [{"id": "probe", "kind": "system", "check": [sys.executable, str(tool), str(calls)]}]})
    )
    worker = (
        "import sys\nfrom pathlib import Path\nfrom scripts import deps_preflight as d\n"
        "d.manifest_paths=lambda: [Path(sys.argv[1])]\nassert [dep.id for dep in d.checked()] == ['probe']\n"
    )
    command = [sys.executable, "-c", worker, str(manifest)]
    processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, (stdout, stderr)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
    subprocess.run(command, check=True, capture_output=True, timeout=30)
    assert calls.read_text().splitlines() == ["check"]
    assert len([event for event in events() if event.get("run") == "full" and event.get("event") == "finish"]) == 1
