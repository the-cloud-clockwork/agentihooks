from pathlib import Path

import pytest
import yaml

from scripts import ci_cpu_quota

_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("raw", ["", "0", "-1", "1.85", "unknown"])
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_required_cpu_metadata_rejects_invalid_millicores(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", raw)
    with pytest.raises(SystemExit) as caught:
        ci_cpu_quota.requested_cpus()
    assert str(caught.value) == "CI_CPU_REQUEST_MILLICORES must be a positive integer"


@pytest.mark.parametrize(
    ("raw", "cpus", "source"),
    [(None, 1.85, "versioned queue request"), ("1", 0.001, "pod metadata"), ("1850", 1.85, "pod metadata")],
)
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_requested_cpu_records_exact_capacity_and_source(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raw: str | None, cpus: float, source: str
) -> None:
    monkeypatch.delenv("CI_CPU_REQUEST_MILLICORES", raising=False)
    if raw is not None:
        monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", raw)
    assert ci_cpu_quota.requested_cpus() == cpus
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"queue CPU request {cpus:g}: {source}\n"


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_only_queue_workers_use_the_requested_cpu_ceiling(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda: 5.0)
    monkeypatch.setattr(ci_cpu_quota.os, "sched_getaffinity", lambda _: set(range(16)))
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")
    monkeypatch.delenv("CI_CPU_REQUEST_LIMIT", raising=False)
    ci_cpu_quota.main()
    assert capsys.readouterr().out == "5\n"
    monkeypatch.setenv("CI_CPU_REQUEST_LIMIT", "1")
    ci_cpu_quota.main()
    captured = capsys.readouterr()
    assert captured.out == "2\n"
    assert "1.85" in captured.err


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_queue_coverage_slices_follow_the_actual_plan_total() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    step = next(s for s in workflow["jobs"]["unit"]["steps"] if s.get("name") == "Summarize the executed lines")
    assert step["env"]["TOTAL_SHARDS"] == "${{ matrix.total || 20 }}"
    assert '--slice "$SHARD/$TOTAL_SHARDS"' in step["run"]
