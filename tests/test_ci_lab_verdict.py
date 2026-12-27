"""Tests for the lab-verdict job: base controlled authority, the lab off switch and the lab App verdict poll."""

import json
import runpy
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_lab_verdict as verdict
from scripts import ci_reuse
from scripts.dep_manifest import _git

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {"on": "push", "jobs": {"lint": {}, "type-gate": {}, "unit": {}}}
LAB = "agenticore-app"


def tree(root: Path, authoritative: list[str], prefix: str = "lab", queue: list[str] | None = None) -> Path:
    """Write a repository tree holding one workflow and a delivery.yaml naming the authoritative gates, and the
    queue gates when given."""
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/test.yml").write_text(yaml.safe_dump(WORKFLOW))
    lab: dict[str, Any] = {
        "authoritative": authoritative,
        "mutation": {"run_on": "every_push", "mutants_per_changed_line": "all", "arid": []},
        "check_prefix": prefix,
    }
    if queue is not None:
        lab["queue"] = {"authoritative": queue}
    (root / "delivery.yaml").write_text(yaml.safe_dump({"lab": lab}))
    return root


def run(run_id: int, status: str, result: str | None = None, app: str = LAB) -> dict[str, Any]:
    """Return one check run as the GitHub API lists it."""
    return {"id": run_id, "status": status, "conclusion": result, "app": {"slug": app}}


class Clock:
    """A fake monotonic clock that advances only when the poll sleeps."""

    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def scripted(answers: dict[str, list[list[dict[str, Any]]]]) -> tuple[Callable[[str], list[dict[str, Any]]], list[str]]:
    """Return a fetch that answers each check name with its next scripted listing, and the names it was asked."""
    asked: list[str] = []

    def fetch(check: str) -> list[dict[str, Any]]:
        asked.append(check)
        listings = answers[check]
        return listings.pop(0) if len(listings) > 1 else listings[0]

    return fetch, asked


def test_head_cannot_widen_authority(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", [])
    tree(tmp_path / "head", ["lint", "unit"])
    assert verdict.authority(grader, "pull_request", {}) == {"authoritative": "{}"}


def test_authority_publishes_the_base_gates_as_an_object(tmp_path: Path) -> None:
    grader = tree(tmp_path, ["unit", "lint"])
    assert verdict.authority(grader, "pull_request", {}) == {"authoritative": '{"lint": true, "unit": true}'}


def test_lab_off_keeps_every_actions_gate(tmp_path: Path) -> None:
    grader = tree(tmp_path, ["lint"])
    assert verdict.authority(grader, "pull_request", {"AGENTIHOOKS_LAB_OFF": "true"}) == {"authoritative": "{}"}


@pytest.mark.feature("lab-off-switch-names-gates")
@pytest.mark.parametrize(
    ("value", "authoritative"),
    [("", '{"lint": true, "unit": true}'), ("false", '{"lint": true, "unit": true}'), ("unit", '{"lint": true}')]
    + [(value, "{}") for value in ("1", "TRUE", "units")],
)
def test_the_off_switch_leaves_the_lab_only_the_gates_it_does_not_name(
    tmp_path: Path, value: str, authoritative: str
) -> None:
    grader = tree(tmp_path, ["lint", "unit"], queue=["lint", "unit"])
    for event in ("pull_request", "workflow_dispatch", "merge_group"):
        found = verdict.authority(grader, event, {"AGENTIHOOKS_LAB_OFF": value})
        assert found == {"authoritative": authoritative}


@pytest.mark.parametrize("event", ["push", "pull_request_target", ""])
def test_authority_is_published_only_on_pull_requests_merge_groups_and_the_gate(tmp_path: Path, event: str) -> None:
    assert verdict.authority(tree(tmp_path, ["lint"], queue=["unit"]), event, {}) == {}


@pytest.mark.feature("lab-verdict-joins-the-gate")
def test_the_gate_run_of_dev_reads_the_pull_request_gates_and_none_while_the_lab_is_off(tmp_path: Path) -> None:
    grader = tree(tmp_path, ["lint"], queue=["unit"])
    assert verdict.authority(grader, "workflow_dispatch", {}) == {"authoritative": '{"lint": true}'}
    assert verdict.authority(grader, "workflow_dispatch", {"AGENTIHOOKS_LAB_OFF": "true"}) == {"authoritative": "{}"}


@pytest.mark.feature("lab-decides-only-the-commit-the-gate-run-is-on")
@pytest.mark.parametrize(
    ("inputs", "authoritative"),
    [
        (None, '{"lint": true}'),
        ({"base": "b" * 40}, '{"lint": true}'),
        ({"head": ""}, '{"lint": true}'),
        ({"head": "a" * 40}, '{"lint": true}'),
        ({"head": "c" * 40}, '{"lint": true}'),
        ({"head": "c" * 39}, "{}"),
        ({"head": "A" * 40}, "{}"),
        ({"head": " "}, "{}"),
    ],
)
def test_the_lab_decides_the_gates_of_a_named_commit_and_none_for_a_name_that_is_no_full_commit(
    tmp_path: Path, inputs: dict[str, str] | None, authoritative: str
) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"inputs": inputs}))
    environ = {"GITHUB_EVENT_PATH": str(event), "GITHUB_SHA": "a" * 40}
    grader = tree(tmp_path, ["lint"])
    assert verdict.authority(grader, "workflow_dispatch", environ) == {"authoritative": authoritative}
    assert verdict.authority(grader, "pull_request", environ) == {"authoritative": '{"lint": true}'}


def test_merge_group_authority_publishes_the_base_queue_gates(tmp_path: Path) -> None:
    grader = tree(tmp_path, ["lint"], queue=["unit", "type-gate"])
    assert verdict.authority(grader, "merge_group", {}) == {"authoritative": '{"type-gate": true, "unit": true}'}
    assert verdict.authority(grader, "pull_request", {}) == {"authoritative": '{"lint": true}'}


def test_merge_group_authority_is_empty_without_queue_gates(tmp_path: Path) -> None:
    assert verdict.authority(tree(tmp_path, ["lint"]), "merge_group", {}) == {"authoritative": "{}"}


def test_head_cannot_widen_queue_authority(tmp_path: Path) -> None:
    grader = tree(tmp_path / "grader", [], queue=[])
    tree(tmp_path / "head", [], queue=["unit"])
    assert verdict.authority(grader, "merge_group", {}) == {"authoritative": "{}"}


def test_lab_off_keeps_every_actions_queue_gate(tmp_path: Path) -> None:
    grader = tree(tmp_path, [], queue=["unit"])
    assert verdict.authority(grader, "merge_group", {"AGENTIHOOKS_LAB_OFF": "true"}) == {"authoritative": "{}"}


def test_absent_runs_have_no_verdict() -> None:
    assert verdict.conclusion([], LAB) is None


def test_pending_run_has_no_verdict() -> None:
    assert verdict.conclusion([run(1, "in_progress")], LAB) is None


@pytest.mark.parametrize(
    ("result", "expected"),
    [("success", "success"), ("skipped", "skipped"), ("failure", "failure"), ("neutral", "failure"), (None, "failure")],
)
def test_only_success_and_skipped_pass_through(result: str | None, expected: str) -> None:
    assert verdict.conclusion([run(1, "completed", result)], LAB) == expected


def test_newest_trusted_run_decides() -> None:
    runs = [run(7, "completed", "failure"), run(9, "completed", "success"), run(8, "completed", "failure")]
    assert verdict.conclusion(runs, LAB) == "success"
    assert verdict.conclusion([run(9, "in_progress"), run(8, "completed", "success")], LAB) is None


def test_named_app_is_the_only_trusted_one() -> None:
    runs = [run(5, "completed", "failure", LAB), run(6, "completed", "success", "other-app")]
    assert verdict.conclusion(runs, LAB) == "failure"
    assert verdict.conclusion(runs, "other-app") == "success"
    assert verdict.conclusion(runs, "") is None


@pytest.mark.feature("lab-lost-unit-leaves-gate-neutral")
def test_a_check_whose_newest_trusted_run_completed_neutral_is_named_as_lost() -> None:
    listings = {
        "lab/lint": [run(1, "completed", "failure"), run(2, "completed", "neutral")],
        "lab/type-gate": [run(3, "completed", "success")],
        "lab/test-count": [run(4, "completed", "neutral"), run(5, "in_progress")],
        "lab/docs": [run(6, "completed", "neutral", app="another-app")],
        "lab/semgrep": [],
    }
    assert verdict.lost(listings, LAB) == ["lab/lint"]


@pytest.mark.feature("lab-lost-unit-leaves-gate-neutral")
def test_main_verdict_fails_a_gate_the_lab_lost_a_unit_of_and_names_the_rerequest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    grader = tree(tmp_path / "grader", ["lint", "type-gate"])
    output = tmp_path / "output"
    listings = {
        "lab/lint": [run(1, "completed", "neutral")],
        "lab/test-count": [run(3, "completed", "neutral")],
        "lab/type-gate": [run(2, "completed", "success")],
    }

    def fetcher(repo: str, sha: str) -> Callable[[str], list[dict[str, Any]]]:
        return lambda check: listings[check]

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict, "WAIT_S", 0.0)
    authoritative = '{"lint": true, "test-count": true, "type-gate": true}'
    args = ["verdict", str(grader), authoritative, "org/repo", "abc", LAB]

    assert verdict.main(args, {"GITHUB_OUTPUT": str(output)}) == 0

    published = "lab_lint=failure\nlab_test-count=failure\nlab_type-gate=success\n"
    assert output.read_text() == published
    assert capsys.readouterr().out == published + (
        "::error::The lab lost a unit of lab/lint and posted no verdict: "
        "run agentihooks ci lab rerequest on the lab/lint check run url to grade it again.\n"
        "::error::The lab lost a unit of lab/test-count and posted no verdict: "
        "run agentihooks ci lab rerequest on the lab/test-count check run url to grade it again.\n"
    )


@pytest.mark.feature("lab-missing-verdict-is-named")
@pytest.mark.parametrize("step", ["verdict", "current"])
def test_a_verdict_that_never_came_is_missing_and_named_in_one_error_line_for_each_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], step: str
) -> None:
    grader = tree(tmp_path / "grader", ["lint", "test-count", "type-gate"])
    listings = {
        "lab/lint": [],
        "lab/test-count": [run(1, "in_progress")],
        "lab/type-gate": [run(2, "completed", "failure")],
    }

    def fetcher(repo: str, sha: str) -> Callable[[str], list[dict[str, Any]]]:
        return lambda check: listings[check]

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict, "WAIT_S", 0.0)
    output = tmp_path / "output"
    authoritative = '{"lint": true, "test-count": true, "type-gate": true}'
    needs = {"lab-verdict": {"outputs": {"authoritative": authoritative}}}
    given = [authoritative] if step == "verdict" else []
    environ = {"GITHUB_OUTPUT": str(output), "NEEDS": json.dumps(needs)}

    assert verdict.main([step, str(grader), *given, "org/repo", "abc", LAB], environ) == 0

    published = output.read_text()
    grades = {"lab_lint": "missing", "lab_test-count": "missing", "lab_type-gate": "failure"}
    if step == "verdict":
        assert published == "".join(f"{name}={grade}\n" for name, grade in grades.items())
    else:
        found = json.loads(published.removeprefix("needs="))["lab-verdict"]["outputs"]
        assert found == {"authoritative": authoritative, **grades}
    assert capsys.readouterr().out.removeprefix(published).splitlines() == [
        "::error::The verdict of lab/lint never came: the lab posted no such check for this commit and base, "
        "so nothing is known about the code.",
        "::error::The verdict of lab/test-count never came: the lab had not finished the check when the wait ended.",
    ]


@pytest.mark.feature("lab-verdict-poll-minute")
def test_pending_then_success_polls_until_complete() -> None:
    clock = Clock()
    fetch, asked = scripted(
        {"lab/lint": [[run(1, "queued")], [run(1, "in_progress")], [run(1, "completed", "success")]]}
    )
    assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 240, clock, clock.sleep) == {"lint": "success"}
    assert asked == ["lab/lint"] * 3
    assert clock.slept == [60.0, 60.0]


def test_failure_is_published() -> None:
    clock = Clock()
    fetch, _ = scripted({"lab/lint": [[run(1, "completed", "failure")]]})
    assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 60, clock, clock.sleep) == {"lint": "failure"}
    assert clock.slept == []


def test_runs_from_other_apps_never_satisfy_the_poll() -> None:
    clock = Clock()
    fetch, asked = scripted({"lab/lint": [[run(1, "completed", "success", "other-app")]]})
    assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 15, clock, clock.sleep) == {"lint": "missing"}
    assert len(asked) == 2


@pytest.mark.parametrize("extra", [[], ["{}", "org/repo", "abc", LAB]])
def test_unknown_step_is_refused(tmp_path: Path, extra: list[str]) -> None:
    args = ["grade", str(tree(tmp_path, ["lint"])), "pull_request", *extra]
    with pytest.raises(ValueError, match="^unknown step 'grade'; expected authority, verdict or current$"):
        verdict.main(args, {"GITHUB_OUTPUT": str(tmp_path / "out")})


def test_verdict_refuses_an_unnamed_app_before_polling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verdict, "fetcher", lambda repo, sha: pytest.fail("polled"))
    args = ["verdict", str(tree(tmp_path, ["lint"])), '{"lint": true}', "org/repo", "abc", ""]
    with pytest.raises(ValueError, match="^no lab App is named; set AGENTIHOOKS_LAB_APP to the lab App slug$"):
        verdict.main(args, {"GITHUB_OUTPUT": str(tmp_path / "out")})
    assert not (tmp_path / "out").exists()


@pytest.mark.feature("lab-verdict-poll-minute")
def test_an_absent_verdict_is_missing_at_the_deadline() -> None:
    clock = Clock()
    fetch, asked = scripted({"lab/lint": [[]]})
    assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 120, clock, clock.sleep) == {"lint": "missing"}
    assert clock.slept == [60.0, 60.0]
    assert len(asked) == 3


@pytest.mark.feature("lab-verdict-poll-minute")
def test_a_pending_verdict_is_missing_at_the_deadline() -> None:
    clock = Clock()
    fetch, _ = scripted({"lab/lint": [[run(1, "in_progress")]]})
    assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 80, clock, clock.sleep) == {"lint": "missing"}
    assert clock.slept == [60.0, 60.0]


def test_completed_gates_are_not_asked_again() -> None:
    clock = Clock()
    fetch, asked = scripted(
        {"lab/lint": [[run(1, "completed", "success")]], "lab/unit": [[], [run(2, "completed", "failure")]]}
    )
    checks = {"lint": "lab/lint", "unit": "lab/unit"}
    assert verdict.verdicts(checks, fetch, LAB, 60, clock, clock.sleep) == {"lint": "success", "unit": "failure"}
    assert asked == ["lab/lint", "lab/unit", "lab/unit"]


def test_no_gates_needs_no_poll() -> None:
    clock = Clock()
    fetch, asked = scripted({})
    assert verdict.verdicts({}, fetch, LAB, 60, clock, clock.sleep) == {}
    assert asked == []
    assert clock.slept == []


def test_fetch_reads_latest_runs_through_the_rate_limited_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], float, bool]] = []

    def gh_api(args: list[str], *, timeout: float, text: bool = False) -> subprocess.CompletedProcess:
        calls.append((args, timeout, text))
        return subprocess.CompletedProcess(args, 0, json.dumps({"total_count": 1, "check_runs": [run(3, "queued")]}))

    monkeypatch.setattr(verdict, "gh_api", gh_api)
    assert verdict.fetcher("org/repo", "abc")("lab/type gate&x") == [run(3, "queued")]
    assert calls == [
        (
            ["repos/org/repo/commits/abc/check-runs?check_name=lab/type%20gate%26x&filter=latest&per_page=100"],
            30.0,
            True,
        )
    ]


def test_lab_outputs_publish_every_authoritative_gate(tmp_path: Path) -> None:
    grader = tree(tmp_path, ["lint"], prefix="grade")
    fetch, asked = scripted(
        {
            "grade/lint": [[run(1, "completed", "success")]],
            "grade/unit": [[run(3, "completed", "cancelled")]],
            "grade/type-gate": [[run(2, "completed", "skipped")]],
        }
    )
    authoritative = '{"unit": true, "lint": true, "type-gate": true, "docs": false}'
    outputs = verdict.lab_outputs(grader, authoritative, fetch, LAB, 0)
    assert outputs == {"lab_lint": "success", "lab_type-gate": "skipped", "lab_unit": "failure"}
    assert asked == ["grade/lint", "grade/type-gate", "grade/unit"]


@pytest.mark.parametrize("authoritative", ["", "{}"])
def test_lab_outputs_publish_nothing_without_authority(tmp_path: Path, authoritative: str) -> None:
    fetch, asked = scripted({})
    assert verdict.lab_outputs(tree(tmp_path, []), authoritative, fetch, LAB, 60) == {}
    assert asked == []


def test_main_authority_writes_the_step_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    grader = tree(tmp_path / "grader", ["lint"])
    output = tmp_path / "output"
    output.write_text("before=1\n")
    environ = {"GITHUB_OUTPUT": str(output)}
    args = ["authority", str(grader), "pull_request"]
    assert verdict.main(args, environ) == 0
    assert output.read_text() == 'before=1\nauthoritative={"lint": true}\n'
    assert capsys.readouterr().out == 'authoritative={"lint": true}\n'


def test_main_authority_honours_lab_off(tmp_path: Path) -> None:
    output = tmp_path / "output"
    environ = {"GITHUB_OUTPUT": str(output), "AGENTIHOOKS_LAB_OFF": "true"}
    args = ["authority", str(tree(tmp_path / "grader", ["lint"])), "pull_request"]
    assert verdict.main(args, environ) == 0
    assert output.read_text() == "authoritative={}\n"


def test_publish_writes_one_line_per_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "output"
    verdict.publish({"lab_lint": "success", "lab_unit": "failure"}, {"GITHUB_OUTPUT": str(output)})
    assert output.read_text() == "lab_lint=success\nlab_unit=failure\n"
    assert capsys.readouterr().out == "lab_lint=success\nlab_unit=failure\n"


def test_main_verdict_polls_the_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    grader = tree(tmp_path / "grader", ["lint"])
    output = tmp_path / "output"
    seen: list[tuple[str, str]] = []
    waits: list[tuple[str, float]] = []

    def fetcher(repo: str, sha: str) -> Callable[[str], list[dict[str, Any]]]:
        seen.append((repo, sha))
        return lambda check: [run(1, "completed", "failure")]

    real = verdict.verdicts

    def recorded(checks: dict[str, str], fetch: Any, app: str, wait: float) -> dict[str, str]:
        waits.append((app, wait))
        clock = Clock()
        return real(checks, fetch, app, wait, clock, clock.sleep)

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict, "verdicts", recorded)
    args = ["verdict", str(grader), '{"lint": true}', "org/repo", "abc", LAB]
    assert verdict.main(args, {"GITHUB_OUTPUT": str(output)}) == 0
    assert output.read_text() == "lab_lint=failure\n"
    assert seen == [("org/repo", "abc")]
    assert waits == [(LAB, 1200.0)]


@pytest.mark.feature("lab-verdict-reader-deadline")
@pytest.mark.parametrize("failed", [False, True])
def test_verdict_reader_preserves_the_prior_deadline_and_api_errors(
    monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    from scripts.ci_budget import rate_limit

    clock = Clock()
    monkeypatch.setattr(rate_limit, "deadline", 5000.0)

    def fetch(check: str) -> list[dict[str, Any]]:
        if failed:
            clock.now += 60
            raise subprocess.CalledProcessError(1, ["gh", "api"], stderr="connection failed")
        return [run(1, "completed", "success")]

    if failed:
        with pytest.raises(subprocess.CalledProcessError, match="returned non-zero exit status"):
            verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 60, clock, clock.sleep)
    else:
        assert verdict.verdicts({"lint": "lab/lint"}, fetch, LAB, 60, clock, clock.sleep) == {"lint": "success"}
    assert rate_limit.deadline == 5000.0


@pytest.mark.feature("lab-verdict-reader-deadline")
def test_main_bounds_rate_limit_wait_and_still_writes_verdicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_budget import rate_limit

    grader = tree(tmp_path / "grader", ["lint", "unit"])
    output = tmp_path / "output"
    clock = Clock()
    real = verdict.verdicts

    def recorded(
        checks: dict[str, str], fetch: Callable[[str], list[dict[str, Any]]], app: str, wait: float
    ) -> dict[str, str]:
        return real(checks, fetch, app, wait, clock, clock.sleep)

    def api(args: list[str], timeout: float, text: bool) -> subprocess.CompletedProcess[str]:
        if "check_name=lab/lint&" in args[0]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"check_runs": [run(1, "completed", "success")]}))
        if clock.now >= 1000:
            raise subprocess.CalledProcessError(1, ["gh", "api", *args], stderr="API rate limit exceeded")
        return subprocess.CompletedProcess(args, 0, json.dumps({"check_runs": []}))

    monkeypatch.setattr(verdict, "verdicts", recorded)
    monkeypatch.setattr(rate_limit, "_run", api)
    monkeypatch.setattr(rate_limit, "reset_wait", lambda: 900.0)
    monkeypatch.setattr(rate_limit, "deadline", None)
    monkeypatch.setattr(rate_limit, "slept", 0.0)
    monkeypatch.setattr(rate_limit.time, "monotonic", clock)
    monkeypatch.setattr(rate_limit.time, "sleep", clock.sleep)
    args = ["verdict", str(grader), '{"lint": true, "unit": true}', "org/repo", "abc", LAB]

    assert verdict.main(args, {"GITHUB_OUTPUT": str(output)}) == 0

    published = "lab_lint=success\nlab_unit=missing\n"
    assert output.read_text() == published
    assert capsys.readouterr().out == f"{published}{verdict.NEVER.format(check='lab/unit')}\n"
    assert clock.slept == [60.0] * 15 + [300.0]
    assert clock.now == 1300.0
    assert rate_limit.deadline is None


def test_module_entry_exits_with_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "output"
    grader = tree(tmp_path / "grader", ["lint"])
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("AGENTIHOOKS_LAB_OFF", raising=False)
    monkeypatch.setattr(sys, "argv", ["scripts.ci_lab_verdict", "authority", str(grader), "push"])
    monkeypatch.delitem(sys.modules, "scripts.ci_lab_verdict", raising=False)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("scripts.ci_lab_verdict", run_name="__main__")
    assert stopped.value.code == 0
    assert output.read_text() == ""


def jobs() -> dict[str, Any]:
    """Return the Tests workflow jobs."""
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def test_the_job_reads_authority_only_from_the_protected_base() -> None:
    job = jobs()["lab-verdict"]
    assert job["if"] == (
        "(github.event_name == 'pull_request' || github.event_name == 'merge_group'"
        " || github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev')"
        " && !(github.ref == 'refs/heads/dev' && github.run_attempt == 1)"
    )
    assert "needs" not in job
    assert job["permissions"] == {"contents": "read"}
    [checkout, *_] = job["steps"]
    assert checkout["with"]["ref"] == (
        "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || inputs.base }}"
    )
    assert checkout["with"]["persist-credentials"] is False
    graded = [step for step in job["steps"] if step.get("id") in ("authority", "verdict")]
    assert [step["id"] for step in graded] == ["authority", "verdict"]
    assert all(step["working-directory"] == "${{ github.workspace }}/" + checkout["with"]["path"] for step in graded)
    assert graded[0]["env"] == {
        "AGENTIHOOKS_LAB_OFF": "${{ vars.AGENTIHOOKS_LAB_OFF }}",
        "EVENT": "${{ github.event_name }}",
    }
    assert 'ci_lab_verdict authority . "$EVENT"\n' in graded[0]["run"]
    assert graded[1]["run"].endswith('verdict . "$AUTHORITATIVE" "$GITHUB_REPOSITORY" "$HEAD" "$LAB_APP"')
    assert graded[1]["env"]["HEAD"] == (
        "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha || github.sha }}"
    )
    token = next(step for step in job["steps"] if step.get("id") == "app-token")
    assert {key for key in token["with"] if key.startswith("permission-")} == {"permission-checks"}
    assert token["with"]["permission-checks"] == "read"
    assert graded[1]["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert token["if"] == graded[1]["if"] == "steps.authority.outputs.authoritative != '{}'"


def test_the_job_publishes_a_result_for_every_declared_lab_gate() -> None:
    outputs = dict(jobs()["lab-verdict"]["outputs"])
    declared = json.loads((ROOT / ".github/gate-wiring.json").read_text())["lab_gates"]
    gates = {entry.removeprefix("lab/") for entry in declared}
    assert outputs.pop("authoritative") == "${{ steps.authority.outputs.authoritative }}"
    assert outputs.pop("lab_unit-selected") == "${{ steps.verdict.outputs['lab_unit-selected'] }}"
    assert outputs == {f"lab_{gate}": f"${{{{ steps.verdict.outputs['lab_{gate}'] }}}}" for gate in gates}


def test_gate_required_grades_the_lab_verdict() -> None:
    gate = jobs()["gate-required"]
    assert "lab-verdict" in gate["needs"]
    assert ci_reuse.GATE_LAB_VERDICT in gate["steps"][-1]["run"]


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    ("event", "against", "expected"),
    [
        ("workflow_dispatch", "grader", "success"),
        ("workflow_dispatch", "c" * 40, "missing"),
        ("workflow_dispatch", "", "missing"),
        ("workflow_dispatch", None, "missing"),
        ("pull_request", "c" * 40, "success"),
    ],
    ids=["same-base", "another-base", "no-base", "no-summary", "pull-request"],
)
def test_a_gate_run_counts_only_a_check_graded_against_its_grader_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str, against: str | None, expected: str
) -> None:
    grader = tree(tmp_path / "grader", ["lint"])
    _git(grader, "init", "-q")
    _git(grader, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(grader, "rev-parse", "HEAD").strip() if against == "grader" else against
    summary = None if base is None else f"14 units of lint on {'a' * 40} against {base}\n\nRun: r"
    output = tmp_path / "output"
    graded = {**run(1, "completed", "success"), "output": {"summary": summary}}

    def fetcher(repo: str, sha: str) -> Callable[[str], list[dict[str, Any]]]:
        return lambda check: [graded]

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict, "WAIT_S", 0.0)
    args = ["verdict", str(grader), '{"lint": true}', "org/repo", "abc", LAB]
    assert verdict.main(args, {"GITHUB_OUTPUT": str(output), "GITHUB_EVENT_NAME": event}) == 0
    assert output.read_text() == f"lab_lint={expected}\n"


@pytest.mark.feature("lab-decides-only-the-commit-the-gate-run-is-on")
@pytest.mark.parametrize("step", ["verdict", "current"])
@pytest.mark.parametrize(
    "case",
    [
        ("workflow_dispatch", "named", True, "named", "success"),
        ("workflow_dispatch", "named", False, "named", "missing"),
        ("workflow_dispatch", "tip", True, "named", "missing"),
        ("pull_request", "tip", True, "tip", "success"),
    ],
    ids=["named-commit", "named-commit-on-another-base", "only-the-tip-is-graded", "no-gate-run"],
)
def test_a_gate_run_that_names_a_commit_counts_only_the_lab_checks_of_that_commit_against_its_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    case: tuple[str, str, bool, str, str],
) -> None:
    event, graded, own_base, read, expected = case
    commits = {"tip": "a" * 40, "named": "c" * 40}
    grader = tree(tmp_path / "grader", ["lint"])
    _git(grader, "init", "-q")
    _git(grader, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(grader, "rev-parse", "HEAD").strip() if own_base else "d" * 40
    summary = f"14 units of lint on {commits[graded]} against {base}"
    check = {**run(1, "completed", "success"), "output": {"summary": summary}}
    asked: list[str] = []

    def fetcher(repo: str, sha: str) -> Callable[[str], list[dict[str, Any]]]:
        asked.append(sha)
        return lambda name: [check] if sha == commits[graded] else []

    monkeypatch.setattr(verdict, "fetcher", fetcher)
    monkeypatch.setattr(verdict, "WAIT_S", 0.0)
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"inputs": {"head": commits["named"]}}))
    output = tmp_path / "output"
    outputs = {"authoritative": '{"lint": true}', "lab_lint": "failure"}
    environ = {
        "GITHUB_OUTPUT": str(output),
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_PATH": str(payload),
        "GITHUB_SHA": commits["tip"],
        "NEEDS": json.dumps({"lab-verdict": {"outputs": outputs}}),
    }
    listed = ['{"lint": true}'] if step == "verdict" else []
    assert verdict.main([step, str(grader), *listed, "org/repo", commits["tip"], LAB], environ) == 0
    assert asked == [commits[read]]
    name, _, value = output.read_text().strip().partition("=")
    found = value if name == "lab_lint" else json.loads(value)["lab-verdict"]["outputs"]["lab_lint"]
    assert found == expected


@pytest.mark.feature("lab-gate-head-grade")
def test_the_gate_run_names_its_base_in_its_title_and_checks_the_grader_out_at_it() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    assert workflow["run-name"].endswith(
        " || github.event_name == 'workflow_dispatch' && inputs.base && "
        "(inputs.head && inputs.head != github.sha && format('Tests of {0} since {1}', inputs.head, inputs.base) || "
        "format('Tests since {0}', inputs.base)) || '' }}"
    )
    steps = workflow["jobs"]["lab-verdict"]["steps"]
    assert steps[0]["with"]["path"] == "grader"
    assert steps[0]["with"]["ref"].endswith("|| inputs.base }}")
    [step] = [step for step in steps if step.get("id") == "verdict"]
    assert step["working-directory"].endswith("/grader")
    assert step["run"].startswith("python -m scripts.ci_lab_verdict verdict . ")
