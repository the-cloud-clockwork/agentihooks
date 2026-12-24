"""Tests for the lab grades the gate reads when it sums up: the current step, then the real summing script."""

import copy
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from scripts import ci_frozen, ci_runner_trust, ci_wiring
from scripts import ci_lab_verdict as verdict
from scripts.dep_manifest import _git
from tests.ci_lab.gate_required_cases import load, materialize

ROOT = Path(__file__).resolve().parents[1]
ANNOUNCED = "ee748418d833764c1940a5c64db3025422ccf212"
GATES = ("lint", "test-count", "type-gate")
HEAD = "a" * 40
APP = "lab-app"
SHELL = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")


def announced_grader() -> ModuleType:
    """Return the announced protected grader that admits the late read on a gate run."""
    path = ROOT / ci_frozen.CANDIDATES / ANNOUNCED
    module = ModuleType("announced_grader")
    exec(compile(path.read_text(), str(path), "exec"), module.__dict__)
    return module


def grader_checkout(root: Path) -> str:
    """Make root the gate's grader checkout and return its revision."""
    root.mkdir()
    (root / "delivery.yaml").write_text((ROOT / "delivery.yaml").read_text())
    (root / ".github").symlink_to(ROOT / ".github")
    _git(root, "init", "-q")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    return _git(root, "rev-parse", "HEAD").strip()


def check(gate: str, state: str, base: str) -> list[dict[str, Any]]:
    """Return the lab's check runs of one gate in the named state."""
    if state == "missing":
        return []
    against = "c" * 40 if state == "another-base" else base
    return [
        {
            "id": 1,
            "status": "in_progress" if state == "pending" else "completed",
            "conclusion": {"pending": None, "failure": "failure", "neutral": "neutral"}.get(state, "success"),
            "app": {"slug": "another-app" if state == "another-app" else APP},
            "output": {"summary": f"3 units of {gate} on {HEAD} against {against}"},
        }
    ]


def gate_needs(captured: str) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Return a dispatched gate run whose only open question is the lab grades captured when the wait ended."""
    fixture = load()
    case = next(case for case in fixture["cases"] if case["name"] == "dispatch with lint")
    event, needs, flags = materialize(fixture, case)
    needs = copy.deepcopy(needs)
    for gate in GATES:
        needs[gate]["result"] = "skipped"
    outputs = {"authoritative": json.dumps(dict.fromkeys(GATES, True)), **{f"lab_{gate}": captured for gate in GATES}}
    needs["lab-verdict"] = {"result": "success", "outputs": outputs}
    return event, needs, flags


def summed(event: str, needs: str, flags: dict[str, str]) -> int:
    """Run the workflow's summing script on the needs and return its exit code."""
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["gate-required"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == "Require every gate to succeed")
    environ = {"PATH": os.environ["PATH"], "NEEDS": needs, "EVENT": event}
    environ |= {name.upper(): flags[name] for name in ("mutation", "inline", "kind", "reused")}
    return subprocess.run([*SHELL, script], env=environ, capture_output=True, text=True).returncode


def read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, needs: dict[str, Any], state: str
) -> tuple[str, list[str]]:
    """Run the current step while the lab's checks are in the state; return the needs it publishes and the checks it
    asked for."""
    grader = tmp_path / "grader"
    base = grader_checkout(grader)
    output = tmp_path / "output"
    asked: list[str] = []

    def fetcher(repo: str, sha: str) -> verdict.Fetch:
        assert (repo, sha) == ("org/repo", HEAD)

        def fetch(name: str) -> list[dict[str, Any]]:
            asked.append(name)
            return check(name.removeprefix("lab/"), state, base)

        return fetch

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict.time, "sleep", lambda seconds: pytest.fail(f"waited {seconds} seconds"))
    environ = {"GITHUB_OUTPUT": str(output), "GITHUB_EVENT_NAME": "workflow_dispatch", "NEEDS": json.dumps(needs)}
    assert verdict.main(["current", str(grader), "org/repo", HEAD, APP], environ) == 0
    key, value = output.read_text().removesuffix("\n").split("=", 1)
    assert key == "needs"
    return value, asked


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_a_grade_that_turns_green_after_the_wait_is_read_as_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event, needs, flags = gate_needs("failure")
    assert summed(event, json.dumps(needs), flags) == 1
    current, asked = read_again(tmp_path, monkeypatch, needs, "success")
    assert summed(event, current, flags) == 0
    assert asked == [f"lab/{gate}" for gate in GATES]


@pytest.mark.feature("lab-gate-reads-late-grades")
@pytest.mark.parametrize("state", ["failure", "neutral", "missing", "pending", "another-app", "another-base"])
def test_a_grade_that_is_not_green_when_the_gate_sums_up_is_read_as_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    event, needs, flags = gate_needs("success")
    assert summed(event, json.dumps(needs), flags) == 0
    current, _ = read_again(tmp_path, monkeypatch, needs, state)
    assert summed(event, current, flags) == 1


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_late_read_changes_only_the_lab_grades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event, needs, flags = gate_needs("failure")
    needs["docs"]["result"] = "failure"
    current, _ = read_again(tmp_path, monkeypatch, needs, "success")
    expected = copy.deepcopy(needs)
    expected["lab-verdict"]["outputs"] |= {f"lab_{gate}": "success" for gate in GATES}
    assert json.loads(current) == expected
    assert summed(event, current, flags) == 1


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_late_read_refuses_an_unnamed_app(tmp_path: Path) -> None:
    _, needs, _ = gate_needs("failure")
    environ = {"GITHUB_OUTPUT": str(tmp_path / "output"), "NEEDS": json.dumps(needs)}
    with pytest.raises(ValueError, match="^no lab App is named; set AGENTIHOOKS_LAB_APP to the lab App slug$"):
        verdict.main(["current", str(ROOT), "org/repo", HEAD, ""], environ)
    assert not (tmp_path / "output").exists()


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_announced_grader_admits_the_late_read_on_a_gate_run_and_no_other_form() -> None:
    grader = announced_grader()
    base = ci_wiring.load(ROOT)
    head = copy.deepcopy(base)
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    job = head["test.yml"]["jobs"]["gate-required"]
    [aggregate] = [step for step in job["steps"] if step.get("name") == "Require every gate to succeed"]
    aggregate["env"]["NEEDS"] = "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"
    job["steps"] = [*grader._lab_refresh_steps(), aggregate]
    assert grader.grade(base, config, head, config, actors) == []
    assert grader.grade(head, config, head, config, actors) == []
    read = job["steps"][4]
    assert read["run"] == 'python -m scripts.ci_lab_verdict current . "$GITHUB_REPOSITORY" "$HEAD" "$LAB_APP"'
    lab = base["test.yml"]["jobs"]["lab-verdict"]
    assert job["steps"][0]["with"] == lab["steps"][0]["with"]
    assert read["env"]["HEAD"] == next(step for step in lab["steps"] if step.get("id") == "verdict")["env"]["HEAD"]
    assert all(lab["if"] in step["if"] for step in job["steps"][:-1])
    read["env"] = {**read["env"], "HEAD": "${{ github.ref }}"}
    assert grader.grade(base, config, head, config, actors)
