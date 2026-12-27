import json
from pathlib import Path

import pytest

from scripts.ci_duration_history import combine
from tests import dev_durations

pytestmark = [pytest.mark.unit, pytest.mark.feature("queue-duration-history")]


def _restore(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    samples: list[dict[str, dict[str, float]]],
    collected: list[str],
) -> dict[str, float]:
    history = root / "history"
    history.mkdir()
    for index, sample in enumerate(samples):
        folder = history / str(index)
        folder.mkdir()
        for name, durations in sample.items():
            (folder / name).write_text(json.dumps(durations))
    monkeypatch.setattr(dev_durations, "_ROOT", root)
    collection = root / "collected.json"
    collection.write_text(json.dumps(collected))
    dev_durations.main(["3.12", str(root / "restored"), "--collection", str(collection), "--history", str(history)])
    return json.loads((root / ".test_durations").read_text())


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
    actual = _restore(tmp_path, monkeypatch, samples, ["t.py::a", "t.py::b"])
    assert actual == {"t.py::a": expected[0], "t.py::b": expected[1]}


@pytest.mark.feature("queue-duration-history")
def test_queue_duration_history_fills_each_sample_before_combining_and_keeps_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = [
        {".test_durations": {"t.py::a": 100.0, "t.py::b": 8.0}, ".test_durations-3.12": {"t.py::a": 4.0}},
        {".test_durations": {"t.py::a": 10.0, "t.py::b": 14.0, "t.py::c": 30.0}},
        {".test_durations": {"t.py::a": 20.0, "t.py::b": 24.0}},
    ]
    actual = _restore(tmp_path, monkeypatch, samples, ["t.py::a", "t.py::b", "t.py::c", "t.py::new"])
    assert actual == {"t.py::a": 10.0, "t.py::b": 14.0, "t.py::c": 22.0, "t.py::new": 14.0}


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
def test_queue_duration_history_combines_measured_samples() -> None:
    samples = [
        {"t.py::a": 90.0, "t.py::b": 2.0},
        {"t.py::a": 10.0, "t.py::b": 8.0},
        {"t.py::a": 12.0, "t.py::b": 4.0},
    ]
    assert combine(samples, ["t.py::a", "t.py::b", "t.py::new"]) == {
        "t.py::a": 12.0,
        "t.py::b": 4.0,
        "t.py::new": 9.0,
    }
    with pytest.raises(ValueError, match=r"^No passed dev push run supplied queue durations$"):
        combine([], ["t.py::a"])
