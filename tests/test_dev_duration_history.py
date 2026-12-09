import json
import subprocess
from pathlib import Path

import pytest
import yaml

from tests import dev_durations

pytestmark = [pytest.mark.unit, pytest.mark.feature("queue-duration-history")]


def _restore(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    samples: list[dict[str, dict[str, float]]],
    collected: list[str],
    failure: bool = False,
) -> tuple[dict[str, float], list[list[str]]]:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert kwargs == {"check": True, "capture_output": True, "text": True}
        if command[1] == "api":
            assert command[2] == (
                "repos/owner/repo/actions/workflows/test.yml/runs?branch=dev&event=push&status=success&per_page=3"
            )
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"workflow_runs": [{"id": i + 1} for i in range(len(samples))]})
            )
        assert command[1:3] == ["run", "download"]
        assert command[4:8] == ["--repo", "owner/repo", "--name", "durations-merged"]
        if failure:
            raise subprocess.CalledProcessError(1, command)
        folder = Path(command[command.index("--dir") + 1])
        folder.mkdir(parents=True, exist_ok=True)
        for name, durations in samples[int(command[3]) - 1].items():
            (folder / name).write_text(json.dumps(durations))
        return subprocess.CompletedProcess(command, 0, "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(dev_durations, "_ROOT", root)
    collection = root / "collected.json"
    collection.write_text(json.dumps(collected))
    dev_durations.main(
        ["3.12", str(root / "restored"), "--collection", str(collection), "--history", "--repository", "owner/repo"]
    )
    return json.loads((root / ".test_durations").read_text()), calls


@pytest.mark.parametrize("count,expected", [(1, [90.0, 2.0]), (2, [50.0, 5.0]), (3, [12.0, 4.0])])
@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_uses_each_test_median(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, expected: list[float]
) -> None:
    samples = [
        {".test_durations": {"t.py::a": 90.0, "t.py::b": 2.0}},
        {".test_durations": {"t.py::a": 10.0, "t.py::b": 8.0}},
        {".test_durations": {"t.py::a": 12.0, "t.py::b": 4.0}},
    ][:count]
    actual, calls = _restore(tmp_path, monkeypatch, samples, ["t.py::a", "t.py::b"])
    assert actual == {"t.py::a": expected[0], "t.py::b": expected[1]}
    assert len(calls) == count + 1
    assert len({call[-1] for call in calls[1:]}) == count


@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_fills_each_sample_before_combining_and_keeps_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = [
        {".test_durations": {"t.py::a": 100.0, "t.py::b": 8.0}, ".test_durations-3.12": {"t.py::a": 4.0}},
        {".test_durations": {"t.py::a": 10.0, "t.py::b": 14.0, "t.py::c": 30.0}},
        {".test_durations": {"t.py::a": 20.0, "t.py::b": 24.0}},
    ]
    actual, _ = _restore(tmp_path, monkeypatch, samples, ["t.py::a", "t.py::b", "t.py::c", "t.py::new"])
    assert actual == {"t.py::a": 10.0, "t.py::b": 14.0, "t.py::c": 22.0, "t.py::new": 14.0}


@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_keeps_a_failed_download_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        _restore(tmp_path, monkeypatch, [{".test_durations": {"t.py::a": 1.0}}], ["t.py::a"], failure=True)
    assert not (tmp_path / ".test_durations").exists()


@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_refuses_an_empty_success_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="passed dev push"):
        _restore(tmp_path, monkeypatch, [], ["t.py::a"])


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_refuses_invalid_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: float
) -> None:
    with pytest.raises(ValueError):
        _restore(tmp_path, monkeypatch, [{".test_durations": {"t.py::a": value}}], ["t.py::a"])


@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_runs_from_the_group_head_after_collection() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["split"]["steps"]
    checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    plan = next(step for step in steps if step.get("id") == "queue-size")
    command = next(line for line in plan["run"].splitlines() if "tests.dev_durations" in line)
    assert '--history --repository "$GITHUB_REPOSITORY"' in command
    assert "--collection collected.json" in command
    assert plan["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
