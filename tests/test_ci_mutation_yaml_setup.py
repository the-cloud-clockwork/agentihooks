import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_wiring
from tests import test_ci_gate_workflow

WORKFLOW = """name: sample
on: [push]
jobs:
  unit:
    steps: &steps
      - run: echo ok
  mirror:
    steps: *steps
"""


@pytest.mark.feature("mutation-stats-yaml-setup")
def test_workflow_setup_avoids_python_yaml_parsing_and_keeps_fresh_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(WORKFLOW)
    monkeypatch.setattr(test_ci_gate_workflow, "_ROOT", tmp_path)
    original = yaml.SafeLoader
    reads: list[str] = []

    def observe(stream: str) -> Any:
        reads.append(stream)
        return original(stream)

    monkeypatch.setattr(yaml, "SafeLoader", observe)
    for read in (lambda: ci_wiring.load(tmp_path)["test.yml"], test_ci_gate_workflow._workflow):
        first = read()
        assert first["name"] == "sample"
        assert first[True] == ["push"]
        steps = first["jobs"]["unit"]["steps"]
        assert steps == [{"run": "echo ok"}]
        assert first["jobs"]["mirror"]["steps"] is steps
        steps.append({"run": "changed"})
        assert read()["jobs"]["unit"]["steps"] == [{"run": "echo ok"}]
    assert reads == []


@pytest.mark.feature("mutation-stats-yaml-setup")
@pytest.mark.parametrize("content", ["jobs: [unterminated", "jobs: !!python/tuple [unsafe]"])
def test_safe_workflow_setup_still_rejects_invalid_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(content)
    monkeypatch.setattr(test_ci_gate_workflow, "_ROOT", tmp_path)
    for read in (lambda: ci_wiring.load(tmp_path), test_ci_gate_workflow._workflow):
        with pytest.raises(yaml.YAMLError):
            read()


@pytest.mark.feature("mutation-stats-yaml-setup")
def test_workflow_setup_falls_back_to_the_pure_loader_without_libyaml(tmp_path: Path) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(WORKFLOW)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.delattr(yaml, "CSafeLoader", raising=False)
            importlib.reload(ci_wiring)
            first = ci_wiring.load(tmp_path)["test.yml"]
            assert first[True] == ["push"]
            steps = first["jobs"]["unit"]["steps"]
            assert first["jobs"]["mirror"]["steps"] is steps
            steps.append({"run": "changed"})
            assert ci_wiring.load(tmp_path)["test.yml"]["jobs"]["unit"]["steps"] == [{"run": "echo ok"}]
            (folder / "test.yml").write_text("jobs: !!python/tuple [unsafe]")
            with pytest.raises(yaml.YAMLError):
                ci_wiring.load(tmp_path)
    finally:
        importlib.reload(ci_wiring)
