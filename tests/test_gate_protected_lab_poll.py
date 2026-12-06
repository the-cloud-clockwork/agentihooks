"""The protected grader accepts the lab verdict job split into a fast authority job and a lab poll job.

The split keeps the authority read under the name lab-verdict and moves the app token and the lab verdict wait into a
lab-poll job; Gate Required may then need lab-poll and read each lab result from it. The single job form stays accepted.
"""

import copy
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_reuse, ci_wiring, gate_protected
from tests.test_gate_protected_lab_queue import _forms, _queued

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
VERDICT = "lab-verdict"
POLL = "lab-poll"
SUMMARY = "gate-required"
STEP_AUTHORITY = "steps.authority.outputs.authoritative"
NEEDS_AUTHORITY = "needs.lab-verdict.outputs.authoritative"
CONDITION = f"{NEEDS_AUTHORITY} != '{{}}'"
VERDICT_REFUSED = (
    "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
)
POLL_REFUSED = (
    "The head's lab verdict and lab poll jobs differ from the reviewed lab verdict job split after its authority "
    "read; the protected branch grades with its own."
)
STEPS_REFUSED = f"The head's {gate_protected.GATE} changes its steps; the protected branch grades with its own."
LINT = '{"lint": true}'
Jobs = dict[str, dict[str, Any]]
Edit = Callable[[dict[str, Any]], dict[str, Any]]
Gate = tuple[str, str, dict[str, Any]]


def _reuse(name: str) -> Any:
    """Return the ci_reuse attribute with the name, so parametrized test ids read as names."""
    return getattr(ci_reuse, name)


def _jobs() -> Jobs:
    """Return a copy of the repository's tests workflow jobs."""
    workflows: dict[str, Any] = ci_wiring.load(ROOT)
    return copy.deepcopy(workflows["test.yml"]["jobs"])


def _legacy() -> Jobs:
    """Return the tests workflow jobs with the lab verdict job in its pull request only form."""
    return _forms()[0]["test.yml"]["jobs"]


def _pinned(job: dict[str, Any]) -> dict[str, Any]:
    """Return the lab verdict job with its dependency install under the grader checkout's locks."""
    steps = [gate_protected.LAB_PINNED_INSTALL if step == gate_protected.LAB_INSTALL else step for step in job["steps"]]
    assert steps != job["steps"]
    return {**job, "steps": steps}


def _split(job: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split the lab verdict job by hand into its authority cut and the lab poll job that waits on the lab."""
    steps: list[dict[str, Any]] = job["steps"]
    end = 1 + next(index for index, step in enumerate(steps) if step.get("id") == "authority")
    outputs: dict[str, Any] = job["outputs"]
    cut = {**job, "outputs": {"authoritative": outputs["authoritative"]}, "steps": steps[:end]}
    poll = {
        **job,
        "needs": VERDICT,
        "if": CONDITION,
        "outputs": {key: value for key, value in outputs.items() if key.startswith("lab_")},
        "steps": copy.deepcopy(steps[: end - 1] + steps[end:]),
    }
    for step in poll["steps"][end - 1 :]:
        del step["if"]
    _step(poll, "verdict")["env"]["AUTHORITATIVE"] = f"${{{{ {NEEDS_AUTHORITY} }}}}"
    return copy.deepcopy(cut), poll


def _split_jobs(jobs: Jobs, edit: Edit = copy.deepcopy) -> Jobs:
    """Return the jobs with the edited lab verdict job split and Gate Required needing the lab poll job."""
    split = copy.deepcopy(jobs)
    split[VERDICT], split[POLL] = _split(edit(copy.deepcopy(jobs[VERDICT])))
    split[SUMMARY]["needs"] = [*jobs[SUMMARY]["needs"], POLL]
    return split


def _problems(base: Jobs, head: Jobs) -> list[str]:
    """Return the lab problems the protected grader finds in the head jobs against the base jobs."""
    return gate_protected._lab_problems(base, head, head[SUMMARY])


def _step(job: dict[str, Any], key: str) -> dict[str, Any]:
    [step] = [step for step in job["steps"] if key in (step.get("id"), step.get("name"), step.get("uses"))]
    return step


def _without_if(job: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in job.items() if key != "if"}


def _widened(job: dict[str, Any]) -> dict[str, Any]:
    return {**job, "permissions": {"contents": "read", "checks": "write"}}


def _head_checkout(job: dict[str, Any]) -> dict[str, Any]:
    _step(job, "actions/checkout@v4")["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    return job


def _forged_authority(job: dict[str, Any]) -> dict[str, Any]:
    _step(job, "verdict")["env"]["AUTHORITATIVE"] = LINT
    return job


def _extra_output(job: dict[str, Any]) -> dict[str, Any]:
    return {**job, "outputs": {**job["outputs"], "lab_forged": "success"}}


FORMS: dict[str, Edit] = {
    "reviewed": copy.deepcopy,
    "pinned": _pinned,
    "merge group": _queued,
    "pinned merge group": lambda job: _queued(_pinned(job)),
}
FORGERIES: dict[str, Edit] = {
    "unconditional": _without_if,
    "widened permissions": _widened,
    "head checkout": _head_checkout,
    "forged authority": _forged_authority,
    "extra output": _extra_output,
}


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_the_single_lab_verdict_job_raises_no_lab_problem() -> None:
    jobs = _jobs()
    assert _problems(jobs, copy.deepcopy(jobs)) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize("form", sorted(FORMS))
def test_the_split_of_every_reviewed_lab_verdict_form_raises_no_lab_problem(form: str) -> None:
    base = _legacy()
    assert _problems(base, _split_jobs(base, FORMS[form])) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize("edit", [copy.deepcopy, _pinned], ids=["reviewed", "pinned"])
def test_the_split_of_the_repository_lab_verdict_job_raises_no_lab_problem(edit: Edit) -> None:
    jobs = _jobs()
    assert _problems(jobs, _split_jobs(jobs, edit)) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_a_base_already_split_raises_no_lab_problem_for_its_own_split() -> None:
    split = _split_jobs(_jobs())
    assert _problems(split, copy.deepcopy(split)) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_the_split_poll_job_waits_on_the_authority_job_with_every_lab_output() -> None:
    job = _jobs()[VERDICT]
    split = gate_protected._lab_split(job)
    assert split is not None
    cut, poll = split
    assert cut == gate_protected._authority_cut(job)
    assert (poll["needs"], poll["if"]) == (VERDICT, CONDITION)
    assert [step.get("id") for step in poll["steps"]] == [None, None, None, "app-token", "verdict"]
    assert [step for step in poll["steps"] if "if" in step] == []
    assert _step(poll, "verdict")["env"]["AUTHORITATIVE"] == f"${{{{ {NEEDS_AUTHORITY} }}}}"
    assert STEP_AUTHORITY not in json.dumps(poll)
    assert set(poll["outputs"]) == {key for key in job["outputs"] if key.startswith("lab_")} != set()
    assert gate_protected._lab_split(cut) is None


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize("forgery", sorted(FORGERIES))
@pytest.mark.parametrize("split_base", [False, True], ids=["single base", "split base"])
def test_a_forged_lab_poll_job_is_red(forgery: str, split_base: bool) -> None:
    jobs = _jobs()
    head = _split_jobs(jobs)
    head[POLL] = FORGERIES[forgery](copy.deepcopy(head[POLL]))
    assert _problems(_split_jobs(jobs) if split_base else jobs, head) == [POLL_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_a_lab_verdict_job_that_still_polls_beside_the_lab_poll_job_is_red() -> None:
    jobs = _jobs()
    head = _split_jobs(jobs)
    head[VERDICT] = copy.deepcopy(jobs[VERDICT])
    assert _problems(jobs, head) == [POLL_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_a_head_dropping_the_base_lab_poll_job_is_red() -> None:
    base = _split_jobs(_jobs())
    head = copy.deepcopy(base)
    del head[POLL]
    assert _problems(base, head) == [POLL_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_a_cut_lab_verdict_job_without_its_lab_poll_job_is_red() -> None:
    jobs = _jobs()
    head = _split_jobs(jobs)
    del head[POLL]
    assert _problems(jobs, head) == [VERDICT_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_a_gate_condition_reading_the_lab_poll_job_is_red() -> None:
    jobs = _jobs()
    head = _split_jobs(jobs)
    head["select"]["if"] = head["select"]["if"].removesuffix(" }}") + " && needs.lab-poll.outputs.lab_lint != '' }}"
    assert _problems(jobs, head) == [
        "The head's select condition differs from its base condition plus its exact lab clause; "
        "the protected branch grades with its own."
    ]


def _summary(needs: list[str], steps: list[dict[str, Any]]) -> Gate:
    """Return a Gate Required job with the needs and steps."""
    return ("test.yml", SUMMARY, {"name": gate_protected.GATE, "needs": needs, "if": "${{ always() }}", "steps": steps})


def _base_summary() -> Gate:
    return _summary(["unit", "lint", "wiring"], [{"run": "jq -e 'all(.[]; .result == \"success\")'"}])


def _repository_summary(prefix: str, poll: bool) -> tuple[Gate, Gate]:
    """Return the repository's Gate Required and a head copy whose lab aggregation is the prefix."""
    job = _jobs()[SUMMARY]
    head = copy.deepcopy(job)
    [step, *rest] = head["steps"]
    assert step["run"].count(ci_reuse.QUEUE_LAB_VERDICT) == 1
    head["steps"] = [{**step, "run": step["run"].replace(ci_reuse.QUEUE_LAB_VERDICT, prefix)}, *rest]
    head["needs"] = [*job["needs"], POLL] if poll else job["needs"]
    return ("test.yml", SUMMARY, job), ("test.yml", SUMMARY, head)


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(
    "form",
    [{}, {"selected": True}, {"queue_tier": True, "consolidated": True}, {"queue_tier": True, "promotion": True}],
)
@pytest.mark.parametrize("render", ["lab_poll_verdict", "queue_lab_poll_verdict"])
def test_a_head_switching_to_the_split_lab_aggregation_with_the_lab_poll_need_is_green(
    form: dict[str, bool], render: str
) -> None:
    head = _summary(["unit", "lint", "wiring", VERDICT, POLL], _reuse(render)(ci_reuse.gate_steps(**form)))
    assert gate_protected._aggregator_problems(_base_summary(), head) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_the_repository_aggregator_with_the_split_lab_aggregation_and_the_lab_poll_need_is_green() -> None:
    assert gate_protected._aggregator_problems(*_repository_summary(_reuse("QUEUE_LAB_POLL_VERDICT"), True)) == []


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(
    ("prefix", "poll"),
    [("QUEUE_LAB_POLL_VERDICT", False), ("QUEUE_LAB_VERDICT", True)],
    ids=["split aggregation without the lab poll need", "single aggregation with the lab poll need"],
)
def test_the_repository_aggregator_mixing_a_lab_aggregation_and_a_lab_job_form_is_red(prefix: str, poll: bool) -> None:
    graded = _repository_summary(_reuse(prefix), poll)
    assert gate_protected._aggregator_problems(*graded) == [STEPS_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(
    "edit",
    [
        ('$poll.outputs["lab_" + .key]', '$verdict.outputs["lab_" + .key]'),
        ('elif $poll.result != "success"', "elif false"),
        ('del(."lab-verdict", ."lab-poll")', 'del(."lab-verdict")'),
    ],
)
def test_a_hand_edited_split_lab_aggregation_is_red(edit: tuple[str, str]) -> None:
    [step] = _reuse("queue_lab_poll_verdict")(ci_reuse.gate_steps(queue_tier=True, consolidated=True))
    assert edit[0] in step["run"]
    head = _summary(["unit", "lint", "wiring", VERDICT, POLL], [{**step, "run": step["run"].replace(*edit)}])
    assert gate_protected._aggregator_problems(_base_summary(), head) == [STEPS_REFUSED]


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(
    ("render", "prefix"),
    [("lab_poll_verdict", "LAB_POLL_VERDICT"), ("queue_lab_poll_verdict", "QUEUE_LAB_POLL_VERDICT")],
)
def test_the_split_renderers_prefix_the_aggregation_with_the_split_lab_aggregation(render: str, prefix: str) -> None:
    steps = [{"name": "Require every gate to succeed", "run": "exit 0\n"}, {"run": "true"}]
    assert _reuse(render)(steps) == [
        {"name": "Require every gate to succeed", "run": _reuse(prefix) + "exit 0\n"},
        {"run": "true"},
    ]


def _aggregate(prefix: str, event: str, needs: dict[str, Any]) -> tuple[int, str | None]:
    """Run the split lab aggregation under bash and jq; return its exit code and the lint result it leaves."""
    environment = {"PATH": os.environ["PATH"], "NEEDS": json.dumps(needs), "EVENT": event}
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", prefix + 'printf "%s" "$NEEDS"\n']
    done = subprocess.run(shell, env=environment, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return done.returncode, None
    left: dict[str, Any] = json.loads(done.stdout)
    assert set(left) == {"lint"}
    return 0, left["lint"]["result"]


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(
    ("prefix", "event"),
    [
        ("LAB_POLL_VERDICT", "pull_request"),
        ("QUEUE_LAB_POLL_VERDICT", "pull_request"),
        ("QUEUE_LAB_POLL_VERDICT", "merge_group"),
    ],
)
@pytest.mark.parametrize(
    ("verdict", "authoritative", "poll", "lab", "expected"),
    [
        ("success", LINT, "success", "failure", (0, "failure")),
        ("success", LINT, "success", "success", (0, "success")),
        ("success", LINT, "success", None, (0, "skipped")),
        ("success", "{}", "skipped", None, (0, "skipped")),
        ("success", LINT, "skipped", None, (1, None)),
        ("success", LINT, "failure", None, (1, None)),
        ("success", "{}", "failure", None, (1, None)),
        ("failure", LINT, "skipped", None, (1, None)),
    ],
)
def test_the_split_lab_aggregation_takes_each_lab_result_from_the_lab_poll_job(
    prefix: str,
    event: str,
    verdict: str,
    authoritative: str,
    poll: str,
    lab: str | None,
    expected: tuple[int, str | None],
) -> None:
    needs = {
        "lint": {"result": "skipped", "outputs": {}},
        VERDICT: {"result": verdict, "outputs": {"authoritative": authoritative}},
        POLL: {"result": poll, "outputs": {} if lab is None else {"lab_lint": lab}},
    }
    assert _aggregate(_reuse(prefix), event, needs) == expected


@pytest.mark.feature("protected-grader-lab-poll-split")
def test_the_split_lab_aggregation_passes_off_pull_requests_with_both_lab_jobs_skipped() -> None:
    needs = {
        "lint": {"result": "success", "outputs": {}},
        VERDICT: {"result": "skipped", "outputs": {}},
        POLL: {"result": "skipped", "outputs": {}},
    }
    assert _aggregate(_reuse("QUEUE_LAB_POLL_VERDICT"), "push", needs) == (0, "success")


@pytest.mark.feature("protected-grader-lab-poll-split")
@pytest.mark.parametrize(("lab", "code"), [("success", 0), ("failure", 1), (None, 1)], ids=["pass", "fail", "absent"])
def test_the_split_gate_required_fails_an_authoritative_gate_without_a_passing_lab_result(
    lab: str | None, code: int
) -> None:
    [step] = ci_reuse.lab_poll_verdict(ci_reuse.gate_steps(queue_tier=True))
    passed = {"result": "success", "outputs": {}}
    needs = {job: passed for job in ("durations", "test-count", "semgrep", "sonar")} | {
        "select": {"result": "success", "outputs": {"scope": "none"}},
        "lint": {"result": "skipped", "outputs": {}},
        VERDICT: {"result": "success", "outputs": {"authoritative": LINT}},
        POLL: {"result": "success", "outputs": {} if lab is None else {"lab_lint": lab}},
    }
    environment = {"PATH": os.environ["PATH"], "NEEDS": json.dumps(needs), "EVENT": "pull_request", "MUTATION": "false"}
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]]
    assert subprocess.run(shell, env=environment, capture_output=True, text=True, check=False).returncode == code
