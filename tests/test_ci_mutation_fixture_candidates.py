from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation.runner import fixture_files


@pytest.mark.feature("mutation-fixture-candidate-once")
@pytest.mark.parametrize("sources", [1, 6])
def test_shared_fixture_candidates_are_checked_once_without_losing_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sources: int
) -> None:
    root, work = tmp_path / "repo", tmp_path / "work"
    (root / "tests").mkdir(parents=True)
    (root / "extra").mkdir()
    work.mkdir()
    fixture = root / "extra/value.json"
    fixture.write_text("{}")
    (root / "extra/other.txt").write_text("input")
    selected = []
    for index in range(sources):
        name = f"tests/test_input_{index}.py"
        (root / name).write_text(
            "from pathlib import Path\n"
            "ROOT = Path(__file__).resolve().parents[1]\n"
            "def test_input():\n"
            '    return (ROOT / "extra").rglob("*")\n'
        )
        selected.append(name)
    original = Path.relative_to
    checks = []

    def relative_to(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == fixture:
            checks.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "relative_to", relative_to)
    assert fixture_files(root, work, selected) == ["extra/other.txt", "extra/value.json"]
    assert checks == [fixture]
