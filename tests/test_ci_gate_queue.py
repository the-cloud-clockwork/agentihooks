import copy
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import (
    ci_branch_lanes,
    ci_gate_queue,
    ci_queue_order,
    ci_reuse,
    ci_runner_trust,
    ci_wiring,
    gate_protected,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def complete():
    passed = [
        "select",
        "split",
        "test-count",
        "shard-check (3.12)",
        "coverage-ratchet",
        "unit (3.12, 2)",
        "unit (3.12, 7)",
    ]
    skipped = [
        "unit-lost",
        "unit rerun (${{ matrix.python-version }}, ${{ matrix.shard }})",
        "unit-selected",
        "lint",
        "docs",
        "sonar",
        "mutation-plan",
        "mutation-stats",
        "mutation",
        "swarm-image",
        "worker-image",
        "brain-smoke",
        "writer-lock",
        "kind-due",
        "helm-kind",
        "semgrep",
        "ledger-load",
        "stage-budget",
        "reuse",
        "dep-manifest",
    ]
    if "install-smoke" in ci_gate_queue.SKIPPED:
        skipped.append("install-smoke")
    return [
        {"id": index, "name": name, "status": "completed", "conclusion": result}
        for index, (name, result) in enumerate(
            [(name, "success") for name in passed] + [(name, "skipped") for name in skipped], 1
        )
    ]


def test_complete_queue_waits_for_the_shard_judge_and_every_inventory_row():
    jobs = complete()
    assert ci_gate_queue.verify(jobs, [2, 7])
    for index, job in enumerate(jobs):
        expected = job["name"] in ci_gate_queue.SKIPPED
        assert ci_gate_queue.verify(jobs[:index] + jobs[index + 1 :], [2, 7]) is expected
        pending = copy.deepcopy(jobs)
        pending[index].update(status="in_progress", conclusion=None)
        assert ci_gate_queue.verify(pending, [2, 7]) is expected


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "neutral", "skipped", None])
@pytest.mark.parametrize("name", ["select", "split", "test-count", "shard-check (3.12)", "unit (3.12, 7)"])
def test_a_failed_or_skipped_required_job_never_passes(name, conclusion):
    jobs = complete()
    next(job for job in jobs if job["name"] == name)["conclusion"] = conclusion
    with pytest.raises(ValueError) as failure:
        ci_gate_queue.verify(jobs, [2, 7])
    assert name in str(failure.value)


@pytest.mark.parametrize("name", ["lint", "reuse", "sonar", "unit-selected", "mutation", "helm-kind"])
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "timed_out"])
def test_a_promotion_or_pull_request_gate_result_never_decides_the_queue(name, conclusion):
    jobs = complete()
    next(job for job in jobs if job["name"] == name)["conclusion"] = conclusion
    assert ci_gate_queue.verify(jobs, [2, 7])


@pytest.mark.parametrize("name", ["select", "unit (3.12, 2)", "shard-check (3.12)"])
def test_duplicate_or_unplanned_shards_are_rejected(name):
    jobs = complete()
    duplicate = dict(next(job for job in jobs if job["name"] == name), id=900)
    with pytest.raises(ValueError, match=re.escape(name)):
        ci_gate_queue.verify(jobs + [duplicate], [2, 7])
    for extra in ["unit (3.12, 3)", "unit (3.11, 2)", "unit rerun (3.12, 3)"]:
        with pytest.raises(ValueError, match=re.escape(extra)):
            ci_gate_queue.verify(jobs + [dict(duplicate, name=extra)], [2, 7])


@pytest.mark.parametrize("shards", [[], [2, 2], [0], [-1], ["2"], [True]])
def test_a_missing_or_invalid_split_plan_is_red(shards):
    with pytest.raises(ValueError, match=re.compile("nonempty.*unique.*positive", re.I)):
        ci_gate_queue.verify(complete(), shards)


@pytest.mark.parametrize("original", ["failure", "cancelled"])
def test_recovery_requires_the_matching_successful_rerun_and_confirmed_loss(original):
    jobs = complete()
    next(job for job in jobs if job["name"] == "unit (3.12, 7)")["conclusion"] = original
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "success"
    jobs = [job for job in jobs if not job["name"].startswith("unit rerun")]
    rerun = {"id": 100, "name": "unit rerun (3.12, 7)", "status": "completed", "conclusion": "success"}
    assert ci_gate_queue.verify(jobs, [2, 7], lost=lambda job: True) is False
    assert ci_gate_queue.verify(jobs + [rerun], [2, 7], lost=lambda job: True)
    with pytest.raises(ValueError):
        ci_gate_queue.verify(jobs + [rerun], [2, 7], lost=lambda job: False)
    for result in ["failure", "cancelled", "skipped"]:
        with pytest.raises(ValueError):
            ci_gate_queue.verify(jobs + [dict(rerun, conclusion=result)], [2, 7], lost=lambda job: True)


@pytest.mark.parametrize("deferred", [False, True])
def test_only_the_reviewed_pair_of_event_names_and_canonical_watcher_normalizes(deferred):
    watcher = ci_gate_queue.watcher("runner", deferred=deferred)
    workflow = {
        "test.yml": {
            "jobs": {
                "gate-required": {
                    "name": ci_gate_queue.SUMMARY_NAME,
                    "runs-on": "runner",
                    "needs": [
                        "select",
                        "split",
                        "unit",
                        "unit-lost",
                        "unit-rerun",
                        "unit-selected",
                        "shard-check",
                        "test-count",
                        "coverage-ratchet",
                        "lint",
                        "docs",
                        "sonar",
                        "mutation-plan",
                        "mutation-stats",
                        "mutation",
                        "swarm-image",
                        "worker-image",
                        "brain-smoke",
                        "writer-lock",
                        "kind-due",
                        "helm-kind",
                        "semgrep",
                        "ledger-load",
                        "stage-budget",
                        "reuse",
                        "dep-manifest",
                        "queue-fail-fast",
                    ],
                },
                "queue-fail-fast": watcher,
                "reuse": {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"},
            }
        }
    }
    if "install-smoke" in ci_gate_queue.SKIPPED:
        workflow["test.yml"]["jobs"]["gate-required"]["needs"].append("install-smoke")
    normalized = ci_gate_queue.normalize(workflow)
    assert normalized["test.yml"]["jobs"]["gate-required"]["name"] == "Gate — Required"
    assert normalized["test.yml"]["jobs"]["queue-fail-fast"]["name"] == "queue-fail-fast"
    assert workflow["test.yml"]["jobs"]["gate-required"]["name"] == ci_gate_queue.SUMMARY_NAME
    for field, value in [("needs", []), ("steps", []), ("if", "true"), ("timeout-minutes", 100), ("runs-on", "other")]:
        changed = copy.deepcopy(workflow)
        changed["test.yml"]["jobs"]["queue-fail-fast"][field] = value
        with pytest.raises(ValueError):
            ci_gate_queue.normalize(changed)
    changed = copy.deepcopy(workflow)
    changed["test.yml"]["jobs"]["gate-required"]["name"] = "other"
    with pytest.raises(ValueError):
        ci_gate_queue.normalize(changed)
    announced = copy.deepcopy(workflow)
    announced["test.yml"]["jobs"]["gate-required"]["needs"].append("install-smoke")
    ci_gate_queue.normalize(announced)
    announced["test.yml"]["jobs"]["gate-required"]["needs"].append("dep-manifest")
    ci_gate_queue.normalize(announced)
    for typed in (False, True):
        lab = copy.deepcopy(announced)
        lab["test.yml"]["jobs"]["gate-required"]["needs"] += ["type-gate"] * typed + ["lab-verdict"]
        assert ci_gate_queue.normalize(lab)["test.yml"]["jobs"]["gate-required"]["name"] == "Gate — Required"
    announced["test.yml"]["jobs"]["gate-required"]["needs"].append("unannounced")
    with pytest.raises(ValueError):
        ci_gate_queue.normalize(announced)
    unlabelled = copy.deepcopy(workflow)
    unlabelled["test.yml"]["jobs"]["gate-required"]["needs"].remove("lint")
    unlabelled["test.yml"]["jobs"]["gate-required"]["needs"].append("lab-verdict")
    with pytest.raises(ValueError):
        ci_gate_queue.normalize(unlabelled)


@pytest.mark.parametrize("deferred", [False, True])
def test_the_early_watcher_binds_the_plan_and_uses_protected_code_and_app_quota(deferred):
    job = ci_gate_queue.watcher("runner", deferred=deferred)
    assert job["name"] == "${{ github.event_name == 'merge_group' && 'Gate — Required' || 'queue-fail-fast' }}"
    assert (
        ci_gate_queue.SUMMARY_NAME
        == "${{ github.event_name == 'merge_group' && 'Queue gate summary' || 'Gate — Required' }}"
    )
    assert job["needs"] == ["split", "select", "reuse", "admission"] + (["shard-check"] if deferred else [])
    assert job["runs-on"] == "runner"
    assert job["timeout-minutes"] == 60
    assert job["outputs"] == {"failed": "${{ steps.watch.outputs.failed }}"}
    assert (
        job["if"]
        == "${{ !cancelled() && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && (github.event_name != 'merge_group' || needs.reuse.outputs.reused != 'true') && github.event_name != 'pull_request' }}"
    )
    checkout, token, watch, cancel = job["steps"]
    assert set(token) == {"name", "id", "if", "uses", "with"}
    assert set(watch) == {"name", "id", "if", "env", "run"}
    assert set(cancel) == {"name", "if", "env", "run"}
    assert "token" in token["name"].lower()
    assert "queue gate" in watch["name"].lower()
    assert "queue run" in cancel["name"].lower()
    assert checkout == {
        "uses": "actions/checkout@v4",
        "if": "github.event_name == 'merge_group'",
        "with": {"ref": "${{ github.event.merge_group.base_sha }}", "persist-credentials": False},
    }
    assert token["uses"] == "actions/create-github-app-token@v3.2.0"
    assert token["id"] == "app-token"
    assert token["if"] == "github.event_name == 'merge_group'"
    assert token["with"] == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-actions": "write",
        "permission-contents": "read",
        "permission-pull-requests": "read",
    }
    assert watch["id"] == "watch"
    assert watch["if"] == "github.event_name == 'merge_group'"
    assert watch["env"] == {
        "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
        "QUEUE_PLAN": "${{ format('[{0}]', needs.split.outputs.queue_312) }}",
    }
    assert (
        watch["run"]
        == 'python3 -m scripts.ci_gate_queue || { echo "failed=queue verification" >> "$GITHUB_OUTPUT"; exit 1; }'
    )
    assert cancel["if"] == "failure() && github.event_name == 'merge_group'"
    assert cancel["env"] == {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"}
    assert cancel["run"] == 'gh run cancel "$GITHUB_RUN_ID" -R "$GITHUB_REPOSITORY"'


def test_protected_grading_accepts_the_exact_early_pair_and_rejects_any_weakened_watcher():
    import json
    from pathlib import Path

    from scripts import ci_runner_trust, ci_wiring, gate_protected

    root = Path(__file__).resolve().parents[1]
    policy = json.loads((root / ci_runner_trust.ACTORS).read_text())
    workflows = ci_wiring.load(root)
    config = json.loads((root / ci_wiring.CONFIG).read_text())
    candidate = copy.deepcopy(workflows)
    jobs = candidate["test.yml"]["jobs"]
    jobs["gate-required"]["name"] = ci_gate_queue.SUMMARY_NAME
    jobs["queue-fail-fast"] = ci_gate_queue.watcher(jobs["gate-required"]["runs-on"])
    assert gate_protected.grade(workflows, config, candidate, config, policy) == []
    assert ci_wiring.check(candidate, config) == []
    for field, value in [("needs", []), ("steps", []), ("if", "true")]:
        changed = copy.deepcopy(candidate)
        changed["test.yml"]["jobs"]["queue-fail-fast"][field] = value
        errors = gate_protected.grade(workflows, config, changed, config, policy)
        assert any("context pair" in error.lower() for error in errors)
        errors = ci_wiring.check(changed, config)
        assert any("context pair" in error.lower() for error in errors)


@pytest.mark.feature("protected-grader-pins-gate-names")
@pytest.mark.parametrize("plain", [False, True])
def test_protected_grading_refuses_an_added_gate_need_whatever_form_the_gate_names_take(plain: bool) -> None:
    from pathlib import Path

    from scripts import ci_runner_trust, ci_wiring, gate_protected

    root = Path(__file__).resolve().parents[1]
    policy = json.loads((root / ci_runner_trust.ACTORS).read_text())
    workflows = ci_wiring.load(root)
    config = json.loads((root / ci_wiring.CONFIG).read_text())
    assert gate_protected.grade(workflows, config, copy.deepcopy(workflows), config, policy) == []
    head = copy.deepcopy(workflows)
    jobs = head["test.yml"]["jobs"]
    if plain:
        jobs["gate-required"]["name"] = "Gate — Required"
        jobs["queue-fail-fast"]["name"] = "queue-fail-fast"
    jobs["gate-required"]["needs"].append("new-required-check")
    errors = gate_protected.grade(workflows, config, head, config, policy)
    assert any(("pins it" if plain else "inventory") in error for error in errors), errors


def test_api_waiting_shard_verification_remains_a_unit_dependent_for_lost_runner_recovery():
    from scripts import ci_lost_runner, ci_queue_retry

    workflow = {
        "jobs": {
            "unit": {},
            "split": {},
            "shard-check": {"needs": ["split"], "steps": [{"run": "python -m scripts.ci_gate_shards"}]},
            "gate-required": {"name": "Gate — Required", "needs": ["shard-check"]},
        }
    }
    assert {"shard-check", "Gate — Required"} <= ci_queue_retry.dependents(workflow)
    lost = {"name": "unit (3.12, 2)", "status": "in_progress"}
    waiting = {"name": "shard-check (3.12)", "status": "in_progress"}
    assert ci_lost_runner.stalled([lost, waiting], [lost], workflow) == (True, "runner lost on unit (3.12, 2)")


def test_reuse_recognizes_the_nonqueue_required_context_of_the_exact_name_pair():
    from scripts import ci_reuse

    workflow = {"jobs": {"gate-required": {"name": ci_gate_queue.SUMMARY_NAME, "needs": ["unit"]}, "unit": {}}}
    assert ci_reuse._passed(
        workflow, [{"name": "Gate — Required", "conclusion": "success"}, {"name": "unit", "conclusion": "success"}]
    )


def test_watch_waits_for_complete_attempt_jobs_and_rechecks_queue_identity(monkeypatch):
    reads, queries, sleeps = [], [], []
    first = [job for job in complete() if job["name"] != "shard-check (3.12)"]
    snapshots = iter([first, complete()])
    monkeypatch.setattr(
        ci_gate_queue,
        "read_jobs",
        lambda endpoint, size: reads.append((endpoint, size)) or next(snapshots),
        raising=False,
    )
    monkeypatch.setattr(
        ci_gate_queue,
        "api",
        lambda endpoint: (
            queries.append(endpoint)
            or [[{"ref": "refs/heads/gh-readonly-queue/dev/pr-1", "object": {"sha": "queue-head"}}]]
        ),
        raising=False,
    )
    monkeypatch.setattr(ci_gate_queue.time, "sleep", sleeps.append)
    ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/heads/gh-readonly-queue/dev/pr-1", "queue-head")
    assert reads == [("repos/owner/repo/actions/runs/123/attempts/2/jobs", 100)] * 2
    assert queries == ["repos/owner/repo/git/matching-refs/heads/gh-readonly-queue/dev/pr-1"] * 3
    assert sleeps == [15]


def test_watch_requests_the_jobs_listing_as_one_100_job_page(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"jobs": complete()}))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: [[{"ref": "refs/queue", "object": {"sha": "head"}}]])
    monkeypatch.setattr(ci_gate_queue.time, "sleep", lambda seconds: None)
    ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")
    assert commands == [["gh", "api", "repos/owner/repo/actions/runs/123/attempts/2/jobs?per_page=100&page=1"]]


@pytest.mark.parametrize(
    "refs", [[], [[{"ref": "other", "object": {"sha": "head"}}]], [[{"ref": "refs/queue", "object": {"sha": "other"}}]]]
)
def test_a_deleted_or_superseded_queue_group_never_passes(monkeypatch, refs):
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: refs, raising=False)
    with pytest.raises(ValueError, match=re.compile("queue group", re.I)):
        ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")


def test_missing_jobs_timeout_and_an_api_failure_never_claims_success(monkeypatch):
    monkeypatch.setattr(
        ci_gate_queue, "api", lambda endpoint: [[{"ref": "refs/queue", "object": {"sha": "head"}}]], raising=False
    )
    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: [], raising=False)
    clock = iter([0, 0, ci_gate_queue.DEADLINE_SECONDS])
    monkeypatch.setattr(ci_gate_queue.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ci_gate_queue.time, "sleep", lambda seconds: None)
    with pytest.raises(TimeoutError, match=re.compile("expected job", re.I)):
        ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")
    monkeypatch.setattr(ci_gate_queue.time, "monotonic", lambda: 0)
    monkeypatch.setattr(
        ci_gate_queue, "api", lambda endpoint: (_ for _ in ()).throw(RuntimeError("API unavailable")), raising=False
    )
    with pytest.raises(RuntimeError, match="API unavailable"):
        ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")


def test_shards_still_waiting_for_runners_at_twenty_minutes_keep_the_group_alive(monkeypatch):
    monkeypatch.setattr(
        ci_gate_queue, "api", lambda endpoint: [[{"ref": "refs/queue", "object": {"sha": "head"}}]], raising=False
    )
    polls = iter([[], complete()])
    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: next(polls), raising=False)
    clock = iter([0, 0, 1200])
    monkeypatch.setattr(ci_gate_queue.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ci_gate_queue.time, "sleep", lambda seconds: None)
    ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")


def test_the_verifier_deadline_ends_inside_the_queue_check_timeout():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    jobs = yaml.safe_load((root / ".github" / "workflows" / "test.yml").read_text())["jobs"]
    assert ci_gate_queue.DEADLINE_SECONDS < ci_queue_order.QUEUE_CHECK_TIMEOUT_SECONDS
    assert ci_gate_queue.DEADLINE_SECONDS < jobs["queue-fail-fast"]["timeout-minutes"] * 60
    shard_check = int(re.search(r"merge_group' && (\d+)", jobs["shard-check"]["timeout-minutes"])[1]) * 60
    assert ci_gate_queue.DEADLINE_SECONDS < shard_check < ci_queue_order.QUEUE_CHECK_TIMEOUT_SECONDS


def test_the_early_gate_rejects_a_changed_graded_job_inventory():
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    jobs = workflow["jobs"]
    jobs["gate-required"]["name"] = ci_gate_queue.SUMMARY_NAME
    jobs["queue-fail-fast"] = ci_gate_queue.watcher(jobs["gate-required"]["runs-on"])
    assert ci_gate_queue.normalize({"test.yml": workflow})
    jobs["gate-required"]["needs"].append("new-required-check")
    with pytest.raises(ValueError, match="inventory"):
        ci_gate_queue.normalize({"test.yml": workflow})


def _reviewed_pair(needs: list[str]) -> dict[str, dict[str, dict[str, object]]]:
    return {
        "test.yml": {
            "jobs": {
                "gate-required": {"name": ci_gate_queue.SUMMARY_NAME, "runs-on": "runner", "needs": needs},
                "queue-fail-fast": ci_gate_queue.watcher("runner"),
                "reuse": {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"},
            }
        }
    }


@pytest.mark.parametrize(
    "announced,added,accepted",
    [
        (True, (), True),
        (True, ("collect", "lint-actions"), True),
        (True, ("collect",), False),
        (True, ("lint-actions",), False),
        (False, ("collect", "lint-actions"), False),
    ],
    ids=["neither", "both", "collect alone", "lint-actions alone", "both without the announced gates"],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_the_early_gate_accepts_the_split_jobs_only_together(
    announced: bool, added: tuple[str, ...], accepted: bool
) -> None:
    inventory = ci_gate_queue.REQUIRED | ci_gate_queue.SKIPPED | {"unit", "unit-lost", "unit-rerun", "queue-fail-fast"}
    workflows = _reviewed_pair(sorted(inventory | (ci_gate_queue.ANNOUNCED if announced else set()) | set(added)))
    if accepted:
        assert ci_gate_queue.normalize(workflows)["test.yml"]["jobs"]["gate-required"]["name"] == "Gate — Required"
    else:
        with pytest.raises(ValueError, match="reviewed graded inventory"):
            ci_gate_queue.normalize(workflows)


@pytest.mark.parametrize(
    ("dropped", "accepted"),
    [("unit-selected", True), ("semgrep", False), ("unit", False), ("shard-check", False)],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_the_early_gate_lets_only_the_selected_tests_job_leave(dropped: str, accepted: bool) -> None:
    inventory = ci_gate_queue.REQUIRED | ci_gate_queue.SKIPPED | {"unit", "unit-lost", "unit-rerun", "queue-fail-fast"}
    workflows = _reviewed_pair(sorted((inventory | ci_gate_queue.ANNOUNCED | ci_gate_queue.SPLIT) - {dropped}))
    if accepted:
        assert ci_gate_queue.normalize(workflows)["test.yml"]["jobs"]["gate-required"]["name"] == "Gate — Required"
    else:
        with pytest.raises(ValueError, match="reviewed graded inventory"):
            ci_gate_queue.normalize(workflows)


@pytest.mark.feature("gate-required-split-jobs")
def test_the_early_gate_refuses_a_gate_that_names_no_needs() -> None:
    workflows = _reviewed_pair([])
    workflows["test.yml"]["jobs"]["gate-required"] = {"name": ci_gate_queue.SUMMARY_NAME, "runs-on": "runner"}
    with pytest.raises(ValueError, match="reviewed graded inventory"):
        ci_gate_queue.normalize(workflows)


def test_pending_originals_wait_without_misclassifying_started_recovery():
    jobs = complete()
    next(job for job in jobs if job["name"] == "unit (3.12, 7)").update(status="in_progress", conclusion=None)
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "success"
    assert ci_gate_queue.verify(jobs, [2, 7]) is False


def test_a_pending_recovery_matrix_placeholder_waits_for_expansion():
    jobs = complete()
    next(job for job in jobs if job["name"] == "unit (3.12, 7)")["conclusion"] = "failure"
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "success"
    next(job for job in jobs if job["name"].startswith("unit rerun")).update(status="queued", conclusion=None)
    assert ci_gate_queue.verify(jobs, [2, 7], lost=lambda job: True) is False


def test_main_binds_the_current_queue_attempt_and_exact_split_plan(monkeypatch):
    observed = []
    values = {
        "GITHUB_EVENT_NAME": "merge_group",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "4",
        "GITHUB_REF": "refs/queue",
        "GITHUB_SHA": "head",
        "QUEUE_PLAN": '[{"shard": 2}, {"shard": 7}]',
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ci_gate_queue, "watch", lambda *args: observed.append(args), raising=False)
    ci_gate_queue.main()
    assert observed == [("owner/repo", "123", "4", [2, 7], "refs/queue", "head")]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    with pytest.raises(ValueError, match="merge_group"):
        ci_gate_queue.main()


def test_watch_checks_queue_identity_again_after_every_gate_passed(monkeypatch):
    snapshots = iter([[[{"ref": "refs/queue", "object": {"sha": "head"}}]], []])
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: next(snapshots), raising=False)
    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: complete(), raising=False)
    with pytest.raises(ValueError, match=re.compile("queue group", re.I)):
        ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")


def test_reuse_resolves_the_watcher_nonqueue_name_as_well_as_the_required_context():
    from scripts import ci_reuse

    workflow = {
        "jobs": {
            "gate-required": {"name": ci_gate_queue.SUMMARY_NAME, "needs": ["unit", "queue-fail-fast"]},
            "unit": {},
            "queue-fail-fast": {"name": ci_gate_queue.GATE_NAME},
        }
    }
    jobs = [{"name": name, "conclusion": "success"} for name in ["Gate — Required", "unit", "queue-fail-fast"]]
    assert ci_reuse._passed(workflow, jobs)


@pytest.mark.parametrize("shards", [[], [2, 2], [True]])
def test_watch_rejects_an_invalid_plan_before_any_api_read(monkeypatch, shards):
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: (_ for _ in ()).throw(AssertionError("must not read")))
    with pytest.raises(ValueError):
        ci_gate_queue.watch("owner/repo", "123", "2", shards, "refs/queue", "head")


def paired():
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    jobs = workflow["jobs"]
    jobs["gate-required"]["name"] = ci_gate_queue.SUMMARY_NAME
    jobs["queue-fail-fast"] = ci_gate_queue.watcher(jobs["gate-required"]["runs-on"])
    return {"test.yml": workflow}


def test_a_positive_first_shard_and_ancillary_jobs_do_not_hide_inventory():
    jobs = complete()
    next(job for job in jobs if job["name"] == "unit (3.12, 2)")["name"] = "unit (3.12, 1)"
    ancillary = [{"name": "Gate — Required", "status": "in_progress"}, {"name": "test-summary", "status": "queued"}]
    assert ci_gate_queue.verify(ancillary + jobs, [1, 7]) is True


@pytest.mark.parametrize("name", ["unit (3.12, 2) (extra)", "unit rerun (3.12, 3)"])
def test_malformed_or_unplanned_jobs_are_rejected_before_missing_originals_finish(name):
    jobs = [job for job in complete() if job["name"] != "unit (3.12, 7)"]
    jobs.append({"name": name, "status": "completed", "conclusion": "success"})
    with pytest.raises(ValueError) as failure:
        ci_gate_queue.verify(jobs, [2, 7])
    assert name in str(failure.value)


def test_another_interpreter_cannot_replace_the_required_shard_checker():
    jobs = complete()
    next(job for job in jobs if job["name"] == "shard-check (3.12)")["name"] = "shard-check (3.11)"
    with pytest.raises(ValueError, match=re.escape("shard-check (3.11)")):
        ci_gate_queue.verify(jobs, [2, 7])


def test_recovery_placeholders_and_unneeded_reruns_report_their_rejection():
    jobs = complete()
    jobs.append({"name": "unit rerun (3.12, 2)", "status": "completed", "conclusion": "success"})
    with pytest.raises(ValueError, match=re.compile("lost original", re.I)):
        ci_gate_queue.verify(jobs, [2, 7])
    jobs = complete()
    next(job for job in jobs if job["name"] == "unit (3.12, 7)")["conclusion"] = "failure"
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "success"
    with pytest.raises(ValueError, match=re.compile("matrix.*lost original", re.I)):
        ci_gate_queue.verify(jobs, [2, 7], lost=lambda job: job["name"] == "unit (3.12, 7)")


def test_a_recovery_watch_uses_the_exact_job_repository_and_shared_loss_cache(monkeypatch):
    jobs = complete()
    original = next(job for job in jobs if job["name"] == "unit (3.12, 7)")
    original["conclusion"] = "failure"
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "success"
    jobs = [job for job in jobs if not job["name"].startswith("unit rerun")]
    jobs.append({"id": 100, "name": "unit rerun (3.12, 7)", "status": "completed", "conclusion": "success"})
    snapshots = iter([[job for job in jobs if job["name"] != "shard-check (3.12)"], jobs])
    caches = []

    def loss(repository, job, seen):
        assert repository == "owner/repo"
        assert job is original
        assert isinstance(seen, dict)
        if caches:
            assert seen is caches[0]
            assert seen[original["id"]] is True
        seen[original["id"]] = True
        caches.append(seen)
        return True

    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: next(snapshots))
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: [[{"ref": "refs/queue", "object": {"sha": "head"}}]])
    monkeypatch.setattr(ci_gate_queue, "logged_loss", loss)
    monkeypatch.setattr(ci_gate_queue.time, "sleep", lambda seconds: None)
    ci_gate_queue.watch("owner/repo", "123", "2", [2, 7], "refs/queue", "head")
    assert len(caches) == 2


def test_context_normalization_rejects_extra_partial_and_incomplete_forms():
    for change in ["extra", "summary", "missing-summary", "missing-needs"]:
        workflow = paired()
        jobs = workflow["test.yml"]["jobs"]
        if change == "extra":
            jobs["extra"] = {"name": ci_gate_queue.GATE_NAME}
        elif change == "summary":
            jobs["gate-required"]["name"] = "${{ true && 'Gate — Required' || 'other' }}"
        elif change == "missing-summary":
            jobs["extra"] = jobs.pop("gate-required")
        else:
            del jobs["gate-required"]["needs"]
        with pytest.raises(ValueError, match=re.compile("context pair|inventory", re.I)):
            ci_gate_queue.normalize(workflow)


@pytest.mark.parametrize("condition", [None, "true", "github.event_name == 'merge_group'", "missing-producer"])
def test_early_gate_compatibility_preserves_the_existing_producer_exclusion(condition):
    workflow = paired()
    assert ci_gate_queue.normalize(workflow)
    if condition is None:
        del workflow["test.yml"]["jobs"]["reuse"]["if"]
    elif condition == "missing-producer":
        del workflow["test.yml"]["jobs"]["reuse"]
    else:
        workflow["test.yml"]["jobs"]["reuse"]["if"] = condition
    with pytest.raises(ValueError, match=re.compile("reuse", re.I)):
        ci_gate_queue.normalize(workflow)


def test_a_stale_queue_group_emits_the_annotation_used_to_count_rebuilds(monkeypatch, capsys):
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: [])
    with pytest.raises(ValueError):
        ci_gate_queue.current("owner/repo", "refs/queue", "head")
    assert capsys.readouterr().out == "::error::queue group is no longer current\n"


def test_paired_names_and_api_waits_remain_exact_dependencies_of_originals_and_reruns():
    from scripts import ci_lost_runner, ci_queue_retry

    workflow = {
        "jobs": {
            "unit": {},
            "unit-rerun": {},
            "split": {},
            "shard-check": {"needs": ["split"], "steps": [{"run": "python -m scripts.ci_gate_shards"}]},
            "gate-required": {"name": ci_gate_queue.SUMMARY_NAME, "needs": ["shard-check", "queue-fail-fast"]},
            "queue-fail-fast": {
                "name": ci_gate_queue.GATE_NAME,
                "needs": ["split"],
                "steps": [{"run": "python3 -m scripts.ci_gate_queue"}],
            },
            "ordinary": {"steps": [{}]},
        }
    }
    names = ci_queue_retry.job_names(workflow)
    assert names == {
        "unit": "unit",
        "unit-rerun": "unit-rerun",
        "split": "split",
        "shard-check": "shard-check",
        "gate-required": "Queue gate summary",
        "queue-fail-fast": "Gate — Required",
        "ordinary": "ordinary",
    }
    assert ci_lost_runner.job_ids(workflow)["Gate — Required"] == "queue-fail-fast"
    assert ci_queue_retry.polling_jobs(workflow) == {"shard-check", "Gate — Required"}
    for root in ["unit", "unit-rerun"]:
        assert ci_queue_retry.dependents(workflow, root) == {"shard-check", "Gate — Required", "Queue gate summary"}
    for missing in ["gate-required", "queue-fail-fast"]:
        changed = copy.deepcopy(workflow)
        changed["jobs"][missing]["name"] = "other"
        expected = {key: value.get("name", key) for key, value in changed["jobs"].items()}
        assert ci_queue_retry.job_names(changed) == expected


def test_reuse_keeps_a_legacy_custom_watcher_display_name():
    from scripts import ci_reuse

    workflow = {
        "jobs": {
            "gate-required": {"name": "Gate — Required", "needs": ["queue-fail-fast"]},
            "queue-fail-fast": {"name": "custom watcher"},
        }
    }
    jobs = [{"name": name, "conclusion": "success"} for name in ["Gate — Required", "custom watcher"]]
    assert ci_reuse._passed(workflow, jobs)


@pytest.mark.feature("queue-gate-bare-shard-check")
def test_a_completed_skipped_bare_checker_is_valid_inventory() -> None:
    jobs = complete()
    checker = next(job for job in jobs if job["name"] == "shard-check (3.12)")
    checker.update(name="shard-check", conclusion="skipped")
    groups = ci_gate_queue.inventory(jobs, {"unit (3.12, 2)", "unit (3.12, 7)"})
    assert groups["shard-check"] == checker


@pytest.mark.feature("queue-gate-bare-shard-check")
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "timed_out", "neutral", None])
def test_a_bare_checker_with_any_other_result_is_rejected(conclusion: str | None) -> None:
    jobs = complete()
    checker = next(job for job in jobs if job["name"] == "shard-check (3.12)")
    checker.update(name="shard-check", conclusion=conclusion)
    with pytest.raises(ValueError, match="Unexpected shard checker: shard-check"):
        ci_gate_queue.inventory(jobs, {"unit (3.12, 2)", "unit (3.12, 7)"})


@pytest.mark.feature("queue-gate-bare-shard-check")
@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_an_unfinished_bare_checker_is_rejected(status: str) -> None:
    jobs = complete()
    checker = next(job for job in jobs if job["name"] == "shard-check (3.12)")
    checker.update(name="shard-check", status=status, conclusion="skipped")
    with pytest.raises(ValueError, match="Unexpected shard checker: shard-check"):
        ci_gate_queue.inventory(jobs, {"unit (3.12, 2)", "unit (3.12, 7)"})


@pytest.mark.feature("queue-gate-bare-shard-check")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
@pytest.mark.parametrize("checker_name", ["shard-check", "shard-check (3.12)"])
def test_a_skipped_checker_does_not_hide_the_failed_original(conclusion: str, checker_name: str) -> None:
    jobs = complete()
    next(job for job in jobs if job["name"] == "shard-check (3.12)").update(name=checker_name, conclusion="skipped")
    next(job for job in jobs if job["name"] == "unit (3.12, 7)")["conclusion"] = conclusion
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "failure"
    with pytest.raises(ValueError, match=re.escape("Original shard did not pass: unit (3.12, 7)")):
        ci_gate_queue.verify(jobs, [2, 7])


@pytest.mark.feature("queue-gate-bare-shard-check")
def test_a_skipped_bare_checker_never_passes_successful_originals() -> None:
    jobs = complete()
    next(job for job in jobs if job["name"] == "shard-check (3.12)").update(name="shard-check", conclusion="skipped")
    with pytest.raises(ValueError, match="Unexpected queue result: shard-check"):
        ci_gate_queue.verify(jobs, [2, 7])


@pytest.mark.feature("queue-gate-bare-shard-check")
def test_a_bare_checker_cannot_duplicate_the_matrix_checker() -> None:
    jobs = complete()
    jobs.append({"id": 100, "name": "shard-check", "status": "completed", "conclusion": "skipped"})
    with pytest.raises(ValueError, match="Duplicate queue job: shard-check"):
        ci_gate_queue.verify(jobs, [2, 7])


@pytest.mark.feature("queue-gate-bare-shard-check")
def test_the_watcher_names_the_timed_out_unit_with_a_skipped_bare_checker(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = complete()
    next(job for job in jobs if job["name"] == "shard-check (3.12)").update(name="shard-check", conclusion="skipped")
    next(job for job in jobs if job["name"] == "unit (3.12, 7)")["conclusion"] = "failure"
    next(job for job in jobs if job["name"] == "unit-lost")["conclusion"] = "failure"
    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: jobs)
    monkeypatch.setattr(ci_gate_queue, "current", lambda repository, ref, head: None)
    monkeypatch.setattr(ci_gate_queue, "logged_loss", lambda repository, job, seen: False)
    with pytest.raises(ValueError, match=re.escape("Original shard did not pass: unit (3.12, 7)")):
        ci_gate_queue.watch("owner/repo", "123", "1", [2, 7], "refs/heads/gh-readonly-queue/dev/pr-1", "queue-head")


FIRST = "!(github.ref == 'refs/heads/dev' && github.run_attempt == 1)"
ON_LAB = (
    "github.event_name == 'pull_request' || github.event_name == 'merge_group' || "
    "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
)
NOT_QUEUED = "github.event_name != 'merge_group' && github.event_name != 'pull_request'"
RESERVED = {
    "admission": ("github.event_name == 'workflow_dispatch'", f"github.event_name == 'workflow_dispatch' && {FIRST}"),
    "reuse": (NOT_QUEUED, f"{NOT_QUEUED} && {FIRST}"),
    "lab-authority": (ON_LAB, f"({ON_LAB}) && {FIRST}"),
    "lab-verdict": (ON_LAB, f"({ON_LAB}) && {FIRST}"),
    "gate-required": ("${{ always() }}", f"${{{{ always() && {FIRST} }}}}"),
    "test-summary": ("${{ always() }}", f"${{{{ always() && {FIRST} }}}}"),
}


def _refused(conditions: dict[str, str], base: dict[str, str] | None = None) -> list[str]:
    """The problems of a head whose Tests jobs carry the conditions, beside a base without a reserved first attempt."""
    workflows = ci_wiring.load(ROOT)
    before, after = copy.deepcopy(workflows), copy.deepcopy(workflows)
    plain = {name: condition for name, (condition, _) in RESERVED.items()}
    for side, given in ((before, base or {}), (after, conditions)):
        for name, condition in (plain | given).items():
            side["test.yml"]["jobs"][name]["if"] = condition
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    return gate_protected.grade(before, config, after, config, json.loads((ROOT / ci_runner_trust.ACTORS).read_text()))


@pytest.mark.feature("protected-grader-reserved-first-attempt")
def test_the_grader_takes_the_one_written_form_of_a_first_attempt_that_runs_no_job() -> None:
    kept = {name: form for name, (_, form) in RESERVED.items()}
    assert _refused({}) == []
    assert _refused(kept) == []
    assert _refused(kept, base=kept) == []
    assert _refused({}, base=kept) == []


@pytest.mark.feature("protected-grader-reserved-first-attempt")
@pytest.mark.parametrize("job", sorted(RESERVED))
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("github.run_attempt == 1", "github.run_attempt == 2"),
        ("github.run_attempt == 1", "github.run_attempt <= 2"),
        (" && github.run_attempt == 1", ""),
        ("github.ref == 'refs/heads/dev' && github.run_attempt", "github.run_attempt"),
        ("refs/heads/dev' && github.run_attempt", "refs/heads/main' && github.run_attempt"),
        (FIRST, f"{FIRST} && github.actor != 'x'"),
        (FIRST, f"({FIRST} || false)"),
        (FIRST, "(github.ref != 'refs/heads/dev' || github.run_attempt != 1)"),
    ],
    ids=[
        "the-second-attempt",
        "two-attempts",
        "every-attempt",
        "every-branch",
        "another-branch",
        "joined-by-and",
        "joined-by-or",
        "another-spelling",
    ],
)
def test_every_other_form_of_a_first_attempt_without_a_job_keeps_its_condition(job: str, old: str, new: str) -> None:
    form = RESERVED[job][1]
    assert old in form
    changed = form.replace(old, new)
    workflows = ci_wiring.load(ROOT)
    workflows["test.yml"]["jobs"]["reuse"]["if"] = NOT_QUEUED
    workflows["test.yml"]["jobs"][job]["if"] = changed
    if job == "reuse":
        with pytest.raises(ValueError, match="requires the existing whole queue reuse exclusion"):
            ci_gate_queue.normalize(workflows)
    else:
        assert ci_gate_queue.normalize(workflows)["test.yml"]["jobs"][job]["if"] == changed
    if job != "admission":
        assert _refused({job: changed}) != []


@pytest.mark.feature("protected-grader-reserved-first-attempt")
def test_no_seventh_job_other_workflow_or_swapped_condition_is_taken() -> None:
    workflows = ci_wiring.load(ROOT)
    for name in ("lint", "select", "promotion-ready"):
        guarded = copy.deepcopy(workflows)
        job = guarded["test.yml"]["jobs"][name]
        job["if"] = f"{job['if'].removesuffix(' }}')} && {FIRST} }}}}"
        assert FIRST in ci_gate_queue.normalize(guarded)["test.yml"]["jobs"][name]["if"]
    other = {"name": "Other", "jobs": {name: {"if": form} for name, (_, form) in RESERVED.items()}}
    assert ci_gate_queue.normalize({**workflows, "other.yml": other})["other.yml"] == other
    assert _refused({"reuse": RESERVED["admission"][1]}) != []
    assert _refused({"gate-required": RESERVED["reuse"][1]}) != []


QUEUE_STEPS = {"select": 6, "test-count": 1, "split": 4, "unit": 6, "unit-rerun": 6, "sonar": 1, "sonar-after-unit": 1}
PROVENANCE = len(ci_reuse.duration_provenance_steps())


def _queue_only(step: dict[str, Any]) -> bool:
    condition = str(step.get("if", ""))
    return "github.event_name == 'merge_group'" in condition and "== 'workflow_dispatch'" not in condition


def _without_queue_steps(workflows: dict[str, dict[Any, Any]]) -> tuple[dict[str, dict[Any, Any]], dict[str, int]]:
    """A copy without the steps only a merge queue runs, and how many each job lost. The steps the protected grader
    pins stay: the reuse job, the duration provenance that starts the select job, and the early watcher."""
    head = copy.deepcopy(workflows)
    cut: dict[str, int] = {}
    for name, job in head["test.yml"]["jobs"].items():
        steps = job.get("steps", [])
        pinned = {"reuse": len(steps), "queue-fail-fast": len(steps), "select": PROVENANCE}.get(name, 0)
        kept = steps[:pinned] + [step for step in steps[pinned:] if not _queue_only(step)]
        if len(kept) != len(steps):
            job["steps"], cut[name] = kept, len(steps) - len(kept)
    return head, cut


def _problems(base: dict[str, dict[Any, Any]], head: dict[str, dict[Any, Any]]) -> list[str]:
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    policy = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    return gate_protected.grade(base, config, head, config, policy) + ci_branch_lanes.problems(
        head["test.yml"], base["test.yml"]
    )


@pytest.mark.feature("protected-grader-queue-steps-may-leave")
def test_the_grader_accepts_the_tests_workflow_with_and_without_its_merge_queue_steps() -> None:
    workflows = ci_wiring.load(ROOT)
    without, cut = _without_queue_steps(workflows)
    assert cut == QUEUE_STEPS
    assert _problems(workflows, workflows) == []
    assert _problems(workflows, without) == []
    assert _problems(without, without) == []
    assert _problems(without, workflows) == []


def _cut_steps(job: str, count: int) -> Callable[[dict[str, Any]], None]:
    def change(jobs: dict[str, Any]) -> None:
        jobs[job]["steps"] = jobs[job]["steps"][count:]

    return change


@pytest.mark.feature("protected-grader-queue-steps-may-leave")
@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda jobs: jobs["gate-required"]["needs"].append("new-required-check"), "reviewed graded inventory"),
        (lambda jobs: jobs["gate-required"]["needs"].remove("lint"), "reviewed graded inventory"),
        (lambda jobs: jobs["gate-required"]["needs"].remove("unit-lost"), "reviewed graded inventory"),
        (_cut_steps("gate-required", 1), "changes its steps"),
        (_cut_steps("reuse", 1), "changes the protected reuse job"),
        (_cut_steps("select", 1), "without protected durations provenance"),
        (_cut_steps("queue-fail-fast", 1), "exact reviewed context pair"),
    ],
    ids=["added-need", "dropped-need", "dropped-queue-need", "gate-step", "reuse-step", "provenance", "watcher"],
)
def test_every_other_row_is_graded_the_same_without_the_merge_queue_steps(
    change: Callable[[dict[str, Any]], object], message: str
) -> None:
    workflows = ci_wiring.load(ROOT)
    kept, (without, _) = copy.deepcopy(workflows), _without_queue_steps(workflows)
    for head in (kept, without):
        change(head["test.yml"]["jobs"])
    found = _problems(workflows, without)
    assert any(message in problem for problem in found), found
    assert found == _problems(workflows, kept)
