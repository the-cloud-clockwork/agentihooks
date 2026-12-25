import pytest

from scripts import ci_reuse, gate_protected
from tests.test_gate_protected import _protected_pair

pytestmark = pytest.mark.unit
DEV_HISTORY = "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && 2147483647 || 0 }}"


@pytest.mark.feature("reuse-template-fetches-only-dev-history")
@pytest.mark.parametrize(
    ("depth", "admitted"),
    [(0, True), (DEV_HISTORY, True), (1, False), (7, False), (DEV_HISTORY.replace("|| 0", "|| 1"), False)],
)
def test_the_protected_grader_admits_the_reuse_job_with_only_the_history_of_dev_and_no_other_depth(
    depth: int | str, admitted: bool
) -> None:
    base, head = _protected_pair()
    for workflow, value in ((base, 0), (head, depth)):
        workflow["jobs"]["reuse"] = ci_reuse.retried_reuse_job()
        workflow["jobs"]["reuse"]["steps"][0]["with"]["fetch-depth"] = value
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    refusal = "The head changes the protected reuse job; the protected branch grades with its own."
    assert problems == ([] if admitted else [refusal])
