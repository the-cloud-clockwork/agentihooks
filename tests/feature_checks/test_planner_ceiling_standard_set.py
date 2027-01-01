"""The session check of the planner ceiling sees a script that reads the old batch chart or names no problem."""

from pathlib import Path

import pytest

from scripts.feature_checks import planner_ceiling_standard_set
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
SCRIPT = Path("scripts", "ci_batch_runner_ceiling.py")


@pytest.mark.feature("mutation-planner-batch-runner-pool")
def test_the_planner_ceiling_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["planner-ceiling-standard-set"] is planner_ceiling_standard_set.holds
    assert planner_ceiling_standard_set.holds() is True


@pytest.mark.feature("mutation-planner-batch-runner-pool")
@pytest.mark.parametrize(
    ("line", "broken"),
    [("values-oss.yaml", "values-oss-batch.yaml"), ("if ours <= theirs:", "if True:")],
    ids=["the old batch chart", "no comparison"],
)
def test_the_planner_ceiling_check_fails_on_a_broken_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, line: str, broken: str
) -> None:
    source = (planner_ceiling_standard_set.ROOT / SCRIPT).read_text()
    assert source.count(line) == 1
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "__init__.py").touch()
    (tmp_path / SCRIPT).write_text(source.replace(line, broken))
    monkeypatch.setattr(planner_ceiling_standard_set, "ROOT", tmp_path)
    assert planner_ceiling_standard_set.holds() is False
