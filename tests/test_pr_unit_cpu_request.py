import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import yaml

from scripts import ci_cpu_quota
from tests import conftest


def _step(job: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    return next(step for step in workflow["jobs"][job]["steps"] if step.get("id") == "tests")


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize("job", ["unit", "unit-selected", "unit-rerun"])
def test_unit_legs_keep_the_worker_helper(job: str) -> None:
    command = _step(job)["run"]
    assert "workers=$(python -m scripts.ci_cpu_quota)" in command
    assert '-n "$workers"' in command
    assert "-n auto" not in command


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize(
    "job,event,expected",
    [
        ("unit", "pull_request", "request"),
        ("unit", "merge_group", "1"),
        ("unit", "push", ""),
        ("unit", "workflow_dispatch", ""),
        ("unit-selected", "pull_request", "floor"),
    ],
)
def test_pull_request_unit_legs_enable_the_request_limit(job: str, event: str, expected: str) -> None:
    flag = _step(job)["env"].get("CI_CPU_REQUEST_LIMIT", "")
    if flag.startswith("${{"):
        expression = flag.removeprefix("${{").removesuffix("}}")
        program = f"const github = {{event_name: {json.dumps(event)}}}; process.stdout.write(String({expression}));"
        flag = subprocess.check_output(["node", "-e", program], text=True)
    assert flag == expected


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize(
    "millicores,quota,expected", [("1850", 5.0, 1), ("3000", 5.0, 3), ("3500", 2.5, 2), ("500", 5.0, 1), (None, 5.0, 5)]
)
def test_pr_workers_round_the_pod_request_down(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    millicores: str | None,
    quota: float,
    expected: int,
) -> None:
    monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda: quota)
    monkeypatch.setattr(ci_cpu_quota.os, "sched_getaffinity", lambda _: set(range(16)))
    monkeypatch.setenv("CI_CPU_REQUEST_LIMIT", "floor")
    if millicores is None:
        monkeypatch.delenv("CI_CPU_REQUEST_MILLICORES", raising=False)
    else:
        monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", millicores)
    ci_cpu_quota.main()
    assert capsys.readouterr().out == f"{expected}\n"


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize("millicores,quota,expected", [("1850", 5.0, 2), ("1850", 1.5, 1), (None, 5.0, 5)])
def test_full_pr_workers_use_the_pod_request_when_available(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    millicores: str | None,
    quota: float,
    expected: int,
) -> None:
    monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda: quota)
    monkeypatch.setattr(ci_cpu_quota.os, "sched_getaffinity", lambda _: set(range(16)))
    monkeypatch.setenv("CI_CPU_REQUEST_LIMIT", "request")
    if millicores is None:
        monkeypatch.delenv("CI_CPU_REQUEST_MILLICORES", raising=False)
    else:
        monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", millicores)
    ci_cpu_quota.main()
    assert capsys.readouterr().out == f"{expected}\n"


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize(
    "mode,quota,expected", [("floor", 5.0, 1), ("floor", 0.5, 1), ("request", 5.0, 2), ("request", 1.5, 1)]
)
def test_full_pr_planner_uses_the_runtime_worker_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    quota: float,
    expected: int,
) -> None:
    monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda: quota)
    monkeypatch.setattr(ci_cpu_quota.os, "sched_getaffinity", lambda _: set(range(16)))
    monkeypatch.setenv("CI_CPU_REQUEST_LIMIT", mode)
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")
    monkeypatch.delenv("QUEUE_SHARDS", raising=False)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("def test_x() -> None:\n    pass\n")
    (tmp_path / ".test_durations").write_text(json.dumps({"tests/test_a.py::test_x": 1.0}))
    config = SimpleNamespace(rootpath=tmp_path, stash=pytest.Stash(), getoption=lambda name: "1/2")
    config.stash[conftest.REUSED] = (frozenset(), frozenset())
    config.stash[conftest.REUSED_SOURCE] = ""
    planner = Mock(wraps=conftest.assign_nodes)
    monkeypatch.setattr(conftest, "assign_nodes", planner)
    ci_cpu_quota.main()
    assert capsys.readouterr().out == f"{expected}\n"
    conftest._shard_files(config)
    assert planner.call_args is not None
    assert planner.call_args.args[3] == expected


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
def test_queue_rerun_keeps_the_full_unit_worker_step() -> None:
    assert _step("unit-rerun") == _step("unit")
