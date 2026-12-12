import json
from pathlib import Path

import pytest
import yaml

from scripts import ci_cpu_quota
from tests import queue_shards

_ROOT = Path(__file__).resolve().parents[1]


def _corpus(tmp_path: Path, cases: int = 240) -> tuple[Path, dict[str, float]]:
    root = tmp_path / "repo"
    tests = root / "tests"
    tests.mkdir(parents=True)
    source = tests / "test_budget.py"
    source.write_text("\n".join(f"def test_case_{i}() -> None:\n    pass\n" for i in range(cases)))
    durations = {f"tests/test_budget.py::test_case_{i}": 100.0 for i in range(cases)}
    (root / ".test_durations").write_text(json.dumps(durations))
    (root / "collection.json").write_text(json.dumps(list(durations)))
    return root, durations


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_exact_request_needs_more_shards_than_a_rounded_up_cpu(tmp_path: Path) -> None:
    root, durations = _corpus(tmp_path, cases=270)
    durations = {node: 50.0 for node in durations}
    exact = queue_shards.matrix(root, {"3.12": durations}, cpu_request=1.85)
    rounded = queue_shards.matrix(root, {"3.12": durations}, cpu_request=2.0)
    assert 20 < len(exact) <= 24
    assert len(exact) > len(rounded)
    assert [leg["shard"] for leg in exact] == list(range(1, len(exact) + 1))
    assert {leg["total"] for leg in exact} == {len(exact)}
    assert max(leg["predicted_seconds"] for leg in exact) < 600
    assert {leg["cpu_request"] for leg in exact} == {1.85}


@pytest.mark.parametrize("peak", [535.0, 560.0])
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_selection_target_leaves_room_below_the_refusal_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], peak: float
) -> None:
    root, durations = _corpus(tmp_path, cases=1)
    monkeypatch.setattr(queue_shards, "_predicted", lambda durations, count, *rest: 580.0 if count < 24 else peak)
    plan = queue_shards.matrix(root, {"3.12": durations}, cpu_request=1.85)
    assert len(plan) == queue_shards.MAX_SHARDS
    assert max(leg["predicted_seconds"] for leg in plan) == peak
    assert "of 360s" in capsys.readouterr().out
    queue_shards._require_budget(560.0)
    with pytest.raises(SystemExit, match="600"):
        queue_shards._require_budget(600.0)


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_recorded_balancing_cost_uses_the_requested_cpu_without_changing_units() -> None:
    nodes = [f"tests/test_budget.py::test_case_{i}" for i in range(10)]
    durations = dict.fromkeys(nodes, 153.60013121187174)
    predicted = queue_shards._seconds(nodes, durations, {}, {"tests/test_budget.py": 1827934}, cpu_request=1.85)
    assert predicted == pytest.approx(835.7547815238331)


@pytest.mark.parametrize("count", [1, 24])
@pytest.mark.parametrize("predicted", [600.0, 720.0, 900.0])
@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_every_combined_plan_rejects_the_safe_deadline_at_any_count(
    monkeypatch: pytest.MonkeyPatch, count: int, predicted: float
) -> None:
    monkeypatch.setattr(queue_shards, "MAX_SHARDS", 24)
    plan = [
        {"python-version": "3.12", "shard": shard, "total": count, "predicted_seconds": predicted}
        for shard in range(1, count + 1)
    ]
    with pytest.raises(SystemExit, match="600"):
        queue_shards.main(["combine", "--plans", json.dumps(plan)[1:-1]])


@pytest.mark.feature("queue-plan-fits-requested-cpu")
def test_queue_split_consumes_exact_requested_millicores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = _corpus(tmp_path)
    monkeypatch.setenv("CI_CPU_REQUEST_MILLICORES", "1850")
    output = root / "output"
    queue_shards.main(
        [
            "--root",
            str(root),
            "--collection",
            str(root / "collection.json"),
            "--version",
            "3.12",
            "--output",
            str(output),
        ]
    )
    legs = json.loads("[" + output.read_text().split("=", 1)[1] + "]")
    assert {leg["cpu_request"] for leg in legs} == {1.85}
    assert 20 < len(legs) <= queue_shards.MAX_SHARDS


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
