import importlib
from pathlib import Path

import pytest
import yaml

from scripts import ci_wiring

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
def test_workflow_setup_uses_the_module_loader_and_keeps_fresh_values(tmp_path: Path) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(WORKFLOW)
    assert ci_wiring.LOADER is getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    first = ci_wiring.load(tmp_path)["test.yml"]
    assert first["name"] == "sample"
    assert first[True] == ["push"]
    steps = first["jobs"]["unit"]["steps"]
    assert steps == [{"run": "echo ok"}]
    assert first["jobs"]["mirror"]["steps"] is steps
    steps.append({"run": "changed"})
    assert ci_wiring.load(tmp_path)["test.yml"]["jobs"]["unit"]["steps"] == [{"run": "echo ok"}]


@pytest.mark.feature("mutation-stats-yaml-setup")
@pytest.mark.parametrize("content", ["jobs: [unterminated", "jobs: !!python/tuple [unsafe]"])
def test_safe_workflow_setup_still_rejects_invalid_yaml(tmp_path: Path, content: str) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(content)
    with pytest.raises(yaml.YAMLError):
        ci_wiring.load(tmp_path)


@pytest.mark.feature("mutation-stats-yaml-setup")
def test_workflow_setup_falls_back_to_the_pure_loader_without_libyaml(tmp_path: Path) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "test.yml").write_text(WORKFLOW)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.delattr(yaml, "CSafeLoader", raising=False)
            importlib.reload(ci_wiring)
            assert ci_wiring.LOADER is yaml.SafeLoader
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
