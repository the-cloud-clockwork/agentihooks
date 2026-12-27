import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import type_gate

pytestmark = pytest.mark.unit

OLD = "def old(value: int) -> str:\n    return value\n"
PLANTED = "\n\ndef planted(amount: int) -> str:\n    return amount\n"
_SETTINGS = "\n".join(f"{key} = {json.dumps(value)}" for key, value in type_gate.CONFIG.items())
PYPROJECT = f"[tool.basedpyright]\n{_SETTINGS}\n"


def _tree(root: Path, files: dict[str, str], baseline: dict[str, int]) -> Path:
    texts = {"pyproject.toml": PYPROJECT, str(type_gate.BASELINE): json.dumps(baseline), "hooks/__init__.py": ""}
    for name, text in {**texts, **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _grade(base: Path, head: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = type_gate.main(["--base", str(base), "--head", str(head)])
    return code, capsys.readouterr().out


def _error(path: Path, line: int) -> dict[str, Any]:
    return {"file": str(path), "severity": "error", "message": f"Wrong {line}", "range": {"start": {"line": line - 1}}}


def _fake_checker(monkeypatch: pytest.MonkeyPatch, diagnostics: list[dict[str, Any]]) -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        files = command[command.index("--pythonpath") + 2 :]
        head = Path(str(kwargs["cwd"]))
        matched = [item for item in diagnostics if Path(item["file"]).relative_to(head).as_posix() in files]
        report = {"generalDiagnostics": matched, "summary": {"filesAnalyzed": len(files)}}
        return subprocess.CompletedProcess(command, 1, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)


@pytest.mark.feature("type-proof-prints-messages")
def test_the_branch_grade_prints_the_message_and_line_of_a_planted_error_before_an_older_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = {"hooks/service.py": 1}
    base = _tree(tmp_path / "base", {"hooks/service.py": OLD}, baseline)
    head = _tree(tmp_path / "head", {"hooks/service.py": OLD + PLANTED}, baseline)
    code, out = _grade(base, head, capsys)
    assert code == 1
    message = 'Type "int" is not assignable to return type "str"'
    assert out.startswith(f"hooks/service.py:6: {message}\n")
    assert out.count(message) == out.count(f"\nhooks/service.py:2: {message}\n") + 1 == 2
    assert "::error::hooks/service.py has 2 type errors, more than the 1 the base allows\n" in out


@pytest.mark.feature("type-proof-prints-messages")
def test_a_long_report_shows_the_errors_on_new_lines_first_and_counts_the_ones_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    old = [f"old_{number} = {number}\n" for number in range(1, 61)]
    baseline = {"hooks/service.py": 60}
    base = _tree(tmp_path / "base", {"hooks/service.py": "".join(old)}, baseline)
    head = _tree(tmp_path / "head", {"hooks/service.py": "".join([*old, "planted = 1\n"])}, baseline)
    _fake_checker(monkeypatch, [_error(head / "hooks/service.py", line) for line in range(1, 62)])
    code, out = _grade(base, head, capsys)
    assert code == 1
    shown = [f"hooks/service.py:{line}: Wrong {line}" for line in [61, *range(1, 50)]]
    assert out.splitlines() == [
        *shown,
        "hooks/service.py: 11 more errors not shown; those on lines the base does not hold come first",
        "61 type errors in 1 files, 60 allowed, 2 errors",
        "::error::hooks/service.py has 61 type errors, more than the 60 the base allows",
        f"::error::{type_gate.BASELINE} records 60 type errors in hooks/service.py, the head has 61; "
        "run python -m scripts.ci_prepush --refresh-types",
    ]


@pytest.mark.feature("type-proof-prints-messages")
def test_a_file_at_its_allowed_errors_prints_no_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = {"hooks/held.py": 1}
    base = _tree(tmp_path / "base", {"hooks/held.py": "a = 1\n", "hooks/planted.py": ""}, baseline)
    head = _tree(tmp_path / "head", {"hooks/held.py": "a = 2\n", "hooks/planted.py": "b = 1\n"}, baseline)
    _fake_checker(monkeypatch, [_error(head / "hooks/held.py", 1), _error(head / "hooks/planted.py", 1)])
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert out.count("hooks/planted.py:1: Wrong 1\n") == 1
    assert "hooks/held.py" not in out
