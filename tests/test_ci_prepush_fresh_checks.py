"""A landing that changes a fresh session check waits for the green run of the test of all of them on its branch."""

import io
import json
import subprocess
import sys
import zipfile
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_budget import rate_limit
from scripts.swarm import merge_queue
from tests.test_ci_prepush import GITHUB, _commit, _git, _Runner, repo

__all__ = ["repo"]

STEP = "fresh session checks"
HOLD = "_fresh_checks_step"
CHECK = "scripts/ci_prepush/fresh_checks_proof.py"
REGISTER = "scripts/swarm/fresh_proof.py"
TEST = "tests/swarm/test_fresh_proof.py"
RUNS = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs"
COMMAND = f"gh workflow run proofs.yml --ref eng/one -f proof=tests -f tests={TEST}"
REGISTERED = "CHECKS = [\n    1,\n    2,\n]\n"
Row = tuple[int, str, str | None, list[str]]
Grade = Callable[[Path], int]


@pytest.fixture
def push(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A branch that registers one more check than its base, with GitHub holding no type proof workflow."""
    monkeypatch.setattr(merge_queue, "graphql", lambda *_, **__: {"resource": None})
    _git(repo, "remote", "add", "origin", GITHUB)
    _commit(repo, {CHECK: "", REGISTER: REGISTERED}, "register")
    _git(repo, "branch", "-f", "base")
    _git(repo, "switch", "-q", "-c", "eng/one")
    _commit(repo, {REGISTER: REGISTERED.replace("]", "    3,\n]")}, "one more")
    return repo


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD")


def _archive(paths: list[str]) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("nested/report.json", json.dumps({"tests": 3}))
        archive.writestr(
            "proof-reports-leg-1-attempt-1/focused-leg-1.json", json.dumps({"leg": 1, "attempt": 1, "paths": paths})
        )
    return packed.getvalue()


def _listed(row: Row) -> dict[str, Any]:
    number, head, conclusion, _ = row
    status = "completed" if conclusion else "in_progress"
    link = f"{RUNS}/{number}"
    return {"id": number, "head_sha": head, "html_url": link, "status": status, "conclusion": conclusion}


def _github(monkeypatch: pytest.MonkeyPatch, rows: list[Row] | Exception) -> list[str]:
    """Have GitHub answer with these runs, newest first: number, head, conclusion or None while it runs, and the test
    paths its report names."""
    reads: list[str] = []

    def gh_api(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        reads.append(args[0])
        if isinstance(rows, Exception):
            raise rows
        if "/actions/workflows/" in args[0]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": [*map(_listed, rows)]}).encode())
        number = int(args[0].split("/")[-2])
        paths = next(row[3] for row in rows if row[0] == number)
        if args[0].endswith("/zip"):
            return subprocess.CompletedProcess(args, 0, _archive(paths))
        held = [{"id": number, "name": "proof-reports", "expired": False}] if paths else []
        return subprocess.CompletedProcess(args, 0, json.dumps({"artifacts": held}).encode())

    monkeypatch.setattr(rate_limit, "gh_api", gh_api)
    return reads


@pytest.fixture
def grade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Grade:
    """Run the step as a landing does, from the repository root; a plan without the step refuses nothing."""

    def run(root: Path) -> int:
        command = dict(ci_prepush.plan(root, "base", tmp_path / "grade", landing=True)).get(STEP)
        if command is None:
            return 0
        assert command[:3] == [sys.executable, "-m", "scripts.ci_prepush.fresh_checks_proof"]
        monkeypatch.chdir(root)
        return import_module(command[2]).main(command[3:])

    return run


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_without_a_run_of_the_test_is_refused_with_the_one_command(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [(3, _head(push), "success", [])])

    assert grade(push) == 1
    said = capsys.readouterr().out
    assert "::error::no green run" in said
    assert said.count(COMMAND) == 1
    assert "branch=eng%2Fone" in reads[0]


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("paths", [[f"{TEST}::test_one"], ["tests/test_alpha.py"]], ids=["one-test", "another-file"])
def test_a_green_run_that_did_not_run_the_whole_test_file_counts_for_nothing(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    _github(monkeypatch, [(3, _head(push), "success", paths)])

    assert grade(push) == 1


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_red_run_newer_than_a_green_one_is_refused_with_its_link(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [(4, _head(push), "failure", [TEST]), (3, _head(push), "success", [TEST])])

    assert grade(push) == 1
    said = capsys.readouterr().out
    assert f"::error::red run {RUNS}/4" in said
    assert COMMAND in said


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_of_an_older_change_is_stale(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    proven = _head(push)
    _commit(push, {"scripts/feature_checks/fresh.py": "F = 1\n"}, "a check module")
    _github(monkeypatch, [(3, proven, "success", [TEST]), (2, "0" * 40, "success", [TEST])])

    assert grade(push) == 1
    said = capsys.readouterr().out
    assert f"::error::stale run {RUNS}/3" in said
    assert COMMAND in said


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("paths", [[TEST], ["tests/test_alpha.py", "tests/swarm"]], ids=["the-file", "its-folder"])
def test_a_green_run_at_the_head_lets_the_landing_go(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    reads = _github(monkeypatch, [(3, _head(push), "success", paths)])

    assert grade(push) == 0
    assert len(reads) == 3


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_still_counts_after_other_work_and_a_rebase_on_a_dev_that_registered_its_own_check(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch
) -> None:
    proven = _head(push)
    _commit(push, {"scripts/alpha.py": "A = 2\n"}, "other work")
    _git(push, "switch", "-q", "base")
    _commit(push, {REGISTER: REGISTERED.replace("[\n", "[\n    0,\n")}, "theirs")
    _git(push, "switch", "-q", "eng/one")
    _git(push, "rebase", "-q", "base")
    reads = _github(monkeypatch, [(3, proven, "success", [TEST])])

    assert _head(push) != proven
    assert grade(push) == 0
    assert len(reads) == 3


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_run_that_has_not_ended_is_named_and_refused(
    push: Path, grade: Grade, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [(3, _head(push), None, [])])

    assert grade(push) == 1
    assert f"{RUNS}/3" in capsys.readouterr().out


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "fault",
    [
        subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 502: bad gateway"),
        subprocess.TimeoutExpired(["gh"], 30),
        FileNotFoundError("gh"),
    ],
    ids=["refused", "slow", "no-gh"],
)
def test_a_github_that_does_not_answer_is_said_and_refused(
    push: Path,
    grade: Grade,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fault: Exception,
) -> None:
    _github(monkeypatch, fault)

    assert grade(push) == 1
    said = capsys.readouterr().out
    assert "::error::GitHub did not answer" in said
    assert "502" in said or not isinstance(fault, subprocess.CalledProcessError)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_touches_no_check_has_no_such_step_and_asks_nothing(
    push: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reads = _github(monkeypatch, [])
    _git(push, "reset", "-q", "--hard", "base")
    _commit(push, {"README.md": "words\n"}, "words")

    assert STEP not in dict(ci_prepush.plan(push, "base", tmp_path / "grade", landing=True))
    assert ci_prepush.run(push, "base", _Runner()) == 0
    assert ci_prepush.lands(push)
    assert reads == []


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_push_of_the_branch_goes_with_the_command_and_its_pass_is_none_for_a_landing(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [])

    assert ci_prepush.run(push, "base", _Runner()) == 0
    warned = [line for line in capfd.readouterr().out.splitlines() if line.startswith("::warning::")]
    assert (len(warned), COMMAND in warned[0], reads) == (1, True, [])
    assert ci_prepush.passed(push)
    assert not ci_prepush.lands(push)

    assert ci_prepush.run(push, "base", _Runner(), landing=True) == 0
    assert ci_prepush.lands(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_check_of_commits_dev_already_holds_says_nothing(push: Path, capfd: pytest.CaptureFixture[str]) -> None:
    _git(push, "update-ref", "refs/remotes/origin/dev", "HEAD")

    assert ci_prepush.run(push, "base", _Runner()) == 0
    assert "::warning::" not in capfd.readouterr().out
    assert ci_prepush.lands(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    push: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    metric = hold_expiry.HOLDS[HOLD].metric
    redis.set(f"{hold_expiry.KEY}:{HOLD}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)

    assert (STEP in dict(ci_prepush.plan(push, "base", tmp_path / "grade", landing=True))) is planned
