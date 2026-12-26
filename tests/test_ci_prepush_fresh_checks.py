"""A landing that changes a fresh session check is told so and logged until the test of all of them ran green."""

import io
import json
import subprocess
import zipfile
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_budget import rate_limit
from scripts.ci_prepush import fresh_checks_proof
from scripts.swarm import merge_queue
from tests.test_ci_prepush import GITHUB, _commit, _git, _Runner, repo

__all__ = ["repo"]

MODULE = "scripts.ci_prepush.fresh_checks_proof"
CHECK = "scripts/ci_prepush/fresh_checks_proof.py"
REGISTER = "scripts/swarm/fresh_proof.py"
TEST = "tests/swarm/test_fresh_proof.py"
RUNS = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs"
COMMAND = f"gh workflow run proofs.yml --ref eng/one -f proof=tests -f tests={TEST}"
REGISTERED = "CHECKS = [\n    1,\n    2,\n]\n"
Row = tuple[int, str, str | None, list[str]]
Land = Callable[[Path], str]


@pytest.fixture
def push(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A branch that registers one more check than its base, with GitHub holding no type proof workflow."""
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "probe")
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
        archive.writestr("proof-reports-leg-1-attempt-1/focused-leg-1.json", json.dumps({"leg": 1, "paths": paths}))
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


def _logged() -> list[dict[str, Any]]:
    kept = Path.home() / ".agentihooks/swarm/probe/gates/log.jsonl"
    rows = [json.loads(line) for line in kept.read_text().splitlines()] if kept.exists() else []
    return [row for row in rows if row["gate"] == "fresh-checks"]


@pytest.fixture
def land(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> Land:
    """Check a landing, which always goes, with GitHub asked in this process, and return its warnings."""

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if command[2] != MODULE:
            return subprocess.CompletedProcess(command, 0)
        monkeypatch.chdir(cwd)
        return subprocess.CompletedProcess(command, import_module(command[2]).main(command[3:]))

    def run(root: Path) -> str:
        assert ci_prepush.run(root, "base", execute, landing=True) == 0
        assert ci_prepush.lands(root)
        return "\n".join(line for line in capfd.readouterr().out.splitlines() if line.startswith("::warning::"))

    return run


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_without_a_run_of_the_test_goes_with_the_one_command_and_one_log_row(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _github(monkeypatch, [(3, _head(push), "success", [])])

    said = land(push)

    assert said.startswith("::warning::no green run")
    assert said.count(COMMAND) == 1
    assert "branch=eng%2Fone" in reads[0]
    (row,) = _logged()
    assert (row["kind"], row["tool"]) == ("observe", "landing")
    assert row["reason"].startswith(f"branch=eng/one head={_head(push)} no green run")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_changes_only_the_shared_checks_file_is_told_and_logged(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [])
    _git(push, "reset", "-q", "--hard", "base")
    _commit(push, {"scripts/swarm/fresh_checks.py": "F = 1\n"}, "the shared file alone")

    said = land(push)

    assert said.startswith("::warning::no green run")
    assert said.count(COMMAND) == 1
    assert len(_logged()) == 1


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("paths", [[f"{TEST}::test_one"], ["tests/test_alpha.py"]], ids=["one-test", "another-file"])
def test_a_green_run_that_did_not_run_the_whole_test_file_counts_for_nothing(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    _github(monkeypatch, [(3, _head(push), "success", paths)])

    assert land(push).startswith("::warning::no green run")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_red_run_newer_than_a_green_one_is_named_with_its_link(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [(4, _head(push), "failure", [TEST]), (3, _head(push), "success", [TEST])])

    said = land(push)

    assert said.startswith(f"::warning::red run {RUNS}/4")
    assert COMMAND in said


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "changed", ["scripts/feature_checks/fresh.py", "scripts/swarm/fresh_checks.py", "scripts/swarm/lab_room_check.py"]
)
def test_a_green_run_of_an_older_change_is_stale(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    proven = _head(push)
    _commit(push, {changed: "F = 1\n"}, "the code of a check")
    _github(monkeypatch, [(3, proven, "success", [TEST]), (2, "0" * 40, "success", [TEST])])

    said = land(push)

    assert said.startswith(f"::warning::stale run {RUNS}/3")
    assert COMMAND in said


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_change_is_compared_without_git_patch_id_and_an_indent_alone_makes_another(
    push: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, words = subprocess.run, set[str]()

    def seen(command: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        words.update(command)
        return run(command, **options)

    monkeypatch.setattr(subprocess, "run", seen)
    before = fresh_checks_proof.change(push, "base", "HEAD")
    _commit(push, {REGISTER: REGISTERED.replace("]", "        3,\n]")}, "indent")

    assert before
    assert fresh_checks_proof.change(push, "base", "HEAD") not in ("", before)
    assert fresh_checks_proof.change(push, "base", "0" * 40) == ""
    assert "patch-id" not in words


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("paths", [[TEST], ["tests/test_alpha.py", "tests/swarm"]], ids=["the-file", "its-folder"])
def test_a_green_run_at_the_head_is_silent(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    reads = _github(monkeypatch, [(3, _head(push), "success", paths)])

    assert (land(push), _logged(), len(reads)) == ("", [], 3)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_still_counts_after_other_work_and_a_rebase_on_a_dev_that_registered_its_own_check(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    proven = _head(push)
    _commit(push, {"scripts/alpha.py": "A = 2\n"}, "other work")
    _git(push, "switch", "-q", "base")
    _commit(push, {REGISTER: REGISTERED.replace("[\n", "[\n    0,\n")}, "theirs")
    _git(push, "switch", "-q", "eng/one")
    _git(push, "rebase", "-q", "base")
    reads = _github(monkeypatch, [(3, proven, "success", [TEST])])

    assert _head(push) != proven
    assert (land(push), len(reads)) == ("", 3)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_run_that_has_not_ended_is_named(push: Path, land: Land, monkeypatch: pytest.MonkeyPatch) -> None:
    _github(monkeypatch, [(3, _head(push), None, [])])

    assert f"{RUNS}/3 has not ended" in land(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "fault",
    [
        subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 502: bad\ngateway"),
        subprocess.TimeoutExpired(["gh"], 30),
        FileNotFoundError("gh"),
    ],
    ids=["refused", "slow", "no-gh"],
)
def test_a_github_that_does_not_answer_is_said_and_logged(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, fault: Exception
) -> None:
    _github(monkeypatch, fault)

    said = land(push)

    assert said.startswith("::warning::GitHub did not answer")
    assert COMMAND in said
    assert "502" in said or not isinstance(fault, subprocess.CalledProcessError)
    assert len(_logged()) == 1


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_touches_no_check_asks_nothing(push: Path, land: Land, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = _github(monkeypatch, [])
    _git(push, "reset", "-q", "--hard", "base")
    _commit(push, {"scripts/swarm/other.py": "O = 1\n"}, "no check")

    assert (land(push), _logged(), reads) == ("", [], [])
    assert ci_prepush.run(push, "base", _Runner()) == 0
    assert ci_prepush.lands(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_push_of_the_branch_is_told_the_command_and_its_landing_still_asks(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [])

    assert ci_prepush.run(push, "base", _Runner()) == 0
    warned = [line for line in capfd.readouterr().out.splitlines() if line.startswith("::warning::")]
    assert (len(warned), COMMAND in warned[0], reads) == (1, True, [])
    assert ci_prepush.passed(push)
    assert not ci_prepush.lands(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_check_of_commits_dev_already_holds_says_nothing(push: Path, capfd: pytest.CaptureFixture[str]) -> None:
    _git(push, "update-ref", "refs/remotes/origin/dev", "HEAD")

    assert ci_prepush.run(push, "base", _Runner()) == 0
    assert "::warning::" not in capfd.readouterr().out
    assert ci_prepush.lands(push)
