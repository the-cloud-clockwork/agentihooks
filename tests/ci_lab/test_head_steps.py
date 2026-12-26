"""A gate grade also runs the steps its graded commit adds or writes differently, beside every step of the base."""

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from scripts.ci_lab import executors, run_static, scheduler, static_exclusions, static_gates
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.units import Priority
from scripts.dep_manifest import _git
from tests.ci_lab.test_executors import FakeWorktrees, Recorder, folder, lease, pod_of
from tests.ci_lab.test_executors import venv as venv
from tests.ci_lab.test_scheduler import (
    ACTOR,
    DELIVERY,
    HEAD_A,
    LOCK,
    Run,
    _commit,
    _no_tests,
    _unknown,
    pull_plan,
    unit,
)
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import origin as origin

WORKFLOW = ".github/workflows/test.yml"
KEPT = {"name": "Kept check", "run": "python tests/kept.py"}
LOOSER = {"name": "Kept check", "run": "python tests/kept.py --loose"}
ADDED = {"name": "New check", "run": "python tests/new.py"}
OTHER = {"name": "New check", "run": "python tests/new.py --other"}
SECRET = {"name": "New check", "run": "python tests/new.py", "env": {"KEY": "${{ secrets.KEY }}"}}
SECRET_IF = {**ADDED, "if": "${{ secrets.KEY != '' }}"}
FIRST = {"id": "first", "run": "echo", "env": {"KEY": "${{ secrets.KEY }}"}}
AFTER = {**ADDED, "env": {"KEY": "${{ steps.first.outputs.key }}"}}
UNSUPPLIED = {"name": "New check", "run": "python tests/new.py", "env": {"KEY": "${{ vars.KEY }}"}}
DISPATCHED = {**ADDED, "if": "github.event_name == 'workflow_dispatch'"}
BASE_STEP, CHANGED_STEP, ADDED_STEP = "lint/kept-check", "lint/kept-check@head", "lint/new-check@head"
CATALOG = json.dumps({"lint/new-check": {"reason": "needs the network"}})

Step = Mapping[str, object]


def _workflow(*steps: Step) -> str:
    return yaml.safe_dump({"jobs": {"lint": {"steps": list(steps)}, "gate-required": {"needs": ["lint"]}}})


def _grade(
    tmp_path: Path,
    repo: Path,
    *steps: Step,
    gate: bool = True,
    promotion: bool = False,
    listed: tuple[str, ...] = (),
    extra: dict[str, str] | None = None,
    base: str = "",
) -> scheduler.Plan:
    delivery = json.dumps({"lab": {**DELIVERY["lab"], "authoritative": list(listed), "gate_required": True}})
    scripts = {"tests/kept.py": "kept = 1\n", "delivery.yaml": delivery}
    base = base or _commit(repo, {WORKFLOW: _workflow(KEPT), **scripts})
    head = _commit(repo, {WORKFLOW: _workflow(*steps), "tests/new.py": "new = 1\n", **(extra or {})})
    node = tmp_path / "node"
    if not node.exists():
        _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    expander = scheduler.MirrorExpander(node, tmp_path / "mirrors" / "stores", toolchain, _no_tests, _unknown)
    request = GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False)
    return expander.expand(replace(request, gate=gate, promotion=head if promotion else ""))


def _steps(plan: scheduler.Plan) -> dict[str, str]:
    return {name: item.key for item in plan.gates["lint"] for name in item.members}


@pytest.mark.feature("lab-gate-runs-added-steps")
@pytest.mark.parametrize(("gate", "promotion"), [(True, False), (False, True)])
@pytest.mark.parametrize(
    ("steps", "more"),
    [
        pytest.param((KEPT, ADDED), {ADDED_STEP}, id="added"),
        pytest.param((LOOSER,), {CHANGED_STEP}, id="changed"),
        pytest.param((ADDED,), {ADDED_STEP}, id="added-while-the-old-one-is-dropped"),
        pytest.param((KEPT,), set(), id="same"),
    ],
)
def test_a_gate_and_a_release_run_the_steps_the_graded_commit_writes_beside_every_step_of_its_base(
    tmp_path: Path, origin: tuple[Path, str, str], steps: tuple[Step, ...], more: set[str], gate: bool, promotion: bool
) -> None:
    found = _grade(tmp_path, origin[0], *steps, gate=gate, promotion=promotion)
    assert set(_steps(found)) == {BASE_STEP} | more
    assert found.elsewhere == ()


@pytest.mark.feature("lab-gate-runs-added-steps")
def test_an_ordinary_pull_request_runs_the_steps_of_its_base_alone(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    assert set(_steps(_grade(tmp_path, origin[0], LOOSER, ADDED, gate=False))) == {BASE_STEP}


@pytest.mark.feature("lab-gate-runs-added-steps")
@pytest.mark.parametrize(
    ("steps", "extra"),
    [
        pytest.param((SECRET,), {}, id="reads-a-secret"),
        pytest.param((SECRET_IF,), {}, id="reads-a-secret-in-its-condition"),
        pytest.param((FIRST, AFTER), {}, id="reads-a-secret-through-an-earlier-step"),
        pytest.param((UNSUPPLIED,), {}, id="reads-an-unknown-name"),
        pytest.param((DISPATCHED,), {}, id="runs-only-on-a-dispatched-gate"),
        pytest.param((ADDED,), {static_exclusions.PATH: CATALOG}, id="excluded-by-the-graded-commit"),
    ],
)
@pytest.mark.parametrize("listed", [(), ("lint",)])
def test_an_added_step_the_lab_cannot_run_is_left_to_github_or_holds_the_group_the_lab_decides(
    tmp_path: Path,
    origin: tuple[Path, str, str],
    steps: tuple[Step, ...],
    extra: dict[str, str],
    listed: tuple[str, ...],
) -> None:
    found = _grade(tmp_path, origin[0], KEPT, *steps, listed=listed, extra=extra)
    assert set(_steps(found)) == ({BASE_STEP, ADDED_STEP} if listed else {BASE_STEP})
    assert found.elsewhere == (() if listed else (ADDED_STEP,))


@pytest.mark.feature("lab-gate-runs-added-steps")
@pytest.mark.parametrize(("step", "decides"), [(ADDED, True), (SECRET, False)])
def test_a_release_with_an_added_step_the_lab_cannot_run_is_not_decided_by_the_lab(
    tmp_path: Path, origin: tuple[Path, str, str], step: Step, decides: bool
) -> None:
    found = _grade(tmp_path, origin[0], KEPT, step, gate=False, promotion=True, listed=("lint",))
    assert found.posts_gate is decides


@pytest.mark.feature("lab-gate-runs-added-steps")
def test_an_empty_workflow_file_in_the_graded_commit_refuses_the_grade(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    with pytest.raises(ValueError, match="cannot read the steps of the graded commit"):
        _grade(tmp_path, origin[0], extra={WORKFLOW: ""})


@pytest.mark.feature("lab-gate-runs-added-steps")
def test_a_step_of_the_graded_commit_is_keyed_on_its_own_text(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    registry = {".github/input-keys.json": json.dumps({"lint/new-check": {"paths": ["tests"], "tools": []}})}
    first = _steps(_grade(tmp_path, origin[0], KEPT, ADDED, extra=registry))
    base = _git(origin[0], "rev-parse", "HEAD~1").strip()
    second = _steps(_grade(tmp_path, origin[0], KEPT, OTHER, extra=registry, base=base))
    assert first[ADDED_STEP] != second[ADDED_STEP]


@pytest.fixture
def trees(tmp_path: Path) -> FakeWorktrees:
    def tree(name: str, *steps: Step, extra: dict[str, str] | None = None) -> Path:
        files = {WORKFLOW: _workflow(*steps), ".github/input-keys.json": "{}", LOCK: "lock", **(extra or {})}
        return folder(tmp_path, name, files)

    return FakeWorktrees(
        {
            "h1": tree("head", LOOSER, ADDED),
            "s1": tree("secret", KEPT, SECRET),
            "d1": tree("dispatched", KEPT, DISPATCHED),
            "u1": tree("unsupplied", KEPT, UNSUPPLIED),
            "x1": tree("excluded", KEPT, ADDED, extra={static_exclusions.PATH: CATALOG}),
            "b1": tree("base", KEPT),
            "g1": tree("grader", KEPT),
        }
    )


@pytest.mark.feature("lab-gate-runs-added-steps")
@pytest.mark.parametrize(
    ("name", "run"),
    [(BASE_STEP, KEPT["run"]), (CHANGED_STEP, LOOSER["run"]), (ADDED_STEP, ADDED["run"])],
)
def test_the_worker_reads_a_step_of_the_graded_commit_from_its_tree_and_every_other_from_the_grader(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, venv: Recorder, trees: FakeWorktrees, name: str, run: str
) -> None:
    summary = folder(tmp_path, "run", {"summary.md": ""}) / "summary.md"
    (tmp_path / "log.txt").touch()
    ran = Recorder(run_static.Result(name, 0, tmp_path / "log.txt", summary))
    monkeypatch.setattr(executors.run_static, "run", ran)
    pod = pod_of(tmp_path, trees)
    executors.static(pod, lease("static", "k", (name,)), pod.runs)
    [(found, *_, grader, _)] = ran.calls
    assert isinstance(found, static_gates.StaticGate)
    assert (found.name, found.run) == (name, run)
    assert grader == trees.trees["g1"]


@pytest.mark.feature("lab-gate-runs-added-steps")
@pytest.mark.parametrize("head", ["s1", "d1", "u1", "x1"])
def test_the_worker_refuses_a_step_of_the_graded_commit_the_lab_cannot_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, venv: Recorder, trees: FakeWorktrees, head: str
) -> None:
    ran = Recorder(None)
    monkeypatch.setattr(executors.run_static, "run", ran)
    pod = pod_of(tmp_path, trees)
    with pytest.raises(ValueError, match="the lab cannot run lint/new-check@head"):
        executors.static(pod, replace(lease("static", "k", (ADDED_STEP,)), head=head), pod.runs)
    assert ran.calls == []


@pytest.mark.feature("lab-gate-runs-added-steps")
def test_the_check_text_names_each_step_run_as_the_graded_commit_writes_it(lab: Callable[..., Run]) -> None:
    added = replace(unit(2), members=(ADDED_STEP,))
    run = lab({HEAD_A: pull_plan({"lint": (unit(1), added), "semgrep": (unit(3),)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    told = "The graded commit adds or changes these steps, so the lab grades each as it writes it or ends it without "
    told += "a verdict: lint/new-check."
    named = {
        gate: told in output.summary
        for _, gate, _, _, output, _ in run.lab.poster.posts
        if gate in ("lint", "semgrep", scheduler.REQUIRED)
    }
    assert named == {"lint": True, "semgrep": False, scheduler.REQUIRED: True}
