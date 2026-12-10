import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests import test_ci_branch_reuse_workflow as workflow
from tests.test_ci_branch_reuse_workflow import SAME_REPO, WRITER, _evaluate, _step

pytestmark = pytest.mark.unit


def _assert_readiness(tmp_path: Path, job: str, present: bool, failed: bool) -> None:
    tmp_path.mkdir(exist_ok=True)
    record = tmp_path / "branch-record/record.json"
    if present:
        record.parent.mkdir()
        record.write_text("{}")
    output = tmp_path / "output"
    output.touch()
    writer = _step(job, WRITER[0])
    script = f"python() {{ return {int(failed)}; }}\n" + writer["run"]
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == int(failed), result.stderr
    ready = present and not failed
    assert output.read_text() == ("ready=true\n" if ready else "")
    for name in WRITER[1:]:
        condition = _step(job, name)["if"]
        assert "hashFiles" not in condition
        values = {**SAME_REPO, f"steps.{writer['id']}.outputs.ready": "true" if ready else ""}
        assert _evaluate(condition.removeprefix("always() && "), values) is ready


@pytest.mark.feature("branch-record-upload-readiness")
@pytest.mark.parametrize("job", ["unit", "unit-rerun"])
@pytest.mark.parametrize("present,failed", [(True, False), (False, False), (True, True)])
def test_branch_uploads_follow_the_record_writer_without_hashing(
    tmp_path: Path, job: str, present: bool, failed: bool
) -> None:
    _assert_readiness(tmp_path, job, present, failed)


@pytest.mark.feature("branch-record-upload-readiness")
@pytest.mark.parametrize(
    "fault",
    [
        "no-output",
        "ignore-file",
        "early-output",
        "record-unguarded",
        "coverage-unguarded",
        "record-hash",
        "coverage-hash",
    ],
)
def test_readiness_regression_rejects_workflow_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    document = yaml.safe_load(workflow.WORKFLOW.read_text())
    steps = document["jobs"]["unit"]["steps"]
    writer = next(step for step in steps if step.get("name") == WRITER[0])
    emit = 'echo "ready=true" >> "$GITHUB_OUTPUT"'
    if fault == "no-output":
        writer["run"] = writer["run"].replace(emit, "true")
    elif fault == "ignore-file":
        writer["run"] = writer["run"].replace(
            "[[ -f branch-record/record.json ]]", "[[ -n branch-record/record.json ]]"
        )
    elif fault == "early-output":
        writer["run"] = emit + "\n" + writer["run"].replace(emit, "true")
    else:
        name = WRITER[1] if fault.startswith("record-") else WRITER[2]
        upload = next(step for step in steps if step.get("name") == name)
        guard = "steps.branch-record.outputs.ready == 'true'"
        replacement = "hashFiles('branch-record/record.json') != ''" if fault.endswith("-hash") else "'true' == 'true'"
        upload["if"] = upload["if"].replace(guard, replacement)
    planted = tmp_path / "mutated.yml"
    planted.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(workflow, "WORKFLOW", planted)
    with pytest.raises(AssertionError):
        for index, (present, failed) in enumerate([(True, False), (False, False), (True, True)]):
            _assert_readiness(tmp_path / str(index), "unit", present, failed)
