import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import kept, runner


def row(name: str, status: str = "killed") -> dict[str, Any]:
    return {"name": name, "status": status, "lines": [], "fingerprint": ""}


def archive(entries: dict[str, Any]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as packed:
        packed.writestr(kept.RECORD, json.dumps(entries))
    return output.getvalue()


@pytest.mark.feature("mutation-gate-keeps-results")
def test_deadline_keeps_finished_rows_and_reserves_report_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    calls: list[float] = []
    clock = [0.0]

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int | None:
        calls.append(timeout)
        if "scripts.ci_mutation.selection" in command:
            (cwd / "mutants").mkdir()
            (cwd / "mutants/a.py.meta").write_text("{}")
            clock[0] += timeout
            return None
        (cwd / "results.json").write_text(json.dumps({"scripts/a.py": [row("scripts.a.x_f__mutmut_1")]}))
        return 0

    monkeypatch.setattr(runner, "prepare_workspace", lambda *args: None)
    monkeypatch.setattr(runner, "run_process", process)
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    result, reason = runner.mutate_files(
        tmp_path, work, {"scripts/a.py": ({2}, ["tests/test_a.py"])}, 1080, (0, 1), None
    )
    assert reason == "over budget"
    assert result["scripts/a.py"][0]["status"] == "killed"
    assert calls == [1020, 60]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_partial_results_remain_visible_when_the_file_is_unfinished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/a.py").write_text("def f(x):\n    return x + 1\n")
    monkeypatch.setattr(runner, "select_tests", lambda *args: ["tests/test_a.py"])
    monkeypatch.setattr(
        runner, "mutate_files", lambda *args: ({"scripts/a.py": [row("scripts.a.x_f__mutmut_1")]}, "over budget")
    )
    result = runner.run_gate(tmp_path, {"scripts/a.py": {2}}, tmp_path / "out", 1080)
    assert result["failed"]
    assert result["not_mutated"] == [{"path": "scripts/a.py", "reason": "over budget"}]
    assert result["graded"][0]["rows"][0]["status"] == "killed"


@pytest.mark.feature("mutation-gate-keeps-results")
def test_split_mutant_is_kept_only_after_every_unit_arrives(tmp_path: Path) -> None:
    name = "scripts.a.x_f__mutmut_1"
    report = {
        "keys": {"scripts/a.py": "exact:a"},
        "expected": {name: {"path": "scripts/a.py", "units": 2}},
        "planned": {"scripts/a.py": 2},
        "units": [{"path": "scripts/a.py", "rows": [row(name, "survived")]}],
        "not_mutated": [],
    }
    target = tmp_path / "kept.json"
    kept.save(tmp_path, target, [report], {})
    assert not kept.settled(json.loads(target.read_text())["exact:a"]["rows"])
    report["units"][0]["rows"].append(row(name, "survived"))
    kept.save(tmp_path, target, [report], {})
    assert kept.settled(json.loads(target.read_text())["exact:a"]["rows"])


@pytest.mark.feature("mutation-gate-keeps-results")
def test_partial_artifacts_union_without_losing_a_finished_mutant() -> None:
    a, b = "scripts.a.x_f__mutmut_1", "scripts.a.x_f__mutmut_2"
    store: dict[str, list[dict[str, Any]]] = {}
    pending = {**row(a, "not checked"), "pending": True}
    kept.merge_record(store, archive({"key": {"path": "scripts/a.py", "partial": True, "rows": [pending, row(b)]}}))
    kept.merge_record(store, archive({"key": {"path": "scripts/a.py", "partial": True, "rows": [row(a)]}}))
    assert {item["name"] for item in store["key"]} == {a, b}
    assert kept.settled(store["key"])
