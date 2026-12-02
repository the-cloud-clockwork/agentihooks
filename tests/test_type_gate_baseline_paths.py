import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import type_gate
from tests.test_type_gate_tree import _fake_checker, _tree

pytestmark = pytest.mark.unit


def _baseline(root: Path, counts: dict[str, int], fragment: bool) -> None:
    if fragment:
        for source, count in counts.items():
            record = root / "tests/type-baseline" / f"{source}.json"
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(count))
    else:
        (root / type_gate.BASELINE).write_text(json.dumps(counts))


@pytest.mark.feature("type-baseline-existing-files")
@pytest.mark.parametrize("tree_mode", [False, True])
@pytest.mark.parametrize("fragment", [False, True])
@pytest.mark.parametrize("count", [0, 3])
@pytest.mark.parametrize("directory", [False, True])
def test_missing_baseline_files_are_named_before_measurement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tree_mode: bool,
    fragment: bool,
    count: int,
    directory: bool,
) -> None:
    counts = {"hooks/gone.py": count, "hooks/also_gone.py": 0}
    base = _tree(tmp_path / "base", {}, counts)
    head = _tree(tmp_path / "head", {}, {})
    _baseline(head, counts, fragment)
    if directory:
        (head / "hooks/gone.py").mkdir()
    _fake_checker(monkeypatch, [])
    args = ["--tree"] if tree_mode else ["--base", str(base)]
    with patch.object(type_gate, "measure", wraps=type_gate.measure) as measure:
        assert type_gate.main([*args, "--head", str(head)]) == 1
        measure.assert_not_called()
    output = capsys.readouterr().out
    assert "::error::" in output
    assert "hooks/also_gone.py" in output
    assert "hooks/gone.py" in output
    assert output.index("hooks/also_gone.py") < output.index("hooks/gone.py")


@pytest.mark.feature("type-baseline-existing-files")
@pytest.mark.parametrize("tree_mode", [False, True])
@pytest.mark.parametrize("fragment", [False, True])
@pytest.mark.parametrize("count", [0, 3])
def test_existing_baseline_files_stay_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tree_mode: bool, fragment: bool, count: int
) -> None:
    files = {"hooks/kept.py": "value: int = 1\n"}
    counts = {"hooks/kept.py": count}
    base = _tree(tmp_path / "base", files, counts)
    head = _tree(tmp_path / "head", files, {})
    _baseline(head, counts, fragment)
    diagnostics = [{"file": str(head / "hooks/kept.py"), "severity": "error"}] if count else []
    _fake_checker(monkeypatch, diagnostics)
    args = ["--tree"] if tree_mode else ["--base", str(base)]
    assert type_gate.main([*args, "--head", str(head)]) == 0


@pytest.mark.feature("type-baseline-existing-files")
def test_deleted_comparison_baseline_files_do_not_block_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _tree(tmp_path / "base", {}, {"hooks/deleted.py": 3})
    head = _tree(tmp_path / "head", {}, {})
    _fake_checker(monkeypatch, [])
    assert type_gate.main(["--base", str(base), "--head", str(head)]) == 0
