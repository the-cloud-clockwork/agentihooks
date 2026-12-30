"""The protected grader admits the lab verdict job cut after its authority read as the unit shards' quick job."""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_runner_trust, ci_wiring, gate_protected
from tests.ci.lab_wiring import edited_lab_condition
from tests.helpers import dead_jobs
from tests.test_gate_protected_lab_queue import _forms

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
QUICK = "lab-authority"
VERDICT = "lab-verdict"
SHARDS = ("unit", "unit-selected")
GATES = (
    "semgrep",
    "writer-lock",
    "test-count",
    "shard-check",
    "sonar",
    "docs",
    "lint",
    "type-gate",
    *SHARDS,
)
EXEMPTION = f"test.yml/{QUICK}"
DECLARATION = {"reason": "The unit shards read the lab authority without the verdict wait.", "owner": "ci-1@swarm"}
JOB_REFUSED = (
    "The head's lab authority job differs from the reviewed lab verdict job cut after its authority read; "
    "the protected branch grades with its own."
)
VERDICT_REFUSED = (
    "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
)
UNWIRED = f"{EXEMPTION} runs on pull requests but is not a need of Gate — Required."
FORGED = 'echo \'authoritative={"unit": true}\' >> "$GITHUB_OUTPUT"'
Edit = Callable[[dict[str, Any]], dict[str, Any]]
Graded = tuple[dict[str, Any], Any, dict[str, Any], Any, Any]


def _refused(gate: str) -> str:
    """Return the problem the grader reports for a gate condition off its reviewed forms."""
    return (
        f"The head's {gate} condition differs from its base condition plus its exact lab clause; "
        "the protected branch grades with its own."
    )


def _clause(job: str, gate: str) -> str:
    """Return the clause that skips the gate in Actions while the job's authority read says the lab grades it."""
    return f"fromJSON(needs.{job}.outputs.authoritative || '{{}}')['{gate}'] != true"


def _move(job: dict[str, Any], gate: str, old: str, new: str) -> None:
    """Point the gate job's need and its lab clause from the old job to the new one."""
    job["needs"] = [new if need == old else need for need in job["needs"]]
    job["if"] = job["if"].replace(_clause(old, gate), _clause(new, gate))


def _cut(job: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the lab verdict job cut after its authority read, keeping only its authoritative output."""
    steps: list[dict[str, Any]] = job["steps"]
    end = 1 + next(index for index, step in enumerate(steps) if step.get("id") == "authority")
    return copy.deepcopy({**job, "outputs": {"authoritative": job["outputs"]["authoritative"]}, "steps": steps[:end]})


def _pinned(job: dict[str, Any]) -> dict[str, Any]:
    """Return the lab verdict job with its dependency install under the grader checkout's locks."""
    steps = [gate_protected.LAB_PINNED_INSTALL if step == gate_protected.LAB_INSTALL else step for step in job["steps"]]
    assert steps != job["steps"]
    return {**job, "steps": steps}


def _forged(job: dict[str, Any]) -> dict[str, Any]:
    """Return the cut job with an authority read that names the unit shards lab graded whatever the base says."""
    cut = _cut(job)
    for step in cut["steps"]:
        if step.get("id") == "authority":
            step["run"] = FORGED
    return cut


def _head_checkout(job: dict[str, Any]) -> dict[str, Any]:
    """Return the cut job checking out the pull request head instead of its protected base."""
    cut = _cut(job)
    cut["steps"][0]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    return cut


def _unwire(workflows: dict[str, Any], config: Any) -> None:
    """Drop the quick job and its exemption and point every gate on it back at the lab verdict job."""
    jobs = workflows["test.yml"]["jobs"]
    jobs.pop(QUICK, None)
    for gate, job in jobs.items():
        if QUICK in job.get("needs", []):
            _move(job, gate, QUICK, VERDICT)
    config["not_gates"].pop(EXEMPTION, None)


def _unwired() -> tuple[dict[str, Any], dict[str, Any], Any, Any]:
    """Return the repository workflows with both shards on the lab verdict job, a head copy, the config and actors."""
    workflows: dict[str, Any] = ci_wiring.load(ROOT)
    config: Any = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    workflows, config = dead_jobs.with_dead_jobs(workflows, config)
    _unwire(workflows, config)
    return workflows, copy.deepcopy(workflows), config, actors


def _wired(quick: Edit = _cut, moved: tuple[str, ...] = SHARDS, declared: bool = True) -> Graded:
    """Return the unwired base and config, a head adding the quick job, its exemption and moved shards, and actors."""
    base, head, config, actors = _unwired()
    jobs = head["test.yml"]["jobs"]
    jobs[QUICK] = quick(jobs[VERDICT])
    for gate in moved:
        _move(jobs[gate], gate, VERDICT, QUICK)
    head_config = copy.deepcopy(config)
    if declared:
        head_config["not_gates"][EXEMPTION] = DECLARATION
    return base, config, head, head_config, actors


def _from_wired(quick: Edit = _cut) -> Graded:
    """Return a base already wiring the quick job, its exemption and both shards, its config, copies of both, actors."""
    _, _, wired, wired_config, actors = _wired(quick)
    return wired, wired_config, copy.deepcopy(wired), copy.deepcopy(wired_config), actors


def _grade(graded: Graded) -> list[str]:
    """Grade the head against the base with the protected grader."""
    base, config, head, head_config, actors = graded
    return gate_protected.grade(base, config, head, head_config, actors)


OFF_CUT: dict[str, Edit] = {
    "the whole verdict job": copy.deepcopy,
    "cut before the authority read": lambda job: {**_cut(job), "steps": _cut(job)["steps"][:-1]},
    "a step after the authority read": lambda job: {**_cut(job), "steps": [*_cut(job)["steps"], {"run": "true"}]},
    "a forged authority output": lambda job: {**_cut(job), "outputs": {"authoritative": '{"unit": true}'}},
    "a verdict output kept": lambda job: {**_cut(job), "outputs": {**job["outputs"]}},
    "another runner": lambda job: {**_cut(job), "runs-on": "ubuntu-latest"},
    "another condition": lambda job: {**_cut(job), "if": "github.event_name == 'pull_request'"},
    "another timeout": lambda job: {**_cut(job), "timeout-minutes": 5},
    "a forged authority read": _forged,
    "the head checked out": _head_checkout,
}

DROPPED_READS: dict[str, Callable[[str, str], str]] = {
    "switched off": lambda condition, gate: "${{ false }}",
    "the clause alone dropped": lambda condition, gate: condition.replace(f" && {_clause(QUICK, gate)}", ""),
    "every other term dropped too": lambda condition, gate: "${{ !cancelled() }}",
}

OTHER_READS: dict[str, tuple[str, Callable[[str], str]]] = {
    "a gate without a verdict clause": (
        "select",
        lambda condition: condition.removesuffix(" }}") + f" && {_clause(QUICK, 'select')} }}}}",
    ),
    "the job result": (
        "select",
        lambda condition: condition.removesuffix(" }}") + " && needs['lab-authority'].result == 'success' }}",
    ),
    "the job in capitals": (
        "select",
        lambda condition: condition.removesuffix(" }}") + " && NEEDS.LAB-AUTHORITY.outputs.authoritative != '' }}",
    ),
    "a lab gated job reading another gate key": (
        "lint",
        lambda condition: condition.replace(_clause(VERDICT, "lint"), _clause(QUICK, "docs")),
    ),
    "another gate key": (
        "unit",
        lambda condition: condition.replace(_clause(VERDICT, "unit"), _clause(QUICK, "unit-selected")),
    ),
    "another output": (
        "unit",
        lambda condition: condition.replace(
            _clause(VERDICT, "unit"), _clause(QUICK, "unit").replace("authoritative", "lab_unit")
        ),
    ),
    "a change beside the clause": (
        "unit",
        lambda condition: condition.replace(_clause(VERDICT, "unit"), _clause(QUICK, "unit")).replace(
            "!cancelled()", "always()"
        ),
    ),
    "both clauses": (
        "unit-selected",
        lambda condition: condition.removesuffix(" }}") + f" && {_clause(QUICK, 'unit-selected')} }}}}",
    ),
}


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("moved", [(), ("unit",), ("unit-selected",), SHARDS, ("lint",), GATES])
@pytest.mark.parametrize("pin", [False, True])
def test_the_cut_job_and_its_exemption_grade_green_with_any_lab_gated_job_moved_onto_it(
    moved: tuple[str, ...], pin: bool
) -> None:
    assert _grade(_wired(lambda job: _cut(_pinned(job) if pin else job), moved)) == []


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_the_cut_job_without_its_exemption_is_unwired() -> None:
    assert _grade(_wired(declared=False)) == [UNWIRED]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("quick", list(OFF_CUT.values()), ids=list(OFF_CUT))
def test_an_authority_job_off_the_cut_is_red_and_gains_neither_its_exemption_nor_the_shards(quick: Edit) -> None:
    assert _grade(_wired(quick)) == [JOB_REFUSED, _refused("unit"), _refused("unit-selected"), UNWIRED]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", SHARDS)
def test_a_shard_reading_the_authority_job_is_red_while_the_head_has_no_cut_job(gate: str) -> None:
    base, head, config, actors = _unwired()
    _move(head["test.yml"]["jobs"][gate], gate, VERDICT, QUICK)
    assert gate_protected.grade(base, config, head, config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize(("gate", "edit"), list(OTHER_READS.values()), ids=list(OTHER_READS))
def test_every_other_read_of_the_authority_job_is_red(gate: str, edit: Callable[[str], str]) -> None:
    base, config, head, head_config, actors = _wired(moved=())
    job = head["test.yml"]["jobs"][gate]
    job["needs"] = [QUICK if need == VERDICT else need for need in job["needs"]]
    job["if"] = edited_lab_condition(job, edit)
    assert gate_protected.grade(base, config, head, head_config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_job_cut_the_same_way_under_another_name_gains_no_exemption_and_no_shard() -> None:
    base, config, head, head_config, actors = _wired(moved=())
    jobs = head["test.yml"]["jobs"]
    jobs["lab-quick"] = jobs.pop(QUICK)
    head_config["not_gates"]["test.yml/lab-quick"] = head_config["not_gates"].pop(EXEMPTION)
    _move(jobs["unit"], "unit", VERDICT, "lab-quick")
    assert gate_protected.grade(base, config, head, head_config, actors) == [
        _refused("unit"),
        "test.yml/lab-quick runs on pull requests but is not a need of Gate — Required.",
    ]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_base_wiring_the_cut_job_holds_the_head_to_the_cut() -> None:
    base, config, head, head_config, actors = _from_wired()
    assert gate_protected.grade(base, config, head, head_config, actors) == []
    head["test.yml"]["jobs"][QUICK]["outputs"]["authoritative"] = '{"unit": true}'
    assert gate_protected.grade(base, config, head, head_config, actors) == [JOB_REFUSED, *map(_refused, SHARDS)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_the_merge_group_rendering_cut_grades_green_beside_a_pull_request_lab_verdict_job() -> None:
    workflows, _, wiring, actors = _forms()
    config: Any = wiring
    workflows, config = dead_jobs.with_dead_jobs(workflows, config)
    _unwire(workflows, config)
    head = copy.deepcopy(workflows)
    jobs = head["test.yml"]["jobs"]
    rendering = gate_protected._merge_group_lab_job(jobs[VERDICT])
    assert rendering is not None and rendering != jobs[VERDICT]
    jobs[QUICK] = _cut(rendering)
    for gate in SHARDS:
        _move(jobs[gate], gate, VERDICT, QUICK)
    head_config = copy.deepcopy(config)
    head_config["not_gates"][EXEMPTION] = DECLARATION
    assert gate_protected.grade(workflows, config, head, head_config, actors) == []


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", SHARDS)
def test_a_clause_moved_onto_the_authority_job_without_needing_it_is_red(gate: str) -> None:
    base, config, head, head_config, actors = _wired(moved=())
    job = head["test.yml"]["jobs"][gate]
    job["if"] = job["if"].replace(_clause(VERDICT, gate), _clause(QUICK, gate))
    assert gate_protected.grade(base, config, head, head_config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_head_dropping_the_wired_cut_job_while_the_shards_read_it_is_red() -> None:
    base, config, head, head_config, actors = _from_wired()
    del head["test.yml"]["jobs"][QUICK]
    del head_config["not_gates"][EXEMPTION]
    assert gate_protected.grade(base, config, head, head_config, actors) == [*map(_refused, SHARDS)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", SHARDS)
def test_a_wired_shard_reading_the_authority_job_without_needing_it_is_red(gate: str) -> None:
    base, config, head, head_config, actors = _from_wired()
    job = head["test.yml"]["jobs"][gate]
    job["needs"] = [need for need in job["needs"] if need != QUICK]
    assert gate_protected.grade(base, config, head, head_config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", SHARDS)
def test_a_shard_moved_back_onto_the_lab_verdict_job_grades_green(gate: str) -> None:
    base, config, head, head_config, actors = _from_wired()
    _move(head["test.yml"]["jobs"][gate], gate, QUICK, VERDICT)
    assert gate_protected.grade(base, config, head, head_config, actors) == []


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_head_reverting_the_whole_wiring_grades_green() -> None:
    base, config, head, head_config, actors = _from_wired()
    _unwire(head, head_config)
    assert gate_protected.grade(base, config, head, head_config, actors) == []


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", SHARDS)
def test_a_clause_moved_back_without_needing_the_lab_verdict_job_is_red(gate: str) -> None:
    base, config, head, head_config, actors = _from_wired()
    job = head["test.yml"]["jobs"][gate]
    job["if"] = job["if"].replace(_clause(QUICK, gate), _clause(VERDICT, gate))
    assert gate_protected.grade(base, config, head, head_config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_wired_pinned_cut_keeps_its_locks() -> None:
    base, config, head, head_config, actors = _from_wired(lambda job: _cut(_pinned(job)))
    jobs = head["test.yml"]["jobs"]
    jobs[QUICK] = _cut(jobs[VERDICT])
    assert gate_protected.grade(base, config, head, head_config, actors) == [JOB_REFUSED, *map(_refused, SHARDS)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_a_wired_cut_may_gain_the_locks() -> None:
    base, config, head, head_config, actors = _from_wired()
    jobs = head["test.yml"]["jobs"]
    jobs[QUICK] = _cut(_pinned(jobs[VERDICT]))
    assert gate_protected.grade(base, config, head, head_config, actors) == []


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", sorted(set(GATES) - {"mutation"}))
def test_a_repository_gate_reading_another_gate_key_from_the_authority_job_is_red(gate: str) -> None:
    workflows: dict[str, Any] = ci_wiring.load(ROOT)
    config: Any = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    workflows, config = dead_jobs.with_dead_jobs(workflows, config)
    head = copy.deepcopy(workflows)
    job = head["test.yml"]["jobs"][gate]
    job["if"] = job["if"].replace(_clause(QUICK, gate), _clause(QUICK, "select"))
    assert gate_protected.grade(workflows, config, head, config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
@pytest.mark.parametrize("gate", sorted(set(GATES) - {"mutation"}))
@pytest.mark.parametrize("weaken", list(DROPPED_READS.values()), ids=list(DROPPED_READS))
def test_a_repository_gate_dropping_its_read_of_the_authority_job_is_red(
    weaken: Callable[[str, str], str], gate: str
) -> None:
    workflows: dict[str, Any] = ci_wiring.load(ROOT)
    config: Any = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    workflows, config = dead_jobs.with_dead_jobs(workflows, config)
    head = copy.deepcopy(workflows)
    job = head["test.yml"]["jobs"][gate]
    reviewed = job["if"]
    job["if"] = edited_lab_condition(job, lambda condition: weaken(condition, gate))
    assert job["if"] != reviewed and QUICK not in job["if"]
    assert gate_protected.grade(workflows, config, head, config, actors) == [_refused(gate)]


@pytest.mark.feature("protected-grader-quick-lab-authority-job")
def test_the_lab_verdict_job_itself_stays_whole() -> None:
    base, head, config, actors = _unwired()
    jobs = head["test.yml"]["jobs"]
    jobs[VERDICT] = _cut(jobs[VERDICT])
    assert gate_protected.grade(base, config, head, config, actors) == [VERDICT_REFUSED]
