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
CI = {"login": "tcc-main-ci[bot]"}
STARTED: dict[str, Any] = {"id": 1, "run_attempt": 2, "actor": CI}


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


def _release(gate_id: int, number: int = 70, conclusion: str | None = "success") -> dict[str, Any]:
    status = "completed" if conclusion else "in_progress"
    title = f"Release of {'c' * 40} from gate {gate_id}"
    return {"id": number, "status": status, "conclusion": conclusion, "display_title": title}


def _answers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runs: list[str] | dict[str, str] | None = None,
    succeeded: list[str] | None = None,
    green: set[str] | None = None,
    message: str = "",
    tip: str = "",
    gates: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Answer GitHub: the short runs' heads newest first, ended unless a state is given, the heads whose short set
    passed, main and dev, and the gate runs, started by CI and past their reservation unless they say otherwise."""
    asked: list[str] = []
    listed = runs if isinstance(runs, dict) else dict.fromkeys(runs or [], "completed")

    def api(path: str) -> Any:
        asked.append(path)
        if "/promote.yml/" in path:
            return {"workflow_runs": [_release(run["id"]) for run in [{**STARTED, **run} for run in gates or []]]}
        if "/check-runs?" in path:
            commit = path.split("/commits/")[1].split("/")[0]
            return {"check_runs": [{"conclusion": "success" if commit in (green or set()) else "failure"}]}
        if path.endswith("&status=success"):
            return {"workflow_runs": [{"head_sha": sha} for sha in succeeded or []]}
        if "/dev-push.yml/" in path:
            return {
                "workflow_runs": [
                    {"head_sha": sha, "run_number": len(listed) - place, "status": status}
                    for place, (sha, status) in enumerate(listed.items())
                ]
            }
        if "/compare/" in path:
            older, newer = path.split("/compare/")[1].split("?")[0].split("...")
            return {"status": "ahead" if gate.contains(newer, older) else "behind"}
        if "/git/trees/" in path:
            return {"tree": [{"path": "README.md", "sha": path}, {"path": ".github", "sha": "same"}]}
        if "/test.yml/" in path:
            return {"workflow_runs": [{**STARTED, **run} for run in gates or []]}
        return {"commit": {"message": message}} if path.endswith("/commits/main") else {"sha": tip}

    monkeypatch.setattr(gate, "_api", api)
    return asked


def _moves(monkeypatch: pytest.MonkeyPatch, commit: str) -> None:
    """Give the commit other workflow files than the rest."""
    answer = gate._api
    moved = {"tree": [{"path": ".github", "sha": "moved"}]}
    monkeypatch.setattr(gate, "_api", lambda path: moved if path.endswith(f"/git/trees/{commit}") else answer(path))


def _reservation(number: int, head: str, tip: str, base: str = "0" * 40, **given: Any) -> dict[str, Any]:
    ended = {"status": "completed", "conclusion": "skipped", "run_attempt": 1}
    return {**ended, "id": number, "head_sha": tip, "display_title": f"Tests of {head} since {base}", **given}


def _github(
    monkeypatch: pytest.MonkeyPatch, gates: list[dict[str, Any]], tip: str, number: int = 90
) -> list[tuple[str, ...]]:
    """Keep the commands sent to GitHub; a gate run sent to it is listed as an ended reservation on the tip of dev."""
    ran: list[tuple[str, ...]] = []

    def run(*command: str) -> str:
        ran.append(command)
        if command[:3] == ("gh", "workflow", "run"):
            base, head = (command[at].partition("=")[2] for at in (-3, -1))
            gates.insert(0, _reservation(number, head, tip, base))
        return ""

    monkeypatch.setattr(gate, "_run", run)
    return ran


def _sent(base: str, head: str) -> tuple[str, ...]:
    command = ("gh", "workflow", "run", "test.yml", "--repo", REPOSITORY, "--ref", "dev")
    return (*command, "-f", "gate_plant=true", "-f", f"base={base}", "-f", f"head={head}")


def _rerun(number: int) -> tuple[str, ...]:
    return ("gh", "api", "-X", "POST", f"repos/{REPOSITORY}/actions/runs/{number}/rerun")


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
    message = f"Promote green dev to main\n\nGraded dev revision: {commits[1]}\n\nTests: https://example.com"
    red = {"status": "completed", "conclusion": "failure", "head_sha": commits[2]}
    other = {"status": "queued", "conclusion": None, "head_sha": commits[2], "display_title": _title(commits[3])}
    gates = [red, other]
    asked = _answers(monkeypatch, message=message, tip=commits[3], gates=gates)
    ran = _github(monkeypatch, gates, commits[3])
    assert gate.start(REPOSITORY, commits[2]) == f"Started the gate on {commits[2]} for everything since {commits[1]}"
    listed = "repos/o/r/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
    assert asked == [
        "repos/o/r/commits/main",
        listed,
        f"repos/o/r/compare/{commits[2]}...{commits[3]}?per_page=1",
        f"repos/o/r/commits/{commits[3]}/check-runs?check_name=Short%20set",
        f"repos/o/r/git/trees/{commits[2]}",
        "repos/o/r/commits/dev",
        f"repos/o/r/git/trees/{commits[3]}",
        listed,
    ]
    assert ran == [_sent(commits[1], commits[2]), _rerun(90)]


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize("reserved_on", [2, 3], ids=["its-own-commit", "a-later-commit-with-the-same-files"])
def test_a_green_round_gets_its_gate_after_dev_changed_its_workflow_files(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, reserved_on: int
) -> None:
    tip = "f" * 40
    gates = [_reservation(7, commits[2], commits[reserved_on], commits[0])]
    _answers(monkeypatch, message=f"Graded dev revision: {commits[1]}", tip=tip, gates=gates)
    _moves(monkeypatch, tip)
    ran = _github(monkeypatch, gates, tip)
    assert gate.start(REPOSITORY, commits[2]) == f"Started the gate on {commits[2]} for everything since {commits[0]}"
    assert ran == [_rerun(7)]


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize("again", [True, False])
def test_a_reservation_on_other_workflow_files_starts_nothing(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    gates = [_reservation(7, commits[2], commits[3])]
    _answers(
        monkeypatch,
        runs=[commits[3], commits[2]],
        green={commits[2], *([commits[3]] if again else [])},
        message=f"Graded dev revision: {commits[1]}",
        tip=commits[3],
        gates=gates,
    )
    _moves(monkeypatch, commits[3])
    ran = _github(monkeypatch, gates, commits[3])
    if again:
        assert gate.start(REPOSITORY, commits[2]).endswith("; the round of a newer push starts the gate")
    else:
        with pytest.raises(SystemExit, match="no newer push is left to start a gate$"):
            gate.start(REPOSITORY, commits[2])
    assert ran == []


@pytest.mark.feature("gate-reserved-at-the-push")
def test_a_reservation_on_moved_files_is_replaced_once_dev_holds_the_files_of_the_head_again(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = [_reservation(7, commits[2], commits[3])]
    message = f"Graded dev revision: {commits[1]}"
    _answers(monkeypatch, message=message, tip="f" * 40, gates=gates)
    _moves(monkeypatch, commits[3])
    ran = _github(monkeypatch, gates, "f" * 40)
    gate.start(REPOSITORY, commits[2])
    assert ran == [_sent(commits[1], commits[2]), _rerun(90)]


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize("ends", [True, False])
def test_a_reservation_is_started_only_once_it_has_ended(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    gates = [_reservation(7, commits[2], commits[2], status="queued", conclusion=None)]
    _answers(monkeypatch, message=f"Graded dev revision: {commits[1]}", tip=commits[2], gates=gates)
    ran = _github(monkeypatch, gates, commits[2])
    waits: list[int] = []

    def sleep(seconds: int) -> None:
        waits.append(seconds)
        if ends:
            gates[0] = _reservation(7, commits[2], commits[2])

    monkeypatch.setattr(gate.time, "sleep", sleep)
    if ends:
        gate.start(REPOSITORY, commits[2])
        assert (waits, ran) == ([5], [_rerun(7)])
    else:
        with pytest.raises(SystemExit, match=f"^the reserved gate of {commits[2]} did not end"):
            gate.start(REPOSITORY, commits[2])
        assert (sum(waits), ran) == (120, [])


@pytest.mark.feature("gate-reserved-at-the-push")
def test_only_a_first_attempt_ci_started_that_ran_no_job_is_run_again(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = [
        _reservation(5, commits[2], commits[2], actor={"login": "nestorcolt"}),
        _reservation(6, commits[2], commits[2], conclusion="failure"),
        _reservation(7, commits[1], commits[2]),
        _reservation(8, commits[2], commits[2], run_attempt=2, conclusion="cancelled"),
    ]
    _answers(monkeypatch, message=f"Graded dev revision: {commits[1]}", tip=commits[2], gates=gates)
    ran = _github(monkeypatch, gates, commits[2])
    gate.start(REPOSITORY, commits[2])
    assert ran == [_sent(commits[1], commits[2]), _rerun(90)]


@pytest.mark.feature("gate-reserved-at-the-push")
def test_a_push_reserves_its_gate_and_drops_the_reservations_of_red_rounds_only(
    commits: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    red, green, running, unknown = "a" * 40, "b" * 40, "c" * 40, "e" * 40
    gates = [
        _reservation(10, unknown, commits[2]),
        _reservation(11, running, commits[2]),
        _reservation(12, green, commits[2]),
        _reservation(13, red, commits[2]),
        _reservation(14, red, commits[2], run_attempt=2),
        _reservation(15, red, commits[2], actor={"login": "nestorcolt"}),
        _reservation(16, red, commits[2], conclusion="failure"),
        _reservation(17, red, commits[2], status="queued", conclusion=None),
    ]
    _answers(
        monkeypatch,
        runs={commits[2]: "in_progress", running: "in_progress", green: "completed", red: "completed"},
        green={green},
        message=f"Graded dev revision: {commits[1]}",
        gates=gates,
    )
    ran = _github(monkeypatch, gates, commits[2])
    assert gate.main(["reserve", "--repository", REPOSITORY, "--head", commits[2]]) == 0
    assert capsys.readouterr().out == f"Reserved the gate on {commits[2]} for everything since {commits[1]}\n"
    dropped = ("gh", "api", "-X", "DELETE", f"repos/{REPOSITORY}/actions/runs/13")
    assert ran == [_sent(commits[1], commits[2]), dropped]


@pytest.mark.feature("gate-reserved-at-the-push")
def test_a_promoted_or_already_held_head_is_not_reserved(commits: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    gates = [_reservation(7, commits[2], commits[2])]
    ran = _github(monkeypatch, gates, commits[2])
    _answers(monkeypatch, message=f"Graded dev revision: {commits[2]}", gates=gates)
    assert gate.reserve(REPOSITORY, commits[2]) == f"{commits[2]} is already promoted; no gate run is due"
    _answers(monkeypatch, message=f"Graded dev revision: {commits[1]}", gates=gates)
    assert gate.reserve(REPOSITORY, commits[2]) == f"The gate already has a run for {commits[2]}"
    assert ran == []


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
        gates=[newer, _reservation(7, commits[1], commits[1])],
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
        gates=[other, _reservation(7, commits[2], commits[2])],
    )
    ran = _github(monkeypatch, [], commits[3])
    assert gate.start(REPOSITORY, commits[2]).startswith(f"Started the gate on {commits[2]}")
    assert ran == [_rerun(7)]


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(
    "run",
    [
        {"status": "queued", "conclusion": None},
        {"status": "in_progress", "conclusion": None},
        {"status": "completed", "conclusion": "success"},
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
    """Run the start step of the Dev push workflow for commits[2] beside one gate run of it: its words, its starts. A
    run it sends is listed as an ended reservation. The promotion is how that run's promotion job ended, and is empty
    when the job was skipped."""
    tools, started = root / "tools", root / "started"
    tools.mkdir()
    before = {"head_sha": commits[3], **STARTED, **gate_run}
    after = _reservation(90, commits[2], commits[3], commits[1], actor=CI)
    answers = {
        "*/commits/main": {"commit": {"message": f"Graded dev revision: {commits[1]}"}},
        "*/commits/dev": {"sha": commits[3]},
        "*/git/trees/*": {"tree": [{"path": ".github", "sha": "same"}]},
        "*/workflows/promote.yml/runs*": {
            "workflow_runs": [
                _release(11 * before["id"]),
                *(_release(before["id"], conclusion=ended or None) for ended in promotion),
            ]
        },
    }
    cases = "\n".join(f"  {path}) echo {shlex.quote(json.dumps(answer))};;" for path, answer in answers.items())
    lists = [shlex.quote(json.dumps({"workflow_runs": runs})) for runs in ([after, before], [before])]
    kept = shlex.quote(str(started))
    scripts = {
        "gh": f'[[ "$1 $2" == "api repos/"* ]] || {{ echo "$*" >> {kept}; exit; }}\n'
        f'case "$2" in\n{cases}\n'
        f"  */workflows/test.yml/runs*) if [[ -e {kept} ]]; then echo {lists[0]}; else echo {lists[1]}; fi;;\n"
        "  *) exit 9;;\nesac",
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
    assert started == [" ".join(command[1:]) for command in (_sent(commits[1], commits[2]), _rerun(90))]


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
    assert started == [" ".join(command[1:]) for command in (_sent(commits[1], commits[2]), _rerun(90))]


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("release", ["success", ""], ids=["passed", "still-open"])
def test_the_start_job_run_again_after_a_gate_that_promoted_starts_no_second_one(
    commits: list[str], tmp_path: Path, release: str
) -> None:
    green = {"status": "completed", "conclusion": "success", "display_title": _title(commits[2])}
    said, started = _start_job(tmp_path, commits, green, (release,))
    assert (said, started) == (f"The gate already has a run for {commits[2]}", [])


GRADED = {"mutation-report": {"files": [], "not_mutated": []}}


def _releases(monkeypatch: pytest.MonkeyPatch, listed: list[dict[str, Any]], later: int) -> list[tuple[str, ...]]:
    """GitHub over release runs; one sent to it is listed after so many more reads."""
    ran: list[tuple[str, ...]] = []
    reads = 0

    def api(path: str) -> Any:
        nonlocal reads
        assert path == "repos/o/r/actions/workflows/promote.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
        reads += bool(ran)
        return {"workflow_runs": [*([_release(41, 99, None)] if reads > later else []), *listed]}

    monkeypatch.setattr(gate, "_api", api)
    monkeypatch.setattr(gate, "_run", lambda *command: ran.append(command) or "")
    monkeypatch.setattr(gate.time, "sleep", lambda seconds: None)
    return ran


@pytest.mark.feature("release-run-of-its-own")
@pytest.mark.parametrize("earlier", [[], [_release(41, conclusion="failure")], [_release(141)]])
def test_a_green_gate_starts_one_release_and_waits_until_it_is_listed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], earlier: list[dict[str, Any]]
) -> None:
    ran = _releases(monkeypatch, earlier, later=2)
    assert gate.main(["start-release", "--repository", REPOSITORY, "--head", "abc", "--gate", "41"]) == 0
    assert capsys.readouterr().out == "Started the release of abc from gate 41\n"
    started = ("gh", "workflow", "run", "promote.yml", "--repo", REPOSITORY, "--ref", "dev")
    assert ran == [(*started, "-f", "head=abc", "-f", "gate=41")]


@pytest.mark.feature("release-run-of-its-own")
@pytest.mark.parametrize("conclusion", ["success", None])
def test_a_gate_with_an_open_or_passed_release_starts_no_second_one(
    monkeypatch: pytest.MonkeyPatch, conclusion: str | None
) -> None:
    ran = _releases(monkeypatch, [_release(41, conclusion=conclusion)], later=0)
    assert gate.start_release(REPOSITORY, "abc", 41) == "The gate 41 already has a release run"
    assert ran == []


@pytest.mark.feature("release-run-of-its-own")
def test_a_release_github_never_lists_ends_the_start_red(monkeypatch: pytest.MonkeyPatch) -> None:
    _releases(monkeypatch, [], later=1000)
    with pytest.raises(SystemExit, match="GitHub lists no run of it"):
        gate.start_release(REPOSITORY, "abc", 41)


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
@pytest.mark.parametrize(
    "arguments", [["start"], ["promote", "--head", "abc"], ["--head", "abc"], ["start-release", "--head", "abc"]]
)
def test_an_incomplete_or_unknown_action_is_refused(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    monkeypatch.setattr(gate, "start", lambda repository, head: pytest.fail(f"started for {head}"))
    with pytest.raises(SystemExit) as refused:
        gate.main(arguments)
    assert refused.value.code == 2
