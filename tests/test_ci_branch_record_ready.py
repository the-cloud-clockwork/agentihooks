import os
import subprocess
from pathlib import Path

import pytest

from tests.test_ci_branch_reuse_workflow import SAME_REPO, WRITER, _evaluate, _step

pytestmark = [pytest.mark.unit, pytest.mark.feature("branch-record-upload-readiness")]


@pytest.mark.parametrize("job", ["unit", "unit-rerun"])
@pytest.mark.parametrize("present,failed", [(True, False), (False, False), (True, True)])
def test_branch_uploads_follow_the_record_writer_without_hashing(
    tmp_path: Path, job: str, present: bool, failed: bool
) -> None:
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
