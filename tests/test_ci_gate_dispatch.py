"""The short run's selection base and the gate's base and start."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
import yaml

from scripts import ci_gate_dispatch as gate

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "o/r"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    made: list[str] = []
    for number in range(4):
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", str(number))
        made.append(_git(tmp_path, "rev-parse", "HEAD"))
    monkeypatch.chdir(tmp_path)
    return made


def _title(head: str) -> str:
    return f"Tests of {head} since {'0' * 40}"


def _answers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runs: list[str] | None = None,
    succeeded: list[str] | None = None,
    green: set[str] | None = None,
    message: str = "",
    tip: str = "",
    gates: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Answer GitHub: the short runs' heads newest first, the heads whose short set passed, main and dev, the gates."""
    asked: list[str] = []
    listed = runs or []

    def api(path: str) -> Any:
        asked.append(path)
        if "/check-suites/" in path:
            return {"check_runs": [{"conclusion": "success"}]}
        if "/check-runs?" in path:
            commit = path.split("/commits/")[1].split("/")[0]
            return {"check_runs": [{"conclusion": "success" if commit in (green or set()) else "failure"}]}
        if path.endswith("&status=success"):
            return {"workflow_runs": [{"head_sha": sha} for sha in succeeded or []]}
        if "/dev-push.yml/" in path:
            return {
                "workflow_runs": [
                    {"head_sha": sha, "run_number": len(listed) - place, "status": "completed"}
                    for place, sha in enumerate(listed)
                ]
            }
        if "/compare/" in path:
            older, newer = path.split("/compare/")[1].split("?")[0].split("...")
            return {"status": "ahead" if gate.contains(newer, older) else "behind"}
        if "/git/trees/" in path:
            return {"tree": [{"path": "README.md", "sha": path}, {"path": ".github", "sha": "same"}]}
        if "/test.yml/" in path:
            return {"workflow_runs": gates or []}
        return {"commit": {"message": message}} if path.endswith("/commits/main") else {"sha": tip}

    monkeypatch.setattr(gate, "_api", api)
    return asked


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_covers_a_push_whose_short_set_was_not_green(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _answers(monkeypatch, runs=commits[::-1], green={commits[1], commits[0]})
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[1]
    assert asked[0] == "repos/o/r/actions/workflows/dev-push.yml/runs?branch=dev&event=push&per_page=100"
    assert sorted(asked[1:]) == sorted(
        f"repos/o/r/commits/{commit}/check-runs?check_name=Short%20set" for commit in commits[:3]
    )


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_finds_a_green_push_older_than_the_newest_runs(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, runs=[commits[3], commits[2]], succeeded=[commits[0]], green={commits[0]})
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[0]


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_reads_the_grades_of_red_pushes_together(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, runs=commits[::-1])
    together = Barrier(3, timeout=10)

    def red(repository: str, commit: str) -> bool:
        together.wait()
        return False

    monkeypatch.setattr(gate, "graded", red)
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[2]


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_skips_the_head_itself_and_commits_outside_its_history(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _answers(monkeypatch, runs=[commits[3], "f" * 40], green={commits[3], "f" * 40})
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[2]
    assert gate.selection_base(REPOSITORY, "0" * 40, commits[3]) == f"{commits[3]}^"
    assert capfd.readouterr().err == ""


@pytest.mark.feature("dev-images-follow-the-short-set")
def test_an_older_push_publishes_no_image_after_a_newer_one_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    newer, own, older = "c" * 40, "b" * 40, "a" * 40
    _answers(monkeypatch, runs=[newer, own, older], green={newer, older})
    assert not gate.publishes(REPOSITORY, own)
    assert gate.publishes(REPOSITORY, newer)
    asked = _answers(monkeypatch, runs=[newer, own, older], green={older})
    assert gate.publishes(REPOSITORY, own)
    assert asked == [
        "repos/o/r/actions/workflows/dev-push.yml/runs?branch=dev&event=push&per_page=100",
        f"repos/o/r/commits/{newer}/check-runs?check_name=Short%20set",
    ]
    _answers(monkeypatch, runs=[newer], green={newer})
    assert not gate.publishes(REPOSITORY, own)


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_the_gate_grades_the_green_commit_while_dev_has_moved_on(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[tuple[str, ...]] = []
    message = f"Promote green dev to main\n\nGraded dev revision: {commits[1]}\n\nTests: https://example.com"
    red = {"status": "completed", "conclusion": "failure", "head_sha": commits[2]}
    other = {"status": "queued", "conclusion": None, "head_sha": commits[2], "display_title": _title(commits[3])}
    asked = _answers(monkeypatch, message=message, tip=commits[3], gates=[red, other])
    monkeypatch.setattr(gate, "_run", lambda *command: ran.append(command) or "")
    assert gate.start(REPOSITORY, commits[2]) == f"Started the gate on {commits[2]} for everything since {commits[1]}"
    assert asked == [
        "repos/o/r/commits/main",
        "repos/o/r/commits/dev",
        f"repos/o/r/git/trees/{commits[3]}",
        f"repos/o/r/git/trees/{commits[2]}",
        "repos/o/r/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100",
        f"repos/o/r/compare/{commits[2]}...{commits[3]}?per_page=1",
        f"repos/o/r/commits/{commits[3]}/check-runs?check_name=Short%20set",
    ]
    command = ("gh", "workflow", "run", "test.yml", "--repo", REPOSITORY, "--ref", "dev")
    assert ran == [(*command, "-f", "gate_plant=true", "-f", f"base={commits[1]}", "-f", f"head={commits[2]}")]


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize(
    ("rounds", "green", "again"),
    [
        ([(3, "in_progress"), (2, "completed")], set[int](), True),
        ([(3, "completed"), (2, "completed")], {3}, True),
        ([(2, "completed")], {2}, True),
        ([(3, "completed"), (2, "completed")], {2}, False),
        ([(3, "completed"), (2, "completed"), (1, "in_progress")], {1, 2}, False),
    ],
)
def test_a_start_refused_for_changed_workflow_files_names_the_round_that_tries_again_or_ends_red(
    commits: list[str],
    monkeypatch: pytest.MonkeyPatch,
    rounds: list[tuple[int, str]],
    green: set[int],
    again: bool,
) -> None:
    monkeypatch.setattr(gate, "_run", lambda *command: pytest.fail(f"started {command}"))
    passed = {commits[number] for number in green}
    _answers(monkeypatch, green=passed, message=f"Graded dev revision: {commits[0]}", tip=commits[3])
    answer = gate._api
    listed = [
        {"head_sha": commits[number], "run_number": len(rounds) - place, "status": status}
        for place, (number, status) in enumerate(rounds)
    ]

    def moved(path: str) -> Any:
        if "/dev-push.yml/" in path:
            return {"workflow_runs": listed}
        return {"tree": [{"path": ".github", "sha": path}]} if "/git/trees/" in path else answer(path)

    monkeypatch.setattr(gate, "_api", moved)
    said = f"dev changed its workflow files after {commits[2]}, so no run can grade it"
    if again:
        assert gate.start(REPOSITORY, commits[2]) == f"{said}; the round of a newer push starts the gate"
    else:
        with pytest.raises(SystemExit, match=f"^{said}, and no newer push is left to start a gate$"):
            gate.start(REPOSITORY, commits[2])


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("status", ["pending", "queued", "in_progress"])
def test_an_older_commit_takes_no_place_from_a_gate_of_a_newer_proven_one(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    monkeypatch.setattr(gate, "_run", lambda *command: pytest.fail(f"started {command}"))
    newer = {"status": status, "conclusion": None, "head_sha": commits[3], "display_title": _title(commits[2])}
    _answers(
        monkeypatch,
        green={commits[1], commits[2]},
        message=f"Graded dev revision: {commits[0]}",
        tip=commits[3],
        gates=[newer],
    )
    assert gate.start(REPOSITORY, commits[1]) == (
        f"The gate of the newer commit {commits[2]} is not finished, so none starts for {commits[1]}"
    )


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize(
    ("graded", "status", "green"),
    [(3, "pending", {2}), (3, "completed", {2, 3}), (1, "pending", {1, 2})],
    ids=["unproven", "finished", "older"],
)
def test_no_other_gate_holds_a_proven_commit_back(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, graded: int, status: str, green: set[int]
) -> None:
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(gate, "_run", lambda *command: ran.append(command) or "")
    other = {
        "status": status,
        "conclusion": "failure" if status == "completed" else None,
        "head_sha": commits[3],
        "display_title": _title(commits[graded]),
    }
    _answers(
        monkeypatch,
        green={commits[number] for number in green},
        message=f"Graded dev revision: {commits[0]}",
        tip=commits[3],
        gates=[other],
    )
    assert gate.start(REPOSITORY, commits[2]).startswith(f"Started the gate on {commits[2]}")
    assert [command[-1] for command in ran] == [f"head={commits[2]}"]


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(
    "run",
    [
        {"status": "queued", "conclusion": None},
        {"status": "in_progress", "conclusion": None},
        {"status": "completed", "conclusion": "success", "check_suite_id": 7},
    ],
)
def test_a_head_the_gate_already_holds_is_not_graded_twice(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, run: dict[str, Any], named: bool
) -> None:
    monkeypatch.setattr(gate, "_run", lambda *command: pytest.fail(f"started {command}"))
    where = (
        {"head_sha": commits[3], "display_title": _title(commits[2])}
        if named
        else {"head_sha": commits[2], "display_title": f"Tests since {commits[1]}"}
    )
    _answers(monkeypatch, message=f"Graded dev revision: {commits[1]}", tip=commits[3], gates=[{**run, **where}])
    assert gate.start(REPOSITORY, commits[2]) == f"The gate already has a run for {commits[2]}"


def _start_job(
    root: Path, commits: list[str], gate_run: dict[str, Any], promotion: tuple[str, ...] = ()
) -> tuple[str, list[str]]:
    """Run the start step of the Dev push workflow for commits[2] beside one gate run of it: its words, its starts.
    The promotion is how that run's promotion job ended, and is empty when the job was skipped."""
    tools, started = root / "tools", root / "started"
    tools.mkdir()
    answers = {
        "*/commits/main": {"commit": {"message": f"Graded dev revision: {commits[1]}"}},
        "*/commits/dev": {"sha": commits[3]},
        "*/git/trees/*": {"tree": [{"path": ".github", "sha": "same"}]},
        "*/workflows/test.yml/runs*": {"workflow_runs": [{"head_sha": commits[3], "check_suite_id": 7, **gate_run}]},
        f"repos/{REPOSITORY}/check-suites/7/check-runs?check_name=promote%20%2F%20promote": {
            "check_runs": [{"conclusion": ended} for ended in promotion]
        },
    }
    cases = "\n".join(f"  {path}) echo {shlex.quote(json.dumps(answer))};;" for path, answer in answers.items())
    scripts = {
        "gh": f'[[ "$1" == api ]] || {{ echo "$*" >> {shlex.quote(str(started))}; exit; }}\n'
        f'case "$2" in\n{cases}\n  *) exit 9;;\nesac',
        "python": f'exec {shlex.quote(sys.executable)} "$@"',
    }
    for name, body in scripts.items():
        (tools / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (tools / name).chmod(0o755)
    step = yaml.safe_load((ROOT / ".github/workflows/dev-push.yml").read_text())["jobs"]["gate"]["steps"][-1]
    given = {"GITHUB_SHA": commits[2], "GITHUB_REPOSITORY": REPOSITORY, "PYTHONPATH": str(ROOT)}
    env = {**os.environ, **given, "PATH": f"{tools}:{os.environ['PATH']}"}
    ran = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=root, env=env, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    return ran.stdout.strip(), started.read_text().splitlines() if started.exists() else []


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_the_start_job_run_again_after_a_red_gate_starts_a_new_one(
    commits: list[str], tmp_path: Path, conclusion: str
) -> None:
    red = {"status": "completed", "conclusion": conclusion, "display_title": _title(commits[2])}
    said, started = _start_job(tmp_path, commits, red)
    assert said == f"Started the gate on {commits[2]} for everything since {commits[1]}"
    assert started == [
        f"workflow run test.yml --repo {REPOSITORY} --ref dev -f gate_plant=true -f base={commits[1]} -f head={commits[2]}"
    ]


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("status", ["pending", "queued", "in_progress"])
def test_the_start_job_run_again_beside_a_running_gate_starts_no_second_one(
    commits: list[str], tmp_path: Path, status: str
) -> None:
    running = {"status": status, "conclusion": None, "display_title": _title(commits[2])}
    said, started = _start_job(tmp_path, commits, running)
    assert (said, started) == (f"The gate already has a run for {commits[2]}", [])


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("promotion", [(), ("failure",)], ids=["skipped", "failed"])
def test_the_start_job_run_again_after_a_green_gate_that_did_not_promote_starts_a_new_one(
    commits: list[str], tmp_path: Path, promotion: tuple[str, ...]
) -> None:
    green = {"status": "completed", "conclusion": "success", "display_title": _title(commits[2])}
    said, started = _start_job(tmp_path, commits, green, promotion)
    assert said == f"Started the gate on {commits[2]} for everything since {commits[1]}"
    assert len(started) == 1


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_start_job_run_again_after_a_gate_that_promoted_starts_no_second_one(
    commits: list[str], tmp_path: Path
) -> None:
    green = {"status": "completed", "conclusion": "success", "display_title": _title(commits[2])}
    said, started = _start_job(tmp_path, commits, green, ("success",))
    assert (said, started) == (f"The gate already has a run for {commits[2]}", [])


GRADED = {"mutation-report": {"files": [], "not_mutated": []}}


def _mutation(head: str, base: str, status: str = "completed", conclusion: str | None = "failure") -> dict[str, Any]:
    return {"id": 7, "status": status, "conclusion": conclusion, "display_title": f"Mutation of {head} since {base}"}


def _listed(
    monkeypatch: pytest.MonkeyPatch, runs: list[dict[str, Any]], reports: dict[str, Any] = GRADED
) -> tuple[list[str], list[tuple[str, ...]]]:
    """Answer GitHub with the Proofs runs of dev, newest first, and their reports, and keep what was asked and
    started."""
    asked: list[str] = []
    ran: list[tuple[str, ...]] = []

    def answer(*command: str) -> str:
        if command[:3] != ("gh", "run", "download"):
            ran.append(command)
            return ""
        given = dict(zip(command[4::2], command[5::2], strict=True))
        assert (command[3], given["--repo"]) == ("7", REPOSITORY)
        if given["--name"] not in reports:
            raise subprocess.CalledProcessError(1, command)
        (Path(given["--dir"]) / "report.json").write_text(json.dumps(reports[given["--name"]]))
        return ""

    monkeypatch.setattr(gate, "_api", lambda path: asked.append(path) or {"workflow_runs": runs})
    monkeypatch.setattr(gate, "_run", answer)
    return asked, ran


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_a_gate_starts_the_mutation_run_of_its_own_head_and_base(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    other = {"status": "in_progress", "conclusion": None, "display_title": "Proofs"}
    asked, ran = _listed(monkeypatch, [other])
    said = f"Started the mutation run on {commits[2]} for everything since {commits[1]}"
    command = ["start-mutation", "--repository", REPOSITORY, "--before", commits[1], "--head", commits[2]]
    assert gate.main(command) == 0
    assert capsys.readouterr().out == f"{said}\n"
    assert asked == ["repos/o/r/actions/workflows/proofs.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"]
    started = ("gh", "workflow", "run", "proofs.yml", "--repo", REPOSITORY, "--ref", "dev")
    named = ("-f", "proof=mutation-gate", "-f", f"base={commits[1]}", "-f", f"head={commits[2]}")
    assert ran == [(*started, *named)]


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize("status", ["queued", "pending", "in_progress"])
def test_no_mutation_run_starts_while_one_is_unfinished(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    finished = _mutation(commits[0], commits[0])
    _, ran = _listed(monkeypatch, [finished, _mutation(commits[1], commits[0], status, None)])
    assert gate.start_mutation(REPOSITORY, commits[1], commits[2]) == (
        f"The mutation run of {commits[1]} is not finished; the next one covers {commits[2]}"
    )
    assert ran == []


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize(("conclusion", "starts"), [("success", 0), ("failure", 0), ("cancelled", 1)])
def test_a_second_start_for_the_same_head_runs_only_after_a_cut_run(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, conclusion: str, starts: int
) -> None:
    _, ran = _listed(monkeypatch, [_mutation(commits[2], commits[1], conclusion=conclusion)])
    said = gate.start_mutation(REPOSITORY, commits[1], commits[2])
    assert len(ran) == starts
    assert (said == f"The mutation run of {commits[2]} is already finished") is not bool(starts)


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize(
    ("last", "conclusion", "promoted", "since"),
    [
        ((1, 0), "failure", 2, 1),
        ((1, 0), "success", 2, 1),
        ((1, 0), "cancelled", 2, 0),
        ((2, 0), "failure", 2, 2),
        ((2, 1), "failure", 1, 1),
    ],
    ids=["skipped-commits", "after-a-green-run", "after-a-cancelled-run", "promoted-head", "not-promoted"],
)
def test_the_next_mutation_run_covers_the_commits_no_run_took(
    commits: list[str],
    monkeypatch: pytest.MonkeyPatch,
    last: tuple[int, int],
    conclusion: str,
    promoted: int,
    since: int,
) -> None:
    head, base = (commits[number] for number in last)
    older = _mutation(commits[0], commits[0])
    _, ran = _listed(monkeypatch, [_mutation(head, base, conclusion=conclusion), older])
    gate.start_mutation(REPOSITORY, commits[promoted], commits[3])
    assert [command[-3] for command in ran] == [f"base={commits[since]}"]


LEFT = {"path": "scripts/a.py", "reason": "left for the next gate"}


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize(
    ("reports", "since"),
    [
        ({"mutation-report": {"not_mutated": []}}, 1),
        ({"mutation-report": {"not_mutated": [LEFT]}}, 0),
        ({"mutation-report-0": {"not_mutated": [], "shard": {"total": 1}}}, 1),
        ({"mutation-report-0": {"not_mutated": [LEFT], "shard": {"total": 1}}}, 0),
        ({"mutation-report-0": {"not_mutated": [], "shard": {"total": 2}}}, 0),
        ({"mutation-report": {"not_mutated": [LEFT]}, "mutation-report-0": {"not_mutated": []}}, 0),
        ({"mutation-report": {"not_mutated": [], "missing_shards": ["0"]}}, 0),
        ({"mutation-report": {}}, 0),
        ({}, 0),
    ],
    ids=[
        "all",
        "left",
        "inline-all",
        "inline-left",
        "one-shard-of-two",
        "merged-wins",
        "lost-shard",
        "malformed",
        "no-report",
    ],
)
def test_a_red_mutation_run_that_left_a_file_is_taken_again_from_its_base(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, reports: dict[str, Any], since: int
) -> None:
    _, ran = _listed(monkeypatch, [_mutation(commits[1], commits[0])], reports)
    gate.start_mutation(REPOSITORY, commits[2], commits[3])
    assert [command[-3] for command in ran] == [f"base={commits[since]}"]


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize(
    ("conclusion", "since", "told"),
    [
        ("success", 1, ""),
        (
            "failure",
            0,
            "mutation-report of run 7 cannot be read: CalledProcessError\n"
            "mutation-report-0 of run 7 cannot be read: CalledProcessError\n",
        ),
    ],
)
def test_only_a_red_mutation_run_is_asked_for_its_report(
    commits: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    conclusion: str,
    since: int,
    told: str,
) -> None:
    _, ran = _listed(monkeypatch, [_mutation(commits[1], commits[0], conclusion=conclusion)], {})
    gate.start_mutation(REPOSITORY, commits[2], commits[3])
    assert [command[-3] for command in ran] == [f"base={commits[since]}"]
    assert capsys.readouterr().err == told


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_a_last_mutation_run_outside_the_history_leaves_the_base_of_the_gate(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ran = _listed(monkeypatch, [_mutation("f" * 40, "e" * 40)])
    gate.start_mutation(REPOSITORY, commits[1], commits[2])
    assert [command[-3] for command in ran] == [f"base={commits[1]}"]


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_a_promoted_head_starts_no_gate_and_an_unusable_base_fails(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "_run", lambda *command: pytest.fail(f"started {command}"))
    _answers(monkeypatch, message=f"Graded dev revision: {commits[3]}")
    assert gate.start(REPOSITORY, commits[3]) == f"{commits[3]} is already promoted; no gate run is due"
    _answers(monkeypatch, message=f"Graded dev revision: {'f' * 40}")
    with pytest.raises(SystemExit, match="is not in the history of"):
        gate.start(REPOSITORY, commits[3])
    _answers(monkeypatch, message="a hand written commit")
    with pytest.raises(SystemExit, match="^main names no graded dev revision"):
        gate.start(REPOSITORY, commits[3])


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_a_github_answer_is_read_from_one_bounded_command(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def answer(command: tuple[str, ...], **options: Any) -> subprocess.CompletedProcess[str]:
        ran.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=' {"sha": "abc"}\n')

    monkeypatch.setattr(subprocess, "run", answer)
    options = {"capture_output": True, "text": True, "check": True, "timeout": 60}
    assert gate._run("gh", "version") == '{"sha": "abc"}'
    assert gate._api("repos/o/r/commits/dev") == {"sha": "abc"}
    assert ran == [(("gh", "version"), options), (("gh", "api", "repos/o/r/commits/dev"), options)]


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
@pytest.mark.parametrize(
    ("failure", "failures", "waits", "read"),
    [
        ("gh: Server Error (HTTP 502)", 1, [5], True),
        ("connection reset by peer", 2, [5, 10], True),
        ("gh: Server Error (HTTP 502)", 3, [5, 10], False),
        ("gh: Not Found (HTTP 404)", 1, [], False),
    ],
)
def test_a_failed_read_is_asked_again_unless_github_refused_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    failures: int,
    waits: list[int],
    read: bool,
) -> None:
    left, waited = [failure] * failures, list[float]()

    def answer(command: tuple[str, ...], **_: Any) -> subprocess.CompletedProcess[str]:
        if left:
            raise subprocess.CalledProcessError(1, command, stderr=left.pop())
        return subprocess.CompletedProcess(command, 0, stdout='{"sha": "abc"}')

    monkeypatch.setattr(subprocess, "run", answer)
    monkeypatch.setattr(gate.time, "sleep", waited.append)
    if read:
        assert gate._api("repos/o/r/commits/dev") == {"sha": "abc"}
    else:
        with pytest.raises(subprocess.CalledProcessError):
            gate._api("repos/o/r/commits/dev")
    assert waited == waits
    assert capsys.readouterr().err == f"{failure}\n" * failures


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_the_start_action_prints_what_became_of_the_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(gate, "start", lambda repository, head: f"{repository} {head}")
    assert gate.main(["start", "--head", "abc"]) == 0
    assert gate.main(["start", "--head", "abc", "--repository", "x/y"]) == 0
    monkeypatch.delenv("GITHUB_REPOSITORY")
    assert gate.main(["start", "--head", "abc"]) == 0
    assert capsys.readouterr().out == "o/r abc\nx/y abc\n abc\n"
    assert not output.exists()


@pytest.mark.feature("dev-images-follow-the-short-set")
@pytest.mark.parametrize(("newest", "value"), [(True, "true"), (False, "false")])
def test_the_publish_action_answers_the_workflow(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, newest: bool, value: str
) -> None:
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    asked: list[tuple[str, str]] = []
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(gate, "publishes", lambda repository, head: asked.append((repository, head)) or newest)
    assert gate.main(["publish", "--repository", REPOSITORY, "--head", "abc"]) == 0
    assert asked == [(REPOSITORY, "abc")]
    assert capsys.readouterr().out == f"publish={value}\n"
    assert output.read_text() == f"earlier=1\npublish={value}\n"


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_action_answers_the_workflow(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    output = tmp_path / "output"
    monkeypatch.setattr(gate, "selection_base", lambda repository, before, head: f"{repository}|{before}|{head}")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    command = ["selection-base", "--repository", REPOSITORY, "--head", "abc"]
    assert gate.main([*command, "--before", "old"]) == 0
    assert output.read_text() == "base=o/r|old|abc\n"
    monkeypatch.delenv("GITHUB_OUTPUT")
    assert gate.main(command) == 0
    assert output.read_text() == "base=o/r|old|abc\n"
    assert capsys.readouterr().out == "base=o/r|old|abc\nbase=o/r||abc\n"


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("arguments", [["start"], ["promote", "--head", "abc"], ["--head", "abc"]])
def test_an_incomplete_or_unknown_action_is_refused(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    monkeypatch.setattr(gate, "start", lambda repository, head: pytest.fail(f"started for {head}"))
    with pytest.raises(SystemExit) as refused:
        gate.main(arguments)
    assert refused.value.code == 2
