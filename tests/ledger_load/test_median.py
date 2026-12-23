import json
from pathlib import Path

import pytest
import yaml

from scripts import ci_load_ratio
from tests.ledger_load import median, shard
from tests.ledger_load.test_shard import log, measure

RECORDED = [
    [1.000, 0.994, 0.907, 0.999, 1.264],
    [1.113, 0.982, 0.995, 1.013, 1.005],
]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize("ratios", RECORDED)
def test_recorded_noisy_shards_pass_the_unchanged_bound(ratios: list[float]) -> None:
    history = json.loads(shard.HISTORY.read_text())
    assert shard.ratio_bounds(history) == {"cpu_ms_per_request": 1.1}
    assert ci_load_ratio.grade(ratios, 1.1) == []


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_real_slowdown_of_all_five_shards_is_red() -> None:
    assert ci_load_ratio.grade([1.15] * 5, 1.1) == ["median head over base ratio 1.150x exceeds the 1.1x bound"]
    assert ci_load_ratio.grade([1.1] * 5, 1.1) == []


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize("ratios", [[1.0] * 4, [1.0] * 6, [1.0] * 4 + [None], [1.0] * 4 + [float("nan")]])
def test_missing_extra_or_unmeasured_shards_are_red(ratios: list[float | None]) -> None:
    assert ci_load_ratio.grade(ratios, 1.1)


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_command_grades_first_side_by_side_measurements_and_requires_every_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = [tmp_path / f"load-pair-{number}" for number in range(1, 6)]
    argv = ["--pairs", *map(str, folders)]
    for folder, ratio in zip(folders, RECORDED[0], strict=True):
        folder.mkdir()
        (folder / "base.log").write_text(log(measure(30.0)))
        (folder / "head.log").write_text(log(measure(30.0 * ratio), measure(300.0)))
    assert median.main(argv) == 0
    assert "median 0.999x" in capsys.readouterr().out
    for folder in folders:
        (folder / "head.log").write_text(log(measure(34.5)))
    assert median.main(argv) == 1
    assert "median head over base ratio 1.150x" in capsys.readouterr().out
    (folders[-1] / "head.log").unlink()
    assert median.main(argv) == 1
    assert "not measured" in capsys.readouterr().out
    (folders[-1] / "head.log").write_text(log(measure(34.5)))
    (folders[-1] / "base.log").write_text(log(measure(0.0)))
    assert median.main(argv) == 1


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_grade_job_refuses_failed_shards_and_grades_the_five_ratios() -> None:
    workflow = yaml.safe_load(Path(".github/workflows/hierarchy-cpu.yml").read_text())
    assert workflow["jobs"]["load"]["strategy"]["matrix"]["pair"] == [1, 2, 3, 4, 5]
    steps = workflow["jobs"]["grade"]["steps"]
    step = next(step for step in steps if "tests.ledger_load.median" in step.get("run", ""))
    assert step["if"] == "${{ !cancelled() && needs.input-key.outputs.hit != 'true' }}"
    assert "load-evidence/load-pair-{1,2,3,4,5}" in step["run"]
    failure = next(step for step in steps if step.get("env", {}).get("LOAD_RESULT") == "${{ needs.load.result }}")
    assert '[[ "$LOAD_RESULT" == success && "$HIERARCHY_RESULT" == success ]]' in failure["run"]
