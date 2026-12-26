"""A commit that drops, silences or empties a step of a check job is named unless a record lets the loss through."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_wiring, kept_steps

ROOT = Path(__file__).resolve().parents[1]
CHECK = {"name": "Hold the limits", "if": "${{ !cancelled() }}", "run": "python -m scripts.limits --head ."}
SCAN = {"name": "Own rules", "run": "semgrep scan --error src"}
SHELL = {"name": "Charts", "run": 'script=scripts/check_charts.py\npython "$RUNNER_TEMP/grader/$script" --root .'}
RECORD = {"job": "lint", "step": "hold-the-limits", "task": "t-limits", "reason": "the limits moved to the linter"}

Workflows = dict[str, dict[str, Any]]


def _workflows(*lint: dict[str, Any], **jobs: Any) -> Workflows:
    called = {"jobs": {"rules": {"steps": [SCAN]}, "charts": {"steps": [SHELL]}}}
    semgrep = {"uses": "./.github/workflows/semgrep.yml"}
    held = {"lint": {"steps": list(lint)}, "semgrep": semgrep, **jobs}
    return {"test.yml": {"jobs": held}, "semgrep.yml": called}


def _losses(base: Workflows, head: Workflows, records: str = "[]", base_records: str = "[]") -> list[str]:
    problems, losses = kept_steps.lost(base, head, records, base_records)
    assert problems == []
    return losses


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(
    ("change", "said"),
    [
        pytest.param(None, "is gone", id="taken-out"),
        pytest.param({"continue-on-error": True}, "got continue-on-error", id="its-failure-ignored"),
    ],
)
def test_a_lint_step_of_this_repository_dropped_or_silenced_is_named(change: dict[str, Any] | None, said: str) -> None:
    base = ci_wiring.load(ROOT)
    head = deepcopy(base)
    steps = head["test.yml"]["jobs"]["lint"]["steps"]
    [place] = [at for at, step in enumerate(steps) if step.get("name") == "Hold the size and complexity limits"]
    steps[place : place + 1] = [] if change is None else [{**steps[place], **change}]
    [line] = _losses(base, head)
    assert line.startswith(f"lint/hold-the-size-and-complexity-limits {said}")
    assert _losses(base, deepcopy(base)) == []


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"if": False}, "is skipped in a gate run"),
        ({"if": "github.event_name == 'pull_request'"}, "is skipped in a gate run"),
        ({"if": "${{ steps.pick.outputs.run == 'yes' }}"}, "no gate run can be read from"),
        ({"run": "echo python -m scripts.limits"}, "no longer calls scripts.limits"),
        ({"continue-on-error": "${{ always() }}"}, "got continue-on-error"),
    ],
)
def test_a_step_a_gate_run_no_longer_grades_with_is_named(change: dict[str, Any], said: str) -> None:
    [line] = _losses(_workflows(CHECK), _workflows({**CHECK, **change}))
    assert line.startswith("lint/hold-the-limits ")
    assert said in line


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(
    "head",
    [
        pytest.param(_workflows({**CHECK, "run": "python -m scripts.limits --head . --strict"}), id="edited"),
        pytest.param(_workflows({**CHECK, "name": "Hold every limit"}), id="renamed"),
        pytest.param(_workflows({**CHECK, "if": "github.event_name != 'merge_group'"}), id="runs-at-a-gate"),
        pytest.param(_workflows({**CHECK, "continue-on-error": False}), id="failure-counted"),
        pytest.param(_workflows(**{"limits": {"steps": [CHECK]}}), id="moved-to-a-new-job"),
        pytest.param(_workflows(lint={"if": "needs.pick.result == 'success'", "steps": [CHECK]}), id="job-needs-one"),
    ],
)
def test_a_step_that_still_calls_its_check_is_kept(head: Workflows) -> None:
    assert _losses(_workflows(CHECK), head) == []


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize("job", ["lint", "limits"])
@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"continue-on-error": True}, "got continue-on-error"),
        ({"if": False}, "is in a job a gate run skips"),
        ({"if": "github.event_name == 'pull_request'"}, "is in a job a gate run skips"),
    ],
)
def test_a_step_whose_job_is_silenced_or_skipped_is_named(job: str, change: dict[str, Any], said: str) -> None:
    [line] = _losses(_workflows(CHECK), _workflows(**{job: {**change, "steps": [CHECK]}}))
    assert line.startswith(f"lint/hold-the-limits {said}")


@pytest.mark.feature("check-step-loss-is-named")
def test_every_step_of_a_called_workflow_whose_call_is_skipped_is_named() -> None:
    head = _workflows(CHECK, semgrep={"if": False, "uses": "./.github/workflows/semgrep.yml"})
    said = [line.partition(". ")[0] for line in _losses(_workflows(CHECK), head)]
    reason = "is in a job a gate run skips"
    assert said == [f"semgrep/rules/own-rules {reason}", f"semgrep/charts/charts {reason}"]


@pytest.mark.feature("check-step-loss-is-named")
def test_a_dropped_step_is_not_covered_by_one_that_was_already_there() -> None:
    twin = {"type-tree": {"steps": [CHECK]}}
    [line] = _losses(_workflows(CHECK, **twin), _workflows(**twin))
    assert line.startswith("lint/hold-the-limits is gone")


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(("job", "name"), [("rules", "own-rules"), ("charts", "charts")])
def test_a_step_dropped_from_a_called_workflow_is_named_even_when_another_scan_is_added(job: str, name: str) -> None:
    head = _workflows(CHECK)
    head["semgrep.yml"] = deepcopy(head["semgrep.yml"])
    others = [{**SCAN, "name": "Other rules"}, {**SHELL, "name": "Other script"}]
    head["semgrep.yml"]["jobs"][job]["steps"] = others
    [line] = _losses(_workflows(CHECK), head)
    assert line.startswith(f"semgrep/{job}/{name} is gone")


@pytest.mark.feature("check-step-loss-is-named")
def test_a_record_lets_its_own_loss_through_and_no_other() -> None:
    base = _workflows(CHECK, {**CHECK, "name": "Second", "run": "python -m scripts.second"})
    [line] = _losses(base, _workflows(), json.dumps([RECORD]))
    assert line.startswith("lint/second is gone")


@pytest.mark.feature("check-step-loss-is-named")
def test_a_refusal_prints_the_record_that_lets_the_loss_through_once_its_reason_is_given() -> None:
    base, head = _workflows(CHECK), _workflows()
    [line] = _losses(base, head)
    record = json.loads(line[line.index("{") :])
    assert (record["job"], record["step"]) == ("lint", "hold-the-limits")
    problems, losses = kept_steps.lost(base, head, json.dumps([record]))
    assert (len(problems), len(losses)) == (1, 1)
    assert _losses(base, head, json.dumps([{**record, "task": "t-limits", "reason": "the linter holds them"}])) == []


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize("broken", ["jobs: [", "jobs: [lint]", "- lint"], ids=["not-yaml", "no-job-names", "a-list"])
@pytest.mark.parametrize("options", [[], ["--report"]], ids=["refusing", "reporting"])
def test_an_error_of_the_check_itself_is_named_as_one_and_never_as_a_dropped_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], broken: str, options: list[str]
) -> None:
    base = _tree(tmp_path / "base", _workflows(CHECK), "[]")
    head = _tree(tmp_path / "head", _workflows(CHECK), "[]")
    (head / ".github/workflows/test.yml").write_text(broken)
    assert kept_steps.main(["--base", str(base), "--head", str(head), *options]) == 2
    printed = capsys.readouterr().out
    assert printed.startswith("::error::The check of dropped steps failed itself and names no dropped step: ")
    assert "hold-the-limits" not in printed


@pytest.mark.feature("check-step-loss-is-named")
def test_a_record_of_a_step_that_stands_is_named_until_it_goes() -> None:
    records, whole, silenced = json.dumps([RECORD]), _workflows(CHECK), _workflows({**CHECK, "if": False})
    stands = "lint/hold-the-limits still stands, so its record in .github/retired-steps.json goes"
    assert _losses(whole, whole, records) == [stands]
    assert _losses(silenced, silenced, records, records) == []
    assert _losses(_workflows(), _workflows(), records, records) == []
    assert _losses(silenced, whole, records, records) == [stands]
    assert _losses(_workflows(), whole, records, records) == [stands]


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize("records", ["{", "{}", '["lint"]', '[{"job": "lint"}]', json.dumps([{**RECORD, "task": " "}])])
def test_a_malformed_record_lets_nothing_through_and_is_named(records: str) -> None:
    problems, losses = kept_steps.lost(_workflows(CHECK), _workflows(), records)
    assert len(problems) == 1
    assert problems[0].startswith(".github/retired-steps.json ")
    assert len(losses) == 1


def _tree(root: Path, workflows: Workflows, records: str) -> Path:
    (root / ".github/workflows").mkdir(parents=True)
    for name, workflow in workflows.items():
        (root / ".github/workflows" / name).write_text(yaml.safe_dump(workflow))
    (root / kept_steps.RECORDS).write_text(records)
    return root


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(
    ("records", "options", "code", "said"),
    [
        ("[]", [], 1, "::error::lint/hold-the-limits is gone"),
        ("[]", ["--report"], 0, "::warning::lint/hold-the-limits is gone"),
        ("{}", ["--report"], 1, "::error::.github/retired-steps.json must be a list"),
        (json.dumps([RECORD]), [], 0, ""),
    ],
    ids=["refused", "reported", "malformed", "recorded"],
)
def test_the_command_refuses_a_loss_and_a_report_names_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], records: str, options: list[str], code: int, said: str
) -> None:
    base = _tree(tmp_path / "base", _workflows(CHECK), "[]")
    head = _tree(tmp_path / "head", _workflows(), records)
    assert kept_steps.main(["--base", str(base), "--head", str(head), *options]) == code
    assert capsys.readouterr().out.startswith(said)


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(("workflow", "job"), [("test.yml", "lint"), ("proofs.yml", "branch-type-gate")])
def test_a_landing_and_a_gate_refuse_a_loss_instead_of_reporting_it(workflow: str, job: str) -> None:
    held = ci_wiring.load(ROOT)[workflow]["jobs"][job]["steps"]
    [call] = [step for step in held if "scripts.kept_steps" in str(step.get("run"))]
    assert "--report" not in call["run"]
    assert "continue-on-error" not in call


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize("missing", ["base", "head"])
def test_a_base_without_the_workflow_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    trees = {name: _tree(tmp_path / name, _workflows(CHECK), "[]") for name in ("base", "head")}
    (trees[missing] / ".github/workflows/test.yml").unlink()
    assert kept_steps.main(["--base", str(trees["base"]), "--head", str(trees["head"]), "--report"]) == 2
    printed = capsys.readouterr().out
    assert printed.startswith("::error::The check of dropped steps failed itself and names no dropped step: ")
    assert "no check step can be compared" in printed
    assert "hold-the-limits" not in printed
