import copy
import inspect
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_frozen, ci_wiring, gate_protected
from scripts.ci_lab import expressions
from tests.ci.lab_wiring import edited_lab_condition

_ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.unit


def _workflow():
    from scripts.ci_branch_lanes import GROUP

    return {
        "concurrency": {"group": GROUP, "queue": "max", "cancel-in-progress": False},
        True: {"pull_request": {"branches": ["dev"]}, "merge_group": None, "push": {"branches": ["dev"]}},
        "jobs": {
            "unit": {"runs-on": "ubuntu-latest"},
            "lint": {"runs-on": "ubuntu-latest"},
            "wiring": {"runs-on": "ubuntu-latest"},
            "gate": {
                "name": "Gate — Required",
                "needs": ["unit", "lint", "wiring"],
                "if": "${{ always() }}",
                "steps": [{"run": "jq -e 'all(.[]; .result == \"success\")'"}],
            },
        },
    }


def _grade(head, base=None, head_config=None, base_config=None):
    base = base or {"test.yml": _workflow()}
    return gate_protected.grade(base, base_config or {}, head, head_config or {})


def _entry():
    return {"reason": "why", "owner": "ci-1@swarm", "expires": "2026-12-01"}


def test_an_unchanged_head_is_green():
    assert _grade({"test.yml": _workflow()}) == []


def test_a_head_adding_a_gated_job_is_green():
    head = _workflow()
    head["jobs"]["audit"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate"]["needs"].append("audit")
    assert _grade({"test.yml": head}) == []


def test_a_head_dropping_a_need_is_red():
    head = _workflow()
    head["jobs"]["gate"]["needs"].remove("lint")
    problems = _grade({"test.yml": head})
    assert "The head's Gate — Required drops the base need lint." in problems


def test_a_head_deleting_the_wiring_job_with_its_need_is_red():
    head = _workflow()
    del head["jobs"]["wiring"]
    head["jobs"]["gate"]["needs"].remove("wiring")
    assert "The head's Gate — Required drops the base need wiring." in _grade({"test.yml": head})


@pytest.mark.parametrize(
    "field, value",
    [
        ("steps", [{"run": "true"}]),
        ("if", "${{ false }}"),
        ("continue-on-error", True),
    ],
)
def test_a_head_rewriting_the_aggregator_is_red(field, value):
    head = _workflow()
    head["jobs"]["gate"][field] = value
    problems = _grade({"test.yml": head})
    assert f"The head's Gate — Required changes its {field}; the protected branch grades with its own." in problems


def test_a_head_moving_the_aggregator_is_red():
    head = _workflow()
    head["jobs"]["required"] = head["jobs"].pop("gate")
    assert "The head moves Gate — Required from test.yml/gate to test.yml/required." in _grade({"test.yml": head})


def test_a_head_without_the_aggregator_is_red():
    head = _workflow()
    del head["jobs"]["gate"]
    assert _grade({"test.yml": head}) == ["The head holds 0 jobs named Gate — Required; exactly one must be."]


def test_a_head_adding_a_second_aggregator_is_red():
    head = _workflow()
    extra = {True: {"pull_request": None}, "jobs": {"fake": {"name": "Gate — Required", "steps": [{"run": "true"}]}}}
    assert "The head holds 2 jobs named Gate — Required; exactly one must be." in _grade(
        {"test.yml": head, "extra.yml": extra}
    )


def test_a_head_declaring_its_own_non_gate_entry_is_red():
    head = _workflow()
    head["jobs"]["planted"] = {"runs-on": "ubuntu-latest"}
    problems = _grade({"test.yml": head}, head_config={"not_gates": {"test.yml/planted": _entry()}})
    assert "test.yml/planted runs on pull requests but is not a need of Gate — Required." in problems


def test_a_head_and_base_declaration_date_never_blocks_grading() -> None:
    base = _workflow()
    base["jobs"]["slow"] = {"runs-on": "ubuntu-latest"}
    head = copy.deepcopy(base)
    old = {**_entry(), "expires": "2026-10-01"}
    problems = _grade(
        {"test.yml": head},
        base={"test.yml": base},
        base_config={"not_gates": {"test.yml/slow": old}},
        head_config={"not_gates": {"test.yml/slow": {**old, "expires": "2027-01-01"}}},
    )
    assert problems == []


def test_a_head_retiring_a_declared_job_with_its_entry_is_green():
    base = _workflow()
    base["jobs"]["slow"] = {"runs-on": "ubuntu-latest"}
    problems = _grade(
        {"test.yml": _workflow()},
        base={"test.yml": base},
        base_config={"not_gates": {"test.yml/slow": _entry()}},
    )
    assert problems == []


def test_a_base_without_the_aggregator_is_red():
    base = _workflow()
    del base["jobs"]["gate"]
    assert _grade({"test.yml": _workflow()}, base={"test.yml": base}) == [
        "The base holds 0 jobs named Gate — Required; nothing protected can grade."
    ]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, workflows: dict, config: dict, message: str) -> str:
    folder = repo / ".github/workflows"
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.iterdir():
        path.unlink()
    for name, workflow in workflows.items():
        (folder / name).write_text(yaml.safe_dump(workflow, allow_unicode=True))
    (repo / ".github/gate-wiring.json").write_text(json.dumps(config))
    _git(repo, "add", "-A", ".github")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "dev")
    return tmp_path


def test_main_grades_the_head_against_its_merge_base(repo, capsys):
    base = _commit(repo, {"test.yml": _workflow()}, {}, "base")
    head = _workflow()
    head["jobs"]["gate"]["needs"].remove("lint")
    _git(repo, "checkout", "-q", "-b", "pr")
    planted = _commit(repo, {"test.yml": head}, {}, "drop lint")
    _git(repo, "checkout", "-q", "dev")
    later = _workflow()
    later["jobs"]["late"] = {"runs-on": "ubuntu-latest"}
    later["jobs"]["gate"]["needs"].append("late")
    _commit(repo, {"test.yml": later}, {}, "dev moves on")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"graded {planted[:12]} against merge base {base[:12]}: 2 protected gate problems"
    assert "::error::The head's Gate — Required drops the base need lint." in out
    assert "late" not in out


def test_main_passes_a_clean_head(repo, capsys):
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _workflow()
    head["jobs"]["audit"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate"]["needs"].append("audit")
    clean = _commit(repo, {"test.yml": head}, {}, "add audit")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", clean]) == 0
    assert "0 protected gate problems" in capsys.readouterr().out


def test_main_reads_declarations_from_the_protected_tip(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workflow = _workflow()
    workflow["jobs"]["slow"] = {"runs-on": "ubuntu-latest"}
    incomplete = {"not_gates": {"test.yml/slow": {"reason": "why", "owner": ""}}}
    _commit(repo, {"test.yml": workflow}, incomplete, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = copy.deepcopy(workflow)
    head["jobs"]["audit"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate"]["needs"].append("audit")
    behind = _commit(repo, {"test.yml": head}, incomplete, "add audit")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", behind]) == 1
    assert "test.yml/slow is declared without its owner." in capsys.readouterr().out
    _commit(
        repo, {"test.yml": workflow}, {"not_gates": {"test.yml/slow": {"reason": "why", "owner": "ci"}}}, "record owner"
    )
    assert gate_protected.main(["--root", str(repo), "--head", behind]) == 0


def test_main_keeps_declarations_dev_retired_after_the_head_branched(repo, capsys):
    workflow = _workflow()
    workflow["jobs"]["slow"] = {"runs-on": "ubuntu-latest"}
    other = {True: {"pull_request": None}, "jobs": {"job": {"runs-on": "ubuntu-latest"}}}
    lasting = {**_entry(), "expires": "2999-01-01"}
    declared = {"outside_gate": {"other.yml/job": lasting}, "not_gates": {"test.yml/slow": lasting}}
    _commit(repo, {"test.yml": workflow, "other.yml": other}, declared, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = copy.deepcopy(workflow)
    head["jobs"]["audit"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate"]["needs"].append("audit")
    behind = _commit(repo, {"test.yml": head, "other.yml": other}, declared, "add audit")
    _git(repo, "checkout", "-q", "dev")
    _commit(repo, {"test.yml": _workflow()}, {}, "retire slow and other")
    assert gate_protected.main(["--root", str(repo), "--head", behind]) == 0
    assert capsys.readouterr().out.splitlines()[-1].endswith(": 0 protected gate problems")


def test_main_reads_top_level_workflows_only_and_runs_without_a_wiring_file(repo, monkeypatch, capsys):
    _commit(repo, {"test.yaml": _workflow()}, {}, "base")
    (repo / ".github/gate-wiring.json").unlink()
    (repo / ".github/workflows/README.md").write_text("not a workflow\n")
    (repo / ".github/workflows/empty.yml").write_text("")
    nested = {True: {"pull_request": None}, "jobs": {"fake": {"name": "Gate — Required"}}}
    (repo / ".github/workflows/old").mkdir()
    (repo / ".github/workflows/old/gate.yml").write_text(yaml.safe_dump(nested, allow_unicode=True))
    _git(repo, "add", "-A", ".github")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "extras")
    monkeypatch.chdir(repo)
    assert gate_protected.main(["--head", "HEAD"]) == 0
    assert "0 protected gate problems" in capsys.readouterr().out


def test_main_needs_a_head():
    with pytest.raises(SystemExit):
        gate_protected.main([])


def test_the_grade_takes_no_date() -> None:
    assert "today" not in inspect.signature(gate_protected.grade).parameters


def test_main_refuses_an_unknown_head(repo):
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    with pytest.raises(subprocess.CalledProcessError):
        gate_protected.main(["--root", str(repo), "--head", "0" * 40])


def test_the_repository_grades_itself_green():
    from scripts import ci_runner_trust

    workflows = ci_wiring.load(_ROOT)
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ci_runner_trust.ACTORS).read_text())
    assert gate_protected.grade(workflows, config, workflows, config, actors) == []


def _protected_workflow():
    return yaml.safe_load((_ROOT / ".github/workflows/gate-protected.yml").read_text())


def test_the_protected_grader_runs_only_from_the_base_on_pull_requests_into_dev():
    workflow = _protected_workflow()
    assert workflow[True] == {
        "pull_request_target": {"branches": ["dev"], "types": ["opened", "synchronize", "reopened"]}
    }
    assert workflow["permissions"] in (
        {"contents": "read", "statuses": "write"},
        {"actions": "read", "contents": "read", "statuses": "write"},
        {"actions": "read", "checks": "read", "contents": "read", "statuses": "write"},
    )


def test_the_protected_grader_never_executes_the_head() -> None:
    steps = _protected_workflow()["jobs"]["grade"]["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ github.base_ref }}"
    assert checkout["with"]["persist-credentials"] is False
    runs = "\n".join(step.get("run", "") for step in steps)
    for command in (
        'python -m pip install "pyyaml>=6.0"',
        "python -m pip install --constraint .github/ci-tools/parser.lock PyYAML==6.0.3",
    ):
        runs = runs.replace(command, "")
    assert "pip install" not in runs
    assert 'python -m scripts.gate_protected --head "$HEAD_SHA"' in runs
    assert "git checkout" not in runs and "git worktree" not in runs


@pytest.mark.parametrize("name", ["test.yml", "branch-lanes.yml"])
def test_branch_lane_grading_holds_the_required_status_from_the_base(repo, capsys, name):
    from scripts.ci_branch_lanes import GROUP

    base = _workflow()
    base["concurrency"] = {"group": GROUP, "queue": "max", "cancel-in-progress": False}
    _commit(repo, {name: base}, {}, "base lane")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _workflow()
    head.pop("concurrency")
    planted = _commit(repo, {name: head}, {}, "drop workflow lane")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 1
    assert "shared hosted lane concurrency group" in capsys.readouterr().out


def test_the_required_grader_preserves_existing_dev_concurrency(repo):
    base = _workflow()
    base["concurrency"] = {"group": "existing-dev-policy"}
    _commit(repo, {"test.yml": base}, {}, "base concurrency")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _workflow()
    head["concurrency"] = base["concurrency"]
    head["jobs"]["lint"]["steps"] = [{"run": "echo changed"}]
    changed = _commit(repo, {"test.yml": head}, {}, "change lint steps")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", changed]) == 0


@pytest.mark.parametrize("fault", ["skip", "command", "proofs", "delete"])
def test_the_required_grader_refuses_a_disabled_branch_lane_preflight(repo, fault, capsys):
    from copy import deepcopy

    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": preflight}, {}, "trusted preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    altered = deepcopy(preflight)
    if fault == "skip":
        altered["jobs"]["grade"]["if"] = False
    elif fault == "command":
        altered["jobs"]["grade"]["steps"][-1]["run"] = "echo accepted"
    elif fault == "proofs":
        altered[True]["push"]["branches-ignore"].append("diffcheck/**")
    files = {"test.yml": _workflow(), "branch-lanes.yml": altered}
    if fault == "delete":
        files.pop("branch-lanes.yml")
    planted = _commit(repo, files, {}, "disable preflight")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 1
    out = capsys.readouterr().out
    assert "::error::The head changes or removes the trusted branch lane preflight." in out.splitlines()
    assert ("shared hosted lane concurrency group" in out) is (fault == "proofs")


def _push_paths(preflight: dict[Any, Any], paths: list[str] | None) -> dict[Any, Any]:
    filtered = copy.deepcopy(preflight)
    if paths is None:
        filtered[True]["push"].pop("paths", None)
    else:
        filtered[True]["push"]["paths"] = paths
    return filtered


def _grade_preflight(repo: Path, base: dict[Any, Any], head: dict[Any, Any]) -> int:
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": base}, {}, "trusted preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    planted = _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": head}, {}, "filter")
    _git(repo, "checkout", "-q", "dev")
    return gate_protected.main(["--root", str(repo), "--head", planted])


@pytest.mark.parametrize(
    ("dev_filtered", "paths", "verdict"),
    [
        (False, [".github/workflows/**"], 0),
        (True, None, 0),
        *((dev_filtered, paths, 1) for dev_filtered in (False, True) for paths in (["docs/**"], [".github/**"])),
    ],
)
def test_the_branch_lane_preflight_may_run_only_for_workflow_changes(
    repo: Path, capsys: pytest.CaptureFixture[str], dev_filtered: bool, paths: list[str] | None, verdict: int
) -> None:
    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    base = _push_paths(preflight, [".github/workflows/**"] if dev_filtered else None)
    assert _grade_preflight(repo, base, _push_paths(preflight, paths)) == verdict
    refused = "::error::The head changes or removes the trusted branch lane preflight." in capsys.readouterr().out
    assert refused is bool(verdict)


@pytest.mark.parametrize("cover_proofs", [False, True])
def test_a_preflight_that_ignored_proofs_may_gain_the_workflow_filter_with_or_without_covering_them(
    repo: Path, cover_proofs: bool
) -> None:
    preflight = _push_paths(yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text()), None)
    ignored = [branch for branch in preflight[True]["push"]["branches-ignore"] if branch != "diffcheck/**"]
    preflight[True]["push"]["branches-ignore"] = [*ignored, "diffcheck/**"]
    head = _push_paths(preflight, [".github/workflows/**"])
    if cover_proofs:
        head[True]["push"]["branches-ignore"] = ignored
    assert _grade_preflight(repo, preflight, head) == 0


@pytest.mark.parametrize("fault", ["paths_ignore", "other_event", "dropped"])
def test_the_branch_lane_preflight_refuses_any_other_trigger_filter(
    repo: Path, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    push = preflight[True]["push"]
    head = copy.deepcopy(preflight)
    head[True] = {
        "paths_ignore": {"push": {**push, "paths-ignore": [".github/workflows/**"]}},
        "other_event": {"push": push, "pull_request": {"paths": [".github/workflows/**"]}},
        "dropped": {"workflow_dispatch": None},
    }[fault]
    assert _grade_preflight(repo, preflight, head) == 1
    assert "::error::The head changes or removes the trusted branch lane preflight." in capsys.readouterr().out


_SPARSE = "/.github/workflows/\n/scripts/__init__.py\n/scripts/gh_config.py\n/scripts/ci_branch_lanes.py\n"
_SHALLOW_FETCH = 'git fetch --no-tags --depth 1 origin "$GITHUB_SHA"'
_FULL_FETCH = 'git fetch --no-tags origin "$GITHUB_SHA"'


def _fetch_step(preflight):
    return next(step for step in preflight["jobs"]["grade"]["steps"] if step.get("run", "").startswith("git fetch"))


def _shallow_preflight(preflight):
    shallow = copy.deepcopy(preflight)
    checkout = shallow["jobs"]["grade"]["steps"][0]["with"]
    checkout.update({"fetch-depth": 1, "sparse-checkout": _SPARSE, "sparse-checkout-cone-mode": False})
    _fetch_step(shallow)["run"] = _SHALLOW_FETCH
    return shallow


def _full_preflight(preflight):
    full = copy.deepcopy(preflight)
    checkout = full["jobs"]["grade"]["steps"][0]["with"]
    checkout.pop("sparse-checkout", None)
    checkout.pop("sparse-checkout-cone-mode", None)
    checkout["fetch-depth"] = 0
    _fetch_step(full)["run"] = _FULL_FETCH
    return full


@pytest.mark.parametrize(
    "fault", [None, "wider", "cone", "history", "fetch", "proofs", "fetch_full", "no_sparse", "no_depth"]
)
def test_the_required_grader_accepts_only_the_exact_shallow_sparse_preflight(repo, fault, capsys):
    preflight = _full_preflight(yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text()))
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": preflight}, {}, "trusted preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    shallow = _shallow_preflight(preflight)
    checkout = shallow["jobs"]["grade"]["steps"][0]["with"]
    if fault == "wider":
        checkout["sparse-checkout"] += "/scripts/\n"
    elif fault == "cone":
        checkout["sparse-checkout-cone-mode"] = True
    elif fault == "history":
        checkout["fetch-depth"] = 0
    elif fault == "fetch":
        _fetch_step(shallow)["run"] = "git fetch --no-tags origin dev"
    elif fault == "proofs":
        shallow[True]["push"]["branches-ignore"].append("diffcheck/**")
    elif fault == "fetch_full":
        _fetch_step(shallow)["run"] = _FULL_FETCH
    elif fault == "no_sparse":
        checkout.pop("sparse-checkout")
        checkout.pop("sparse-checkout-cone-mode")
    elif fault == "no_depth":
        checkout.pop("fetch-depth")
    planted = _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": shallow}, {}, "shallow preflight")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == (0 if fault is None else 1)
    refused = "::error::The head changes or removes the trusted branch lane preflight." in capsys.readouterr().out
    assert refused is (fault is not None)


@pytest.mark.parametrize("fault", [None, "history", "sparse", "fetch"])
def test_a_branch_still_carrying_the_full_preflight_passes_a_shallow_base(repo, fault):
    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": _shallow_preflight(preflight)}, {}, "shallow base")
    _git(repo, "checkout", "-q", "-b", "pr")
    full = _full_preflight(preflight)
    checkout = full["jobs"]["grade"]["steps"][0]["with"]
    if fault == "history":
        checkout["fetch-depth"] = 1
    elif fault == "sparse":
        checkout["sparse-checkout"] = _SPARSE
    elif fault == "fetch":
        _fetch_step(full)["run"] = _SHALLOW_FETCH
    planted = _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": full}, {}, "full preflight")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == (0 if fault is None else 1)


@pytest.mark.parametrize(
    ("form", "cover_proofs"), [(_full_preflight, True), (_shallow_preflight, True), (_shallow_preflight, False)]
)
def test_either_checkout_form_covers_proof_branches_from_a_preflight_that_ignored_them(repo, form, cover_proofs):
    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    old = _full_preflight(preflight)
    if "diffcheck/**" not in old[True]["push"]["branches-ignore"]:
        old[True]["push"]["branches-ignore"].append("diffcheck/**")
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": old}, {}, "old preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = form(old)
    if cover_proofs:
        head[True]["push"]["branches-ignore"].remove("diffcheck/**")
    planted = _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": head}, {}, "covering preflight")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 0


@pytest.mark.parametrize("cover_proofs", [False, True])
@pytest.mark.parametrize("quoted", [False, True])
def test_the_required_grader_preserves_preflight_and_allows_proof_coverage(repo, cover_proofs, quoted):
    from copy import deepcopy

    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    event_key = "on" if quoted else True
    if quoted:
        preflight["on"] = preflight.pop(True)
    old = deepcopy(preflight)
    old[event_key]["push"]["branches-ignore"].append("diffcheck/**")
    _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": old}, {}, "old preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = preflight if cover_proofs else old
    workflow = _workflow()
    workflow["jobs"]["lint"]["steps"] = [{"run": "echo changed"}]
    changed = _commit(repo, {"test.yml": workflow, "branch-lanes.yml": head}, {}, "retain preflight")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", changed]) == 0


def test_the_protected_grader_reports_gate_required_on_the_head():
    steps = _protected_workflow()["jobs"]["grade"]["steps"]
    statuses = [step for step in steps if "statuses/$HEAD_SHA" in step.get("run", "")]
    resolved = [step for step in steps if "python -m scripts.gate_required_status" in step.get("run", "")]
    assert all('context="$CONTEXT"' in step["run"] for step in statuses)
    assert _protected_workflow()["env"]["CONTEXT"] == gate_protected.GATE
    assert len(statuses) + len(resolved) == 2
    assert (statuses + resolved)[-1]["if"] == "${{ always() }}"
    if resolved:
        assert '--protected "$protected"' in resolved[0]["run"]


@pytest.mark.parametrize("weakened", [False, True])
def test_only_the_canonical_reuse_protocol_is_an_allowed_transition(weakened):
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["gate-required"] = base["jobs"].pop("gate")
    head = copy.deepcopy(base)
    head["jobs"]["reuse"] = ci_reuse.reuse_job()
    head["jobs"]["queue-baseline"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate-required"]["needs"].extend(["reuse", "queue-baseline"])
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps()
    if weakened:
        head["jobs"]["gate-required"]["steps"][0]["run"] += "true\n"
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert bool(problems) == weakened, problems


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        {},
        {"with": {"ref": "untrusted"}},
        {"with": {"fetch-depth": 1}},
        {"with": {"filter": "blob:none"}},
        {"with": {"repository": "untrusted/repository"}},
        {"env": {"EXTRA": "1"}},
        {"env": {"GIT_HTTP_LOW_SPEED_LIMIT": "999"}},
        {"env": {"GIT_HTTP_LOW_SPEED_TIME": "61"}},
    ],
)
def test_protected_provenance_checkout_accepts_only_exact_git_bounds(bounded, change):
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    base["jobs"]["select"] = {"steps": ci_reuse.duration_provenance_steps()}
    base["jobs"]["gate"]["needs"].append("select")
    head = copy.deepcopy(base)
    checkout = head["jobs"]["select"]["steps"][0]
    if bounded:
        checkout["env"] = {
            "GIT_HTTP_LOW_SPEED_LIMIT": "1000",
            "GIT_HTTP_LOW_SPEED_TIME": "60",
        }
    for field, values in change.items():
        checkout[field] = checkout.get(field, {}) | values
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert problems == (["The head skips reuse without protected durations provenance."] if change else [])


@pytest.mark.parametrize(
    "uses",
    [
        "./provenance-grader/.github/actions/retry-upload",
        "./.github/actions/retry-upload",
        "./provenance-grader/.github/actions/other-upload",
    ],
)
@pytest.mark.parametrize("bounded", [False, True])
def test_protected_provenance_admits_only_the_retried_evidence_upload(uses, bounded):
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    base["jobs"]["select"] = {"steps": ci_reuse.duration_provenance_steps()}
    base["jobs"]["gate"]["needs"].append("select")
    head = copy.deepcopy(base)
    head["jobs"]["select"]["steps"] = ci_reuse.retried_duration_provenance_steps()
    if bounded:
        head["jobs"]["select"]["steps"][0]["env"] = {
            "GIT_HTTP_LOW_SPEED_LIMIT": "1000",
            "GIT_HTTP_LOW_SPEED_TIME": "60",
        }
    head["jobs"]["select"]["steps"][-1]["uses"] = uses
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    admitted = uses == "./provenance-grader/.github/actions/retry-upload"
    assert problems == ([] if admitted else ["The head skips reuse without protected durations provenance."])


@pytest.mark.parametrize(
    ("change", "red"),
    [
        ({}, False),
        ({"drop": ("files_1", "files_2", "files_3")}, False),
        ({"drop": ("files_1",)}, True),
        ({"drop": ("files_1", "files_2", "files_3", "legs")}, True),
        ({"drop": ("legs",)}, True),
        ({"set": {"files_1": "${{ steps.other.outputs.files_1 }}"}}, True),
        ({"drop": ("files_1", "files_2", "files_3"), "set": {"extra": "1"}}, True),
        ({"absent": ("files_3",), "drop": ("files_1", "files_2")}, True),
        ({"set": {"sonar": "${{ steps.select.outputs.sonar }}"}}, False),
        ({"set": {"sonar": "skip"}}, True),
        ({"drop": ("legs",), "set": {"sonar": "${{ steps.select.outputs.sonar }}"}}, True),
        ({"base": {"sonar": "skip"}, "set": {"sonar": "${{ steps.select.outputs.sonar }}"}}, True),
    ],
)
def test_protected_select_outputs_admit_only_dropping_the_unused_file_outputs_or_adding_sonar(change, red):
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    base["jobs"]["select"] = {
        "outputs": {
            "legs": "${{ steps.select.outputs.legs }}",
            **{f"files_{leg}": f"${{{{ steps.select.outputs.files_{leg} }}}}" for leg in (1, 2, 3)},
        },
        "steps": ci_reuse.duration_provenance_steps(),
    }
    for key in change.get("absent", ()):
        del base["jobs"]["select"]["outputs"][key]
    base["jobs"]["select"]["outputs"].update(change.get("base", {}))
    base["jobs"]["gate"]["needs"].append("select")
    head = copy.deepcopy(base)
    outputs = head["jobs"]["select"]["outputs"]
    for key in change.get("drop", ()):
        del outputs[key]
    outputs.update(change.get("set", {}))
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert problems == (["The head changes the durations provenance context outputs."] if red else [])


@pytest.mark.parametrize(
    ("base_outputs", "head_outputs", "red"),
    [
        ({}, {"ledger": "${{ steps.select.outputs.ledger }}"}, False),
        ({"sonar": "${{ steps.select.outputs.sonar }}"}, {"ledger": "${{ steps.select.outputs.ledger }}"}, False),
        ({}, {"ledger": "run"}, True),
        ({"ledger": "run"}, {"ledger": "${{ steps.select.outputs.ledger }}"}, True),
        ({}, {"ledger": "${{ steps.select.outputs.ledger }}", "extra": "1"}, True),
    ],
)
def test_protected_select_outputs_admit_adding_the_ledger_mark_only_while_the_base_has_none(
    base_outputs: dict[str, str], head_outputs: dict[str, str], red: bool
) -> None:
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    base["jobs"]["select"] = {
        "outputs": {"legs": "${{ steps.select.outputs.legs }}", **base_outputs},
        "steps": ci_reuse.duration_provenance_steps(),
    }
    base["jobs"]["gate"]["needs"].append("select")
    head = copy.deepcopy(base)
    head["jobs"]["select"]["outputs"].update(head_outputs)
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert problems == (["The head changes the durations provenance context outputs."] if red else [])


def test_protected_durations_outputs_may_not_drop_the_unused_select_file_outputs():
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    base["jobs"]["select"] = {
        "outputs": {f"files_{leg}": f"${{{{ steps.select.outputs.files_{leg} }}}}" for leg in (1, 2, 3)},
        "steps": ci_reuse.duration_provenance_steps(),
    }
    base["jobs"]["gate"]["needs"].append("select")
    head = copy.deepcopy(base)
    head["jobs"]["durations"] = {"outputs": {}, "steps": ci_reuse.duration_provenance_steps()}
    head["jobs"]["gate"]["needs"].append("durations")
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert "The head changes the durations provenance context outputs." in problems


def _provenance_workflow(job="select", permissions=None):
    from scripts import ci_reuse

    workflow = _workflow()
    workflow["jobs"]["reuse"] = {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"}
    workflow["jobs"][job] = {
        "permissions": {"contents": "read"} if permissions is None else permissions,
        "timeout-minutes": 5,
        "steps": ci_reuse.duration_provenance_steps(),
    }
    workflow["jobs"]["gate"]["needs"].append(job)
    return workflow


@pytest.mark.parametrize("previous", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
@pytest.mark.parametrize("permissions", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
def test_selection_permissions_accept_the_current_or_compatible_grader(previous, permissions):
    base = _provenance_workflow(permissions=previous)
    head = copy.deepcopy(base)
    head["jobs"]["select"]["permissions"] = permissions
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    legacy = ["The head changes the durations provenance context permissions."]
    assert problems in ([[]] if previous == permissions else [[], legacy])


@pytest.mark.parametrize("previous", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
@pytest.mark.parametrize("permissions", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
def test_selection_provenance_accepts_exactly_both_read_permission_forms(previous, permissions):
    base = _provenance_workflow(permissions=previous)
    head = copy.deepcopy(base)
    head["jobs"]["select"]["permissions"] = permissions
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == []


@pytest.mark.parametrize("previous", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
@pytest.mark.parametrize(
    "permissions",
    [
        {},
        {"actions": "read"},
        {"contents": "write"},
        {"contents": "read", "actions": "write"},
        {"contents": "write", "actions": "read"},
        {"contents": "read", "checks": "read"},
        {"contents": "read", "actions": "read", "checks": "read"},
        "read-all",
        "write-all",
    ],
)
def test_selection_permissions_reject_every_other_form(previous, permissions):
    base = _provenance_workflow(permissions=previous)
    head = copy.deepcopy(base)
    head["jobs"]["select"]["permissions"] = permissions
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == [
        "The head changes the durations provenance context permissions."
    ]


@pytest.mark.parametrize("previous", [{}, {"contents": "write"}, {"contents": "read", "checks": "read"}])
@pytest.mark.parametrize("permissions", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
def test_selection_permissions_do_not_rewrite_an_unreviewed_base_form(previous, permissions):
    base = _provenance_workflow(permissions=previous)
    head = copy.deepcopy(base)
    head["jobs"]["select"]["permissions"] = permissions
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == [
        "The head changes the durations provenance context permissions."
    ]


@pytest.mark.parametrize("job", ["select", "durations"])
@pytest.mark.parametrize("permissions", [{"contents": "read"}, {"contents": "read", "actions": "read"}])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("env", {"UNTRUSTED": "1"}),
        ("defaults", {"run": {"shell": "sh"}}),
        ("needs", ["unit"]),
        ("timeout-minutes", 6),
        ("outputs", {"untrusted": "value"}),
        ("environment", "untrusted"),
        ("container", "untrusted"),
        ("concurrency", "untrusted"),
    ],
)
def test_selection_permission_compatibility_preserves_other_provenance_context(job, permissions, field, value):
    base = _provenance_workflow(job, permissions)
    head = copy.deepcopy(base)
    head["jobs"][job][field] = value
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == [
        f"The head changes the durations provenance context {field}."
    ]


def test_selection_permission_compatibility_does_not_expand_the_durations_job():
    base = _provenance_workflow("durations")
    head = copy.deepcopy(base)
    head["jobs"]["durations"]["permissions"] = {"contents": "read", "actions": "read"}
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == [
        "The head changes the durations provenance context permissions."
    ]


@pytest.mark.parametrize("weakened", [False, True])
@pytest.mark.parametrize("anton", [False, True])
def test_the_protected_grader_admits_only_the_exact_paged_reuse_variant(weakened, anton):
    from scripts import ci_reuse

    base, head = _protected_pair()
    head["jobs"]["reuse"] = ci_reuse.paged_reuse_job()
    policy = _POLICY if anton else None
    if anton:
        head["jobs"]["reuse"]["runs-on"] = _anton()
        [install] = [
            step for step in head["jobs"]["reuse"]["steps"] if step.get("name") == "Install metadata dependencies"
        ]
        install["env"] = {"PYTHONNOUSERSITE": "1"}
    if weakened:
        [step] = [
            step
            for step in head["jobs"]["reuse"]["steps"]
            if step.get("name") == "Fetch the evidence of recent passed runs"
        ]
        step["run"] = step["run"].replace("--page-size 5", "--page-size 100")
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, policy)
    assert bool(problems) == weakened, problems


@pytest.mark.parametrize("uses", ["./.github/actions/retry-upload", "./.github/actions/other-upload"])
@pytest.mark.parametrize("anton", [False, True])
def test_the_protected_grader_admits_only_the_retried_evidence_upload(uses, anton):
    from scripts import ci_reuse

    base, head = _protected_pair()
    head["jobs"]["reuse"] = ci_reuse.retried_reuse_job()
    policy = _POLICY if anton else None
    if anton:
        head["jobs"]["reuse"]["runs-on"] = _anton()
        [install] = [
            step for step in head["jobs"]["reuse"]["steps"] if step.get("name") == "Install metadata dependencies"
        ]
        install["env"] = {"PYTHONNOUSERSITE": "1"}
    [publish] = [
        step for step in head["jobs"]["reuse"]["steps"] if step.get("name") == "Publish protected tested tree evidence"
    ]
    publish["uses"] = uses
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, policy)
    assert bool(problems) == (uses != "./.github/actions/retry-upload"), problems


def test_a_head_cannot_replace_the_protected_reuse_decision():
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["gate-required"] = base["jobs"].pop("gate")
    base["jobs"]["reuse"] = ci_reuse.reuse_job()
    base["jobs"]["gate-required"]["needs"].append("reuse")
    head = copy.deepcopy(base)
    head["jobs"]["reuse"]["steps"] = [{"run": "echo reused=true"}]
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert "The head changes the protected reuse job; the protected branch grades with its own." in problems


def test_an_unchanged_protected_reuse_producer_stays_accepted():
    base = _workflow()
    base["jobs"]["reuse"] = {"runs-on": "ubuntu-latest", "steps": [{"run": "echo legacy"}]}
    base["jobs"]["gate"]["needs"].append("reuse")
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": copy.deepcopy(base)}, {}) == []


def test_removing_the_protected_reuse_producer_names_the_violation():
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = ci_reuse.reuse_job()
    base["jobs"]["gate"]["needs"].append("reuse")
    head = copy.deepcopy(base)
    del head["jobs"]["reuse"]
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert "The head removes the protected reuse job." in problems


def test_a_head_moving_the_gate_away_from_the_protected_reuse_job_is_named_not_crashed():
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["reuse"] = ci_reuse.reuse_job()
    base["jobs"]["gate"]["needs"].append("reuse")
    problems = gate_protected.grade({"test.yml": base}, {}, {"other.yml": copy.deepcopy(base)}, {})
    assert "The head removes the protected reuse job." in problems


_POLICY = {
    "actors": ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"],
    "queue_actor": "github-merge-queue[bot]",
}
_MEMBERS = '["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]'


def _anton(pool="anton-oss-light"):
    return (
        "${{ (github.event_name != 'pull_request_target' && (github.event_name != 'pull_request' || "
        "github.event.pull_request.head.repo.full_name == github.repository) && "
        f"contains(fromJSON('{_MEMBERS}'), github.actor) && contains(fromJSON('{_MEMBERS}'), github.triggering_actor) || "
        "(github.event_name == 'merge_group' || github.event_name == 'push' && github.ref == 'refs/heads/dev') && "
        f"github.actor == 'github-merge-queue[bot]' && github.triggering_actor == 'github-merge-queue[bot]') && '{pool}' || 'ubuntu-latest' }}}}"
    )


@pytest.mark.feature("gate-removes-unreachable-push-reuse")
@pytest.mark.parametrize("weakened", [False, True])
def test_dispatch_reuse_removes_only_unreachable_evidence_steps(weakened: bool) -> None:
    base, head = _protected_pair()
    job = _anton_reuse()
    job["if"] = "github.event_name != 'merge_group' && github.event_name != 'pull_request'"
    job["steps"] = [
        step
        for step in job["steps"]
        if step.get("name") not in {"Mint the tcc main ci App token", "Fetch the evidence of recent passed runs"}
    ]
    if weakened:
        decision = next(step for step in job["steps"] if step.get("id") == "decision")
        decision["run"] += "true\n"
    head["jobs"]["reuse"] = job
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert bool(problems) == weakened, problems


def _anton_reuse(pool="anton-oss-light"):
    from scripts import ci_reuse

    job = ci_reuse.reuse_job()
    job["runs-on"] = _anton(pool)
    [install] = [step for step in job["steps"] if step.get("name") == "Install metadata dependencies"]
    install["env"] = {"PYTHONNOUSERSITE": "1"}
    return job


def _protected_pair():
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["gate-required"] = base["jobs"].pop("gate")
    base["jobs"]["gate-required"]["runs-on"] = "ubuntu-latest"
    base["jobs"]["reuse"] = ci_reuse.reuse_job()
    base["jobs"]["gate-required"]["needs"].append("reuse")
    return base, copy.deepcopy(base)


def test_the_reuse_job_and_the_gate_may_move_behind_the_runner_trust_selector():
    base, head = _protected_pair()
    head["jobs"]["reuse"] = _anton_reuse()
    head["jobs"]["gate-required"]["runs-on"] = _anton()
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY) == []
    assert gate_protected.grade({"test.yml": head}, {}, {"test.yml": base}, {}, _POLICY) == []


def test_the_reuse_job_and_gate_accept_trusted_queue_rerun_selectors():
    base, head = _protected_pair()
    runner = _anton().replace(
        "github.triggering_actor == 'github-merge-queue[bot]'",
        "(github.triggering_actor == 'github-merge-queue[bot]' || "
        f"contains(fromJSON('{_MEMBERS}'), github.triggering_actor))",
    )
    head["jobs"]["reuse"] = _anton_reuse()
    head["jobs"]["reuse"]["runs-on"] = runner
    head["jobs"]["gate-required"]["runs-on"] = runner
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY) == []
    assert gate_protected.grade({"test.yml": head}, {}, {"test.yml": base}, {}, _POLICY) == []


@pytest.mark.parametrize(
    "runner", [_anton("anton-oss"), "anton-oss-light", "ubuntu-22.04", _anton().replace("&&", "||", 1)]
)
def test_the_gate_takes_no_other_runner(runner):
    base, head = _protected_pair()
    head["jobs"]["gate-required"]["runs-on"] = runner
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert problems == ["The head's Gate — Required changes its runs-on; the protected branch grades with its own."]


def _without_install_env(job):
    [install] = [step for step in job["steps"] if step.get("name") == "Install metadata dependencies"]
    del install["env"]
    return job


def _changed_step(job):
    job["steps"][-1]["name"] = "renamed"
    return job


def _other_pool(job):
    job["runs-on"] = _anton("anton-oss-batch")
    return job


@pytest.mark.parametrize("weaken", [_without_install_env, _changed_step, _other_pool])
def test_the_reuse_job_moves_only_in_its_canonical_anton_form(weaken):
    base, head = _protected_pair()
    head["jobs"]["reuse"] = weaken(_anton_reuse())
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert problems == ["The head changes the protected reuse job; the protected branch grades with its own."]


def test_without_a_dict_policy_only_the_hosted_runner_is_accepted():
    base, head = _protected_pair()
    head["jobs"]["reuse"] = _anton_reuse()
    head["jobs"]["gate-required"]["runs-on"] = _anton()
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, list(_POLICY["actors"]))
    assert problems == [
        "The head's Gate — Required changes its runs-on; the protected branch grades with its own.",
        "The head changes the protected reuse job; the protected branch grades with its own.",
    ]
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}) == problems


def _trusted_base(repo, actors=None):
    candidate = _workflow()
    candidate["jobs"]["gate"]["runs-on"] = "ubuntu-latest"
    _commit(repo, {"test.yml": candidate}, {}, "base workflows")
    policy = repo / ".github/workflows/trusted-actors.json"
    policy.write_text(json.dumps(actors or ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"]))
    _git(repo, "add", ".github/workflows/trusted-actors.json")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "protected approvals")
    return candidate, _git(repo, "rev-parse", "HEAD")


def test_protected_cli_accepts_a_hosted_head_from_an_actor_owned_base(repo):
    candidate, base = _trusted_base(repo)
    head = _commit(repo, {"test.yml": candidate}, {}, "hosted head")
    assert gate_protected.main(["--root", str(repo), "--base", base, "--head", head]) == 0


def test_protected_cli_accepts_the_gate_behind_the_selector_of_the_base_policy(repo):
    candidate, base = _trusted_base(repo, _POLICY)
    candidate["jobs"]["gate"]["runs-on"] = _anton()
    head = _commit(repo, {"test.yml": candidate}, {}, "gate on anton")
    assert gate_protected.main(["--root", str(repo), "--base", base, "--head", head]) == 0


def test_protected_cli_refuses_a_policy_without_its_queue_actor_before_building_a_selector(repo):
    candidate, base = _trusted_base(repo, {"actors": _POLICY["actors"]})
    candidate["jobs"]["gate"]["runs-on"] = _anton()
    head = _commit(repo, {"test.yml": candidate}, {}, "gate on anton")
    with pytest.raises(ValueError, match="trusted actors"):
        gate_protected.main(["--root", str(repo), "--base", base, "--head", head])


def test_protected_cli_rejects_a_private_runner_with_no_actor_check(repo, capsys):
    candidate, base = _trusted_base(repo)
    candidate["jobs"]["private"] = {"runs-on": "anton"}
    candidate["jobs"]["gate"]["needs"].append("private")
    head = _commit(repo, {"test.yml": candidate}, {}, "unguarded private head")
    assert gate_protected.main(["--root", str(repo), "--base", base, "--head", head]) == 1
    assert "test.yml/private: runner trust" in capsys.readouterr().out


def test_protected_cli_keeps_wiring_errors_when_runner_admission_is_safe(repo):
    candidate, base = _trusted_base(repo)
    candidate["jobs"]["gate"]["needs"].remove("unit")
    head = _commit(repo, {"test.yml": candidate}, {}, "lost required unit")
    assert gate_protected.main(["--root", str(repo), "--base", base, "--head", head]) == 1


def test_protected_cli_validates_approvals_from_the_base_not_head(repo):
    candidate, base = _trusted_base(repo, ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]", "stranger"])
    head = _commit(repo, {"test.yml": candidate}, {}, "head without policy")
    with pytest.raises(ValueError, match="trusted actors"):
        gate_protected.main(["--root", str(repo), "--base", base, "--head", head])


def _aggregators():
    base, head = _workflow(), _workflow()
    for workflow in (base, head):
        workflow["jobs"]["gate-required"] = workflow["jobs"].pop("gate")
    return base, head


@pytest.mark.parametrize("selected", [False, True])
def test_a_head_switching_to_either_canonical_aggregation_is_green(selected):
    from scripts import ci_reuse

    base, head = _aggregators()
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(selected=selected)
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


_QUEUE_TIER_OPENING = 'if [[ "${EVENT:-}" == merge_group || "${EVENT:-}" == pull_request ]]; then\n'


@pytest.mark.parametrize(
    "form",
    [{}, {"selected": True}, {"queue_tier": True, "consolidated": True}, {"queue_tier": True, "promotion": True}],
)
def test_a_head_switching_to_a_lab_aggregation_is_green(form: dict[str, bool]) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    head["jobs"]["gate-required"]["steps"] = ci_reuse.lab_verdict(ci_reuse.gate_steps(**form))
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


def test_the_repository_aggregator_rendered_for_the_lab_grades_green() -> None:
    from scripts import ci_reuse, ci_runner_trust

    workflows = ci_wiring.load(_ROOT)
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ci_runner_trust.ACTORS).read_text())
    step = workflows["test.yml"]["jobs"]["gate-required"]["steps"][0]
    assert step["run"].count(ci_reuse.GATE_LAB_VERDICT + _QUEUE_TIER_OPENING) == 1
    assert gate_protected.grade(workflows, config, workflows, config, actors) == []


@pytest.mark.parametrize(
    "edit",
    [
        ('if $event != "pull_request" then . else', "if false then . else"),
        ('($verdict.outputs["lab_" + .key] // "") != ""', "true"),
        ('error("authoritative is not a JSON object")', "{}"),
    ],
)
def test_a_hand_edited_lab_aggregation_is_red(edit: tuple[str, str]) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    [step] = ci_reuse.lab_verdict(ci_reuse.gate_steps(queue_tier=True, consolidated=True))
    assert edit[0] in step["run"]
    head["jobs"]["gate-required"]["steps"] = [{**step, "run": step["run"].replace(*edit)}]
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        f"The head's {gate_protected.GATE} changes its steps; the protected branch grades with its own."
    ]


def _repository_lab_form() -> tuple[dict[str, Any], dict[str, Any], ci_wiring.Wiring, dict[str, Any]]:
    """Return the repository workflows, a head copy of them, the wiring config and the actors."""
    from scripts import ci_runner_trust

    workflows = ci_wiring.load(_ROOT)
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ci_runner_trust.ACTORS).read_text())
    return workflows, copy.deepcopy(workflows), config, actors


def test_a_forged_lab_verdict_job_is_red() -> None:
    workflows, head, config, actors = _repository_lab_form()
    head["test.yml"]["jobs"]["lab-verdict"] = {
        "runs-on": "ubuntu-latest",
        "outputs": {"authoritative": '{"lint": true}', "lab_lint": "success"},
        "steps": [{"run": "true"}],
    }
    assert gate_protected.grade(workflows, config, head, config, actors) == [
        "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
    ]


def test_a_head_dropping_the_lab_verdict_job_is_red() -> None:
    workflows, head, config, actors = _repository_lab_form()
    del head["test.yml"]["jobs"]["lab-verdict"]
    assert gate_protected.grade(workflows, config, head, config, actors) == [
        "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
    ]


@pytest.mark.parametrize(
    ("gate", "edit"),
    [
        ("lint", lambda condition: condition.removesuffix(" }}") + " && false }}"),
        ("lint", lambda condition: gate_protected.lab_clause(condition, "lint")),
        ("lint", lambda condition: condition.replace(f" && {gate_protected.LAB_CLAUSE_PREFIX}['lint'] != true", "")),
        ("lint", lambda condition: condition.replace("['lint'] != true", "['docs'] != true")),
        ("lint", lambda condition: condition.replace("!= 'merge_group'", "!= 'schedule'", 1)),
        ("lint", lambda _: gate_protected.lab_clause("${{ github.event_name != 'pull_request' || false }}", "lint")),
        ("select", lambda condition: gate_protected.lab_clause(condition, "select").replace("!= true", "!= false")),
        (
            "select",
            lambda condition: condition.replace(
                "${{ ", f"${{{{ {gate_protected.LAB_CLAUSE_PREFIX}['select'] != true && ", 1
            ),
        ),
        (
            "select",
            lambda condition: gate_protected.lab_clause(condition.replace("!cancelled()", "always()"), "select"),
        ),
        ("select", lambda condition: condition.removesuffix(" }}") + " && needs['lab-verdict'].result == 'success' }}"),
        (
            "select",
            lambda condition: (
                condition.removesuffix(" }}")
                + " && fromJSON(needs[format('lab-{0}', 'verdict')].outputs.authoritative || '{}')['select'] != true }}"
            ),
        ),
        ("select", lambda condition: condition.removesuffix(" }}") + " && !contains(toJSON(needs), 'lint') }}"),
        (
            "select",
            lambda _: (
                "${{ fromJSON(NEEDS[format('lab-{0}', 'verdict')].outputs.authoritative || '{}')['select'] != true }}"
            ),
        ),
        ("select", lambda _: "${{ NEEDS.LAB-VERDICT.outputs.authoritative != '' }}"),
    ],
)
def test_a_gate_condition_off_its_base_plus_its_exact_lab_clause_is_red(gate: str, edit: Callable[[str], str]) -> None:
    workflows, head, config, actors = _repository_lab_form()
    job = head["test.yml"]["jobs"][gate]
    job["if"] = edited_lab_condition(job, edit)
    assert gate_protected.grade(workflows, config, head, config, actors) == [
        f"The head's {gate} condition differs from its base condition plus its exact lab clause; "
        "the protected branch grades with its own."
    ]


@pytest.mark.parametrize(
    ("gate", "edit"),
    [
        ("select", lambda condition: gate_protected.lab_clause(condition, "select")),
        ("select", lambda condition: condition.removesuffix(" }}") + " && always() }}"),
    ],
)
def test_a_gate_without_a_base_lab_clause_grades_green_with_its_exact_clause_or_none(
    gate: str, edit: Callable[[str], str]
) -> None:
    workflows, head, config, actors = _repository_lab_form()
    jobs = head["test.yml"]["jobs"]
    jobs[gate]["if"] = edit(jobs[gate]["if"])
    assert gate_protected.grade(workflows, config, head, config, actors) == []


@pytest.mark.parametrize(
    ("condition", "rendered"),
    [
        (None, "${{ fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['lint'] != true }}"),
        (
            "${{ !cancelled() }}",
            "${{ !cancelled() && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['lint'] != true }}",
        ),
        (
            "github.event_name != 'push'",
            "github.event_name != 'push' && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['lint'] != true",
        ),
        ("${{ always()", "${{ always() && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['lint'] != true"),
        ("always() }}", "always() }} && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['lint'] != true"),
    ],
)
def test_the_lab_clause_extends_the_base_condition(condition: str | None, rendered: str) -> None:
    assert gate_protected.lab_clause(condition, "lint") == rendered


@pytest.mark.parametrize(
    ("condition", "free"),
    [
        ("${{ needs.select.result == 'success' }}", False),
        ("${{ needs['select'].result == 'success' }}", False),
        ("${{ needs [ 'select' ] .result == 'success' }}", False),
        ("${{ needs . select.result == 'success' }}", False),
        ("${{ contains(github.event.head_commit.message, 'needs') }}", False),
        ("${{ contains(github.event.head_commit.message, 'it''s needs') }}", False),
        ("${{ github.event.needs == 'x' && x-needs.y }}", False),
        ("${{ fromJSON(needs[format('lab-{0}', 'verdict')].outputs.authoritative || '{}')['select'] != true }}", True),
        ("${{ needs[ 'select' ] && needs[vars.job].result }}", True),
        ("${{ !contains(toJSON(needs), 'lint') }}", True),
        ("${{ contains(needs.*.result, 'failure') }}", True),
        ("${{ 'it''s' == needs }}", True),
        ("${{ NEEDS['select'].result }}", False),
        ("${{ Needs[format('x', 'y')] }}", True),
    ],
)
def test_a_condition_reads_the_needs_context_freely_when_a_computed_read_remains(condition: str, free: bool) -> None:
    assert gate_protected._reads_needs_freely(condition) is free


def _lab_aggregators() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a base and a head copy of a small workflow in the lab form, lint behind its lab clause and unit outside."""
    from scripts import ci_reuse

    base, _ = _aggregators()
    jobs = base["jobs"]
    jobs["lab-verdict"] = {"runs-on": "ubuntu-latest", "if": "github.event_name == 'pull_request'"}
    jobs["lint"] = {
        "runs-on": "ubuntu-latest",
        "needs": ["lab-verdict"],
        "if": gate_protected.lab_clause("${{ !cancelled() }}", "lint"),
    }
    jobs["unit"] = {"runs-on": "ubuntu-latest", "if": "${{ !cancelled() }}"}
    jobs["gate-required"]["needs"] = [*jobs["gate-required"]["needs"], "lab-verdict"]
    jobs["gate-required"]["steps"] = ci_reuse.lab_verdict(ci_reuse.gate_steps())
    return base, copy.deepcopy(base)


@pytest.mark.parametrize(
    "edit",
    [
        lambda jobs: jobs.update(
            {"lab-verdict": {"runs-on": "ubuntu-latest", "outputs": {"authoritative": '{"lint": true}'}}}
        ),
        lambda jobs: jobs.pop("lab-verdict"),
    ],
)
def test_a_small_lab_form_refuses_a_forged_or_dropped_lab_verdict_job(edit: Callable[[dict[str, Any]], object]) -> None:
    base, head = _lab_aggregators()
    edit(head["jobs"])
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        "The head's lab verdict job differs from the reviewed rendering; the protected branch grades with its own."
    ]


@pytest.mark.parametrize(
    ("gate", "edit"),
    [
        ("lint", lambda condition: condition.removesuffix(" }}") + " && false }}"),
        ("lint", lambda condition: gate_protected.lab_clause(condition, "lint")),
        ("lint", lambda _: "${{ !cancelled() }}"),
        ("lint", lambda condition: condition.replace("['lint']", "['unit']")),
        ("lint", lambda _: gate_protected.lab_clause("${{ github.event_name != 'pull_request' || false }}", "lint")),
        ("lint", lambda condition: condition.upper()),
        ("lint", lambda _: None),
        ("unit", lambda _: gate_protected.lab_clause("${{ always() }}", "unit")),
        ("unit", lambda _: "${{ needs['lab-verdict'].result == 'success' }}"),
        ("unit", lambda _: "${{ needs[format('lab-{0}', 'verdict')].result == 'success' }}"),
        ("unit", lambda _: "${{ !contains(toJSON(needs), 'lint') }}"),
        ("unit", lambda _: "${{ NEEDS.LAB-VERDICT.result == 'success' }}"),
    ],
)
def test_a_small_lab_form_refuses_a_gate_condition_off_its_base_plus_its_exact_lab_clause(
    gate: str, edit: Callable[[str], str | None]
) -> None:
    base, head = _lab_aggregators()
    head["jobs"][gate]["if"] = edit(head["jobs"][gate]["if"])
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        f"The head's {gate} condition differs from its base condition plus its exact lab clause; "
        "the protected branch grades with its own."
    ]


@pytest.mark.parametrize(
    "condition",
    ["${{ !cancelled() }}", gate_protected.lab_clause("${{ !cancelled() }}", "unit"), "${{ always() }}", None],
)
def test_a_small_lab_form_lets_a_gate_without_a_base_lab_clause_change_or_take_its_exact_clause(
    condition: str | None,
) -> None:
    base, head = _lab_aggregators()
    head["jobs"]["unit"]["if"] = condition
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


@pytest.mark.parametrize("docs", [False, True])
@pytest.mark.parametrize("form", ["canonical", "unchanged", "weakened", "unwired"])
def test_typing_admission_requires_the_exact_reviewed_aggregation(docs: bool, form: str) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, consolidated=True, docs=docs)
    head["jobs"]["gate-required"]["steps"] = copy.deepcopy(base["jobs"]["gate-required"]["steps"])
    for workflow in (base, head):
        if docs:
            workflow["jobs"]["docs"] = {"runs-on": "ubuntu-latest"}
            workflow["jobs"]["gate-required"]["needs"].append("docs")
    head["jobs"]["type-gate"] = {"if": "github.event_name == 'pull_request'", "runs-on": "ubuntu-latest"}
    if form != "unwired":
        head["jobs"]["gate-required"]["needs"].append("type-gate")
    if form != "unchanged":
        head["jobs"]["gate-required"]["steps"] = ci_reuse.typing_required(head["jobs"]["gate-required"]["steps"])
    if form == "weakened":
        step = head["jobs"]["gate-required"]["steps"][0]
        step["run"] = step["run"].replace('"type-gate", ', "")
    problems = _grade({"test.yml": head}, base={"test.yml": base})
    assert bool(problems) == (form != "canonical"), problems


@pytest.mark.parametrize("status", ["success", "failure", "cancelled", "skipped", "missing"])
@pytest.mark.parametrize("scope", ["full", "selected", "none"])
def test_typing_aggregation_requires_success_on_every_pull_request_scope(status: str, scope: str) -> None:
    from scripts import ci_reuse

    [step] = ci_reuse.typing_required(ci_reuse.gate_steps(queue_tier=True, consolidated=True))
    required = ["select", "test-count", "lint", "semgrep", "sonar"]
    required += (
        ["split", "unit", "shard-check"] if scope == "full" else ["unit-selected"] if scope == "selected" else []
    )
    needs = {name: {"result": "success"} for name in required}
    needs["select"]["outputs"] = {"scope": scope}
    if status != "missing":
        needs["type-gate"] = {"result": status}
    env = dict(
        os.environ, EVENT="pull_request", NEEDS=json.dumps(needs), MUTATION="false", REUSED="false", KIND="false"
    )
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == (status == "success"), result.stdout + result.stderr


@pytest.mark.parametrize(
    "event,status,expected",
    [
        ("push", "skipped", True),
        ("push", "failure", False),
        ("merge_group", "skipped", True),
        ("merge_group", "success", False),
    ],
)
def test_typing_aggregation_keeps_typing_off_the_queue_and_promotion(event: str, status: str, expected: bool) -> None:
    from scripts import ci_reuse

    [step] = ci_reuse.typing_required(ci_reuse.gate_steps(queue_tier=True, consolidated=True, promotion=True))
    required = ["select", "split", "shard-check", "test-count"] if event == "merge_group" else ["select"]
    needs = {name: {"result": "success"} for name in required}
    needs["select"]["outputs"] = {"scope": "full"}
    if event == "merge_group":
        needs.update(
            {
                "unit": {"result": "success"},
                "unit-lost": {"result": "skipped"},
                "unit-rerun": {"result": "skipped"},
                "queue-fail-fast": {"result": "success"},
            }
        )
        step = ci_reuse.lost_rerun([step])[0]
    needs["type-gate"] = {"result": status}
    env = dict(os.environ, EVENT=event, NEEDS=json.dumps(needs), MUTATION="false", REUSED="false", KIND="false")
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == expected, result.stdout + result.stderr


@pytest.mark.parametrize("missing", [None, "promotion-ready", "promote"])
def test_feature_suite_requires_both_promotion_dependencies(missing: str | None) -> None:
    from scripts import ci_wiring

    workflow = _workflow()
    jobs = workflow["jobs"]
    jobs["feature-suite"] = {"if": "github.event_name == 'push'", "runs-on": "ubuntu-latest"}
    for job_id in ("promotion-ready", "promote"):
        jobs[job_id] = {
            "if": "github.event_name == 'push'",
            "runs-on": "ubuntu-latest",
            "needs": [] if job_id == missing else ["feature-suite"],
        }
    problems = ci_wiring.check({"test.yml": workflow}, {})
    assert problems == ([] if missing is None else [f"test.yml/feature-suite is not a need of {missing}."])


@pytest.mark.parametrize("docs", [False, True])
def test_documentation_aggregation_accepts_only_the_canonical_transition(docs):
    from scripts import ci_reuse

    base, head = _aggregators()
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, consolidated=True, docs=docs)
    if docs:
        head["jobs"]["docs"] = {"runs-on": "ubuntu-latest"}
        head["jobs"]["gate-required"]["needs"].append("docs")
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []
    head["jobs"]["gate-required"]["steps"][0]["run"] += "\necho weakened"
    assert _grade({"test.yml": head}, base={"test.yml": base})


@pytest.mark.parametrize("postgres", [False, True])
def test_postgres_aggregation_accepts_only_the_canonical_transition(postgres):
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.gate_steps(queue_tier=True, consolidated=True, docs=True)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.postgres_required(steps) if postgres else steps
    head["jobs"]["docs"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate-required"]["needs"].append("docs")
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []
    head["jobs"]["gate-required"]["steps"][0]["run"] = head["jobs"]["gate-required"]["steps"][0]["run"].replace(
        '"sonar"', '"semgrep"'
    )
    assert _grade({"test.yml": head}, base={"test.yml": base})


def test_a_base_requiring_the_postgres_scenario_refuses_a_head_that_drops_it():
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.gate_steps(queue_tier=True, consolidated=True)
    base["jobs"]["gate-required"]["steps"] = ci_reuse.postgres_required(steps)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.postgres_required(steps)
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []
    head["jobs"]["gate-required"]["steps"] = steps
    problems = _grade({"test.yml": head}, base={"test.yml": base})
    assert any("changes its steps" in problem for problem in problems), problems


def test_the_tests_gate_may_start_requiring_the_postgres_scenario_on_pull_requests():
    from scripts import ci_reuse

    base = {path.name: yaml.safe_load(path.read_text()) for path in (_ROOT / ".github/workflows").glob("*.yml")}
    head = copy.deepcopy(base)
    gate = head["test.yml"]["jobs"]["gate-required"]
    gate["steps"] = ci_reuse.postgres_required(gate["steps"])
    assert '"sonar", "writer-lock"]' in gate["steps"][0]["run"]
    config = json.loads((_ROOT / ".github/gate-wiring.json").read_text())
    policy = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    assert gate_protected.grade(base, config, head, config, policy) == []


@pytest.mark.parametrize("weakened", [False, True])
def test_the_tests_gate_may_skip_sonar_when_selection_marks_the_pull_request_test_only(weakened: bool) -> None:
    from scripts import ci_reuse

    head = {path.name: yaml.safe_load(path.read_text()) for path in (_ROOT / ".github/workflows").glob("*.yml")}
    gate = head["test.yml"]["jobs"]["gate-required"]
    steps = gate["steps"]
    if "sonar-prepare" in gate["needs"]:
        steps = ci_reuse.sonar_preparation(steps, reverse=True)
        assert steps is not None
    base = copy.deepcopy(head)
    del base["test.yml"]["jobs"]["select"]["outputs"]["sonar"]
    base_gate = base["test.yml"]["jobs"]["gate-required"]
    base_gate["steps"] = copy.deepcopy(steps)
    step = base_gate["steps"][0]
    for old, new in reversed(ci_reuse.TEST_ONLY_SONAR):
        step["run"] = step["run"].replace(new, old)
    assert ci_reuse.test_only_sonar(base_gate["steps"]) == steps
    assert '- (if .select.outputs.sonar == "skip" then ["sonar"] else [] end)' in gate["steps"][0]["run"]
    if "sonar-prepare" in gate["needs"]:
        prepared = ci_reuse.sonar_preparation(base_gate["steps"])
        assert prepared is not None
        base_gate["steps"] = prepared
    if weakened:
        gate["steps"][0]["run"] = gate["steps"][0]["run"].replace('"skip"', '"skip" or true')
    config = json.loads((_ROOT / ".github/gate-wiring.json").read_text())
    policy = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    problems = gate_protected.grade(base, config, head, config, policy)
    assert bool(problems) == weakened, problems


@pytest.mark.parametrize("weakened", [False, True])
def test_the_tests_gate_may_require_ledger_load_when_selection_marks_a_ledger_server_change(weakened: bool) -> None:
    from scripts import ci_reuse

    base = {path.name: yaml.safe_load(path.read_text()) for path in (_ROOT / ".github/workflows").glob("*.yml")}
    head = copy.deepcopy(base)
    head["test.yml"]["jobs"]["select"]["outputs"]["ledger"] = "${{ steps.select.outputs.ledger }}"
    gate = head["test.yml"]["jobs"]["gate-required"]
    gate["steps"] = ci_reuse.ledger_required(gate["steps"])
    assert '+ (if .select.outputs.ledger == "run" then ["ledger-load"] else [] end)' in gate["steps"][0]["run"]
    if weakened:
        gate["steps"][0]["run"] = gate["steps"][0]["run"].replace('["ledger-load"] else []', "[] else []")
    config = json.loads((_ROOT / ".github/gate-wiring.json").read_text())
    policy = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    problems = gate_protected.grade(base, config, head, config, policy)
    assert bool(problems) == weakened, problems


def test_a_base_skipping_sonar_on_test_only_changes_still_refuses_a_head_that_drops_the_writer_lock() -> None:
    from scripts import ci_reuse

    base = {path.name: yaml.safe_load(path.read_text()) for path in (_ROOT / ".github/workflows").glob("*.yml")}
    gate = base["test.yml"]["jobs"]["gate-required"]
    steps = gate["steps"]
    if "sonar-prepare" in gate["needs"]:
        steps = ci_reuse.sonar_preparation(steps, reverse=True)
        assert steps is not None
    assert ci_reuse.TEST_ONLY_SONAR[0][1] in steps[0]["run"]
    assert ci_reuse.POSTGRES_REQUIRED[1] in gate["steps"][0]["run"]
    head = copy.deepcopy(base)
    step = head["test.yml"]["jobs"]["gate-required"]["steps"][0]
    step["run"] = step["run"].replace(ci_reuse.POSTGRES_REQUIRED[1], ci_reuse.POSTGRES_REQUIRED[0])
    config = json.loads((_ROOT / ".github/gate-wiring.json").read_text())
    policy = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    assert gate_protected.grade(base, config, base, config, policy) == []
    problems = gate_protected.grade(base, config, head, config, policy)
    assert any("changes its steps" in problem for problem in problems), problems


@pytest.mark.parametrize("existing", [False, True])
def test_a_declared_documentation_check_cannot_switch_to_legacy_aggregation(existing):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, consolidated=True)
    head["jobs"]["docs"] = {"runs-on": "ubuntu-latest", "if": False}
    head["jobs"]["gate-required"]["needs"].append("docs")
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, consolidated=True)
    if existing:
        base["jobs"]["docs"] = {"runs-on": "ubuntu-latest"}
        base["jobs"]["gate-required"]["needs"].append("docs")
        base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, consolidated=True, docs=True)
    problems = _grade({"test.yml": head}, base={"test.yml": base})
    assert any("changes its steps" in problem for problem in problems), problems


def test_unchanged_noncanonical_documentation_gate_preserves_its_protected_steps():
    base, head = _workflow(), _workflow()
    for workflow in (base, head):
        workflow["jobs"]["docs"] = {"runs-on": "ubuntu-latest"}
        workflow["jobs"]["gate"]["needs"].append("docs")
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


@pytest.mark.parametrize("change", ["outcome", "byte", "extra"])
@pytest.mark.parametrize("selected", [False, True])
def test_a_head_altering_the_queue_canonical_aggregation_is_red(change, selected):
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.gate_steps(selected=selected)
    [step] = steps
    altered = {
        "outcome": [{**step, "run": step["run"].replace("success", "failure")}],
        "byte": [{**step, "run": step["run"][:-1]}],
        "extra": [*steps, {"run": "true"}],
    }
    head["jobs"]["gate-required"]["steps"] = altered[change]
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        "The head's Gate — Required changes its steps; the protected branch grades with its own."
    ]


_REVIEWED_SUMMARY = """
- uses: actions/checkout@v4
  if: ${{ always() }}
  with:
    ref: ${{ github.sha }}
    sparse-checkout: scripts/ci_gate_summary.py
    sparse-checkout-cone-mode: false
    persist-credentials: false

- name: Download this run's test durations
  if: ${{ always() }}
  uses: actions/download-artifact@v8.0.2
  with:
    pattern: durations-3.*
    path: test-reports

- name: Download this run's test flakes
  if: ${{ always() }}
  uses: actions/download-artifact@v8.0.2
  with:
    pattern: flakes-3.*
    path: test-reports

- name: Summarize this run's tests
  if: ${{ always() }}
  run: python3 "$GITHUB_WORKSPACE/scripts/ci_gate_summary.py" test-reports | tee -a "$GITHUB_STEP_SUMMARY"
"""

_FORMS = [
    {},
    {"selected": True},
    {"queue_tier": True},
    {"queue_tier": True, "promotion": True},
    {"queue_tier": True, "consolidated": True},
    {"queue_tier": True, "promotion": True, "consolidated": True},
]


@pytest.mark.parametrize("form", _FORMS)
def test_the_summary_follows_the_unchanged_aggregation(form):
    from scripts import ci_reuse

    [aggregation, *summary] = ci_reuse.gate_steps(**form, summary=True)
    assert [aggregation] == ci_reuse.gate_steps(**form)
    assert summary == yaml.safe_load(_REVIEWED_SUMMARY)


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("summary", [False, True])
def test_a_head_adding_the_reviewed_summary_is_green(form, summary):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(**form)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(**form, summary=summary)
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("summary", [False, True])
def test_a_head_taking_the_inline_mutation_form_is_green(form, summary):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(**form)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.inline_mutation(ci_reuse.gate_steps(**form, summary=summary))
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(("shell", "problems"), [("bash", 0), ("sh", 1), ("pwsh", 1)])
def test_a_head_running_the_summary_under_pipefail_bash_is_green(form, shell, problems):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(**form, summary=True)
    steps = ci_reuse.gate_steps(**form, summary=True)
    steps[-1]["shell"] = shell
    head["jobs"]["gate-required"]["steps"] = steps
    assert len(_grade({"test.yml": head}, base={"test.yml": base})) == problems
    assert ci_reuse.pipefail_summary(ci_reuse.gate_steps(**form, summary=True))[-1]["shell"] == "bash"
    assert ci_reuse.pipefail_summary(steps)[:-1] == ci_reuse.gate_steps(**form, summary=True)[:-1]
    assert "shell" not in ci_reuse.gate_steps(**form, summary=True)[-1]


_SELECTION_DIAGNOSTIC = """selection=$(jq -r '.select.result // ""' <<< "$NEEDS")
if [[ "$selection" == failure || "$selection" == cancelled ]]; then
  echo "::error::Test selection $selection; fix selection before downstream test and coverage checks."
  exit 1
fi
"""


@pytest.mark.parametrize("diagnostic", [False, True])
def test_selection_diagnostic_preserves_the_current_required_gate(diagnostic):
    base = ci_wiring.load(_ROOT)
    legacy = base["test.yml"]["jobs"]["gate-required"]["steps"][0]
    legacy["run"] = _without_forwarded_stats(legacy["run"])
    head = copy.deepcopy(base)
    if diagnostic:
        step = head["test.yml"]["jobs"]["gate-required"]["steps"][0]
        step["run"] = _SELECTION_DIAGNOSTIC + step["run"]
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    assert gate_protected.grade(base, config, head, config, actors) == []


@pytest.mark.parametrize("diagnostic", [False, True])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('then .value.result == "success"', 'then .value.result != "failure"'),
        ('"semgrep", "sonar"', '"semgrep"'),
        ('"sonar", "writer-lock"]', '"sonar"]'),
        ('then ["sonar"] else [] end', 'then ["sonar"] else ["sonar"] end'),
        ("exit 1", "exit 0"),
    ],
)
def test_selection_diagnostic_cannot_weaken_required_success(diagnostic, before, after):
    base = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/test.yml").read_text())
    head = copy.deepcopy(base)
    step = head["jobs"]["gate-required"]["steps"][0]
    assert before in step["run"]
    step["run"] = step["run"].replace(before, after)
    if diagnostic:
        step["run"] = _SELECTION_DIAGNOSTIC + step["run"]
    assert "The head's Gate — Required changes its steps; the protected branch grades with its own." in _grade(
        {"test.yml": head}, base={"test.yml": base}
    )


def test_selection_diagnostic_transform_only_prepends_the_reviewed_script():
    from scripts import ci_reuse

    steps = ci_reuse.gate_steps(queue_tier=True, promotion=True, consolidated=True, summary=True)
    original = copy.deepcopy(steps)
    transformed = ci_reuse.selection_diagnostic(steps)
    assert transformed == [{**original[0], "run": _SELECTION_DIAGNOSTIC + original[0]["run"]}, *original[1:]]
    assert steps == original


@pytest.mark.parametrize("diagnostic", [False, True])
@pytest.mark.parametrize("form", _FORMS)
def test_selection_diagnostic_accepts_legacy_canonical_forms(diagnostic, form):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(**form)
    steps = ci_reuse.gate_steps(**form)
    if diagnostic:
        steps[0]["run"] = _SELECTION_DIAGNOSTIC + steps[0]["run"]
    head["jobs"]["gate-required"]["steps"] = steps
    assert _grade({"test.yml": head}, base={"test.yml": base}) == []


@pytest.mark.parametrize("weaken", ["trusted output", "no skip guard"])
def test_a_head_weakening_the_inline_mutation_form_is_red(weaken):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(queue_tier=True, promotion=True)
    [step] = ci_reuse.inline_mutation(ci_reuse.gate_steps(queue_tier=True, promotion=True))
    if weaken == "trusted output":
        step["env"]["INLINE"] = "${{ needs.mutation-plan.outputs.inline }}"
    else:
        step["run"] = step["run"].replace(' and $inline == "true")', ")")
    head["jobs"]["gate-required"]["steps"] = [step]
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        "The head's Gate — Required changes its steps; the protected branch grades with its own."
    ]


@pytest.mark.parametrize("change", ["extra", "before", "reordered", "altered", "partial"])
def test_a_head_changing_the_summary_steps_is_red(change):
    from scripts import ci_reuse

    base, head = _aggregators()
    [aggregation, *summary] = ci_reuse.gate_steps(queue_tier=True, promotion=True, summary=True)
    altered = {
        "extra": [aggregation, *summary, {"run": "true"}],
        "before": [{"run": "true"}, aggregation, *summary],
        "reordered": [*summary, aggregation],
        "altered": [aggregation, *summary[:-1], {**summary[-1], "run": "true"}],
        "partial": [aggregation, *summary[1:]],
    }
    head["jobs"]["gate-required"]["steps"] = altered[change]
    assert _grade({"test.yml": head}, base={"test.yml": base}) == [
        "The head's Gate — Required changes its steps; the protected branch grades with its own."
    ]


@pytest.mark.parametrize("separate", [False, True])
@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("runner", ["ubuntu-latest", _anton()])
def test_the_reviewed_summary_may_run_outside_required_grading(separate, declared, runner):
    from scripts import ci_reuse

    base, head = _aggregators()
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(summary=True)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(summary=not separate)
    config: ci_wiring.Wiring = {}
    if separate:
        head["jobs"]["test-summary"] = {
            "needs": ["unit", "unit-selected"],
            "if": "${{ always() }}",
            "runs-on": runner,
            "timeout-minutes": 5,
            "steps": yaml.safe_load(_REVIEWED_SUMMARY),
        }
        head["jobs"]["unit-selected"] = {"runs-on": "ubuntu-latest"}
        head["jobs"]["gate-required"]["needs"].append("unit-selected")
        if declared:
            config = {"not_gates": {"test.yml/test-summary": _entry()}}
    expected = (
        []
        if not separate or declared
        else ["test.yml/test-summary runs on pull requests but is not a need of Gate — Required."]
    )
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, config, _POLICY) == expected


@pytest.mark.parametrize("shell", [None, "bash", "sh", "pwsh"])
@pytest.mark.parametrize("declared_on_base", [False, True])
def test_the_separate_summary_accepts_only_the_reviewed_shell(shell, declared_on_base):
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.summary_steps()
    if shell is not None:
        steps[-1]["shell"] = shell
    head["jobs"]["test-summary"] = {
        "needs": ["unit", "unit-selected"],
        "if": "${{ always() }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "steps": steps,
    }
    head["jobs"]["unit-selected"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate-required"]["needs"].append("unit-selected")
    config: ci_wiring.Wiring = {"not_gates": {"test.yml/test-summary": _entry()}}
    problems = gate_protected.grade(
        {"test.yml": base},
        config if declared_on_base else {},
        {"test.yml": head},
        config,
        _POLICY,
    )
    if shell in (None, "bash"):
        assert problems == []
    else:
        assert "The test summary must use the reviewed reporting job." in problems


@pytest.mark.parametrize("gated", [False, True])
@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("stage", ["mutation-refine", "mutation-probe", "mutation-replan", "mutation-shard", "audit"])
def test_a_mutation_stage_runs_outside_required_grading_only_when_the_required_mutation_job_merges_it(
    gated: bool, merged: bool, stage: str
) -> None:
    base, head = _aggregators()
    head["jobs"][stage] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["mutation"] = {"needs": [stage] if merged else [], "runs-on": "ubuntu-latest"}
    if gated:
        head["jobs"]["gate-required"]["needs"].append("mutation")
    else:
        head["jobs"]["mutation"]["if"] = "github.event_name == 'push'"
    config: ci_wiring.Wiring = {"not_gates": {f"test.yml/{stage}": _entry()}}
    accepted = gated and merged and stage != "audit"
    expected = [] if accepted else [f"test.yml/{stage} runs on pull requests but is not a need of Gate — Required."]
    assert gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, config, _POLICY) == expected


@pytest.mark.parametrize("stage", ["mutation-refine", "mutation-probe", "mutation-replan", "mutation-shard"])
def test_a_merged_mutation_stage_ignores_the_base_declaration_date(stage: str) -> None:
    base, head = _aggregators()
    head["jobs"][stage] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["mutation"] = {"needs": [stage], "runs-on": "ubuntu-latest"}
    head["jobs"]["gate-required"]["needs"].append("mutation")
    key = f"test.yml/{stage}"
    base_config: ci_wiring.Wiring = {"not_gates": {key: {**_entry(), "expires": "2026-10-01"}}}
    head_config: ci_wiring.Wiring = {"not_gates": {key: {**_entry(), "expires": "2027-01-01"}}}
    problems = gate_protected.grade({"test.yml": base}, base_config, {"test.yml": head}, head_config, _POLICY)
    assert problems == []


def _separate_summary(head: dict[str, Any], steps: list[Any]) -> ci_wiring.Wiring:
    head["jobs"]["test-summary"] = {
        "needs": ["unit", "unit-selected"],
        "if": "${{ always() }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "steps": steps,
    }
    head["jobs"]["unit-selected"] = {"runs-on": "ubuntu-latest"}
    head["jobs"]["gate-required"]["needs"].append("unit-selected")
    return {"not_gates": {"test.yml/test-summary": _entry()}}


@pytest.mark.parametrize("pipefail", [False, True])
def test_the_separate_summary_may_retry_each_download_once(pipefail):
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.retried_summary(ci_reuse.summary_steps())
    if pipefail:
        steps = ci_reuse.pipefail_summary(steps)
    config = _separate_summary(head, steps)
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY) == []


def _downloads_on(steps: list[dict[str, Any]], uses: list[str]) -> list[dict[str, Any]]:
    releases = iter(uses)
    return [
        {**step, "uses": next(releases)} if str(step.get("name")).startswith("Download") else step for step in steps
    ]


@pytest.mark.parametrize("uses", ["actions/download-artifact@v4", "actions/download-artifact@v8.0.2"])
@pytest.mark.parametrize("retried", [False, True])
def test_the_separate_summary_accepts_each_reviewed_download_release(uses: str, retried: bool) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = _downloads_on(ci_reuse.summary_steps(), [uses, uses])
    if retried:
        steps = ci_reuse.retried_summary(steps)
    config = _separate_summary(head, steps)
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY) == []


@pytest.mark.parametrize(
    "uses",
    [
        ["actions/download-artifact@v8", "actions/download-artifact@v8"],
        ["actions/download-artifact@main", "actions/download-artifact@main"],
        ["actions/download-artifact@v4", "actions/download-artifact@v8.0.2"],
        ["actions/upload-artifact@v4", "actions/upload-artifact@v4"],
    ],
)
def test_the_separate_summary_refuses_an_unreviewed_download_release(uses: list[str]) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    config = _separate_summary(head, _downloads_on(ci_reuse.summary_steps(), uses))
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY)
    assert "The test summary must use the reviewed reporting job." in problems


def test_the_summary_download_pins_only_the_artifact_downloads() -> None:
    from scripts import ci_reuse

    checkout, durations, flakes, summarize = ci_reuse.summary_steps()
    pinned = gate_protected._summary_download([checkout, durations, flakes, summarize], "actions/download-artifact@v9")
    assert pinned == [
        checkout,
        {**durations, "uses": "actions/download-artifact@v9"},
        {**flakes, "uses": "actions/download-artifact@v9"},
        summarize,
    ]


def _one_download_summary(uses: str, name: str, pattern: str) -> list[dict[str, Any]]:
    from scripts import ci_reuse

    checkout, durations, _flakes, summarize = ci_reuse.summary_steps()
    reports = {**durations, "name": name, "uses": uses, "with": {"pattern": pattern, "path": "test-reports"}}
    return [checkout, reports, summarize]


@pytest.mark.feature("test-summary-downloads-every-report-in-one-step")
@pytest.mark.parametrize("uses", ["actions/download-artifact@v4", "actions/download-artifact@v8.0.2"])
@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("pipefail", [False, True])
def test_the_separate_summary_accepts_one_download_of_every_report(uses: str, retried: bool, pipefail: bool) -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = _one_download_summary(uses, "Download this run's test reports", "{durations,flakes}-3.*")
    if retried:
        steps = ci_reuse.retried_summary(steps)
    if pipefail:
        steps = ci_reuse.pipefail_summary(steps)
    config = _separate_summary(head, steps)
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY) == []


@pytest.mark.feature("test-summary-downloads-every-report-in-one-step")
@pytest.mark.parametrize(
    ("name", "pattern"),
    [
        ("Download this run's test reports", "*"),
        ("Download this run's test reports", "durations-3.*"),
        ("Download this run's test durations", "{durations,flakes}-3.*"),
    ],
)
def test_the_separate_summary_refuses_one_download_of_other_reports(name: str, pattern: str) -> None:
    base, head = _aggregators()
    config = _separate_summary(head, _one_download_summary("actions/download-artifact@v8.0.2", name, pattern))
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY)
    assert "The test summary must use the reviewed reporting job." in problems


@pytest.mark.feature("test-summary-downloads-every-report-in-one-step")
def test_the_one_download_puts_one_step_for_every_report_where_the_first_download_was() -> None:
    from scripts import ci_reuse

    checkout, durations, flakes, summarize = ci_reuse.summary_steps()
    reports = {
        **durations,
        "name": "Download this run's test reports",
        "with": {"pattern": "{durations,flakes}-3.*", "path": "test-reports"},
    }
    assert gate_protected._one_download([checkout, durations, flakes, summarize]) == [checkout, reports, summarize]


def test_the_retried_summary_waits_and_downloads_each_report_once_more():
    from scripts import ci_reuse

    checkout, durations, flakes, summarize = ci_reuse.summary_steps()
    steps = ci_reuse.retried_summary([checkout, durations, flakes, summarize])
    assert [step.get("name") for step in steps] == [
        None,
        "Download this run's test durations",
        "Download this run's test durations, wait before attempt 2",
        "Download this run's test durations, attempt 2",
        "Download this run's test flakes",
        "Download this run's test flakes, wait before attempt 2",
        "Download this run's test flakes, attempt 2",
        "Summarize this run's tests",
    ]
    assert steps[0] == checkout and steps[-1] == summarize
    assert steps[1] == {**durations, "id": "download-this-runs-test-durations", "continue-on-error": True}
    assert steps[4] == {**flakes, "id": "download-this-runs-test-flakes", "continue-on-error": True}
    for first, wait, second in (steps[1:4], steps[4:7]):
        retry = f"steps.{first['id']}.outcome == 'failure'"
        assert wait == {
            "name": f"{first['name']}, wait before attempt 2",
            "if": retry,
            "shell": "bash",
            "run": f'echo "::warning::{first["name"]} failed, as an artifact service outage does; '
            'retrying it once in 30 seconds."\nsleep 30\n',
        }
        assert second == {
            "name": f"{first['name']}, attempt 2",
            "if": retry,
            "uses": first["uses"],
            "with": first["with"],
        }


@pytest.mark.parametrize("change", ["second continues", "no wait", "first fails the job"])
def test_a_separate_summary_cannot_weaken_its_download_retry(change):
    from scripts import ci_reuse

    base, head = _aggregators()
    steps = ci_reuse.retried_summary(ci_reuse.summary_steps())
    if change == "second continues":
        steps[3] = {**steps[3], "continue-on-error": True}
    elif change == "no wait":
        del steps[2]
    else:
        steps[1] = {key: value for key, value in steps[1].items() if key != "continue-on-error"}
    config = _separate_summary(head, steps)
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, config, _POLICY)
    assert "The test summary must use the reviewed reporting job." in problems


@pytest.mark.parametrize("change", ["steps", "needs", "if", "runs-on", "timeout-minutes", "env"])
@pytest.mark.parametrize("declared_on_base", [False, True])
def test_a_separate_summary_cannot_change_its_reviewed_job(change, declared_on_base):
    from scripts import ci_reuse

    base, head = _aggregators()
    summary = {
        "needs": ["unit", "unit-selected"],
        "if": "${{ always() }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "steps": ci_reuse.summary_steps(),
    }
    summary[change] = {
        "steps": [{"run": "true"}],
        "needs": ["unit"],
        "if": "${{ success() }}",
        "runs-on": "anton",
        "timeout-minutes": 30,
        "env": {"EXTRA": "value"},
    }[change]
    head["jobs"]["test-summary"] = summary
    config = {"not_gates": {"test.yml/test-summary": _entry()}}
    problems = _grade(
        {"test.yml": head},
        base={"test.yml": base},
        head_config=config,
        base_config=config if declared_on_base else {},
    )
    assert "The test summary must use the reviewed reporting job." in problems


def test_the_separate_summary_ignores_the_protected_declaration_date() -> None:
    from scripts import ci_reuse

    base, head = _aggregators()
    head["jobs"]["test-summary"] = {
        "needs": ["unit", "unit-selected"],
        "if": "${{ always() }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "steps": ci_reuse.summary_steps(),
    }
    key = "test.yml/test-summary"
    problems = _grade(
        {"test.yml": head},
        base={"test.yml": base},
        base_config={"not_gates": {key: {**_entry(), "expires": "2026-10-01"}}},
        head_config={"not_gates": {key: _entry()}},
    )
    assert problems == []


@pytest.mark.parametrize("promotion", [False, True])
@pytest.mark.parametrize("weakened", [False, True])
@pytest.mark.parametrize("watcher_loss", [False, True])
@pytest.mark.parametrize("lost_rerun", [False, True])
def test_the_promotion_gate_form_is_an_allowed_transition(weakened, promotion, watcher_loss, lost_rerun):
    from scripts import ci_reuse

    base = _workflow()
    base["jobs"]["gate-required"] = base["jobs"].pop("gate")
    base["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps()
    head = copy.deepcopy(base)
    head["jobs"]["gate-required"]["steps"] = ci_reuse.gate_steps(
        queue_tier=True, promotion=promotion, watcher_loss=watcher_loss
    )
    if lost_rerun:
        head["jobs"]["gate-required"]["steps"] = ci_reuse.lost_rerun(head["jobs"]["gate-required"]["steps"])
    if weakened:
        head["jobs"]["gate-required"]["steps"][0]["run"] += "true\n"
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {})
    assert bool(problems) == weakened, problems


@pytest.mark.parametrize(
    ("disabled", "removed", "red"),
    [(True, True, False), (True, False, True), (False, True, True)],
)
def test_only_a_disabled_job_the_head_removes_may_leave_the_gate(disabled, removed, red):
    base = _workflow()
    base["jobs"]["queue-baseline"] = {"runs-on": "ubuntu-latest", "if": False if disabled else "${{ always() }}"}
    base["jobs"]["gate"]["needs"].append("queue-baseline")
    head = copy.deepcopy(base)
    head["jobs"]["gate"]["needs"].remove("queue-baseline")
    if removed:
        del head["jobs"]["queue-baseline"]
    problems = _grade({"test.yml": head}, {"test.yml": base})
    dropped = "The head's Gate — Required drops the base need queue-baseline."
    assert (dropped in problems) == red, problems


@pytest.mark.parametrize(
    ("event", "skipped", "reused", "green"),
    [
        ("push", {"lint", "semgrep", "test-count"}, "false", True),
        ("push", {"lint", "semgrep", "test-count", "queue-baseline"}, "false", True),
        ("push", {"lint", "semgrep", "test-count", "sonar"}, "false", False),
        ("push", {"unit"}, "false", False),
        ("workflow_dispatch", {"lint"}, "false", False),
        ("push", set(), "true", False),
        ("push", set(), "false", True),
    ],
)
def test_the_promotion_gate_skips_only_pull_request_tier_jobs_on_a_push(event, skipped, reused, green):
    from scripts import ci_reuse

    [step] = ci_reuse.gate_steps(queue_tier=True, promotion=True)
    jobs = [
        "durations",
        "split",
        "unit",
        "shard-check",
        "test-count",
        "lint",
        "semgrep",
        "sonar",
        "reuse",
        "queue-baseline",
    ]
    needs = {job: {"result": "skipped" if job in skipped else "success"} for job in jobs}
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(os.environ, NEEDS=json.dumps(needs), REUSED=reused, EVENT=event, MUTATION="false", KIND="false"),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == green, result.stdout + result.stderr


def test_the_required_grader_refuses_widened_events_behind_a_conditional_lane(repo, capsys):
    block = {"group": "${{ github.event_name == 'push' && github.ref || 'hosted-lane-a' }}", "queue": "max"}
    base = {
        "name": "Replay",
        True: {"push": {"branches": ["dev"]}},
        "concurrency": block,
        "jobs": {"replay": {"runs-on": "x"}},
    }
    _commit(repo, {"test.yml": _workflow(), "replay.yml": base}, {}, "conditional lane")
    _git(repo, "checkout", "-q", "-b", "pr")
    widened = {**base, True: {"push": None}}
    planted = _commit(repo, {"test.yml": _workflow(), "replay.yml": widened}, {}, "widen push events")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 1
    out = capsys.readouterr().out.splitlines()
    assert "::error::replay.yml: job replay has no shared hosted lane concurrency group" in out


def test_the_required_grader_skips_lane_grading_of_an_unchanged_workflow(repo, capsys):
    unchanged = {"name": "Replay", "concurrency": float("nan"), "jobs": {"replay": {"runs-on": "x"}}}
    head = _commit(repo, {"test.yml": _workflow(), "replay.yml": unchanged}, {}, "unchanged lane")
    assert gate_protected.main(["--root", str(repo), "--head", head]) == 0
    assert "replay.yml" not in capsys.readouterr().out


@pytest.mark.parametrize("trusted", [False, True])
def test_only_the_trusted_preflight_skips_lane_grading(repo, capsys, trusted):
    preflight = yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text())
    _commit(repo, {"test.yml": _workflow()}, {}, "no preflight")
    _git(repo, "checkout", "-q", "-b", "pr")
    added = _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": preflight}, {}, "add preflight")
    _git(repo, "checkout", "-q", "dev")
    if trusted:
        _commit(repo, {"test.yml": _workflow(), "branch-lanes.yml": preflight}, {}, "trust preflight")
    assert gate_protected.main(["--root", str(repo), "--head", added]) == (0 if trusted else 1)
    assert ("shared hosted lane concurrency group" in capsys.readouterr().out) is not trusted


def _equivalence():
    return yaml.safe_load((_ROOT / ".github/workflows/equivalence.yml").read_text())


def _equivalence_steps(workflow):
    return workflow["jobs"]["ledger-equivalence"]["steps"]


def _graded(steps, group):
    return next(step for step in steps if step.get("run", "").endswith(f'equivalence.sh" {group}'))


def _skip_store(workflow):
    steps = _equivalence_steps(workflow)
    steps.remove(_graded(steps, "store"))


def _pass_store(workflow):
    _graded(_equivalence_steps(workflow), "store")["run"] = "true"


def _pass_page(workflow):
    _graded(_equivalence_steps(workflow), "page")["run"] = "true"


def _grade_from_head(workflow):
    [pick] = [step for step in _equivalence_steps(workflow) if step.get("name") == "Pick the protected grader"]
    pick["run"] = 'echo "GRADER=$PWD/head" >> "$GITHUB_ENV"'


def _swap_grader(workflow):
    steps = _equivalence_steps(workflow)
    steps.insert(
        steps.index(_graded(steps, "plant")),
        {"run": "cp head/tests/swarm_ledger/equivalence.sh base/tests/swarm_ledger/equivalence.sh"},
    )


def _copy_into_base(workflow):
    [install] = [step for step in _equivalence_steps(workflow) if step.get("name") == "Install dependencies"]
    install["run"] += " && cp -r head/tests/swarm_ledger/. base/tests/swarm_ledger/"


def _head_browser(workflow):
    [browser] = [step for step in _equivalence_steps(workflow) if "browser-cache" in step.get("uses", "")]
    browser["uses"] = "./head/.github/actions/browser-cache"


def _tolerate_failure(workflow):
    workflow["jobs"]["ledger-equivalence"]["continue-on-error"] = True


def _hook_shell(workflow):
    workflow["jobs"]["ledger-equivalence"]["env"]["BASH_ENV"] = "head/hook.sh"


def _container(workflow):
    workflow["jobs"]["ledger-equivalence"]["container"] = "ghcr.io/head/grader:latest"


def _stop_triggering(workflow):
    workflow[True]["pull_request"]["paths"] = ["docs/**"]


def _rename_job(workflow):
    workflow["jobs"]["renamed"] = workflow["jobs"].pop("ledger-equivalence")


def _after_page(text):
    def plant(workflow):
        _equivalence_steps(workflow).append({"run": text})

    plant.__name__ = f"after_page_{text.split()[-1]}"
    return plant


def _commit_equivalence(repo, workflow, message):
    workflows = {"test.yml": _workflow()}
    if workflow is not None:
        workflows["equivalence.yml"] = workflow
    return _commit(repo, workflows, {"outside_gate": {"equivalence.yml/ledger-equivalence": _entry()}}, message)


@pytest.mark.parametrize(
    "fault",
    [
        _skip_store,
        _pass_store,
        _pass_page,
        _grade_from_head,
        _swap_grader,
        _copy_into_base,
        _head_browser,
        _tolerate_failure,
        _hook_shell,
        _container,
        _stop_triggering,
        _rename_job,
        _after_page("echo GRADER"),
        _after_page('echo x >> "$GITHUB_ENV"'),
        _after_page('echo x >> "$GITHUB_PATH"'),
        _after_page("bash head/tests/swarm_ledger/equivalence.sh"),
        pytest.param(None, id="drop_workflow"),
    ],
)
def test_the_required_grader_refuses_a_head_that_rewrites_the_equivalence_grading(repo, capsys, fault):
    _commit_equivalence(repo, _equivalence(), "base grader")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _equivalence()
    if fault is not None:
        fault(head)
    planted = _commit_equivalence(repo, head if fault is not None else None, "rewrite the grading")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", planted]) == 1
    assert (
        "::error::The head changes the ledger equivalence grading; the protected branch grades with its own."
        in capsys.readouterr().out.splitlines()
    )


def test_the_required_grader_passes_equivalence_edits_outside_the_grading(repo, capsys):
    _commit_equivalence(repo, _equivalence(), "base grader")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _equivalence()
    head["jobs"]["ledger-equivalence"]["timeout-minutes"] = 20
    steps = _equivalence_steps(head)
    steps[steps.index(_graded(steps, "page")) + 1]["with"]["retention-days"] = 1
    steps.append({"run": "ls -la"})
    changed = _commit_equivalence(repo, head, "tune the job")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", changed]) == 0
    assert "ledger equivalence" not in capsys.readouterr().out


def _event_base(workflow):
    steps = _equivalence_steps(workflow)
    steps[:] = [step for step in steps if step.get("id") != "comparison-base"]
    steps[0]["with"].pop("fetch-depth", None)
    steps[1]["with"]["ref"] = "${{ github.event.pull_request.base.sha }}"
    return workflow


def _dev_parent(workflow):
    steps = _equivalence_steps(_event_base(workflow))
    steps[0]["with"]["fetch-depth"] = 2
    steps.insert(
        1,
        {
            "name": "Select the dev parent of the tested merge",
            "id": "comparison-base",
            "run": 'echo "sha=$(git -C head rev-parse HEAD^1)" >> "$GITHUB_OUTPUT"',
        },
    )
    steps[2]["with"]["ref"] = "${{ steps.comparison-base.outputs.sha }}"
    return workflow


def _grade_equivalence(repo, base, head):
    _commit_equivalence(repo, base, "base grader")
    _git(repo, "checkout", "-q", "-b", "pr")
    changed = _commit_equivalence(repo, head, "select the dev parent")
    _git(repo, "checkout", "-q", "dev")
    return gate_protected.main(["--root", str(repo), "--head", changed])


def test_the_required_grader_accepts_the_dev_parent_base_selection(repo, capsys):
    assert _grade_equivalence(repo, _event_base(_equivalence()), _dev_parent(_equivalence())) == 0
    assert "0 protected gate problems" in capsys.readouterr().out


def test_the_required_grader_keeps_accepting_the_dev_parent_form_once_dev_carries_it(repo):
    head = _dev_parent(_equivalence())
    head["jobs"]["ledger-equivalence"]["timeout-minutes"] = 20
    assert _grade_equivalence(repo, _dev_parent(_equivalence()), head) == 0


def _duplicate_selector(workflow):
    steps = _equivalence_steps(_dev_parent(workflow))
    steps.insert(1, copy.deepcopy(steps[1]))
    return workflow


@pytest.mark.parametrize("head", [_duplicate_selector, _event_base])
def test_a_dev_carrying_the_dev_parent_form_refuses_any_other_selection(repo, capsys, head):
    assert _grade_equivalence(repo, _dev_parent(_equivalence()), head(_equivalence())) == 1
    assert (
        "::error::The head changes the ledger equivalence grading; the protected branch grades with its own."
        in capsys.readouterr().out.splitlines()
    )


_LEDGER_PATHS = ["scripts/swarm_ledger/**", "tests/swarm_ledger/**", ".github/workflows/equivalence.yml"]


def _pull_request_paths(workflow: dict[Any, Any], paths: list[str] | None) -> dict[Any, Any]:
    if paths is None:
        workflow[True]["pull_request"].pop("paths", None)
    else:
        workflow[True]["pull_request"]["paths"] = paths
    return workflow


_EQUIVALENCE_REFUSED = (
    "::error::The head changes the ledger equivalence grading; the protected branch grades with its own."
)


@pytest.mark.parametrize(
    ("dev_filtered", "paths", "verdict"),
    [
        (False, _LEDGER_PATHS, 0),
        (True, None, 0),
        *(
            (dev_filtered, paths, 1)
            for dev_filtered in (False, True)
            for paths in (_LEDGER_PATHS[:2], ["scripts/**"], [*_LEDGER_PATHS, "docs/**"])
        ),
    ],
)
def test_the_equivalence_grading_may_run_only_for_ledger_changes(
    repo: Path, capsys: pytest.CaptureFixture[str], dev_filtered: bool, paths: list[str] | None, verdict: int
) -> None:
    base = _pull_request_paths(_equivalence(), _LEDGER_PATHS if dev_filtered else None)
    assert _grade_equivalence(repo, base, _pull_request_paths(_equivalence(), paths)) == verdict
    assert (_EQUIVALENCE_REFUSED in capsys.readouterr().out.splitlines()) is bool(verdict)


@pytest.mark.parametrize("fault", ["paths_ignore", "other_event", "dropped"])
def test_the_equivalence_grading_refuses_any_other_trigger_filter(
    repo: Path, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    head = _pull_request_paths(_equivalence(), None)
    pull_request = head[True]["pull_request"]
    head[True] = {
        "paths_ignore": {"pull_request": {**pull_request, "paths-ignore": ["docs/**"]}},
        "other_event": {"pull_request": pull_request, "push": {"paths": _LEDGER_PATHS}},
        "dropped": {"workflow_dispatch": None},
    }[fault]
    assert _grade_equivalence(repo, _pull_request_paths(_equivalence(), None), head) == 1
    assert _EQUIVALENCE_REFUSED in capsys.readouterr().out.splitlines()


def _full_history(steps):
    steps[0]["with"]["fetch-depth"] = 0


def _second_parent(steps):
    steps[1]["run"] = steps[1]["run"].replace("HEAD^1", "HEAD^2")


def _selector_writes_env(steps):
    steps[1]["run"] = 'echo "GRADER=$PWD/head" >> "$GITHUB_ENV"'


def _head_ref(steps):
    steps[2]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"


def _event_ref(steps):
    steps[2]["with"]["ref"] = "${{ github.event.pull_request.base.sha }}"


def _selector_after_base(steps):
    steps[1], steps[2] = steps[2], steps[1]


def _selector_without_id(steps):
    del steps[1]["id"]


def _fetch_before_base(steps):
    steps.insert(2, {"run": "git -C head fetch origin dev"})


def _grader_word_after_page(steps):
    steps.append({"run": "echo GRADER"})


@pytest.mark.parametrize(
    "fault",
    [
        _full_history,
        _second_parent,
        _selector_writes_env,
        _head_ref,
        _event_ref,
        _selector_after_base,
        _selector_without_id,
        _fetch_before_base,
        _grader_word_after_page,
    ],
)
def test_the_required_grader_refuses_any_other_dev_parent_selection(repo, capsys, fault):
    head = _dev_parent(_equivalence())
    fault(_equivalence_steps(head))
    assert _grade_equivalence(repo, _event_base(_equivalence()), head) == 1
    assert (
        "::error::The head changes the ledger equivalence grading; the protected branch grades with its own."
        in capsys.readouterr().out.splitlines()
    )


def test_the_required_grader_leaves_equivalence_alone_before_its_base_grades(repo, capsys):
    base = _equivalence()
    steps = _equivalence_steps(base)
    for step in [step for step in steps if "GRADER" in step.get("run", "")]:
        steps.remove(step)
    _commit_equivalence(repo, base, "inline grading")
    _git(repo, "checkout", "-q", "-b", "pr")
    added = _commit_equivalence(repo, _equivalence(), "add the base grader")
    _git(repo, "checkout", "-q", "dev")
    assert gate_protected.main(["--root", str(repo), "--head", added]) == 0
    assert "ledger equivalence" not in capsys.readouterr().out


_FORWARDED_STATS = """NEEDS=$(jq 'if ."mutation-plan".result == "success" and ."mutation-plan".outputs.forwarded == "true" and ."mutation-stats".result == "skipped" then ."mutation-stats".result = "success" else . end' <<< "$NEEDS")
"""


def _without_forwarded_stats(run):
    return run.removeprefix(_SELECTION_DIAGNOSTIC).removeprefix(_FORWARDED_STATS).removeprefix(_COLLECTED_STATS)


def _with_forwarded_stats(run):
    assert run.startswith(_SELECTION_DIAGNOSTIC)
    return _SELECTION_DIAGNOSTIC + _FORWARDED_STATS + _without_forwarded_stats(run)


def test_the_current_required_gate_accepts_the_forwarded_statistics_form():
    base = ci_wiring.load(_ROOT)
    head = copy.deepcopy(base)
    step = head["test.yml"]["jobs"]["gate-required"]["steps"][0]
    step["run"] = _with_forwarded_stats(step["run"])
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    assert gate_protected.grade(base, config, head, config, actors) == []


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (' and ."mutation-plan".outputs.forwarded == "true"', ""),
        ('."mutation-plan".result == "success" and ', ""),
        ('."mutation-stats".result == "skipped"', '."mutation-stats".result != "success"'),
        ('."mutation-stats".result = "success"', '."mutation".result = "success"'),
    ],
)
def test_a_weakened_forwarded_statistics_form_is_red(before, after):
    base = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    head = copy.deepcopy(base)
    step = head["jobs"]["gate-required"]["steps"][0]
    step["run"] = _with_forwarded_stats(step["run"]).replace(before, after, 1)
    assert "The head's Gate — Required changes its steps; the protected branch grades with its own." in _grade(
        {"test.yml": head}, base={"test.yml": base}
    )


_COLLECTED_STATS = """NEEDS=$(jq 'if ."mutation-plan".result == "success" and (."mutation-plan".outputs.forwarded == "true" or ."mutation-plan".outputs.collected == "true") and ."mutation-stats".result == "skipped" then ."mutation-stats".result = "success" else . end' <<< "$NEEDS")
"""


def _with_collected_stats(run: str) -> str:
    assert run.startswith(_SELECTION_DIAGNOSTIC)
    return _SELECTION_DIAGNOSTIC + _COLLECTED_STATS + _without_forwarded_stats(run).removeprefix(_COLLECTED_STATS)


def test_the_required_gate_accepts_a_stats_skip_when_the_plan_collected() -> None:
    base = ci_wiring.load(_ROOT)
    head = copy.deepcopy(base)
    step = head["test.yml"]["jobs"]["gate-required"]["steps"][0]
    step["run"] = _with_collected_stats(step["run"])
    config = json.loads((_ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((_ROOT / ".github/workflows/trusted-actors.json").read_text())
    assert gate_protected.grade(base, config, head, config, actors) == []


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (' or ."mutation-plan".outputs.collected == "true"', ' or ."mutation-plan".outputs.collected != "false"'),
        ('."mutation-plan".outputs.collected == "true"', '."mutation-shard".result == "skipped"'),
        ('."mutation-plan".result == "success" and ', ""),
        ('."mutation-stats".result == "skipped"', '."mutation-stats".result != "success"'),
    ],
)
def test_a_weakened_collected_statistics_form_is_red(before: str, after: str) -> None:
    base = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    head = copy.deepcopy(base)
    step = head["jobs"]["gate-required"]["steps"][0]
    step["run"] = _with_collected_stats(step["run"]).replace(before, after, 1)
    assert "The head's Gate — Required changes its steps; the protected branch grades with its own." in _grade(
        {"test.yml": head}, base={"test.yml": base}
    )


@pytest.mark.parametrize("prefix", ["", _SELECTION_DIAGNOSTIC], ids=["bare", "after_selection_diagnostic"])
def test_the_forwarded_statistics_line_without_the_selection_diagnostic_is_red(prefix):
    base = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    head = copy.deepcopy(base)
    step = head["jobs"]["gate-required"]["steps"][0]
    step["run"] = _FORWARDED_STATS + prefix + _without_forwarded_stats(step["run"])
    assert "The head's Gate — Required changes its steps; the protected branch grades with its own." in _grade(
        {"test.yml": head}, base={"test.yml": base}
    )


def test_the_forwarded_statistics_transform_only_prepends_the_reviewed_line():
    from scripts import ci_reuse

    steps = ci_reuse.gate_steps(queue_tier=True, promotion=True, consolidated=True, summary=True)
    original = copy.deepcopy(steps)
    assert ci_reuse.forwarded_stats(steps) == [
        {**original[0], "run": _FORWARDED_STATS + original[0]["run"]},
        *original[1:],
    ]
    assert steps == original


@pytest.mark.parametrize("plan", ["success", "failure", "skipped"])
@pytest.mark.parametrize("forwarded", ["true", "false", None])
@pytest.mark.parametrize("stats", ["success", "failure", "cancelled", "skipped"])
def test_the_forwarded_statistics_form_passes_only_a_forwarded_skip(plan, forwarded, stats):
    from scripts import ci_reuse

    [step] = ci_reuse.selection_diagnostic(
        ci_reuse.forwarded_stats(ci_reuse.gate_steps(queue_tier=True, consolidated=True))
    )
    needs = {name: {"result": "success"} for name in ("test-count", "lint", "semgrep", "sonar", "mutation")}
    needs["select"] = {"result": "success", "outputs": {"scope": "none"}}
    needs["mutation-plan"] = {"result": plan, "outputs": {} if forwarded is None else {"forwarded": forwarded}}
    needs["mutation-stats"] = {"result": stats}
    env = dict(os.environ, NEEDS=json.dumps(needs), MUTATION="true", KIND="false", EVENT="pull_request", REUSED="false")
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    expected = plan == "success" and (stats == "success" or (stats == "skipped" and forwarded == "true"))
    assert (result.returncode == 0) == expected, result.stdout + result.stderr


def _put(repo: Path, files: dict, message: str) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _hash(text: str) -> str:
    return subprocess.run(
        ["git", "hash-object", "--stdin"], input=text, check=True, capture_output=True, text=True
    ).stdout.strip()


def _registry(*accepted: str) -> str:
    return json.dumps({"scripts/gate.py": list(accepted)})


@pytest.fixture
def frozen(repo):
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    _put(repo, {"scripts/gate.py": "old\n", gate_protected.FROZEN: _registry(_hash("old\n"))}, "freeze")
    _git(repo, "checkout", "-q", "-b", "pr")
    return repo


def _frozen_grade(repo, head, capsys):
    _git(repo, "checkout", "-q", "dev")
    code = gate_protected.main(["--root", str(repo), "--head", head])
    return code, capsys.readouterr().out


def test_a_planted_edit_to_a_frozen_gate_file_is_red(frozen, capsys):
    head = _put(frozen, {"scripts/gate.py": "planted\n"}, "plant")
    code, out = _frozen_grade(frozen, head, capsys)
    assert code == 1
    assert (
        f"::error::The head changes the frozen gate file scripts/gate.py to content {gate_protected.FROZEN} "
        "on the base does not accept; announce its blob there by its own pull request first.\n"
    ) in out


def test_deleting_a_frozen_gate_file_is_red(frozen, capsys):
    head = _put(frozen, {"scripts/gate.py": None}, "delete")
    assert _frozen_grade(frozen, head, capsys)[0] == 1


def test_announcing_a_blob_alone_is_green(frozen, capsys):
    head = _put(frozen, {gate_protected.FROZEN: _registry(_hash("old\n"), _hash("new\n"))}, "announce")
    code, out = _frozen_grade(frozen, head, capsys)
    assert code == 0
    assert out.endswith(": 0 protected gate problems\n")


def test_landing_an_announced_blob_is_green(frozen, capsys):
    _git(frozen, "checkout", "-q", "dev")
    _put(frozen, {gate_protected.FROZEN: _registry(_hash("old\n"), _hash("new\n"))}, "announce")
    _git(frozen, "checkout", "-q", "-b", "land")
    head = _put(frozen, {"scripts/gate.py": "new\n"}, "land")
    assert _frozen_grade(frozen, head, capsys)[0] == 0


def test_announcing_and_landing_in_one_pull_request_is_red(frozen, capsys):
    head = _put(
        frozen,
        {"scripts/gate.py": "new\n", gate_protected.FROZEN: _registry(_hash("old\n"), _hash("new\n"))},
        "both",
    )
    code, out = _frozen_grade(frozen, head, capsys)
    assert code == 1
    assert (
        f"::error::The head changes {gate_protected.FROZEN} and the frozen gate file scripts/gate.py together; "
        "land the registry by its own pull request first.\n"
    ) in out


@pytest.mark.parametrize("registry", ["{}", None])
def test_dropping_a_path_from_the_registry_is_red(frozen, capsys, registry):
    head = _put(frozen, {gate_protected.FROZEN: registry}, "unfreeze")
    code, out = _frozen_grade(frozen, head, capsys)
    assert code == 1
    assert "::error::The head drops the frozen gate file scripts/gate.py from" in out


def test_a_head_behind_a_landed_frozen_change_is_green(frozen, capsys):
    head = _put(frozen, {"notes.txt": "unrelated\n"}, "unrelated")
    _git(frozen, "checkout", "-q", "dev")
    _put(frozen, {gate_protected.FROZEN: _registry(_hash("old\n"), _hash("new\n"))}, "announce")
    _put(frozen, {"scripts/gate.py": "new\n"}, "land")
    assert _frozen_grade(frozen, head, capsys)[0] == 0


_LINT_PROTECTED = "Require trusted actors before private runner admission"


def _accepting(one: tuple[str, ...], two: tuple[str, ...]) -> str:
    """Render a registry freezing two gate files at the given contents, one line per accepted blob."""
    accepted = {"gates/one.py": [_hash(text) for text in one], "gates/two.py": [_hash(text) for text in two]}
    return json.dumps(accepted, indent=2) + "\n"


def _behind_dev(repo: Path, change: dict[str, str]) -> dict[str, str]:
    """Open a pull request on dev, land a frozen announcement and gate change on dev, return the event context."""
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    frozen = {
        "gates/one.py": "old\n",
        "gates/two.py": "two\n",
        gate_protected.FROZEN: _accepting(("old\n",), ("two\n",)),
    }
    opened = _put(repo, frozen, "freeze")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _put(repo, change, "change")
    _git(repo, "checkout", "-q", "dev")
    _put(repo, {gate_protected.FROZEN: _accepting(("old\n", "new\n"), ("two\n",))}, "announce")
    _put(repo, {"gates/one.py": "new\n"}, "land")
    _git(repo, "checkout", "-q", "--detach")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "merge", head)
    return {
        "github.event.pull_request.base.sha": opened,
        "github.event.pull_request.head.sha": head,
        "github.sha": _git(repo, "rev-parse", "HEAD"),
    }


def _lint_protected(repo: Path, runner: Path, grader: str, context: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the Tests lint step that grades the protected gate, from a grader worktree at the given revision that
    imports this checkout's gate code, with the step env read from the event context."""
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint"]["steps"]
    step = next(step for step in steps if step.get("name") == _LINT_PROTECTED)
    _git(repo, "worktree", "add", "--detach", str(runner / "grader"), grader)
    (runner / "grader/scripts").symlink_to(_ROOT / "scripts")
    (runner / "bin").mkdir()
    (runner / "bin/python").write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    (runner / "bin/python").chmod(0o755)
    env = {
        **os.environ,
        "GITHUB_SHA": context["github.sha"],
        "PATH": f"{runner / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner),
        **{name: expressions.interpolate(value, context) for name, value in step.get("env", {}).items()},
    }
    command = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]]
    return subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True, timeout=300)


@pytest.mark.feature("protected-lint-grades-the-pull-request-head")
@pytest.mark.parametrize("announces", [False, True], ids=["unrelated", "registry"])
def test_the_protected_lint_step_passes_a_pull_request_behind_landed_frozen_changes(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, announces: bool
) -> None:
    announcement = {gate_protected.FROZEN: _accepting(("old\n",), ("two\n", "next\n"))}
    event = _behind_dev(repo, announcement if announces else {"notes.txt": "unrelated\n"})
    opened, head = event["github.event.pull_request.base.sha"], event["github.event.pull_request.head.sha"]
    graded = _lint_protected(repo, tmp_path_factory.mktemp("runner"), opened, event)
    assert (graded.returncode, graded.stdout) == (
        0,
        f"graded {head[:12]} against merge base {opened[:12]}: 0 protected gate problems\n",
    ), graded.stderr


@pytest.mark.feature("protected-lint-grades-the-pull-request-head")
def test_the_protected_lint_step_still_refuses_a_frozen_edit_behind_dev(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    event = _behind_dev(repo, {"gates/two.py": "planted\n"})
    graded = _lint_protected(
        repo, tmp_path_factory.mktemp("runner"), event["github.event.pull_request.base.sha"], event
    )
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert (
        f"::error::The head changes the frozen gate file gates/two.py to content {gate_protected.FROZEN} "
        "on the base does not accept; announce its blob there by its own pull request first.\n"
    ) in graded.stdout
    assert "gates/one.py" not in graded.stdout


@pytest.mark.feature("protected-lint-grades-the-pull-request-head")
def test_the_protected_lint_step_grades_the_run_revision_outside_a_pull_request(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    base = _commit(repo, {"test.yml": _workflow()}, {}, "base")
    head = _put(repo, {"notes.txt": "unrelated\n"}, "change")
    outside = {"github.event.pull_request.head.sha": "", "github.sha": head}
    graded = _lint_protected(repo, tmp_path_factory.mktemp("runner"), base, outside)
    assert (graded.returncode, graded.stdout) == (
        0,
        f"graded {head[:12]} against merge base {base[:12]}: 0 protected gate problems\n",
    ), graded.stderr


def test_a_base_without_a_registry_freezes_nothing(repo, capsys):
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _put(repo, {"scripts/gate_protected.py": "anything\n"}, "edit")
    assert _frozen_grade(repo, head, capsys)[0] == 0


def test_the_repository_registry_freezes_the_grader_and_rulesets_at_their_current_content() -> None:
    registry = json.loads((_ROOT / gate_protected.FROZEN).read_text())
    rulesets = {str(path.relative_to(_ROOT)) for path in (_ROOT / ".github/rulesets").glob("*.json")}
    expected = {"scripts/gate_protected.py", ".github/workflows/gate-protected.yml", *rulesets}
    assert set(registry) in (
        expected,
        expected | {"scripts/ci_reuse.py"},
        expected | {"scripts/ci_reuse.py", ".github/workflows/writer-lock.yml"},
    )
    for path, accepted in registry.items():
        assert _git(_ROOT, "rev-parse", f"HEAD:{path}") in accepted, path


def test_every_stored_frozen_candidate_is_its_own_announced_blob() -> None:
    announced = {
        blob for accepted in json.loads((_ROOT / gate_protected.FROZEN).read_text()).values() for blob in accepted
    }
    stored = sorted((_ROOT / ci_frozen.CANDIDATES).iterdir())
    assert stored
    for path in stored:
        assert _git(_ROOT, "hash-object", "--no-filters", str(path)) == path.name, path.name
        assert path.name in announced, path.name


def test_the_ci_tool_pin_candidates_are_stored_for_admission() -> None:
    registry = json.loads((_ROOT / gate_protected.FROZEN).read_text())
    for frozen_path, blob in (
        ("scripts/gate_protected.py", "086855f1d1e7a0ee44af2c05468b7bc33ee26856"),
        (".github/workflows/gate-protected.yml", "ceb96c5d549c6766bc317390d4278f1d3644edd0"),
    ):
        stored = _ROOT / ci_frozen.CANDIDATES / blob
        assert blob in registry[frozen_path], frozen_path
        assert stored.is_file(), frozen_path
        assert _git(_ROOT, "hash-object", "--no-filters", str(stored)) == blob, frozen_path


@pytest.mark.feature("frozen-writer-lock-workflow")
def test_the_repository_registry_refuses_a_head_dropping_any_writer_lock_job(repo: Path) -> None:
    lock = ".github/workflows/writer-lock.yml"
    text = (_ROOT / lock).read_text()
    registry = (_ROOT / gate_protected.FROZEN).read_text()
    base = _put(repo, {lock: text, gate_protected.FROZEN: registry}, "base")
    clean = _put(repo, {"README.md": "clean\n"}, "clean")
    assert gate_protected._frozen_problems(repo, base, base, clean) == []
    refusal = (
        f"The head changes the frozen gate file {lock} to content {gate_protected.FROZEN} on the base does not "
        "accept; announce its blob there by its own pull request first."
    )
    workflow = yaml.safe_load(text)
    assert workflow["jobs"]
    for job in workflow["jobs"]:
        _git(repo, "checkout", "-q", "--detach", base)
        jobs = {name: body for name, body in workflow["jobs"].items() if name != job}
        head = _put(repo, {lock: yaml.safe_dump({**workflow, "jobs": jobs})}, f"drop {job}")
        assert gate_protected._frozen_problems(repo, base, base, head) == [refusal], job


def test_the_repository_registry_leaves_the_delivery_config_unfrozen() -> None:
    assert "delivery.yaml" not in json.loads((_ROOT / gate_protected.FROZEN).read_text())


def test_a_head_editing_the_delivery_config_under_the_repository_registry_grades_green(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, {"test.yml": _workflow()}, {}, "base")
    registry = (_ROOT / gate_protected.FROZEN).read_text()
    _put(repo, {"delivery.yaml": "lab:\n  authoritative: []\n", gate_protected.FROZEN: registry}, "freeze")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _put(repo, {"delivery.yaml": "lab:\n  authoritative: [lint]\n"}, "flip lint")
    code, out = _frozen_grade(repo, head, capsys)
    assert (code, out.count("::error::")) == (0, 0), out


def test_the_accepted_steps_renderings_are_built_once_per_combination() -> None:
    from scripts import ci_reuse

    gate_protected._accepted_steps_renderings.cache_clear()
    calls = {"n": 0}
    original = ci_reuse.gate_steps

    def counting(
        selected: bool = False,
        queue_tier: bool = False,
        promotion: bool = False,
        consolidated: bool = False,
        summary: bool = False,
        docs: bool = False,
        watcher_loss: bool = False,
    ) -> list[dict[str, object]]:
        calls["n"] += 1
        return original(
            selected=selected,
            queue_tier=queue_tier,
            promotion=promotion,
            consolidated=consolidated,
            summary=summary,
            docs=docs,
            watcher_loss=watcher_loss,
        )

    ci_reuse.gate_steps = counting
    try:
        base, head = _aggregators()
        head["jobs"]["gate-required"]["steps"] = [{"run": "echo not a recognised rendering"}]
        _grade({"test.yml": head}, base={"test.yml": base})
        first = calls["n"]
        assert first > 0
        _grade({"test.yml": head}, base={"test.yml": base})
        assert calls["n"] == first
    finally:
        ci_reuse.gate_steps = original
