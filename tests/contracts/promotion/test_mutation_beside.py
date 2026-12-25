"""The mutation jobs run beside a release: they keep their own colour and hold nothing."""

import hashlib
import json
import os
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_wiring
from scripts.ci_budget import GATE
from scripts.ci_mutation import beside
from scripts.swarm import dev_red, promotion_watch

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
JOBS = {
    "mutation-stats-seed",
    "mutation-plan",
    "mutation-stats",
    "mutation-refine",
    "mutation-probe",
    "mutation-replan",
    "mutation-shard",
    "mutation",
}
READY = "promotion-ready"
LIMIT = "Let two releases at most go out beside a red Gate Required"
LAST = "47dfe22480b6e2c115781b3ca395c5ecf26a2f7c"
ANNOUNCED = "4f007b194dde555091e7eed8a7de7b35c134736b"
SKIPPABLE = {"unit-lost", "unit-rerun", "unit-selected", "sonar-prepare", "helm-kind", "launch-hotfix"}


@cache
def workflow() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def needed(jobs: dict[str, Any], name: str) -> set[str]:
    direct = ci_wiring.needs_of(jobs[name])
    return direct.union(*(needed(jobs, need) for need in direct))


def ready(folder: Path, red: str = "", state: str = "failure") -> subprocess.CompletedProcess[str]:
    """Run the steps of the Promotion ready job on a full gate whose needs are green, but for one."""
    job = workflow()[READY]
    needs: dict[str, Any] = {name: {"result": "skipped" if name in SKIPPABLE else "success"} for name in job["needs"]}
    needs["select"]["outputs"] = {"scope": "full"}
    if red:
        needs[red] = {**needs[red], "result": state}
    split, *_, check = job["steps"]
    kept = folder / "env"
    kept.write_text("")
    first = {**os.environ, "ALL": json.dumps(needs), "GITHUB_ENV": str(kept)}
    subprocess.run(["bash", "-e", "-c", split["run"]], env=first, check=True)
    passed = dict(line.split("=", 1) for line in kept.read_text().splitlines())
    literal = {key: value for key, value in check["env"].items() if "${{" not in value}
    env = {**os.environ, **passed, **literal, "EVENT": "workflow_dispatch", "KIND": "false", "REUSED": "false"}
    return subprocess.run(["bash", "-e", "-c", check["run"]], env=env, capture_output=True, text=True)


@pytest.mark.feature("mutation-beside-release")
def test_the_promotion_reaches_every_job_but_the_mutation_ones() -> None:
    jobs = workflow()
    assert {name for name in jobs if name.startswith("mutation")} == JOBS
    for name in (READY, "promote"):
        assert not (JOBS | {"gate-required"}) & needed(jobs, name)
    graded = ci_wiring.needs_of(jobs["gate-required"])
    assert graded - ci_wiring.needs_of(jobs[READY]) == {"mutation-plan", "mutation-stats", "mutation"}


@pytest.mark.feature("mutation-beside-release")
def test_gate_required_keeps_its_mutation_needs_and_promotion_ready_repeats_its_check() -> None:
    jobs = workflow()
    [gate] = jobs["gate-required"]["steps"]
    assert {"mutation-plan", "mutation-stats", "mutation"} <= set(jobs["gate-required"]["needs"])
    assert jobs[READY]["steps"][-1]["run"] == gate["run"]
    assert jobs[READY]["steps"][-1]["env"]["MUTATION"] == "false"


@pytest.mark.feature("mutation-beside-release")
def test_promotion_ready_holds_on_every_graded_job_that_did_not_pass(tmp_path: Path) -> None:
    passed = ready(tmp_path)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    jobs = workflow()
    graded = ci_wiring.needs_of(jobs["gate-required"]) - JOBS
    for name in sorted(graded):
        for state in ("failure", "cancelled", "") if name in SKIPPABLE else ("failure", "cancelled", "", "skipped"):
            if (name, state) != ("lab-verdict", "skipped"):
                assert ready(tmp_path, name, state).returncode != 0, (name, state)


def counted(folder: Path, releases: str | None, grader: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the step that counts the releases with a gh that gives both answers, or fails where there is none."""
    steps = workflow()[READY]["steps"]
    [step] = [step for step in steps if step.get("name") == LIMIT]
    mint = steps[steps.index(step) - 1]
    assert {key: value for key, value in mint["with"].items() if key.startswith("permission-")} == {
        "permission-contents": "read"
    }
    literal = {"LAST": LAST, "GRADER": ANNOUNCED}
    assert mint["id"] == "app-token"
    graded = "${{ github.event.inputs.head || github.sha }}"
    assert step["env"] == {"GH_TOKEN": "${{ steps.app-token.outputs.token }}", **literal, "GRADED": graded}
    count, blob = (
        "echo unreachable >&2; exit 1" if answer is None else f"echo '{answer}'" for answer in (releases, grader)
    )
    tool = folder / "gh"
    tool.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{folder}/asked"\n'
        f'case "$2" in */compare/*) {count} ;; */contents/*) {blob} ;; *) exit 2 ;; esac\n'
    )
    tool.chmod(0o755)
    path = f"{folder}{os.pathsep}{os.environ['PATH']}"
    commits = {"GRADED": "a" * 40, "GITHUB_SHA": "b" * 40}
    env = {**os.environ, **literal, "PATH": path, "GITHUB_REPOSITORY": "owner/repo", **commits}
    return subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)


@pytest.mark.feature("mutation-beside-release")
def test_the_step_that_counts_releases_names_the_announced_grader() -> None:
    accepted = json.loads((ROOT / "tests/registry/FROZEN_GATES.json").read_text())
    assert ANNOUNCED in json.dumps(accepted)
    text = (ROOT / "tests/registry/FROZEN_CANDIDATES" / ANNOUNCED).read_bytes()
    assert hashlib.sha1(b"blob %d\0" % len(text) + text, usedforsecurity=False).hexdigest() == ANNOUNCED


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(("releases", "grader"), [("0", None), ("1", ANNOUNCED)])
def test_promotion_ready_lets_any_first_release_out_and_a_second_with_the_new_grader(
    tmp_path: Path, releases: str, grader: str | None
) -> None:
    done = counted(tmp_path, releases, grader)
    assert done.returncode == 0, done.stdout + done.stderr
    asked = (tmp_path / "asked").read_text().splitlines()
    assert asked[0] == f"api repos/owner/repo/compare/{LAST}...main --jq .ahead_by"
    read = f"api repos/owner/repo/contents/scripts/gate_protected.py?ref={'a' * 40} --jq .sha"
    assert asked[1:] == ([read] if grader else [])


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(
    ("releases", "grader", "said"),
    [
        ("1", "512f9c37d46dd4d67e1fab0045093d7e2a58c782", "waits for the head that holds the new protected grader"),
        ("1", "null", "protected grader of this head cannot be read"),
        ("1", "", "protected grader of this head cannot be read"),
        ("1", None, "protected grader of this head cannot be read"),
        ("2", ANNOUNCED, "The operator allowed two"),
        ("11", ANNOUNCED, "The operator allowed two"),
        ("null", ANNOUNCED, "cannot be counted"),
        ("", ANNOUNCED, "cannot be counted"),
        (None, ANNOUNCED, "cannot be counted"),
    ],
)
def test_promotion_ready_is_red_and_says_which_limit_holds_the_release(
    tmp_path: Path, releases: str | None, grader: str | None, said: str
) -> None:
    done = counted(tmp_path, releases, grader)
    assert done.returncode == 1
    [line] = [line for line in done.stdout.splitlines() if line.startswith("::error::")]
    assert said in line


@pytest.mark.feature("mutation-beside-release")
def test_the_promotion_script_and_the_watches_name_the_same_jobs() -> None:
    script = json.dumps(str(ROOT / ".github/scripts/promote.cjs"))
    listed = subprocess.run(
        ["node", "-p", f"JSON.stringify(require({script}).EXEMPT)"], capture_output=True, text=True, check=True
    )
    assert set(json.loads(listed.stdout)) == JOBS | {"test-summary", GATE}
    assert set(dev_red.BESIDE) == JOBS


@pytest.mark.feature("mutation-beside-release")
def test_the_mutation_jobs_keep_their_colour() -> None:
    jobs = workflow()
    for name in JOBS:
        assert "continue-on-error" not in jobs[name]
    assert ci_wiring.check(ci_wiring.load(ROOT), json.loads((ROOT / ci_wiring.CONFIG).read_text())) == []


@pytest.mark.feature("mutation-beside-release")
def test_a_report_names_its_survivors_by_file_and_the_files_not_graded() -> None:
    row = {"name": "scripts.a.x_f__mutmut_1", "status": "survived", "lines": [4, 5]}
    report: dict[str, Any] = {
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


@pytest.mark.feature("mutation-beside-release")
def test_a_long_report_names_how_many_survivors_it_leaves_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(beside, "ROWS", 1)
    rows = [{"name": f"x_f__mutmut_{n}", "status": "survived", "lines": [n]} for n in (1, 2, 3)]
    files = [{"path": "a.py", "counts": {"survived": 3}, "failures": rows}]
    text = beside.describe({"files": files, "not_mutated": []})
    assert "x_f__mutmut_1" in text and "x_f__mutmut_2" not in text
    assert "2 more are in the uploaded mutation report." in text


@pytest.mark.feature("mutation-beside-release")
def test_the_summary_is_added_to_the_step_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("before\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    beside.summarize("after\n")
    assert summary.read_text() == "before\nafter\n"
    monkeypatch.delenv("GITHUB_STEP_SUMMARY")
    beside.summarize("never\n")
    assert summary.read_text() == "before\nafter\n"


def answer(names: dict[str, str]) -> Any:
    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        rows = [json.dumps({"id": 7, "conclusion": "failure"})]
        if "/jobs?" in argv[2]:
            rows = [name for name, conclusion in names.items() if conclusion != "success"]
        return subprocess.CompletedProcess(argv, 0, "\n".join(rows), "")

    return run


@pytest.mark.feature("mutation-beside-release")
def test_a_gate_red_by_mutation_alone_blocks_no_task_and_files_none() -> None:
    red = {"mutation-stats (3)": "failure", "mutation-shard (1)": "cancelled", GATE: "failure"}
    assert dev_red.failing_run("/repo", answer(red)) is None
    for other in ("unit (3.12, 1)", "mutation-extra"):
        assert dev_red.failing_run("/repo", answer({**red, other: "failure"})) == 7
    assert dev_red.failing_run("/repo", answer({GATE: "failure"})) == 7
    assert dev_red.failing_run("/repo", answer({})) == 7
    found = [{"name": name, "conclusion": conclusion} for name, conclusion in red.items()]
    assert promotion_watch.failed_jobs(found) == []
    assert promotion_watch.failed_jobs([*found, {"name": "lint", "conclusion": "failure"}]) == ["lint"]
    assert promotion_watch.failed_jobs([{"name": GATE, "conclusion": "failure"}]) == [GATE]


@pytest.mark.feature("mutation-beside-release")
def test_the_operators_decision_is_recorded_as_a_demotion_of_one_control() -> None:
    [entry] = yaml.safe_load((ROOT / "delivery.yaml").read_text())["delivery"]["demotions"]
    assert (entry["control"], entry["to"], entry["by"], str(entry["decided"])) == (
        "T9",
        "report",
        "operator",
        "2026-12-24",
    )
    assert entry["words"] == "Twst worked on besides. Yes it can go to release"
    assert "promotion-ready" in entry["reason"]
    assert "Two releases at most" in entry["reason"]
