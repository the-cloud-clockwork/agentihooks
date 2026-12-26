import copy
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_gate_queue, ci_reuse, ci_runner_trust, ci_wiring, gate_protected
from tests.ci.lab_wiring import legacy_lab_wiring

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]
_REFUSED = "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
_STEPS = f"The head's {gate_protected.GATE} changes its steps; the protected branch grades with its own."
_EVENTS = "github.event_name == 'pull_request' || github.event_name == 'merge_group'"
_BASE = "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}"
_HEAD = "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha }}"
_PINNED = (
    "python -m pip install --quiet --constraint grader/.github/ci-tools/parser.lock "
    "--constraint grader/.github/ci-tools/lint-tools.lock PyYAML==6.0.3 jsonschema==4.25.1"
)
_WIDENED = ('if $event != "pull_request" then .', 'if $event != "pull_request" and $event != "merge_group" then .')
_GATE_EVENTS = f"{_EVENTS} || github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
Workflows = dict[str, dict[str, Any]]


_GATE_BASE = "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || inputs.base }}"
_GATE_HEAD = "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha || github.sha }}"


def _gated(job: dict[str, Any]) -> dict[str, Any]:
    """Render the merge group lab verdict job for the gate run on dev by hand."""
    rendering = copy.deepcopy(job)
    rendering["if"] = _GATE_EVENTS
    _step(rendering, "actions/checkout@v4")["with"]["ref"] = _GATE_BASE
    _step(rendering, "verdict")["env"]["HEAD"] = _GATE_HEAD
    return rendering


def _forms() -> tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]]:
    workflows = copy.deepcopy(ci_wiring.load(_ROOT))
    getattr(ci_gate_queue, "_unreserved")(workflows["test.yml"]["jobs"])
    job = _lab(workflows)
    if job["if"] == _GATE_EVENTS:
        job["if"] = _EVENTS
        for options, key, gate, queue in (
            (_step(job, "actions/checkout@v4")["with"], "ref", _GATE_BASE, _BASE),
            (_step(job, "verdict")["env"], "HEAD", _GATE_HEAD, _HEAD),
        ):
            assert options[key] == gate
            options[key] = queue
    if job["if"] == _EVENTS:
        queued = copy.deepcopy(job)
        job["if"] = "github.event_name == 'pull_request'"
        checkout = _step(job, "actions/checkout@v4")
        assert checkout["with"]["ref"] == _BASE
        checkout["with"]["ref"] = "${{ github.event.pull_request.base.sha }}"
        authority = _step(job, "authority")
        assert authority["env"]["EVENT"] == "${{ github.event_name }}"
        authority["env"].pop("EVENT")
        command = 'python -m scripts.ci_lab_verdict authority . "$EVENT"'
        assert authority["run"].count(command) == 1
        authority["run"] = authority["run"].replace(
            command, "python -m scripts.ci_lab_verdict authority . pull_request"
        )
        verdict = _step(job, "verdict")
        assert verdict["env"]["HEAD"] == _HEAD
        verdict["env"]["HEAD"] = "${{ github.event.pull_request.head.sha }}"
        assert _queued(job) == queued
    install = _step(job, "Install the lab verdict dependencies")
    if install["run"] == _PINNED:
        install["run"] = gate_protected.LAB_INSTALL["run"]
    summary = _summary(workflows)
    for form in (ci_reuse.GATE_LAB_VERDICT, ci_reuse.QUEUE_LAB_VERDICT):
        summary["run"] = summary["run"].replace(form, ci_reuse.LAB_VERDICT)
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    legacy_lab_wiring(workflows, config)
    actors = json.loads((_ROOT / ci_runner_trust.ACTORS).read_text())
    return workflows, copy.deepcopy(workflows), config, actors


def _step(job: dict[str, Any], key: str) -> dict[str, Any]:
    [step] = [step for step in job["steps"] if key in (step.get("id"), step.get("name"), step.get("uses"))]
    return step


def _queued(job: dict[str, Any]) -> dict[str, Any]:
    """Render the pull request lab verdict job for merge groups by hand, as the workflow flip writes it."""
    rendering = copy.deepcopy(job)
    rendering["if"] = _EVENTS
    _step(rendering, "actions/checkout@v4")["with"]["ref"] = _BASE
    authority = _step(rendering, "authority")
    authority["env"]["EVENT"] = "${{ github.event_name }}"
    authority["run"] = authority["run"].replace("authority . pull_request", 'authority . "$EVENT"')
    _step(rendering, "verdict")["env"]["HEAD"] = _HEAD
    return rendering


def _pinned(job: dict[str, Any]) -> dict[str, Any]:
    rendering = copy.deepcopy(job)
    _step(rendering, "Install the lab verdict dependencies")["run"] = _PINNED
    return rendering


def _lab(workflows: Workflows) -> dict[str, Any]:
    return workflows["test.yml"]["jobs"]["lab-verdict"]


def _summary(workflows: Workflows) -> dict[str, Any]:
    return workflows["test.yml"]["jobs"]["gate-required"]["steps"][-1]


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_repository_lab_job_is_the_reviewed_pull_request_rendering() -> None:
    workflows, _, _, _ = _forms()
    job = _lab(workflows)
    assert job["if"] == "github.event_name == 'pull_request'"
    assert _step(job, "actions/checkout@v4")["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert _step(job, "authority")["run"].count("python -m scripts.ci_lab_verdict authority . pull_request") == 1
    assert _step(job, "verdict")["env"]["HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert getattr(gate_protected, "_merge_group_lab_job")(job) == _queued(job)


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_exact_merge_group_rendering_of_the_repository_lab_job_grades_green(pinned: bool) -> None:
    workflows, head, config, actors = _forms()
    job = _pinned(_lab(workflows)) if pinned else _lab(workflows)
    head["test.yml"]["jobs"]["lab-verdict"] = _queued(job)
    assert gate_protected.grade(workflows, config, head, config, actors) == []


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_a_pinned_base_takes_its_merge_group_rendering_and_keeps_its_pin() -> None:
    workflows, head, config, actors = _forms()
    workflows["test.yml"]["jobs"]["lab-verdict"] = _pinned(_lab(workflows))
    head["test.yml"]["jobs"]["lab-verdict"] = _queued(_pinned(_lab(head)))
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    head["test.yml"]["jobs"]["lab-verdict"] = _queued(_lab(_forms()[0]))
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


@pytest.mark.feature("gate-required-split-jobs")
def test_the_merge_group_job_and_the_queue_lab_aggregation_grade_green_together() -> None:
    workflows, head, config, actors = _forms()
    head["test.yml"]["jobs"]["lab-verdict"] = _queued(_lab(head))
    summary = _summary(head)
    assert summary["run"].count(ci_reuse.LAB_VERDICT) == 1
    summary["run"] = summary["run"].replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT"))
    assert gate_protected.grade(workflows, config, head, config, actors) == []


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_a_queued_base_keeps_its_merge_group_rendering() -> None:
    workflows, head, config, actors = _forms()
    workflows["test.yml"]["jobs"]["lab-verdict"] = _queued(_lab(workflows))
    head["test.yml"]["jobs"]["lab-verdict"] = copy.deepcopy(_lab(workflows))
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    head["test.yml"]["jobs"]["lab-verdict"] = _lab(_forms()[0])
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_repository_lab_job_is_the_gate_rendering_of_the_merge_group_job() -> None:
    workflows = ci_wiring.load(_ROOT)
    getattr(ci_gate_queue, "_unreserved")(workflows["test.yml"]["jobs"])
    assert _lab(workflows) == _gated(_queued(_lab(_forms()[0])))


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_a_merge_group_base_takes_only_the_exact_gate_rendering() -> None:
    workflows, head, config, actors = _forms()
    queued = _queued(_lab(workflows))
    workflows["test.yml"]["jobs"]["lab-verdict"] = queued
    job = _gated(queued)
    head["test.yml"]["jobs"]["lab-verdict"] = job
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    _step(job, "actions/checkout@v4")["with"]["ref"] = _GATE_BASE.replace("inputs.base", "github.sha")
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


@pytest.mark.parametrize("part", ["condition", "checkout", "head", "command"])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_a_base_with_the_gate_rendering_keeps_it_exactly(part: str) -> None:
    workflows, head, config, actors = _forms()
    gated = _gated(_queued(_lab(workflows)))
    workflows["test.yml"]["jobs"]["lab-verdict"] = gated
    job = copy.deepcopy(gated)
    head["test.yml"]["jobs"]["lab-verdict"] = job
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    if part == "condition":
        job["if"] = _EVENTS
    elif part == "checkout":
        _step(job, "actions/checkout@v4")["with"]["ref"] = "${{ github.sha }}"
    elif part == "head":
        _step(job, "verdict")["env"]["HEAD"] = "${{ github.sha }}"
    else:
        _step(job, "verdict")["run"] = "true"
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


@pytest.mark.parametrize(
    "edit",
    [
        ('and $event != "workflow_dispatch" then .', 'or $event != "workflow_dispatch" then .'),
        ('and $event != "workflow_dispatch" then .', 'and $event != "push" then .'),
        ('($verdict.outputs["lab_" + .key] // "") != ""', "true"),
    ],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_a_hand_edited_gate_lab_aggregation_is_red(edit: tuple[str, str]) -> None:
    workflows, head, config, actors = _forms()
    summary = _summary(head)
    plain = summary["run"]
    summary["run"] = plain.replace(ci_reuse.LAB_VERDICT, ci_reuse.GATE_LAB_VERDICT)
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    assert ci_reuse.GATE_LAB_VERDICT.count(edit[0]) == 1
    summary["run"] = plain.replace(ci_reuse.LAB_VERDICT, ci_reuse.GATE_LAB_VERDICT.replace(*edit))
    assert gate_protected.grade(workflows, config, head, config, actors) == [_STEPS]


@pytest.mark.parametrize(
    ("verdict", "event", "passed"),
    [
        ("success", "workflow_dispatch", True),
        ("failure", "workflow_dispatch", False),
        ("success", "merge_group", True),
        ("success", "pull_request", True),
        ("success", "push", False),
    ],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_the_gate_lab_aggregation_takes_lab_results_on_the_gate_run_and_never_on_a_push(
    verdict: str, event: str, passed: bool
) -> None:
    [step] = ci_reuse.gate_lab_verdict(ci_reuse.gate_steps())
    needs = _lab_needs("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": verdict})
    result = _gate(step["run"], needs, event)
    assert (result.returncode == 0) == passed, result.stdout + result.stderr


def _revert(part: str) -> Callable[[dict[str, Any], dict[str, Any]], None]:
    def revert(head: dict[str, Any], base: dict[str, Any]) -> None:
        if part == "condition":
            head["if"] = base["if"]
        elif part == "checkout":
            _step(head, "actions/checkout@v4")["with"] = copy.deepcopy(_step(base, "actions/checkout@v4")["with"])
        elif part == "event":
            del _step(head, "authority")["env"]["EVENT"]
        elif part == "authority":
            _step(head, "authority")["run"] = _step(base, "authority")["run"]
        else:
            _step(head, "verdict")["env"]["HEAD"] = _step(base, "verdict")["env"]["HEAD"]

    return revert


@pytest.mark.parametrize("part", ["condition", "checkout", "event", "authority", "head"])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_a_partial_merge_group_rendering_is_red(part: str) -> None:
    workflows, head, config, actors = _forms()
    job = _queued(_lab(workflows))
    _revert(part)(job, _lab(workflows))
    head["test.yml"]["jobs"]["lab-verdict"] = job
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


_WEAKENED: dict[str, Callable[[dict[str, Any]], object]] = {
    "runner": lambda job: job.update({"runs-on": "ubuntu-latest"}),
    "permissions": lambda job: job["permissions"].update({"contents": "write"}),
    "timeout": lambda job: job.update({"timeout-minutes": 360}),
    "outputs": lambda job: job["outputs"].update({"authoritative": '{"unit": true}'}),
    "token": lambda job: _step(job, "app-token")["with"].update({"permission-checks": "write"}),
    "command": lambda job: _step(job, "verdict").update({"run": "true"}),
    "extra": lambda job: job["steps"].append({"run": "true"}),
    "event value": lambda job: _step(job, "authority")["env"].update({"EVENT": "merge_group"}),
    "event list": lambda job: job.update({"if": f"{_EVENTS} || github.event_name == 'push'"}),
    "base": lambda job: _step(job, "actions/checkout@v4")["with"].update({"ref": "${{ github.sha }}"}),
    "head": lambda job: _step(job, "verdict")["env"].update({"HEAD": "${{ github.sha }}"}),
    "lab off": lambda job: _step(job, "authority")["env"].pop("AGENTIHOOKS_LAB_OFF"),
}


@pytest.mark.parametrize("edit", sorted(_WEAKENED))
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_merge_group_rendering_cannot_change_any_other_field(edit: str) -> None:
    workflows, head, config, actors = _forms()
    job = _queued(_lab(workflows))
    _WEAKENED[edit](job)
    head["test.yml"]["jobs"]["lab-verdict"] = job
    assert gate_protected.grade(workflows, config, head, config, actors) == [_REFUSED]


@pytest.mark.parametrize("part", ["condition", "checkout", "authority", "head"])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_an_unreviewed_base_gains_no_merge_group_rendering(part: str) -> None:
    job = copy.deepcopy(_lab(_forms()[0]))
    if part == "condition":
        job["if"] = "github.event_name == 'pull_request' && true"
    elif part == "checkout":
        _step(job, "actions/checkout@v4")["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    elif part == "authority":
        _step(job, "authority")["run"] = "python -m scripts.ci_lab_verdict authority . merge_group"
    else:
        _step(job, "verdict")["env"]["HEAD"] = "${{ github.sha }}"
    assert getattr(gate_protected, "_merge_group_lab_job")(job) == job
    assert getattr(gate_protected, "_merge_group_lab_job")(None) is None


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_merge_group_rendering_leaves_the_reviewed_job_unchanged() -> None:
    job = _lab(_forms()[0])
    before = copy.deepcopy(job)
    getattr(gate_protected, "_merge_group_lab_job")(job)
    assert job == before


@pytest.mark.parametrize(
    "edit",
    [
        ('and $event != "merge_group" then .', 'or $event != "merge_group" then .'),
        ('($verdict.outputs["lab_" + .key] // "") != ""', "true"),
        ('if $event != "pull_request" and', 'if $event != "push" and'),
    ],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_a_hand_edited_queue_lab_aggregation_is_red(edit: tuple[str, str]) -> None:
    workflows, head, config, actors = _forms()
    summary = _summary(head)
    summary["run"] = summary["run"].replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT").replace(*edit))
    assert edit[0] in getattr(ci_reuse, "QUEUE_LAB_VERDICT")
    assert gate_protected.grade(workflows, config, head, config, actors) == [_STEPS]


@pytest.mark.feature("gate-required-split-jobs")
def test_the_queue_lab_verdict_widens_only_the_substitution_event() -> None:
    assert ci_reuse.LAB_VERDICT.count(_WIDENED[0]) == 1
    assert getattr(ci_reuse, "QUEUE_LAB_VERDICT") == ci_reuse.LAB_VERDICT.replace(*_WIDENED)


@pytest.mark.feature("gate-required-split-jobs")
def test_the_queue_lab_aggregation_only_prefixes_the_reviewed_aggregation() -> None:
    form = {"queue_tier": True, "consolidated": True, "summary": True, "docs": True, "watcher_loss": True}
    [lab, *lab_rest] = getattr(ci_reuse, "queue_lab_verdict")(ci_reuse.gate_steps(**form))
    [plain, *rest] = ci_reuse.gate_steps(**form)
    assert lab_rest == rest
    assert lab == {**plain, "run": getattr(ci_reuse, "QUEUE_LAB_VERDICT") + plain["run"]}


def _gate(run: str, needs: dict[str, dict[str, Any]], event: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, NEEDS=json.dumps(needs), MUTATION="false", KIND="false", EVENT=event, REUSED="false")
    return subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True, text=True, check=False)


def _lab_needs(lint: str, verdict: str | None, outputs: dict[str, str]) -> dict[str, dict[str, Any]]:
    needs: dict[str, dict[str, Any]] = {"lint": {"result": lint}, "unit": {"result": "success"}}
    if verdict is not None:
        needs["lab-verdict"] = {"result": verdict, "outputs": outputs}
    return needs


@pytest.mark.parametrize(
    "lint, verdict, outputs, event, passed",
    [
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": "success"}, "pull_request", True),
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": "failure"}, "pull_request", False),
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": "success"}, "merge_group", True),
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": "failure"}, "merge_group", False),
        ("skipped", "success", {"authoritative": '{"lint": true}'}, "merge_group", False),
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": ""}, "merge_group", False),
        ("skipped", "success", {"authoritative": '{"lint": false}', "lab_lint": "success"}, "merge_group", False),
        ("skipped", "success", {"authoritative": '{"unit": true}', "lab_lint": "success"}, "merge_group", False),
        ("skipped", "success", {"authoritative": "{}", "lab_lint": "success"}, "merge_group", False),
        ("skipped", "success", {"authoritative": '{"lint": true}', "lab_lint": "success"}, "push", False),
        ("failure", "success", {"authoritative": '{"lint": true}', "lab_lint": "success"}, "merge_group", True),
        ("success", "skipped", {}, "merge_group", True),
        ("success", "skipped", {}, "push", True),
        ("success", "skipped", {}, "pull_request", False),
        ("success", "failure", {}, "merge_group", False),
        ("success", "cancelled", {}, "merge_group", False),
        ("success", "success", {"authoritative": "[]"}, "merge_group", False),
        ("success", None, {}, "merge_group", True),
    ],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_the_queue_lab_aggregation_takes_authoritative_lab_results_on_merge_groups(
    lint: str, verdict: str | None, outputs: dict[str, str], event: str, passed: bool
) -> None:
    [step] = getattr(ci_reuse, "queue_lab_verdict")(ci_reuse.gate_steps())
    result = _gate(step["run"], _lab_needs(lint, verdict, outputs), event)
    assert (result.returncode == 0) == passed, result.stdout + result.stderr


_QUEUE_GATES = ("unit", "shard-check", "test-count")


def _merge_group_needs(lab: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Return every need of the repository's Gate Required on a merge group the lab grades for the queue gates."""
    gate = _forms()[0]["test.yml"]["jobs"]["gate-required"]
    needs: dict[str, dict[str, Any]] = {name: {"result": "skipped"} for name in gate["needs"]}
    for name in ("select", "split", "collect", "coverage-ratchet"):
        needs[name] = {"result": "success"}
    needs["queue-fail-fast"] = {"result": "success", "outputs": {"failed": ""}}
    authoritative = json.dumps(dict.fromkeys(_QUEUE_GATES, True))
    needs["lab-verdict"] = {"result": "success", "outputs": {"authoritative": authoritative, **lab}}
    return needs


@pytest.mark.parametrize(
    "lab, queued, passed",
    [
        ({f"lab_{gate}": "success" for gate in _QUEUE_GATES}, True, True),
        ({f"lab_{gate}": "success" for gate in _QUEUE_GATES}, False, False),
        ({**{f"lab_{gate}": "success" for gate in _QUEUE_GATES}, "lab_unit": "failure"}, True, False),
        ({**{f"lab_{gate}": "success" for gate in _QUEUE_GATES}, "lab_shard-check": "cancelled"}, True, False),
        ({f"lab_{gate}": "success" for gate in _QUEUE_GATES if gate != "test-count"}, True, False),
        ({f"lab_{gate}": "success" for gate in _QUEUE_GATES if gate != "unit"}, True, False),
    ],
)
@pytest.mark.feature("gate-required-split-jobs")
def test_the_repository_summary_with_the_queue_lab_verdict_grades_merge_groups_from_the_lab(
    lab: dict[str, str], queued: bool, passed: bool
) -> None:
    run = _summary(_forms()[0])["run"]
    if queued:
        run = run.replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT"))
    result = _gate(run, _merge_group_needs(lab), "merge_group")
    assert (result.returncode == 0) == passed, result.stdout + result.stderr


def _lab_watcher(runner: str, deferred: bool, lab: bool) -> dict[str, Any]:
    rendering = ci_gate_queue.watcher(runner, deferred=deferred)
    if lab:
        rendering["needs"].append("lab-verdict")
        _step(rendering, "watch")["env"]["LAB_VERDICT"] = "${{ toJSON(needs.lab-verdict) }}"
    return rendering


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize("lab", [False, True])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_only_the_exact_lab_watcher_dependency_and_environment_are_admitted(deferred: bool, lab: bool) -> None:
    workflows, head, config, actors = _forms()
    jobs = head["test.yml"]["jobs"]
    runner = jobs["gate-required"]["runs-on"]
    rendering = _lab_watcher(runner, deferred, lab)
    jobs["queue-fail-fast"] = rendering
    if lab:
        jobs["lab-verdict"] = _queued(_lab(head))
        summary = _summary(head)
        summary["run"] = summary["run"].replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT"))
    before = copy.deepcopy(head)
    expected = copy.deepcopy(head)
    expected["test.yml"]["jobs"]["gate-required"]["name"] = gate_protected.GATE
    expected["test.yml"]["jobs"]["queue-fail-fast"]["name"] = "queue-fail-fast"
    expected_jobs = expected["test.yml"]["jobs"]
    expected_jobs.pop("queue-order")
    for name in ("select", "collect", "test-count", "split", "unit"):
        expected_jobs[name]["needs"].remove("queue-order")
        expected_jobs[name]["if"] = expected_jobs[name]["if"].replace(
            "(github.event_name != 'merge_group' || needs.queue-order.result == 'success') && ", "", 1
        )
    assert ci_gate_queue.normalize(head) == expected
    assert gate_protected.grade(workflows, config, head, config, actors) == []
    assert head == before
    assert getattr(ci_gate_queue, "watcher")(runner, deferred=deferred, lab=lab) == rendering


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize(
    "edit",
    [
        "missing env",
        "missing lab env",
        "extra env",
        "lab env without need",
        "extra watcher need",
        "extra summary need",
        "command",
    ],
)
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_lab_watcher_refuses_inconsistent_or_weakened_fields(deferred: bool, edit: str) -> None:
    workflows, head, config, actors = _forms()
    jobs = head["test.yml"]["jobs"]
    early = _lab_watcher(jobs["gate-required"]["runs-on"], deferred, True)
    jobs["queue-fail-fast"] = early
    jobs["lab-verdict"] = _queued(_lab(head))
    summary = _summary(head)
    summary["run"] = summary["run"].replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT"))
    watch = _step(early, "watch")
    if edit == "missing env":
        watch.pop("env")
    elif edit == "missing lab env":
        watch["env"].pop("LAB_VERDICT")
    elif edit == "extra env":
        watch["env"]["UNREVIEWED"] = "true"
    elif edit == "lab env without need":
        early["needs"].remove("lab-verdict")
    elif edit == "extra watcher need":
        early["needs"].append("unreviewed")
    elif edit == "extra summary need":
        jobs["gate-required"]["needs"].append("unreviewed")
    else:
        watch["run"] = "true"
    message = (
        "The early queue gate must preserve the reviewed graded inventory"
        if edit == "extra summary need"
        else "The early queue gate must use the exact reviewed context pair and verifier"
    )
    with pytest.raises(ValueError, match=message):
        ci_gate_queue.normalize(head)
    assert gate_protected.grade(workflows, config, head, config, actors) == [message]


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_reviewed_lab_base_is_stable_after_repository_queue_cutover(
    monkeypatch: pytest.MonkeyPatch, queued: bool, pinned: bool
) -> None:
    baseline, _, _, _ = _forms()
    source = copy.deepcopy(baseline)
    job = _pinned(_lab(source)) if pinned else copy.deepcopy(_lab(source))
    if queued:
        job = _queued(job)
        summary = _summary(source)
        summary["run"] = summary["run"].replace(ci_reuse.LAB_VERDICT, getattr(ci_reuse, "QUEUE_LAB_VERDICT"))
    source["test.yml"]["jobs"]["lab-verdict"] = job
    before = copy.deepcopy(source)

    def load(_: Path) -> Workflows:
        return source

    monkeypatch.setattr(ci_wiring, "load", load)
    reviewed, head, _, _ = _forms()
    job = _lab(reviewed)
    assert job["if"] == "github.event_name == 'pull_request'"
    assert _step(job, "actions/checkout@v4")["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert _step(job, "authority")["run"].count("python -m scripts.ci_lab_verdict authority . pull_request") == 1
    assert _step(job, "verdict")["env"]["HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert _step(job, "Install the lab verdict dependencies")["run"] == gate_protected.LAB_INSTALL["run"]
    assert _summary(reviewed)["run"].count(ci_reuse.LAB_VERDICT) == 1
    assert getattr(ci_reuse, "QUEUE_LAB_VERDICT") not in _summary(reviewed)["run"]
    assert _lab(reviewed) == _lab(baseline)
    assert _summary(reviewed) == _summary(baseline)
    assert reviewed == head
    assert source == before


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize("lab", [False, True])
@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_reviewed_watcher_pair_normalizes_as_a_direct_contract(deferred: bool, lab: bool) -> None:
    rendering = _lab_watcher("runner", deferred, lab)
    assert ci_gate_queue.watcher("runner", deferred=deferred, lab=lab) == rendering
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
                        "install-smoke",
                        "type-gate",
                        "lab-verdict",
                    ],
                },
                "queue-fail-fast": rendering,
                "reuse": {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"},
            },
        },
    }
    before = copy.deepcopy(workflow)
    expected = copy.deepcopy(workflow)
    expected["test.yml"]["jobs"]["gate-required"]["name"] = "Gate — Required"
    expected["test.yml"]["jobs"]["queue-fail-fast"]["name"] = "queue-fail-fast"
    assert ci_gate_queue.normalize(workflow) == expected
    assert workflow == before
    if lab:
        workflow["test.yml"]["jobs"]["gate-required"].pop("runs-on")
        workflow["test.yml"]["jobs"]["queue-fail-fast"]["runs-on"] = ""
        expected["test.yml"]["jobs"]["gate-required"].pop("runs-on")
        expected["test.yml"]["jobs"]["queue-fail-fast"]["runs-on"] = ""
        before = copy.deepcopy(workflow)
        assert ci_gate_queue.normalize(workflow) == expected
        assert workflow == before


@pytest.mark.feature("protected-grader-pins-gate-names")
def test_the_merge_group_converter_preserves_the_direct_job_contract() -> None:
    job = {
        "if": "github.event_name == 'pull_request'",
        "steps": [
            {
                "uses": "actions/checkout@v4",
                "with": {"ref": "${{ github.event.pull_request.base.sha }}", "persist-credentials": False},
            },
            {
                "id": "authority",
                "env": {"KEEP": "authority"},
                "run": "python -m scripts.ci_lab_verdict authority . pull_request",
            },
            {
                "id": "verdict",
                "env": {"HEAD": "${{ github.event.pull_request.head.sha }}", "KEEP": "verdict"},
            },
        ],
    }
    before = copy.deepcopy(job)
    convert = getattr(gate_protected, "_merge_group_lab_job")
    assert convert(job) == _queued(job)
    assert job == before
    for index in range(3):
        partial = copy.deepcopy(job)
        partial["steps"].pop(index)
        assert convert(partial) == partial
    for index, key, value in (
        (0, "with", {}),
        (0, "with", {"ref": "unreviewed"}),
        (1, "id", "unreviewed"),
        (1, "run", "true"),
        (2, "id", "unreviewed"),
        (2, "env", {}),
        (2, "env", {"HEAD": "unreviewed"}),
    ):
        partial = copy.deepcopy(job)
        partial["steps"][index][key] = value
        unchanged = copy.deepcopy(partial)
        assert convert(partial) == unchanged
        assert partial == unchanged
    assert convert(None) is None
