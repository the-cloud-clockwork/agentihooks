import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.dep_inputs import DepInputs


def recorded(root: Path, count: int = 8) -> DepInputs:
    recorder = DepInputs(root / "inputs", root)
    recorder.children.mkdir(parents=True)
    for name in ("shared.txt", "fixture.txt", "child.txt", "own.txt"):
        (root / name).write_text(name)
    recorder.shared[0].add(str(root / "shared.txt"))
    recorder.shared[1].add("shared.reason")
    fixture_log = recorder.children / "fixture"
    fixture_log.write_text(str(root / "child.txt") + "\n")
    for index in range(count):
        test = f"test_sample.py::test_{index}"
        recorder.tests[test] = [
            {str(root / "own.txt"), str(root / "shared.txt")},
            {"test.reason"} if index % 2 else set(),
        ]
        recorder.fixtures[test] = {"fixture"}
        recorder.escaping["fixture"] = {"fixture.reason"}
        recorder.fixture_inputs[test] = [[{str(root / "fixture.txt")}, set(), {fixture_log}]]
        recorder.logs[test] = recorder.children / f"test-{index}"
        recorder.logs[test].write_text(str(root / "child.txt") + "\n")
    return recorder


@pytest.mark.feature("dep-tail-finalization")
def test_finalization_keeps_complete_and_incremental_records(tmp_path: Path) -> None:
    recorder = recorded(tmp_path)
    expected = []
    for index, test in enumerate(recorder.tests):
        expected.append(
            json.dumps(
                {
                    "test": test,
                    "files": ["child.txt", "fixture.txt", "own.txt", "shared.txt"],
                    "escapes": True,
                    "reasons": sorted({"shared.reason", "fixture.reason"} | ({"test.reason"} if index % 2 else set())),
                }
            )
        )
        recorder.finish(test)
    recorder.pytest_sessionfinish(None)
    [session] = recorder.folder.glob("*.jsonl")
    assert session.read_text() == "".join(line + "\n" for line in expected)
    assert recorder.finished.read_text() == session.read_text()


@pytest.mark.feature("dep-tail-finalization")
def test_shared_checks_follow_live_file_and_symlink_changes(tmp_path: Path) -> None:
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    target = tmp_path / "target.txt"
    link = tmp_path / "link.txt"
    link.symlink_to(target)
    recorder.shared[0].update(map(str, (target, link)))
    assert recorder.shared_relative() == set()
    target.write_text("first")
    assert recorder.shared_relative() == {"target.txt", "link.txt"}
    target.unlink()
    assert recorder.shared_relative() == set()
    target.mkdir()
    assert recorder.shared_relative() == set()
    target.rmdir()
    target.write_text("second")
    assert recorder.shared_relative() == {"target.txt", "link.txt"}
    recorder.children.mkdir(parents=True)
    child = tmp_path / "child.txt"
    child.write_text("child")
    (recorder.children / f"{os.getpid()}-shared").write_text(str(child) + "\n")
    assert recorder.shared_relative() == {"target.txt", "link.txt", "child.txt"}


@pytest.mark.feature("dep-tail-finalization")
def test_invalid_and_missing_input_names_stay_excluded(tmp_path: Path) -> None:
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    assert recorder.relative({str(tmp_path / "missing.txt"), str(tmp_path / "\0.txt")}) == []


@pytest.mark.feature("mutation-stats-read-evidence")
def test_a_recorded_folder_keeps_its_name_after_it_is_removed(tmp_path: Path) -> None:
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    folder = tmp_path / "notes"
    folder.mkdir()
    opened = {str(folder) + "/", str(tmp_path / "\0") + "/"}
    folder.rmdir()
    assert recorder.relative(opened) == ["notes/"]


@pytest.mark.feature("dep-tail-finalization")
def test_internal_file_checks_skip_metadata_instrumentation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = recorded(tmp_path, 1)
    calls = []
    metadata = recorder.metadata

    def observed(operation: Callable[..., object], path: object, *args: object, **kwargs: object) -> object:
        calls.append(path)
        return metadata(operation, path, *args, **kwargs)

    monkeypatch.setattr(recorder, "metadata", observed)
    recorder.observe_metadata()
    try:
        recorder.relative({str(tmp_path / "own.txt")})
        recorder.shared_relative()
    finally:
        recorder.metadata_patches.undo()
    assert {str(tmp_path / "own.txt"), str(tmp_path / "shared.txt")}.isdisjoint(map(os.fspath, calls))


@pytest.mark.feature("dep-tail-finalization")
def test_final_flush_checks_each_overlapping_path_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = recorded(tmp_path, 32)
    calls = Counter()
    original = recorder.stat

    def measured(path: str) -> os.stat_result:
        calls[path] += 1
        return original(path)

    monkeypatch.setattr(recorder, "stat", measured)
    recorder.pytest_sessionfinish(None)
    assert calls == Counter({str(tmp_path / name): 1 for name in ("own.txt", "child.txt", "fixture.txt", "shared.txt")})
    (tmp_path / "own.txt").unlink()
    previous = set(recorder.folder.glob("*.jsonl"))
    recorder.pytest_sessionfinish(None)
    [latest] = set(recorder.folder.glob("*.jsonl")) - previous
    assert calls == Counter({str(tmp_path / name): 2 for name in ("own.txt", "child.txt", "fixture.txt", "shared.txt")})
    assert all("own.txt" not in json.loads(line)["files"] for line in latest.read_text().splitlines())
