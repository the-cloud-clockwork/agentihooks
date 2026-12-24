"""The mutation jobs run beside a release: they keep their own colour and hold nothing."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_reuse, ci_wiring, gate_protected
from scripts.ci_mutation import beside
from scripts.swarm import dev_red, promotion_watch

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
PARTS = {"mutation-plan", "mutation-stats", "mutation-refine", "mutation-probe", "mutation-replan", "mutation-shard"}
JOBS = PARTS | {"mutation-stats-seed", "mutation", "mutation-outcome"}


def workflow() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def needed(jobs: dict[str, Any], name: str) -> set[str]:
    direct = ci_wiring.needs_of(jobs[name])
    return direct.union(*(needed(jobs, need) for need in direct))


def gate(event: str, red: str = "", state: str = "failure") -> subprocess.CompletedProcess[str]:
    """Run the Gate Required step of this tree on a run whose jobs are green, but for one."""
    jobs = workflow()
    job = jobs["gate-required"]
    skipped = {"unit-lost", "unit-rerun", "unit-selected", "queue-fail-fast", "sonar-prepare", "helm-kind"}
    needs = {name: {"result": "skipped" if name in skipped else "success"} for name in job["needs"]}
    needs["select"]["outputs"] = {"scope": "full"}
    if event == "pull_request":
        extra = {"coverage-ratchet", "dep-manifest", "swarm-image", "worker-image", "brain-smoke", "install-smoke"}
        extra |= {"kind-due", "ledger-load", "stage-budget", "reuse"}
        needs.update({name: {"result": "skipped"} for name in extra})
    if red:
        needs[red] = {**needs[red], "result": state}
    env = {"NEEDS": json.dumps(needs), "EVENT": event, "KIND": "false", "REUSED": "false"}
    [step] = job["steps"]
    literal = {key: value for key, value in step["env"].items() if "${{" not in value}
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]], env={**os.environ, **literal, **env}, capture_output=True, text=True
    )


@pytest.mark.feature("mutation-beside-release")
def test_no_mutation_job_is_reached_from_the_gate_or_the_promotion() -> None:
    jobs = workflow()
    assert {name for name in jobs if name.startswith("mutation")} == JOBS
    for name in ("gate-required", "promotion-ready", "promote"):
        assert not JOBS & needed(jobs, name)
    assert not [name for name, job in jobs.items() if "mutation-outcome" in ci_wiring.needs_of(job)]


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize("event", ["workflow_dispatch", "pull_request"])
def test_the_gate_is_green_without_a_mutation_result_and_red_with_any_other_red_job(event: str) -> None:
    passed = gate(event)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    for red in ("unit", "lint", "type-gate", "test-count"):
        for state in ("failure", "cancelled"):
            assert gate(event, red, state).returncode == 1


@pytest.mark.feature("mutation-beside-release")
def test_the_promotion_script_and_the_watches_name_the_same_jobs() -> None:
    script = json.dumps(str(ROOT / ".github/scripts/promote.cjs"))
    listed = subprocess.run(
        ["node", "-p", f"JSON.stringify(require({script}).EXEMPT)"], capture_output=True, text=True, check=True
    )
    assert set(json.loads(listed.stdout)) == JOBS | {"test-summary"}
    assert set(dev_red.BESIDE) == JOBS


@pytest.mark.feature("mutation-beside-release")
def test_the_mutation_jobs_keep_their_colour_and_are_declared_outside_the_gate() -> None:
    jobs = workflow()
    declared = json.loads((ROOT / ci_wiring.CONFIG).read_text())["not_gates"]
    for name in JOBS:
        assert "continue-on-error" not in jobs[name]
    assert {f"test.yml/{name}" for name in JOBS - {"mutation-stats-seed"}} <= declared.keys()
    assert ci_wiring.check(ci_wiring.load(ROOT), json.loads((ROOT / ci_wiring.CONFIG).read_text())) == []


@pytest.mark.feature("mutation-beside-release")
def test_the_protected_grader_accepts_the_gate_step_and_still_refuses_a_weaker_one() -> None:
    workflows = ci_wiring.load(ROOT)
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    assert gate_protected.grade(workflows, config, workflows, config) == []
    weaker = json.loads(json.dumps(workflows["test.yml"]["jobs"]["gate-required"]))
    weaker["steps"][0]["env"]["KIND"] = "false"
    head = {**workflows, "test.yml": {**workflows["test.yml"]}}
    head["test.yml"]["jobs"] = {**workflows["test.yml"]["jobs"], "gate-required": weaker}
    assert gate_protected.grade(workflows, config, head, config) != []
    [step] = ci_reuse.mutation_beside(ci_reuse.gate_steps())
    assert step["env"]["MUTATION"] == "false"
    assert "INLINE" not in step["env"]


def needs(plan: str = "success", stats: str = "success", merged: str = "success", **outputs: str) -> dict[str, Any]:
    found = {name: {"result": "success", "outputs": {}} for name in PARTS | {"mutation", "lab-verdict"}}
    found["mutation-plan"] = {"result": plan, "outputs": {"shards": "[0, 1]", "stats_parts": "[0]", **outputs}}
    found["mutation-stats"]["result"], found["mutation"]["result"] = stats, merged
    return found


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(
    "found, passes",
    [
        (needs(), True),
        (needs(plan="failure"), False),
        (needs(stats="failure", merged="skipped"), False),
        (needs(stats="cancelled", merged="skipped"), False),
        (needs(stats="skipped"), False),
        (needs(stats="skipped", collected="true"), True),
        (needs(stats="skipped", forwarded="true", shards="[0]", merged="skipped"), True),
        (needs(merged="failure"), False),
        (needs(merged="skipped"), False),
        (needs(merged="skipped", shards="[0]"), True),
        ({**needs(), "lab-verdict": {"result": "failure", "outputs": {}}}, False),
        ({**needs(), "lab-verdict": {"result": "skipped", "outputs": {}}}, True),
        (needs(merged="skipped", shards="[0]", stats_parts="[0, 1]"), False),
        ({**needs(merged="skipped"), "lab-verdict": {"result": "success", "outputs": {"authoritative": '{"mutation": true}', "lab_mutation": "success"}}}, True),
        ({**needs(), "lab-verdict": {"result": "success", "outputs": {"authoritative": '{"mutation": true}', "lab_mutation": "failure"}}}, False),
    ],
)  # fmt: skip
def test_the_outcome_job_applies_the_rule_the_gate_held_pull_requests_to(
    monkeypatch: pytest.MonkeyPatch, found: dict[str, Any], passes: bool
) -> None:
    monkeypatch.setenv("NEEDS", json.dumps(found))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert beside.main() == int(not passes)


@pytest.mark.feature("mutation-beside-release")
def test_the_outcome_says_not_graded_where_nothing_ran_and_never_passed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    for found, said in (
        (needs(stats="failure", merged="skipped"), "Not graded: mutation-stats ended failure, so no mutant has a result."),
        (needs(plan="cancelled", stats="skipped", merged="skipped"), "Not graded: mutation-plan ended cancelled"),
        (needs(merged="failure"), "The mutation job ended failure; its summary names the survivors and the files not graded."),
        (needs(), "Every changed file was graded and no survivor is left."),
    ):  # fmt: skip
        monkeypatch.setenv("NEEDS", json.dumps(found))
        beside.main()
        printed = capsys.readouterr().out
        assert said in printed
        assert said in summary.read_text()
        assert "passed" not in printed


@pytest.mark.feature("mutation-beside-release")
def test_a_report_names_its_survivors_by_file_and_the_files_not_graded() -> None:
    row = {"name": "scripts.a.x_f__mutmut_1", "status": "survived", "lines": [4, 5]}
    report = {
        "files": [
            {"path": "scripts/a.py", "counts": {"survived": 1, "killed": 2}, "failures": [row]},
            {"path": "scripts/b.py", "counts": {"killed": 3}, "failures": []},
        ],
        "not_mutated": [{"path": "scripts/c.py", "reason": "over budget"}],
    }
    text = beside.describe(report)
    assert "Mutants graded: 6; survivors or unsettled: 1 in 1 files; files not graded: 1" in text
    assert "| scripts/a.py | scripts.a.x_f__mutmut_1 | survived | 4, 5 |" in text
    assert "| scripts/c.py | not graded, over budget |" in text
    assert "scripts/b.py" not in text
    assert "passed" not in text


def answer(names: dict[str, str]) -> Any:
    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        rows = [json.dumps({"id": 7, "conclusion": "failure"})]
        if "/jobs?" in argv[2]:
            rows = [name for name, conclusion in names.items() if conclusion != "success"]
        return subprocess.CompletedProcess(argv, 0, "\n".join(rows), "")

    return run


@pytest.mark.feature("mutation-beside-release")
def test_a_gate_red_by_mutation_alone_blocks_no_task_and_files_none() -> None:
    red = {"mutation-stats (3)": "failure", "mutation-shard (1)": "cancelled", "unit (3.12, 1)": "success"}
    assert dev_red.failing_run("/repo", answer(red)) is None
    assert dev_red.failing_run("/repo", answer({**red, "unit (3.12, 1)": "failure"})) == 7
    assert dev_red.failing_run("/repo", answer({**red, "mutation-extra": "failure"})) == 7
    assert dev_red.failing_run("/repo", answer({})) == 7
    found = [{"name": name, "conclusion": conclusion} for name, conclusion in red.items()]
    assert promotion_watch.failed_jobs(found) == []
    assert promotion_watch.failed_jobs([*found, {"name": "lint", "conclusion": "failure"}]) == ["lint"]


@pytest.mark.feature("mutation-beside-release")
def test_the_operators_decision_is_recorded_as_a_demotion_of_one_control() -> None:
    [entry] = yaml.safe_load((ROOT / "delivery.yaml").read_text())["delivery"]["demotions"]
    assert (entry["control"], entry["to"], entry["by"], str(entry["decided"])) == (
        "T9",
        "report",
        "operator",
        "2026-12-24",
    )
    assert entry["words"] == "Twst worked on besides"
    assert entry["reason"]
