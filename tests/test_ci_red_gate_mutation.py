"""A dev gate that is already red skips the mutation work it has not started, and still ends red."""

import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DEV_GATE = {"event_name": "workflow_dispatch", "ref": "refs/heads/dev", "base_ref": ""}
BRANCH_GATE = {**DEV_GATE, "ref": "refs/heads/diffcheck/plant"}
PULL_REQUEST = {"event_name": "pull_request", "ref": "refs/pull/1/merge", "base_ref": "dev"}
STAGES = ("mutation-probe", "mutation-shard")
OUTPUTS = {
    "mutation-plan": {"shards": "[0, 1]", "stats_parts": "[0, 1, 2, 3, 4]", "collected": "false", "forwarded": "false"},
    "mutation-refine": {"shards": "[0, 1]", "probe": "true", "probe_shards": "[0]"},
}
PROBE_CHECKS = {
    "lint",
    "lint-actions",
    "type-gate",
    "tick-pattern-tree",
    "docs",
    "test-count",
    "collect",
    "semgrep",
    "writer-lock",
    "install-smoke",
    "brain-smoke",
    "ledger-load",
    "feature-suite",
    "split",
}
SHARD_CHECKS = PROBE_CHECKS | {"unit", "helm-kind", "worker-image", "swarm-image"}
LATE = {"sonar", "sonar-after-unit", "dep-manifest", "stage-budget", "queue-fail-fast", "launch-hotfix"}
LONG = {"type-gate-tree", "tick-scale", "shard-check", "coverage-ratchet", "hierarchy-cpu"}
SAVE = "Save the test stats of a gate whose shards were skipped"


@cache
def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def _runs(condition: str, results: dict[str, str], github: dict[str, str]) -> bool:
    def value(match: re.Match[str]) -> str:
        job, field = match["job"], match["field"]
        return repr(results[job] if field == "result" else OUTPUTS.get(job, {}).get(field.partition(".")[2], ""))

    body = condition.removeprefix("${{").removesuffix("}}").replace("!cancelled()", "True")
    body = body.replace("needs.*.result", repr(list(results.values())))
    body = re.sub(r"needs\.(?P<job>[\w-]+)\.(?P<field>result|outputs\.\w+)", value, body)
    body = re.sub(r"github\.(\w+)", lambda match: repr(github[match[1]]), body)
    body = re.sub(r"!(?!=)", " not ", body.replace("&&", " and ").replace("||", " or "))
    names: dict[str, Any] = {"contains": lambda found, wanted: wanted in found}
    return bool(eval(body.strip(), {"__builtins__": {}}, names))


def _checks(stage: str) -> list[str]:
    return [need for need in _jobs()[stage]["needs"] if not need.startswith("mutation") and need != "admission"]


def _stage_runs(stage: str, github: dict[str, str], changed: dict[str, str]) -> bool:
    results = dict.fromkeys(_jobs()[stage]["needs"], "success") | changed
    return _runs(_jobs()[stage]["if"], results, github)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_a_red_check_skips_the_mutation_work_a_dev_gate_has_not_started(stage: str) -> None:
    assert {"lint", "semgrep", "type-gate", "test-count"} <= set(_checks(stage))
    assert _stage_runs(stage, DEV_GATE, {})
    for check in _checks(stage):
        assert not _stage_runs(stage, DEV_GATE, {check: "failure"}), check


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_the_shards_also_read_the_checks_that_end_while_the_probes_run() -> None:
    assert set(_checks("mutation-probe")) == PROBE_CHECKS
    assert set(_checks("mutation-shard")) == SHARD_CHECKS


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("state", ["cancelled", "skipped"])
@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_a_check_the_lost_runner_repair_may_still_turn_green_is_not_red(stage: str, state: str) -> None:
    for check in _checks(stage):
        assert _stage_runs(stage, DEV_GATE, {check: state}), check


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("github", [PULL_REQUEST, BRANCH_GATE])
@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_a_pull_request_and_a_branch_gate_mutate_beside_a_red_check(stage: str, github: dict[str, str]) -> None:
    for check in _checks(stage):
        assert _stage_runs(stage, github, {check: "failure"}), check


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_no_mutation_stage_waits_for_a_check_that_ends_after_it_could_start(stage: str) -> None:
    assert not (LATE | LONG) & set(_checks(stage))


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_the_shards_stay_skipped_when_the_probes_were() -> None:
    skipped = {"mutation-probe": "skipped", "mutation-replan": "skipped"}
    assert _stage_runs("mutation-shard", DEV_GATE, skipped)
    assert not _stage_runs("mutation-shard", DEV_GATE, skipped | {"lint": "failure"})


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_a_gate_whose_shards_were_skipped_ends_red() -> None:
    merge = _jobs()["mutation"]
    skipped: dict[str, str] = dict.fromkeys(("mutation-probe", "mutation-replan", "mutation-shard"), "skipped")
    results: dict[str, str] = dict.fromkeys(merge["needs"], "success") | skipped
    condition = merge["if"].partition(" && fromJSON(needs.lab-authority")[0] + " }}"
    assert _runs(condition, results, DEV_GATE)
    finish = next(step for step in merge["steps"] if step.get("name") == "Fail when a shard did not finish")
    assert _runs(finish["if"], results, DEV_GATE)
    assert "exit 1" in finish["run"]


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_the_measured_test_stats_are_saved_once_whether_or_not_a_shard_ran() -> None:
    jobs = _jobs()
    steps = {step.get("name"): step for step in jobs["mutation"]["steps"]}
    shard = {step.get("name"): step for step in jobs["mutation-shard"]["steps"]}
    names = list(steps)
    save = steps[SAVE]
    assert save["with"] == shard["Save the merged test stats"]["with"]
    download = steps["Download every part's test stats cache"]
    assert download["with"] == shard["Download every part's test stats cache"]["with"]
    assert names.index("Download every part's test stats cache") < names.index(SAVE)
    assert names.index(SAVE) < names.index("Merge the shard reports")
    results = dict.fromkeys(jobs["mutation"]["needs"], "success")
    for step in (download, save):
        condition = step["if"].partition(" && steps.")[0]
        assert not _runs(condition, results, DEV_GATE)
        assert _runs(condition, results | {"mutation-shard": "skipped"}, DEV_GATE)
        assert not _runs(condition, results | {"mutation-shard": "skipped", "mutation-stats": "skipped"}, DEV_GATE)
