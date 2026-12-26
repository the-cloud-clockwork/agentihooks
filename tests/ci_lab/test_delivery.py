"""Tests for the delivery.yaml lab block, the cutover output and the runtime config schema."""

import json
import runpy
import sys
from pathlib import Path

import pytest
import yaml

from scripts.ci_lab import __main__ as entry
from scripts.ci_lab import delivery, static_exclusions

ROOT = Path(__file__).resolve().parents[2]
JOBS: dict[str, object] = {"lint": {}, "type-gate": {}, "unit": {}}
WORKFLOW = {"on": "push", "jobs": JOBS}
RUNTIME = {
    "classes": ["hotfix", "pull_request", "queue", "promotion", "backfill"],
    "backfill": {"auditShare": 0.05, "moduleSweeps": True},
}


def tree(root: Path, lab: dict[str, object]) -> Path:
    """Write a repository tree holding one workflow and a delivery.yaml with the given lab block."""
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/test.yml").write_text(yaml.safe_dump(WORKFLOW))
    (root / "delivery.yaml").write_text(yaml.safe_dump({"queue": ["./ci/unit"], "lab": lab}))
    return root


def block(**changes: object) -> dict[str, object]:
    """Return a valid lab block with the given keys replaced."""
    base: dict[str, object] = {
        "authoritative": [],
        "mutation": {"run_on": "every_push", "mutants_per_changed_line": "all", "arid": []},
        "check_prefix": "lab",
    }
    return {**base, **changes}


def test_head_copy_is_ignored(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block())
    tree(tmp_path / "head", block(authoritative=["lint", "unit"]))
    assert delivery.authoritative(grader) == ()


def test_authoritative_reads_grader_gates(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["unit", "lint"]))
    assert delivery.authoritative(grader) == ("unit", "lint")


def test_unknown_gate_name_is_an_error(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["lint", "no-such-gate"]))
    with pytest.raises(delivery.DeliveryError, match="no-such-gate"):
        delivery.authoritative(grader)


def test_gates_are_job_ids_of_every_workflow(tmp_path: Path) -> None:
    grader = tree(tmp_path, block())
    (tmp_path / ".github/workflows/other.yaml").write_text(yaml.safe_dump({"jobs": {"docs": {}}}))
    (tmp_path / ".github/workflows/notes.txt").write_text("jobs: {ignored: {}}")
    assert delivery.gates(grader) == frozenset({"lint", "type-gate", "unit", "docs"})


def test_lab_block_parses(tmp_path: Path) -> None:
    mutation = {"run_on": "ready", "mutants_per_changed_line": 3, "arid": ["scripts/x.py:f"]}
    expected = block(mutation=mutation, check_prefix="grade")
    assert delivery.lab(tree(tmp_path, expected)) == expected


def test_all_mutants_is_kept(tmp_path: Path) -> None:
    assert delivery.lab(tree(tmp_path, block()))["mutation"]["mutants_per_changed_line"] == delivery.ALL_MUTANTS


@pytest.mark.feature("lab-posts-gate-required")
def test_the_lab_block_keeps_each_job_left_to_the_gate_run_with_its_reason(tmp_path: Path) -> None:
    left = {"unit": "the promotion waits for the gate run"}
    assert delivery.lab(tree(tmp_path, block(left_to_gate_run=left)))["left_to_gate_run"] == left


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize(
    ("left", "named"),
    [({"unit": ""}, "left_to_gate_run"), (["unit"], "left_to_gate_run"), ({"no-such-job": "why"}, "no-such-job")],
    ids=["no-reason", "a-list", "an-unknown-job"],
)
def test_a_job_left_to_the_gate_run_needs_a_reason_and_a_workflow_that_has_it(
    tmp_path: Path, left: object, named: str
) -> None:
    with pytest.raises(delivery.DeliveryError, match=named):
        delivery.lab(tree(tmp_path, block(left_to_gate_run=left)))


@pytest.mark.parametrize(
    "lab",
    [
        block(mutation={"run_on": "sometimes", "mutants_per_changed_line": "all", "arid": []}),
        block(mutation={"run_on": "ready", "mutants_per_changed_line": 0, "arid": []}),
        block(mutation={"run_on": "ready", "mutants_per_changed_line": "some", "arid": []}),
        block(mutation={"run_on": "ready", "mutants_per_changed_line": True, "arid": []}),
        block(mutation={"run_on": "ready", "mutants_per_changed_line": "all", "arid": "x"}),
        block(mutation={"run_on": "ready", "arid": []}),
        block(check_prefix=""),
        block(authoritative="lint"),
        block(authoritative=["lint", "lint"]),
        block(queue={"authoritative": "lint"}),
        block(queue={"authoritative": ["lint", "lint"]}),
        block(queue={"authoritative": [""]}),
        block(extra=1),
        {"authoritative": []},
    ],
)
def test_invalid_lab_block_is_an_error(tmp_path: Path, lab: dict[str, object]) -> None:
    with pytest.raises(delivery.DeliveryError):
        delivery.lab(tree(tmp_path, lab))


def test_missing_lab_block_is_an_error(tmp_path: Path) -> None:
    root = tree(tmp_path, block())
    (root / "delivery.yaml").write_text(yaml.safe_dump({"queue": ["./ci/unit"]}))
    with pytest.raises(delivery.DeliveryError, match="lab"):
        delivery.lab(root)


def test_cutover_writes_skip_to_github_output(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["lint"]))
    output = tmp_path / "output"
    output.write_text("before=1\n")
    code = delivery.main(["cutover", "--grader-root", str(grader)], {"GITHUB_OUTPUT": str(output)})
    assert code == 0
    assert output.read_text() == 'before=1\nskip=["lint"]\n'


@pytest.mark.parametrize(
    ("value", "skip"), [("true", []), ("false", ["lint"]), ("", ["lint"]), ("1", []), ("TRUE", [])]
)
def test_lab_off_forces_an_empty_skip(tmp_path: Path, value: str, skip: list[str]) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["lint"]))
    output = tmp_path / "output"
    environ = {"GITHUB_OUTPUT": str(output), "AGENTIHOOKS_LAB_OFF": value}
    assert delivery.main(["cutover", "--grader-root", str(grader)], environ) == 0
    assert json.loads(output.read_text().removeprefix("skip=")) == skip


def test_cutover_refuses_an_unknown_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["ghost"]))
    output = tmp_path / "output"
    assert delivery.main(["cutover", "--grader-root", str(grader)], {"GITHUB_OUTPUT": str(output)}) == 1
    assert not output.exists()
    assert "ghost" in capsys.readouterr().err


def test_queue_cutover_reads_the_grader_queue_gates(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block(queue={"authoritative": ["unit", "lint"], "full_suite_entries": 3}))
    tree(tmp_path / "head", block(queue={"authoritative": ["type-gate"]}))
    assert delivery.queue_cutover(grader, {}) == ["unit", "lint"]


@pytest.mark.parametrize("lab", [block(), block(queue={}), block(queue={"full_suite_entries": 3})])
def test_queue_cutover_is_empty_without_queue_gates(tmp_path: Path, lab: dict[str, object]) -> None:
    assert delivery.queue_cutover(tree(tmp_path, lab), {}) == []


@pytest.mark.parametrize(
    ("value", "skip"), [("true", []), ("false", ["unit"]), ("", ["unit"]), ("1", []), ("TRUE", [])]
)
def test_lab_off_empties_the_queue_gates(tmp_path: Path, value: str, skip: list[str]) -> None:
    grader = tree(tmp_path, block(queue={"authoritative": ["unit"]}))
    assert delivery.queue_cutover(grader, {"AGENTIHOOKS_LAB_OFF": value}) == skip


@pytest.mark.feature("lab-off-switch-names-gates")
@pytest.mark.parametrize(
    ("value", "left"),
    [
        ("lint", ["type-gate", "unit"]),
        ("lint,unit", ["type-gate"]),
        (" unit , lint ", ["type-gate"]),
        ("unit,lint,type-gate", []),
        ("lint,type_gate", []),
        ("lint,true", []),
        ("lint,", []),
        ("lint type-gate", []),
    ],
)
def test_the_off_switch_hands_back_only_the_gates_it_names_and_every_gate_for_a_name_no_job_has(
    tmp_path: Path, value: str, left: list[str]
) -> None:
    listed = ["lint", "type-gate", "unit"]
    grader = tree(tmp_path, block(authoritative=listed, queue={"authoritative": listed}))
    environ = {"AGENTIHOOKS_LAB_OFF": value}
    assert delivery.cutover(grader, environ) == left
    assert delivery.queue_cutover(grader, environ) == left


def test_an_unknown_queue_gate_is_an_error(tmp_path: Path) -> None:
    grader = tree(tmp_path, block(authoritative=["lint"], queue={"authoritative": ["unit", "phantom", "ghost"]}))
    with pytest.raises(delivery.DeliveryError) as unknown:
        delivery.queue_cutover(grader, {})
    assert str(unknown.value) == "lab.queue.authoritative names unknown gates: ghost, phantom"
    with pytest.raises(delivery.DeliveryError, match="lab.queue.authoritative"):
        delivery.authoritative(grader)


def step(name: str, *reads: str) -> dict[str, object]:
    """Return a gate step whose env reads the given context names."""
    env = {f"VALUE_{index}": f"${{{{ {read} }}}}" for index, read in enumerate(reads)}
    return {"name": name, "run": "python -m scripts.gate_protected", "env": env}


def static_tree(root: Path, lab: dict[str, object], jobs: dict[str, object]) -> Path:
    """Write a repository tree whose Tests workflow holds the given jobs in place of the empty ones."""
    tree(root, lab)
    workflow = {**WORKFLOW, "jobs": {**JOBS, **jobs}}
    (root / ".github/workflows/test.yml").write_text(yaml.safe_dump(workflow))
    return root


HELD_STEP = step("Held check", "github.sha", "runner.temp", "secrets.TOKEN")
MIXED_LINT = {
    "steps": [step("Zeta check", "github.head_ref"), HELD_STEP, step("Alpha check", "github.ref", "github.actor")]
}
UNGRADABLE_LINT = (
    "lint, but the lab cannot grade lint/alpha-check (github.actor, github.ref), lint/zeta-check (github.head_ref)."
)


def listing(key: str, gates: list[str]) -> dict[str, object]:
    """Return a lab block that lists the gates under the given authority list only."""
    return block(queue={"authoritative": gates}) if key == "lab.queue.authoritative" else block(authoritative=gates)


AUTHORITY_LISTS = pytest.mark.parametrize("key", ["lab.authoritative", "lab.queue.authoritative"])


@AUTHORITY_LISTS
@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_a_listed_job_with_gates_the_lab_cannot_grade_is_refused_by_name(tmp_path: Path, key: str) -> None:
    jobs: dict[str, object] = {"lint": MIXED_LINT, "type-gate": {"steps": [HELD_STEP]}}
    grader = static_tree(tmp_path, listing(key, ["type-gate", "lint", "unit"]), jobs)
    with pytest.raises(delivery.DeliveryError) as refused:
        delivery.authoritative(grader)
    with pytest.raises(delivery.DeliveryError) as queue_refused:
        delivery.queue_cutover(grader, {})
    assert str(refused.value) == str(queue_refused.value) == f"{key} names {UNGRADABLE_LINT}"


@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_the_refusal_names_every_list_and_job_in_a_stable_order(tmp_path: Path) -> None:
    jobs: dict[str, object] = {"lint": MIXED_LINT, "type-gate": {"steps": [step("Types", "github.head_ref")]}}
    lab = block(authoritative=["type-gate", "lint"], queue={"authoritative": ["lint"]})
    with pytest.raises(delivery.DeliveryError) as refused:
        delivery.lab(static_tree(tmp_path, lab, jobs))
    assert str(refused.value) == (
        f"lab.authoritative names {UNGRADABLE_LINT} "
        "lab.authoritative names type-gate, but the lab cannot grade type-gate/types (github.head_ref). "
        f"lab.queue.authoritative names {UNGRADABLE_LINT}"
    )


@AUTHORITY_LISTS
@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_a_gradeable_listed_job_is_accepted_beside_an_unlisted_ungradable_one(tmp_path: Path, key: str) -> None:
    lab = listing(key, ["type-gate", "unit"])
    jobs: dict[str, object] = {"lint": MIXED_LINT, "type-gate": {"steps": [HELD_STEP]}}
    assert delivery.lab(static_tree(tmp_path, lab, jobs)) == lab


@AUTHORITY_LISTS
@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_a_gate_of_a_called_workflow_refuses_the_calling_job(tmp_path: Path, key: str) -> None:
    jobs: dict[str, object] = {"lint": {"uses": "./.github/workflows/called.yml"}}
    grader = static_tree(tmp_path, listing(key, ["lint"]), jobs)
    called = {"on": "workflow_call", "jobs": {"checks": {"steps": [step("Alpha check", "github.head_ref")]}}}
    (grader / ".github/workflows/called.yml").write_text(yaml.safe_dump(called))
    with pytest.raises(delivery.DeliveryError) as refused:
        delivery.lab(grader)
    assert str(refused.value) == (
        f"{key} names lint, but the lab cannot grade lint/checks/alpha-check (github.head_ref)."
    )


@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_an_excluded_step_does_not_hide_the_ungradable_gate_of_its_job(tmp_path: Path) -> None:
    grader = static_tree(tmp_path, block(authoritative=["lint"]), {"lint": MIXED_LINT})
    exclusions = grader / static_exclusions.PATH
    exclusions.parent.mkdir(parents=True)
    exclusions.write_text(json.dumps({"lint/zeta-check": {"reason": "planted"}}))
    with pytest.raises(delivery.DeliveryError) as refused:
        delivery.authoritative(grader)
    assert str(refused.value) == f"lab.authoritative names {UNGRADABLE_LINT}"


@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_the_cutover_command_refuses_an_ungradable_job_unless_the_lab_is_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    grader = static_tree(tmp_path / "grader", block(authoritative=["lint"]), {"lint": MIXED_LINT})
    output = tmp_path / "output"
    argv = ["cutover", "--grader-root", str(grader)]
    assert delivery.main(argv, {"GITHUB_OUTPUT": str(output)}) == 1
    assert not output.exists()
    assert capsys.readouterr().err == f"lab.authoritative names {UNGRADABLE_LINT}\n"
    assert delivery.main(argv, {"GITHUB_OUTPUT": str(output), "AGENTIHOOKS_LAB_OFF": "true"}) == 0
    assert output.read_text() == "skip=[]\n"


@pytest.mark.feature("lab-authority-gradeable-jobs")
def test_a_listed_static_job_outside_the_tests_workflow_is_accepted(tmp_path: Path) -> None:
    grader = tree(tmp_path, block(authoritative=["lint"]))
    (grader / ".github/workflows/test.yml").rename(grader / ".github/workflows/other.yml")
    assert delivery.authoritative(grader) == ("lint",)


def test_runtime_config_validates() -> None:
    assert delivery.runtime(RUNTIME) is RUNTIME


@pytest.mark.parametrize("fraction", [-0.01, 1.01, 2, "half"])
def test_runtime_rejects_an_audit_share_outside_zero_to_one(fraction: object) -> None:
    backfill = {"auditShare": fraction, "moduleSweeps": True}
    with pytest.raises(delivery.DeliveryError, match="auditShare"):
        delivery.runtime({**RUNTIME, "backfill": backfill})


@pytest.mark.parametrize("fraction", [0, 1])
def test_runtime_accepts_audit_share_bounds(fraction: float) -> None:
    backfill = {"auditShare": fraction, "moduleSweeps": True}
    document = {**RUNTIME, "backfill": backfill}
    assert delivery.runtime(document) == document


@pytest.mark.parametrize(
    "document",
    [
        {**RUNTIME, "classes": ["hotfix", "nightly"]},
        {**RUNTIME, "classes": ["hotfix", "hotfix"]},
        {**RUNTIME, "classes": []},
        {**RUNTIME, "backfill": {"auditShare": 1.5, "moduleSweeps": True}},
        {**RUNTIME, "backfill": {"auditShare": 0.05, "moduleSweeps": "yes"}},
        {**RUNTIME, "backfill": {"moduleSweeps": True}},
        {**RUNTIME, "backfill": {"auditShare": 0.05}},
        {**RUNTIME, "extra": 1},
        {"classes": RUNTIME["classes"]},
    ],
)
def test_runtime_rejects_invalid_documents(document: dict[str, object]) -> None:
    with pytest.raises(delivery.DeliveryError):
        delivery.runtime(document)


def test_load_runtime_reads_the_mounted_file(tmp_path: Path) -> None:
    path = tmp_path / "runtime.yaml"
    path.write_text(yaml.safe_dump(RUNTIME))
    assert delivery.load_runtime(path) == RUNTIME


@pytest.mark.feature("lab-runtime-no-budget")
def test_runtime_accepts_configuration_without_a_daily_budget() -> None:
    document = {name: value for name, value in RUNTIME.items() if name != "budget"}
    assert delivery.runtime(document) == document


@pytest.mark.feature("lab-runtime-no-budget")
def test_runtime_rejects_the_removed_budget_key() -> None:
    document = {**RUNTIME, "budget": {"coreMinutesPerDay": 1440, "shed": {}}}
    with pytest.raises(delivery.DeliveryError, match="budget"):
        delivery.runtime(document)


@pytest.mark.feature("lab-runtime-no-budget")
@pytest.mark.parametrize("legacy", [False, True])
def test_mounted_runtime_accepts_slot_configuration_and_discards_the_legacy_budget(
    tmp_path: Path, legacy: bool
) -> None:
    document = {name: value for name, value in RUNTIME.items() if name != "budget"}
    mounted = {**document}
    if legacy:
        mounted["budget"] = {"coreMinutesPerDay": 1, "shed": {"promotion": 0.0}}
    path = tmp_path / "runtime.yaml"
    path.write_text(yaml.safe_dump(mounted))
    assert delivery.load_runtime(path) == document


@pytest.mark.feature("lab-runtime-no-budget")
def test_mounted_runtime_keeps_rejecting_unknown_configuration(tmp_path: Path) -> None:
    document = {**RUNTIME, "extra": True}
    path = tmp_path / "runtime.yaml"
    path.write_text(yaml.safe_dump(document))
    with pytest.raises(delivery.DeliveryError, match="extra"):
        delivery.load_runtime(path)


@pytest.mark.feature("lab-authoritative-static-gates")
def test_the_repository_file_lists_lint_type_gate_and_test_count_as_lab_authoritative() -> None:
    listed = ["lint", "type-gate", "test-count"]
    assert delivery.lab(ROOT)["authoritative"] == listed
    assert delivery.authoritative(ROOT) == tuple(listed)
    assert delivery.cutover(ROOT, {}) == listed
    assert delivery.cutover(ROOT, {delivery.LAB_OFF: "true"}) == []
    assert delivery.queue_cutover(ROOT, {}) == []
    assert delivery.lab(ROOT)["check_prefix"] == "lab"


@pytest.mark.feature("lab-static-jobs-hold-lab-steps")
def test_the_exclusion_catalog_keeps_lab_authority_for_the_split_static_gates(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    workflow = {"on": "push", "jobs": {"lint": {}, "type-gate": {}, "test-count": {}}}
    (tmp_path / ".github/workflows/test.yml").write_text(yaml.safe_dump(workflow))
    lab_block = block(authoritative=["lint", "type-gate", "test-count"])
    (tmp_path / "delivery.yaml").write_text(yaml.safe_dump({"lab": lab_block}))
    exclusions = tmp_path / static_exclusions.PATH
    exclusions.parent.mkdir(parents=True, exist_ok=True)
    exclusions.write_text((ROOT / static_exclusions.PATH).read_text())
    assert delivery.authoritative(tmp_path) == ("lint", "type-gate", "test-count")


def test_template_carries_the_lab_block() -> None:
    template = yaml.safe_load((ROOT / "profiles/package/templates/ci/delivery.yaml").read_text())
    assert template["lab"] == block()


def test_module_entry_runs_cutover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    grader = tree(tmp_path / "grader", block())
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["scripts.ci_lab", "cutover", "--grader-root", str(grader)])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("scripts.ci_lab", run_name="__main__")
    assert exited.value.code == 0
    assert output.read_text() == "skip=[]\n"


def test_entry_main_dispatches_to_delivery(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", block(authoritative=["unit"]))
    output = tmp_path / "output"
    assert entry.main(["cutover", "--grader-root", str(grader)], {"GITHUB_OUTPUT": str(output)}) == 0
    assert output.read_text() == 'skip=["unit"]\n'


def test_runtime_command_validates_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good.yaml"
    good.write_text(yaml.safe_dump(RUNTIME))
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({**RUNTIME, "backfill": {"auditShare": 1.5, "moduleSweeps": True}}))
    assert delivery.main(["runtime", str(good)], {}) == 0
    assert capsys.readouterr().err == ""
    assert delivery.main(["runtime", str(bad)], {}) == 1
    assert "backfill.auditShare" in capsys.readouterr().err


def test_error_messages_name_the_file_and_path(tmp_path: Path) -> None:
    backfill = {"auditShare": 1.5, "moduleSweeps": True}
    with pytest.raises(delivery.DeliveryError) as runtime_error:
        delivery.runtime({**RUNTIME, "backfill": backfill})
    assert str(runtime_error.value) == "runtime backfill.auditShare: 1.5 is greater than the maximum of 1"
    root = tree(tmp_path / "missing", block())
    (root / "delivery.yaml").write_text(yaml.safe_dump({"queue": []}))
    with pytest.raises(delivery.DeliveryError) as missing:
        delivery.lab(root)
    assert str(missing.value) == "delivery.yaml : 'lab' is a required property"
    ghosts = tree(tmp_path / "ghosts", block(authoritative=["phantom", "ghost", "lint"]))
    with pytest.raises(delivery.DeliveryError) as unknown:
        delivery.lab(ghosts)
    assert str(unknown.value) == "lab.authoritative names unknown gates: ghost, phantom"


@pytest.mark.parametrize("argv", [[], ["cutover"]])
def test_command_and_grader_root_are_required(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        delivery.main(argv, {})
    assert exited.value.code == 2
    assert capsys.readouterr().err.startswith("usage: python -m scripts.ci_lab ")
