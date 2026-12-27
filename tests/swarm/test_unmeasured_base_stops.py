"""A Tests run started on a branch never runs its shards without a measured base."""

import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import unmeasured_base_stops as played
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("branch-check-stops-without-measured-base")
def test_a_base_with_a_measured_run_is_taken_as_it_is() -> None:
    assert played.looked_up(ROOT, (played.LATER, played.BASE, played.NEAR))[0] == played.BASE


@pytest.mark.feature("branch-check-stops-without-measured-base")
@pytest.mark.parametrize("measured", [(played.NEAR, played.FAR), (played.LATER, played.FAR, played.NEAR)])
def test_a_base_without_one_gives_way_to_its_newest_measured_ancestor(measured: tuple[str, ...]) -> None:
    taken, said = played.looked_up(ROOT, measured)
    assert taken == played.NEAR, said


@pytest.mark.feature("branch-check-stops-without-measured-base")
@pytest.mark.parametrize("measured", [(), (played.LATER,)], ids=["nothing", "only-a-later-commit"])
def test_a_base_without_a_measured_ancestor_ends_red_with_the_reason(measured: tuple[str, ...]) -> None:
    taken, said = played.looked_up(ROOT, measured)
    assert taken == ""
    assert "::error::No measured dev push Tests run" in said
    assert played.REASON in said


@pytest.mark.feature("branch-check-stops-without-measured-base")
def test_the_gate_on_dev_takes_no_ancestor() -> None:
    taken, said = played.looked_up(ROOT, (played.NEAR,), "dev")
    assert taken == ""
    assert played.REASON not in said


@pytest.mark.feature("branch-check-stops-without-measured-base")
@pytest.mark.parametrize(
    ("event", "ref", "selection", "starts"),
    [
        ("workflow_dispatch", "refs/heads/feature", "failure", False),
        ("workflow_dispatch", "refs/heads/feature", "success", True),
        ("workflow_dispatch", "refs/heads/dev", "failure", True),
        ("workflow_dispatch", "refs/heads/dev", "success", True),
        ("merge_group", "refs/heads/gh-readonly-queue/dev/pr-1-a", "failure", True),
        ("pull_request", "refs/pull/1/merge", "failure", True),
    ],
)
def test_only_a_branch_check_whose_selection_failed_starts_no_shard(
    event: str, ref: str, selection: str, starts: bool
) -> None:
    assert played.shards_start(ROOT, event, ref, selection) is starts


@pytest.mark.feature("branch-check-stops-without-measured-base")
def test_the_fresh_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["branch-check-stops-without-base"] is played.stops
    assert played.stops()


@pytest.mark.feature("branch-check-stops-without-measured-base")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('if [[ "$GITHUB_REF_NAME" != dev ]]; then', "if false; then"),
        ('if [[ "$GITHUB_REF_NAME" != dev ]]; then', "if true; then"),
        ("needs.select.result != 'success' && '3.12'", "needs.select.result == 'none' && '3.12'"),
    ],
    ids=["no-ancestor-is-asked", "the-gate-asks-too", "the-shards-start"],
)
def test_the_check_fails_once_a_repair_is_taken_out(tmp_path: Path, old: str, new: str) -> None:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    shutil.copy(ROOT / ".github/workflows/test.yml", workflows)
    text = (workflows / "test.yml").read_text()
    assert text.count(old) == 1
    (workflows / "test.yml").write_text(text.replace(old, new))
    assert not played.stops(tmp_path)
