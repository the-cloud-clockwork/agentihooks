import pytest

from scripts import ci_reuse, gate_protected
from tests.test_gate_protected import _protected_pair

pytestmark = pytest.mark.unit
DEV_HISTORY = "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && 2147483647 || 0 }}"
NO_OLD_CONTENTS = DEV_HISTORY.replace("2147483647 || 0", "'blob:none' || ''")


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


def _dev_checkout_pair() -> list[dict[str, object]]:
    settings = {"ref": "dev", "fetch-depth": DEV_HISTORY, "filter": NO_OLD_CONTENTS, "persist-credentials": False}
    limits = {"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60"}
    name = "Check out dev without old file contents"
    checkout = {"uses": "actions/checkout@v4", "env": limits, "with": settings}
    return [
        {"name": name, "id": "checkout", "continue-on-error": True, **checkout},
        {"name": f"{name}, attempt 2", "if": "steps.checkout.outcome == 'failure'", **checkout},
    ]


@pytest.mark.feature("reuse-template-leaves-out-old-file-contents")
@pytest.mark.parametrize("dropped", [None, 0, 1])
def test_the_protected_grader_admits_the_reuse_job_without_old_file_contents_only_with_its_stall_limit_and_retry(
    dropped: int | None,
) -> None:
    base, head = _protected_pair()
    job = ci_reuse.retried_reuse_job()
    rest = [step for step in job["steps"] if step.get("uses") != "actions/checkout@v4"]
    checkouts = [step for index, step in enumerate(_dev_checkout_pair()) if index != dropped]
    head["jobs"]["reuse"] = {**job, "steps": [*checkouts, *rest]}
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    refusal = "The head changes the protected reuse job; the protected branch grades with its own."
    assert problems == ([] if dropped is None else [refusal])
