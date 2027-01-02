import json
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts.feature_checks import hive_receipt_by_tree


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize(
    ("receipt", "accepted"),
    [
        (
            {
                "tree": "candidate-tree",
                "inputs": {"hive-three": {"version": "current"}},
                "hives": {"hive-three": ["image:old"]},
            },
            True,
        ),
        (
            {
                "tree": "old-tree",
                "inputs": {"hive-three": {"version": "current"}},
                "hives": {"hive-three": ["image:old"]},
            },
            False,
        ),
        (
            {
                "tree": "candidate-tree",
                "inputs": {"hive-three": {"version": "old"}},
                "hives": {"hive-three": ["image:old"]},
            },
            False,
        ),
        ({"tree": "candidate-tree", "inputs": {"hive-three": {"version": "current"}}, "hives": {}}, False),
    ],
)
def test_landing_requires_the_candidate_tree_and_current_hive_pins(receipt: dict[str, object], accepted: bool) -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_profiles.matches(receipt, "candidate-tree", {"hive-three": {"version": "current"}}) is accepted


@pytest.mark.feature("hive-profile-compatibility")
def test_publication_stays_open_but_bundle_landing_requires_compatibility() -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks-bundle.git", True)
    assert not hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks-bundle.git", False)
    assert not hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks.git", True)


@pytest.mark.feature("hive-profile-compatibility")
def test_the_receipt_is_read_from_a_job_log_that_holds_escape_sequences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_prepush import hive_profiles

    receipt = {
        "tree": "candidate-tree",
        "inputs": {"hive-three": {"version": "current"}},
        "hives": {"hive-three": ["image:new"]},
    }
    answers = {
        ("git", "rev-parse"): "candidate-tree",
        ("git", "branch"): "candidate",
        (
            "gh",
            "repos/the-cloud-clockwork/agentihooks-bundle/actions/workflows/tests.yml/runs?per_page=100",
        ): json.dumps(
            {
                "workflow_runs": [
                    {
                        "id": 7,
                        "conclusion": "success",
                        "head_commit": {"tree_id": "candidate-tree"},
                        "head_repository": {"full_name": "the-cloud-clockwork/agentihooks-bundle"},
                    }
                ]
            }
        ),
        ("gh", "repos/the-cloud-clockwork/antoncore/commits/main"): "current-core",
        ("gh", "repos/the-cloud-clockwork/agentihooks-bundle/actions/runs/7/jobs"): json.dumps(
            {"jobs": [{"id": 9, "name": "hive-profiles", "conclusion": "success"}]}
        ),
    }

    def gh(_root: Path, *args: str) -> str:
        key = (args[0], args[2] if args[1] == "api" else args[1])
        if key in answers:
            return answers[key]
        assert key == ("gh", "repos/the-cloud-clockwork/agentihooks-bundle/actions/jobs/9/logs")
        if "--allow-escape-sequences" not in args:
            raise subprocess.CalledProcessError(1, args, stderr="the response contains terminal escape sequences")
        return f"\x1b[36mrender\x1b[0m\n2026-12-30T15:41:00Z {hive_profiles.MARKER}{json.dumps(receipt)}"

    monkeypatch.setattr(hive_profiles, "command", gh)
    monkeypatch.setattr(hive_profiles.hive_pins, "current", lambda *_args: {"hive-three": {"version": "current"}})
    assert hive_profiles.main(["--root", str(tmp_path)]) == 0


def _landing_with_receipt(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    receipt: dict[str, object],
    current: Mapping[str, object],
    conclusion: str = "success",
) -> int:
    from scripts.ci_prepush import hive_profiles

    repo = "the-cloud-clockwork/agentihooks-bundle"
    answers = {
        ("git", "rev-parse", "HEAD^{tree}"): "candidate-tree",
        ("git", "branch", "--show-current"): "candidate",
        ("gh", "api", "repos/the-cloud-clockwork/antoncore/commits/main", "--jq", ".sha"): "current-core",
        ("gh", "api", f"repos/{repo}/actions/workflows/tests.yml/runs?per_page=100"): json.dumps(
            {
                "workflow_runs": [
                    {
                        "id": 7,
                        "conclusion": "success",
                        "head_commit": {"tree_id": receipt["tree"]},
                        "head_repository": {"full_name": repo},
                    }
                ]
            }
        ),
        ("gh", "api", f"repos/{repo}/actions/runs/7/jobs", "--paginate"): json.dumps(
            {"jobs": [{"id": 9, "name": "hive-profiles", "conclusion": conclusion}]}
        ),
        ("gh", "api", f"repos/{repo}/actions/jobs/9/logs", "--allow-escape-sequences"): (
            hive_profiles.MARKER + json.dumps(receipt)
        ),
    }

    def command(_root: Path, *args: str) -> str:
        return answers[args]

    monkeypatch.setattr(hive_profiles, "command", command)
    monkeypatch.setattr(hive_profiles.hive_pins, "current", lambda *_args: current)
    return hive_profiles.main(["--root", str(root)])


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize("change", ["build", "values", "added", "removed"])
def test_a_moved_hive_requests_only_its_profile_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], change: str
) -> None:
    old = {"hive-three": {"version": "build-old", "values": [{"sha256": "image-old"}]}}
    current = {"hive-three": {"version": "build-new", "values": [{"sha256": "image-new"}]}}
    if change == "values":
        current["hive-three"]["version"] = "build-old"
    elif change == "added":
        current = {**old, "hive-four": {"version": "build-new"}}
    elif change == "removed":
        old = {**old, "hive-four": {"version": "build-old"}}
        current = {"hive-three": old["hive-three"]}
    receipt = {"tree": "candidate-tree", "inputs": old, "hives": {name: ["image:old"] for name in old}}

    assert _landing_with_receipt(tmp_path, monkeypatch, receipt, current) == 1
    output = capsys.readouterr().out
    assert "gh run rerun 7 --job 9 --repo the-cloud-clockwork/agentihooks-bundle" in output
    assert "gh workflow run tests.yml" not in output
    changed = "hive-four" if change in {"added", "removed"} else "hive-three"
    assert changed in output
    assert ("added" if change == "added" else "build-old") in output
    if change != "values":
        assert "build-new" in output or "removed" in output
    if change == "values":
        assert "image-old" in output and "image-new" in output


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize("missing", ["changed-bundle-tests", "images", "inputs", "failed-profile"])
def test_a_bundle_without_valid_same_tree_proof_still_requests_the_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    receipt: dict[str, object] = {
        "tree": "candidate-tree",
        "inputs": {"hive-three": {"version": "build-old"}},
        "hives": {"hive-three": ["image:old"]},
    }
    if missing == "changed-bundle-tests":
        receipt["tree"] = "tree-before-bundle-tests-changed"
    elif missing == "images":
        receipt["hives"] = {"hive-three": []}
    elif missing == "inputs":
        receipt["inputs"] = {}
    conclusion = "failure" if missing == "failed-profile" else "success"
    assert (
        _landing_with_receipt(tmp_path, monkeypatch, receipt, {"hive-three": {"version": "build-new"}}, conclusion) == 1
    )
    output = capsys.readouterr().out
    assert "gh workflow run tests.yml --repo the-cloud-clockwork/agentihooks-bundle --ref candidate" in output
    assert "gh run rerun" not in output


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize("run", [{}, {"conclusion": None, "status": "in_progress"}])
def test_a_green_receipt_of_the_tree_counts_from_another_branch(run: dict[str, object]) -> None:
    assert hive_receipt_by_tree.accepts(run)


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize(
    ("run", "receipt"),
    [
        (hive_receipt_by_tree.OTHER_TREE, {"tree": "other-tree"}),
        (hive_receipt_by_tree.OTHER_TREE, {}),
        ({}, {"tree": "other-tree"}),
        ({}, {"inputs": {"hive-three": {"version": "old"}}}),
        (hive_receipt_by_tree.RED, {}),
        ({"conclusion": "cancelled"}, {}),
        (hive_receipt_by_tree.FORK, {}),
        ({"head_repository": None}, {}),
    ],
)
def test_a_receipt_of_something_else_is_refused_on_any_branch(
    run: dict[str, object], receipt: dict[str, object]
) -> None:
    assert not hive_receipt_by_tree.accepts(run, receipt)


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize("found", [[], [7]])
def test_the_fresh_check_fails_on_a_search_by_branch_or_without_its_filters(
    monkeypatch: pytest.MonkeyPatch, found: list[int]
) -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_receipt_by_tree.finds()
    monkeypatch.setattr(hive_profiles, "runs_of", lambda *_args: found)
    assert not hive_receipt_by_tree.finds()


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize(
    "asked",
    ["gh workflow run tests.yml", "gh run rerun 7 --job 9", "gh run rerun 7 --job 9 or gh workflow run tests.yml"],
)
def test_the_fresh_check_fails_when_every_refusal_asks_the_same(monkeypatch: pytest.MonkeyPatch, asked: str) -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_receipt_by_tree.asks_hive_job_alone()
    request = hive_profiles.request

    def same(branch: str, inputs: dict[str, object], stale: tuple[int, int, dict[str, object]] | None) -> str:
        request(branch, inputs, stale)
        return asked

    monkeypatch.setattr(hive_profiles, "request", same)
    assert not hive_receipt_by_tree.asks_hive_job_alone()


@pytest.mark.feature("hive-profile-compatibility")
def test_a_reusable_publication_stamp_cannot_skip_hive_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_prepush import hive_profiles
    from scripts.swarm import landing

    monkeypatch.setattr(
        landing.publish, "git", lambda *_args: "https://github.com/the-cloud-clockwork/agentihooks-bundle.git"
    )
    monkeypatch.setattr(landing.ci_prepush, "lands", lambda _root: True)
    monkeypatch.setattr(hive_profiles, "verify", lambda _root: False)
    with pytest.raises(landing.SwarmError, match="pinned hive profile compatibility proof"):
        landing._check(tmp_path, "python", "candidate-head")
