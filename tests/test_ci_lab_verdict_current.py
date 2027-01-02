"""Tests for the lab grades the gate reads when it sums up: the current step, then the real summing script."""

import copy
import json
import os
import runpy
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_frozen, ci_gate_queue, ci_runner_trust, ci_wiring
from scripts import ci_lab_verdict as verdict
from scripts.dep_manifest import _git
from tests.ci_lab.gate_required_cases import load, materialize
from tests.helpers.dead_jobs import with_dead_jobs
from tests.helpers.workflow_yaml import texts_parsed_once as texts_parsed_once

pytestmark = pytest.mark.usefixtures("texts_parsed_once")
ROOT = Path(__file__).resolve().parents[1]
ANNOUNCED = "4f007b194dde555091e7eed8a7de7b35c134736b"
GATES = ("lint", "test-count", "type-gate")
HEAD = "a" * 40
APP = "lab-app"
SHELL = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")


def announced_grader() -> dict[str, Any]:
    """Return the names of the announced protected grader that admits the late read on a gate run."""
    return runpy.run_path(str(ROOT / ci_frozen.CANDIDATES / ANNOUNCED))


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


def quick_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Make each sleep of the reader move its clock at once; return the seconds of every sleep."""
    slept: list[float] = []
    monkeypatch.setattr(verdict.time, "monotonic", lambda: 100.0 + sum(slept))
    monkeypatch.setattr(verdict.time, "sleep", slept.append)
    return slept


@pytest.mark.feature("lab-late-read-outlasts-a-fault")
@pytest.mark.parametrize(
    "fault",
    [
        subprocess.CalledProcessError(1, ["gh"], stderr="gh: API rate limit exceeded (HTTP 403)"),
        subprocess.CalledProcessError(1, ["gh"], stderr="gh: Bad Gateway (HTTP 502)"),
        subprocess.CalledProcessError(1, ["gh"], stderr="error connecting to api.github.com"),
        subprocess.TimeoutExpired(["gh"], 30),
    ],
    ids=["rate limit", "server", "network", "timeout"],
)
@pytest.mark.parametrize(("conclusion", "code"), [("success", 0), ("failure", 1)])
def test_a_read_github_did_not_answer_is_repeated_and_the_grade_then_read_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Exception, conclusion: str, code: int
) -> None:
    event, needs, flags = gate_needs("success")
    faults = [fault, fault]

    def fetch(name: str) -> list[dict[str, Any]]:
        if faults:
            raise faults.pop()
        return check(name.removeprefix("lab/"), conclusion, "b" * 40)

    def fetcher(repo: str, sha: str) -> verdict.Fetch:
        return fetch

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    slept = quick_clock(monkeypatch)
    output = tmp_path / "output"
    environ = {"GITHUB_OUTPUT": str(output), "NEEDS": json.dumps(needs)}
    assert verdict.main(["current", str(ROOT), "org/repo", HEAD, APP], environ) == 0
    assert slept == [10.0, 10.0]
    assert summed(event, output.read_text().removeprefix("needs=").strip(), flags) == code


@pytest.mark.feature("lab-late-read-outlasts-a-fault")
@pytest.mark.parametrize(
    ("stderr", "slept"), [("gh: Not Found (HTTP 404)", []), ("gh: Bad Gateway (HTTP 502)", [10.0] * 6)]
)
def test_a_refused_read_fails_at_once_and_a_lasting_fault_after_a_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str, slept: list[float]
) -> None:
    _, needs, _ = gate_needs("success")

    def fetch(name: str) -> list[dict[str, Any]]:
        raise subprocess.CalledProcessError(1, ["gh", "api", name], stderr=stderr)

    def fetcher(repo: str, sha: str) -> verdict.Fetch:
        return fetch

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    waited = quick_clock(monkeypatch)
    environ = {"GITHUB_OUTPUT": str(tmp_path / "output"), "NEEDS": json.dumps(needs)}
    with pytest.raises(subprocess.CalledProcessError):
        verdict.main(["current", str(ROOT), "org/repo", HEAD, APP], environ)
    assert waited == slept
    assert not (tmp_path / "output").exists()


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


@pytest.mark.feature("lab-grade-replaces-only-a-skipped-check")
@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("ran", ["failure", "cancelled"])
def test_a_green_lab_grade_never_replaces_a_red_github_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: str, ran: str
) -> None:
    event, needs, flags = gate_needs("success")
    assert summed(event, json.dumps(needs), flags) == 0
    needs[gate]["result"] = ran
    current, _ = read_again(tmp_path, monkeypatch, needs, "success")
    assert summed(event, current, flags) == 1


@pytest.mark.feature("lab-grade-replaces-only-a-skipped-check")
@pytest.mark.parametrize(("state", "code"), [("success", 0), ("failure", 1), ("missing", 1)])
def test_a_lab_grade_still_decides_beside_a_green_github_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, code: int
) -> None:
    event, needs, flags = gate_needs("success")
    needs["lint"]["result"] = "success"
    current, _ = read_again(tmp_path, monkeypatch, needs, state)
    assert summed(event, current, flags) == code


@pytest.mark.feature("lab-grade-replaces-only-a-skipped-check")
def test_gate_required_reads_the_lab_grades_through_the_reviewed_steps() -> None:
    from scripts import gate_protected

    steps = ci_wiring.load(ROOT)["test.yml"]["jobs"]["gate-required"]["steps"]
    [aggregate] = getattr(gate_protected, "_without_lab_refresh")(steps)
    assert len(steps) == 6
    assert aggregate["name"] == "Require every gate to succeed"


@pytest.mark.feature("lab-grade-replaces-only-a-skipped-check")
def test_the_fresh_session_check_fails_once_a_green_lab_grade_replaces_a_red_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import lab_grade_skipped_only
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["lab-grade-skipped-only"] is lab_grade_skipped_only.kept
    assert lab_grade_skipped_only.kept() is True
    monkeypatch.setattr(verdict, "PASSED", (*verdict.PASSED, "failure"))
    assert lab_grade_skipped_only.kept() is False


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_late_read_refuses_an_unnamed_app(tmp_path: Path) -> None:
    _, needs, _ = gate_needs("failure")
    environ = {"GITHUB_OUTPUT": str(tmp_path / "output"), "NEEDS": json.dumps(needs)}
    with pytest.raises(ValueError, match="^no lab App is named; set AGENTIHOOKS_LAB_APP to the lab App slug$"):
        verdict.main(["current", str(ROOT), "org/repo", HEAD, ""], environ)
    assert not (tmp_path / "output").exists()


def late_read_forms(grader: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Return the workflows with no late read, the same with it before the summing step, and that job's steps."""
    base = ci_wiring.load(ROOT)
    getattr(ci_gate_queue, "_unreserved")(base["test.yml"]["jobs"])
    base, _ = with_dead_jobs(base, {})
    job = base["test.yml"]["jobs"]["gate-required"]
    [aggregate] = [step for step in job["steps"] if step.get("name") == "Require every gate to succeed"]
    aggregate["env"]["NEEDS"] = "${{ toJSON(needs) }}"
    job["steps"] = [aggregate]
    head = copy.deepcopy(base)
    job = head["test.yml"]["jobs"]["gate-required"]
    [aggregate] = job["steps"]
    aggregate["env"]["NEEDS"] = "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"
    job["steps"] = [*grader["_lab_refresh_steps"](), aggregate]
    return base, head, job["steps"]


def protected_problems(grader: dict[str, Any], base: dict[str, Any], head: dict[str, Any]) -> list[str]:
    """Return what the announced grader refuses in the head's workflows."""
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    return grader["grade"](base, config, head, config, actors)


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_gate_reads_the_lab_grades_again_before_it_sums_up() -> None:
    [*late, aggregate] = ci_wiring.load(ROOT)["test.yml"]["jobs"]["gate-required"]["steps"]
    assert late == announced_grader()["_lab_refresh_steps"]()
    assert aggregate["name"] == "Require every gate to succeed"
    assert aggregate["env"]["NEEDS"] == "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_announced_grader_admits_the_late_read_on_a_gate_run() -> None:
    grader = announced_grader()
    base, head, steps = late_read_forms(grader)
    assert protected_problems(grader, base, head) == []
    assert protected_problems(grader, head, head) == []
    assert steps[4]["run"] == 'python -m scripts.ci_lab_verdict current . "$GITHUB_REPOSITORY" "$HEAD" "$LAB_APP"'
    lab = base["test.yml"]["jobs"]["lab-verdict"]
    assert steps[0]["with"] == lab["steps"][0]["with"]
    assert steps[4]["env"]["HEAD"] == next(step for step in lab["steps"] if step.get("id") == "verdict")["env"]["HEAD"]
    assert all(lab["if"] in step["if"] for step in steps[:-1])


@pytest.mark.feature("lab-gate-reads-late-grades")
@pytest.mark.parametrize(
    ("step", "field", "value"),
    [
        (0, "with", {"ref": "${{ github.sha }}", "path": "grader", "persist-credentials": False}),
        (3, "with", {"permission-checks": "write"}),
        (4, "if", "${{ always() }}"),
        (4, "env", {"HEAD": "${{ github.ref }}"}),
        (4, "run", 'echo needs={} >> "$GITHUB_OUTPUT"'),
        (5, "env", {"NEEDS": "${{ toJSON(needs) }}"}),
    ],
)
def test_the_announced_grader_refuses_an_altered_late_read(
    step: int, field: str, value: str | dict[str, object]
) -> None:
    grader = announced_grader()
    base, head, steps = late_read_forms(grader)
    steps[step][field] = value if isinstance(value, str) else {**steps[step][field], **value}
    assert protected_problems(grader, base, head)


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_a_rate_limited_late_read_fails_and_names_the_unread_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    event, needs, flags = gate_needs("success")
    output = tmp_path / "output"

    def limited(name: str) -> list[dict[str, Any]]:
        raise subprocess.CalledProcessError(1, ["gh", "api", name], stderr="API rate limit exceeded")

    def fetcher(repo: str, sha: str) -> verdict.Fetch:
        return limited

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    slept = quick_clock(monkeypatch)
    environ = {"GITHUB_OUTPUT": str(output), "NEEDS": json.dumps(needs)}
    assert verdict.main(["current", str(ROOT), "org/repo", HEAD, APP], environ) == 0
    assert slept == [10.0] * 6
    assert summed(event, output.read_text().removeprefix("needs=").strip(), flags) == 1
    assert capsys.readouterr().out.splitlines()[1:] == [
        f"::error::The GitHub API rate limit kept lab/{gate} unread, so its gate counts as failed." for gate in GATES
    ]


@pytest.mark.feature("lab-gate-reads-late-grades")
def test_the_late_read_refuses_an_extra_argument() -> None:
    _, needs, _ = gate_needs("failure")
    with pytest.raises(ValueError, match="too many values to unpack"):
        verdict.main(["current", str(ROOT), "{}", "org/repo", HEAD, APP], {"NEEDS": json.dumps(needs)})
