import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import type_gate
from tests.test_type_gate import PYPROJECT

pytestmark = pytest.mark.unit

IMPORTS = {"hooks/user.py": "from hooks import lib\n", "hooks/far.py": "from hooks import user\n"}


def _tree(root: Path, files: dict[str, str], baseline: dict[str, int]) -> Path:
    for name, text in {"pyproject.toml": PYPROJECT, "hooks/__init__.py": "", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / type_gate.BASELINE).parent.mkdir(parents=True, exist_ok=True)
    (root / type_gate.BASELINE).write_text(json.dumps(baseline, indent=2) + "\n")
    return root


def _measured(monkeypatch: pytest.MonkeyPatch, counts: dict[str, int]) -> list[list[str] | None]:
    asked: list[list[str] | None] = []

    def measure(head: Path, files: list[str] | None = None) -> dict[str, int]:
        asked.append(files)
        return {path: counts[path] for path in files or [] if counts.get(path)}

    monkeypatch.setattr(type_gate, "measure", measure)
    monkeypatch.setattr(type_gate, "compared", lambda head, files, _allowed, *_found: measure(head, files))
    monkeypatch.setattr(type_gate, "settled", lambda _head, counted, _allowed: counted)
    monkeypatch.setattr(type_gate, "_basedpyright_version", lambda: type_gate.BASEDPYRIGHT_VERSION)
    return asked


def _refresh(base: Path, head: Path) -> int:
    return type_gate.main(["--write", "--base", str(base), "--head", str(head)])


def _layout_checker(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    runs: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        checked = command[command.index("--pythonpath") + 2 :]
        runs.append(checked)
        root = Path(str(kwargs["cwd"]))
        diagnostics = [
            {"file": str(root / path), "severity": "error"} for index, path in enumerate(checked) for _ in range(index)
        ]
        report = {"generalDiagnostics": diagnostics, "summary": {"filesAnalyzed": len(checked)}}
        return subprocess.CompletedProcess(command, 1, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    return runs


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_keeps_every_other_shared_baseline_entry_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    same = {**IMPORTS, "hooks/other.py": "y = 1\n", "hooks/zz.py": "w = 1\n"}
    recorded = {"hooks/far.py": 3, "hooks/gone.py": 2, "hooks/lib.py": 5, "hooks/other.py": 9, "hooks/user.py": 4}
    recorded["hooks/zz.py"] = 7
    base = _tree(tmp_path / "base", {**same, "hooks/lib.py": "x = 1\n", "hooks/gone.py": "z = 1\n"}, recorded)
    head = _tree(tmp_path / "head", {**same, "hooks/lib.py": "x = 2\n"}, recorded)
    others = ('"hooks/far.py"', '"hooks/other.py"', '"hooks/zz.py"')
    lines = (head / type_gate.BASELINE).read_text().splitlines()
    kept = [line for line in lines if line.strip().startswith(others)]
    asked = _measured(monkeypatch, {"hooks/far.py": 1, "hooks/lib.py": 2, "hooks/other.py": 1, "hooks/zz.py": 1})

    assert _refresh(base, head) == 0

    assert capsys.readouterr().out == ""
    assert asked == [["hooks/lib.py", "hooks/user.py"]]
    written = (head / type_gate.BASELINE).read_text()
    assert written == '{\n  "hooks/far.py": 3,\n  "hooks/lib.py": 2,\n  "hooks/other.py": 9,\n  "hooks/zz.py": 7\n}\n'
    assert kept == ['  "hooks/far.py": 3,', '  "hooks/other.py": 9,', '  "hooks/zz.py": 7']
    assert [line for line in written.splitlines() if line.strip().startswith(others)] == kept


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_that_drops_the_last_shared_baseline_entry_changes_only_the_comma_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    same = {"hooks/far.py": "w = 1\n", "hooks/other.py": "y = 1\n"}
    recorded = {"hooks/far.py": 3, "hooks/other.py": 9, "hooks/zz.py": 7}
    base = _tree(tmp_path / "base", {**same, "hooks/zz.py": "x = 1\n"}, recorded)
    head = _tree(tmp_path / "head", {**same, "hooks/zz.py": "x = 2\n"}, recorded)
    before = (head / type_gate.BASELINE).read_text().splitlines()
    asked = _measured(monkeypatch, {"hooks/far.py": 1, "hooks/other.py": 1})

    assert _refresh(base, head) == 0

    assert capsys.readouterr().out == ""
    assert asked == [["hooks/zz.py"]]
    after = (head / type_gate.BASELINE).read_text().splitlines()
    assert before == ["{", '  "hooks/far.py": 3,', '  "hooks/other.py": 9,', '  "hooks/zz.py": 7', "}"]
    assert after == ["{", '  "hooks/far.py": 3,', '  "hooks/other.py": 9', "}"]


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_keeps_every_other_record_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    same = {**IMPORTS, "hooks/other.py": "y = 1\n"}
    allowed = {"hooks/far.py": 3, "hooks/gone.py": 2, "hooks/lib.py": 5, "hooks/other.py": 9, "hooks/user.py": 4}
    base = _tree(tmp_path / "base", {**same, "hooks/lib.py": "x = 1\n", "hooks/gone.py": "z = 1\n"}, allowed)
    head = _tree(tmp_path / "head", {**same, "hooks/lib.py": "x = 2\n"}, {"hooks/lib.py": 5})
    records = head / "tests/type-baseline/hooks"
    records.mkdir(parents=True)
    for name in ("far", "gone", "other", "user"):
        (records / f"{name}.py.json").write_text(str(allowed[f"hooks/{name}.py"]) + "\n")
    for name in ("far", "other"):
        os.utime(records / f"{name}.py.json", ns=(1_000_000_000, 1_000_000_000))
    asked = _measured(monkeypatch, {"hooks/far.py": 1, "hooks/lib.py": 2, "hooks/other.py": 1, "hooks/user.py": 1})

    assert _refresh(base, head) == 0

    assert capsys.readouterr().out == ""
    assert asked == [["hooks/lib.py", "hooks/user.py"]]
    assert (head / type_gate.BASELINE).read_text() == '{\n  "hooks/lib.py": 2\n}\n'
    assert sorted(path.name for path in records.iterdir()) == ["far.py.json", "other.py.json", "user.py.json"]
    assert [(records / f"{name}.py.json").read_text() for name in ("far", "other", "user")] == ["3\n", "9\n", "1\n"]
    assert [(records / f"{name}.py.json").stat().st_mtime_ns for name in ("far", "other")] == [1_000_000_000] * 2
    assert type_gate.load(head) == {"hooks/far.py": 3, "hooks/lib.py": 2, "hooks/other.py": 9, "hooks/user.py": 1}


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_writes_the_full_refresh_counts_from_the_same_checker_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    same = {f"tests/test_{index:04}.py": "" for index in range(300)}
    same["tests/test_0100_user.py"] = "from hooks import lib\n"
    allowed = {"hooks/lib.py": 500, "tests/test_0100_user.py": 500}
    base = _tree(tmp_path / "base", {**same, "hooks/lib.py": "x = 1\n"}, allowed)
    head = _tree(tmp_path / "head", {**same, "hooks/lib.py": "x = 2\n"}, allowed)
    full = tmp_path / "full"
    shutil.copytree(head, full)
    runs = _layout_checker(monkeypatch)

    assert type_gate.main(["--write", "--head", str(full)]) == 0
    whole = sorted(runs)
    runs.clear()
    assert _refresh(base, head) == 0

    scoped = type_gate.load(head) or {}
    everything = type_gate.load(full) or {}
    assert scoped == {"hooks/lib.py": 1, "tests/test_0100_user.py": 103}
    assert {path: everything[path] for path in scoped} == scoped
    assert [len(checked) for checked in whole] == [125, 178]
    assert runs == [whole[0][:104]]


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_never_raises_an_entry_past_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    allowed = {"hooks/lib.py": 2, "hooks/user.py": 3}
    base = _tree(tmp_path / "base", {**IMPORTS, "hooks/lib.py": "x = 1\n"}, allowed)
    head = _tree(
        tmp_path / "head",
        {**IMPORTS, "hooks/lib.py": "x = 2\n", "hooks/new.py": "z = 1\n"},
        {"hooks/lib.py": 2, "hooks/user.py": 1},
    )
    asked = _measured(monkeypatch, {"hooks/lib.py": 5, "hooks/new.py": 4, "hooks/user.py": 2})

    assert _refresh(base, head) == 1

    assert capsys.readouterr().out == (
        "::error::hooks/lib.py has 5 type errors, more than the 2 the base allows\n"
        "::error::hooks/new.py has 4 type errors, more than the 0 the base allows\n"
    )
    assert asked == [["hooks/lib.py", "hooks/new.py", "hooks/user.py"]]
    written = type_gate.load(head) or {}
    assert written == {"hooks/lib.py": 2, "hooks/user.py": 2}
    assert all(count <= allowed.get(path, 0) for path, count in written.items())


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_a_scoped_refresh_clears_the_drift_the_gate_grades_on_an_entry_the_branch_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {**IMPORTS, "hooks/lib.py": "x = 1\n", "hooks/other.py": "y = 1\n"}
    base = _tree(tmp_path / "base", files, {"hooks/lib.py": 3, "hooks/other.py": 2})
    head = _tree(tmp_path / "head", files, {"hooks/lib.py": 1, "hooks/other.py": 2})
    asked = _measured(monkeypatch, {"hooks/lib.py": 3, "hooks/other.py": 1})
    gate = ["--base", str(base), "--head", str(head)]

    assert type_gate.main(gate) == 1
    drift = capsys.readouterr().out
    assert _refresh(base, head) == 0
    assert type_gate.main(gate) == 0

    assert asked == [["hooks/lib.py"], ["hooks/lib.py"], []]
    assert (head / type_gate.BASELINE).read_text() == '{\n  "hooks/lib.py": 3,\n  "hooks/other.py": 2\n}\n'
    assert drift == (
        "3 type errors in 1 files, 5 allowed, 1 errors\n"
        f"::error::{type_gate.BASELINE} records 1 type errors in hooks/lib.py, the head has 3; "
        "run python -m scripts.ci_prepush --refresh-types\n"
    )


@pytest.mark.feature("type-baseline-scoped-refresh")
@pytest.mark.parametrize("bare", ["base", "head"])
def test_a_scoped_refresh_without_a_base_or_head_baseline_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bare: str
) -> None:
    base = _tree(tmp_path / "base", {"hooks/lib.py": "x = 1\n"}, {"hooks/lib.py": 2})
    head = _tree(tmp_path / "head", {"hooks/lib.py": "x = 2\n"}, {"hooks/lib.py": 2})
    (tmp_path / bare / type_gate.BASELINE).unlink()
    asked = _measured(monkeypatch, {"hooks/lib.py": 1})

    assert _refresh(base, head) == 1

    assert capsys.readouterr().out == (
        "::error::a scoped refresh needs tests/TYPE_BASELINE.json in the base and the head\n"
    )
    assert asked == []
    assert type_gate.load(head) == (None if bare == "head" else {"hooks/lib.py": 2})
