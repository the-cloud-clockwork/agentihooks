"""A landing that changes a fresh session check is refused until the test of all of them ran green, and one that changes
another list is told so and logged."""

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
from scripts.swarm import hold_expiry, merge_queue
from tests.swarm import hold_discovery
from tests.test_ci_prepush import GITHUB, _commit, _git, _Runner, repo

__all__ = ["repo"]

MODULE = "scripts.ci_prepush.fresh_checks_proof"
CHECK = "scripts/ci_prepush/fresh_checks_proof.py"
REGISTER = "scripts/swarm/fresh_proof.py"
TEST = "tests/swarm/test_fresh_proof.py"
RUNS = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs"
COMMAND = f"gh workflow run proofs.yml --ref eng/one -f proof=tests -f tests={TEST}"
REGISTERED = "CHECKS = [\n    1,\n    2,\n]\n"
HOLDS = "tests/swarm/test_hold_registry.py"
TICK = "tests/test_docs_tick.py"
LOCKED = "tests/test_locked_tests.py"
FIELDS = "tests/swarm_ledger/test_task_state_guard.py"
REFUSES = "def f(task):\n    raise SwarmError(task)\n"
Row = tuple[int, str, str | None, list[Any]]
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


def _archive(*records: dict[str, Any]) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("nested/report.json", json.dumps({"tests": 3}))
        for number, record in enumerate(records, 1):
            name = f"proof-reports-leg-1-attempt-{number}/focused-leg-1.json"
            archive.writestr(name, json.dumps({"leg": 1, "attempt": number, **record}))
    return packed.getvalue()


def _leg(broke: list[str] | None, items: int = 5, **counts: int) -> dict[str, Any]:
    """The record of a leg that ran the test beside another file, with the files of its broken cases."""
    return {"paths": [TEST, "tests/test_alpha.py"], "items": items, "counts": counts, "broke": broke}


def _listed(row: Row) -> dict[str, Any]:
    number, head, conclusion, _ = row
    status = "completed" if conclusion else "in_progress"
    link = f"{RUNS}/{number}"
    found = {"id": number, "head_sha": head, "html_url": link, "status": status, "conclusion": conclusion}
    return {**found, "path": ".github/workflows/proofs.yml"}


def _github(monkeypatch: pytest.MonkeyPatch, rows: list[Row] | Exception, left_out: tuple[Row, ...] = ()) -> list[str]:
    """Have GitHub answer with these runs, newest first: number, head, conclusion or None while it runs, and the test
    paths its report names or the records of its attempts. Its list names no run of ``left_out``; the check record of
    their commit does."""
    reads: list[str] = []

    def gh_api(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        reads.append(args[0])
        if isinstance(rows, Exception):
            raise rows
        if "/actions/workflows/" in args[0]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": [*map(_listed, rows)]}).encode())
        if "/commits/" in args[0]:
            named = [{"conclusion": "success", "details_url": f"{RUNS}/{row[0]}/job/7"} for row in left_out]
            named += [{"conclusion": "skipped", "details_url": f"{RUNS}/99/job/8"}]
            return subprocess.CompletedProcess(args, 0, json.dumps({"check_runs": named}).encode())
        found = {str(row[0]): row for row in (*rows, *left_out)}
        if (last := args[0].split("/")[-1]) in found:
            return subprocess.CompletedProcess(args, 0, json.dumps(_listed(found[last])).encode())
        number = args[0].split("/")[-2]
        held = found[number][3]
        records: list[dict[str, Any]] = held if held and isinstance(held[0], dict) else [{"paths": held}]
        if args[0].endswith("/zip"):
            return subprocess.CompletedProcess(args, 0, _archive(*records))
        artifacts = [{"id": int(number), "name": "proof-reports", "expired": False}] if held else []
        return subprocess.CompletedProcess(args, 0, json.dumps({"artifacts": artifacts}).encode())

    monkeypatch.setattr(rate_limit, "gh_api", gh_api)
    return reads


def _logged() -> list[dict[str, Any]]:
    kept = Path.home() / ".agentihooks/swarm/probe/gates/log.jsonl"
    rows = [json.loads(line) for line in kept.read_text().splitlines()] if kept.exists() else []
    return [row for row in rows if row["gate"] == "fresh-checks"]


@pytest.fixture
def check(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> Callable[[Path], tuple[int, str]]:
    """Check a landing with GitHub asked in this process, and return its exit code and what it is told."""

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if command[2] != MODULE:
            return subprocess.CompletedProcess(command, 0)
        monkeypatch.chdir(cwd)
        return subprocess.CompletedProcess(command, import_module(command[2]).main(command[3:]))

    def run(root: Path) -> tuple[int, str]:
        code = ci_prepush.run(root, "base", execute, landing=True)
        return code, "\n".join(line for line in capfd.readouterr().out.splitlines() if line.startswith("::"))

    return run


@pytest.fixture
def land(check: Callable[[Path], tuple[int, str]]) -> Land:
    """Check a landing that goes and return its warnings."""

    def run(root: Path) -> str:
        code, said = check(root)
        assert (code, ci_prepush.lands(root)) == (0, True)
        assert "::error::" not in said
        return said

    return run


@pytest.fixture
def refuse(check: Callable[[Path], tuple[int, str]]) -> Land:
    """Check a landing that is refused, which leaves no pass, and return its one reason."""

    def run(root: Path) -> str:
        code, said = check(root)
        assert (code, ci_prepush.passed(root)) == (1, False)
        assert (said.count("::error::"), "::warning::" in said) == (1, False)
        return said

    return run


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_without_a_run_of_the_test_is_refused_with_the_one_command_and_one_log_row(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _github(monkeypatch, [(3, _head(push), "success", [])])

    said = refuse(push)

    assert said.startswith("::error::no green run")
    assert said.count(COMMAND) == 1
    assert "branch=eng%2Fone" in reads[0]
    (row,) = _logged()
    assert (row["kind"], row["tool"]) == ("deny", "landing")
    assert row["reason"].startswith(f"branch=eng/one head={_head(push)} no green run")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_goes_with_a_notice_once_the_hold_is_retired(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [])
    asked: list[str] = []

    def live(_: object, name: str) -> bool:
        asked.append(name)
        return name != "_fresh_checks_step"

    monkeypatch.setattr(hold_expiry, "live", live)

    assert land(push).startswith("::warning::no green run")
    assert "_fresh_checks_step" in asked
    assert [row["kind"] for row in _logged()] == ["observe"]


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_goes_when_the_reader_of_the_runs_breaks(push: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, int(command[2] == MODULE))

    assert ci_prepush.run(push, "base", execute, landing=True) == 0
    assert ci_prepush.lands(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_changes_only_the_shared_checks_file_is_refused_and_logged(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [])
    _git(push, "reset", "-q", "--hard", "base")
    _commit(push, {"scripts/swarm/fresh_checks.py": "F = 1\n"}, "the shared file alone")

    said = refuse(push)

    assert said.startswith("::error::no green run")
    assert said.count(COMMAND) == 1
    assert len(_logged()) == 1


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("paths", [[f"{TEST}::test_one"], ["tests/test_alpha.py"]], ids=["one-test", "another-file"])
def test_a_green_run_that_did_not_run_the_whole_test_file_counts_for_nothing(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    _github(monkeypatch, [(3, _head(push), "success", paths)])

    assert refuse(push).startswith("::error::no green run")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_red_run_newer_than_a_green_one_is_named_with_its_link(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [(4, _head(push), "failure", [TEST]), (3, _head(push), "success", [TEST])])

    said = refuse(push)

    assert said.startswith(f"::error::red run {RUNS}/4")
    assert COMMAND in said


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "legs",
    [
        [_leg(["tests/test_alpha.py"], passed=4, failed=1)],
        [_leg(["tests/test_alpha.py"], passed=4, errors=1)],
        [_leg([], passed=4, skipped=1)],
        [_leg([TEST], passed=4, failed=1), _leg(["tests/test_alpha.py"], passed=4, failed=1)],
    ],
    ids=["another-failed", "another-errored", "another-leg-failed", "green-in-the-rerun"],
)
def test_a_run_red_for_another_test_alone_proves_the_landing(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, legs: list[Any]
) -> None:
    _github(monkeypatch, [(3, _head(push), "failure", legs)])

    assert (land(push), _logged()) == ("", [])


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("broken", ["tests/test_alpha.py", TEST])
@pytest.mark.parametrize("job", ["1_tests leg 1.txt", "23_tests leg 1 _ execute_job.txt"])
def test_old_reports_read_the_failed_files_from_their_run_attempt_logs(
    push: Path, land: Land, refuse: Land, monkeypatch: pytest.MonkeyPatch, broken: str, job: str
) -> None:
    record = {"paths": [TEST, "tests/test_alpha.py"], "items": 5, "counts": {"failed": 1, "passed": 4}}
    _github(monkeypatch, [(1, _head(push), "failure", [record])])
    read = fresh_checks_proof._read
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(
            job,
            f"2026-12-28T00:00:00Z FAILED {broken}::test_one - assert False\n2026-12-28T00:00:01Z ==== 1 failed, 4 passed in 1.00s ====\n",
        )

    def legacy(path: str) -> bytes:
        return packed.getvalue() if path.endswith("/attempts/1/logs") else read(path)

    monkeypatch.setattr(fresh_checks_proof, "_read", legacy)
    if broken == TEST:
        assert f"red run {RUNS}/1 of {TEST}" in refuse(push)
    else:
        assert land(push) == ""


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("job", ["1_tests leg 2.txt", "1_tests leg 1 _ admission.txt"])
def test_old_reports_never_borrow_failure_names_from_another_leg(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch, job: str
) -> None:
    record = {"paths": [TEST], "items": 5, "counts": {"failed": 1, "passed": 4}}
    _github(monkeypatch, [(1, _head(push), "failure", [record])])
    read = fresh_checks_proof._read
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(job, "FAILED tests/test_alpha.py::test_one\n==== 1 failed, 4 passed in 1.00s ====\n")
    monkeypatch.setattr(
        fresh_checks_proof, "_read", lambda path: packed.getvalue() if path.endswith("/attempts/1/logs") else read(path)
    )
    assert f"red run {RUNS}/1 of {TEST}" in refuse(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("summary", ["==== 1 failed, 3 passed in 1.00s ====", "==== 1 failed, 4 passed in 1.00s ===="])
def test_old_reports_without_complete_failure_names_cannot_prove_a_test_green(
    push: Path, land: Land, refuse: Land, monkeypatch: pytest.MonkeyPatch, summary: str
) -> None:
    record = {"paths": [TEST], "items": 5, "counts": {"failed": 1, "passed": 4}}
    _github(monkeypatch, [(1, _head(push), "failure", [record])])
    read = fresh_checks_proof._read
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("1_tests leg 1.txt", summary)
    monkeypatch.setattr(
        fresh_checks_proof, "_read", lambda path: packed.getvalue() if path.endswith("/attempts/1/logs") else read(path)
    )
    if "3 passed" in summary:
        assert "GitHub did not answer" in land(push)
    else:
        assert f"red run {RUNS}/1 of {TEST}" in refuse(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_legacy_log_that_github_cannot_read_never_holds_a_landing(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = {"paths": [TEST], "items": 5, "counts": {"failed": 1, "passed": 4}}
    _github(monkeypatch, [(1, _head(push), "failure", [record])])
    read = fresh_checks_proof._read

    def legacy(path: str) -> bytes:
        if path.endswith("/attempts/1/logs"):
            raise OSError("old log unavailable")
        return read(path)

    monkeypatch.setattr(fresh_checks_proof, "_read", legacy)
    assert "GitHub did not answer" in land(push)


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "legs",
    [
        [_leg([TEST, "tests/test_alpha.py"], passed=3, failed=2)],
        [_leg(None, passed=4, failed=1)],
        [_leg([], passed=3)],
        [_leg([], items=0)],
        [_leg(["tests/test_alpha.py"], passed=4, failed=1), _leg([TEST], passed=4, failed=1)],
    ],
    ids=["the-test-failed", "names-unknown", "cases-left-out", "nothing-collected", "red-in-the-rerun"],
)
def test_a_red_run_that_does_not_show_the_whole_test_green_refuses(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch, legs: list[Any]
) -> None:
    _github(monkeypatch, [(3, _head(push), "failure", legs)])

    assert refuse(push).startswith(f"::error::red run {RUNS}/3 of {TEST}")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_still_counts_once_dev_holds_a_part_of_the_change_it_ran(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, one, two = (f"scripts/feature_checks/{name}.py" for name in ("fresh", "registered/one", "registered/two"))
    _instead(push, {code: "ONE = 1\nTWO = 2\n", one: "ONE\n", two: "TWO\n"})
    proven = _head(push)
    _git(push, "switch", "-q", "base")
    _commit(push, {code: "ONE = 1\n", one: "ONE\n"}, "the first part landed")
    _git(push, "switch", "-q", "-C", "eng/one", "base")
    _commit(push, {code: "ONE = 1\nTWO = 2\n", two: "TWO\n"}, "the rest")
    _github(monkeypatch, [(3, proven, "success", [TEST])])

    assert (land(push), _logged()) == ("", [])


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_counts_for_nothing_once_the_branch_drops_a_part_of_the_change_it_ran(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, dropped = "scripts/feature_checks/kept.py", "scripts/feature_checks/dropped.py"
    _instead(push, {kept: "K = 1\n", dropped: "D = 1\n"})
    proven = _head(push)
    _instead(push, {kept: "K = 1\n"})
    _github(monkeypatch, [(3, proven, "success", [TEST])])

    assert refuse(push).startswith(f"::error::stale run {RUNS}/3")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_green_run_the_list_of_github_left_out_is_read_from_the_commit_it_ran(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(push, "update-ref", "refs/remotes/origin/eng/one", "HEAD")
    reads = _github(monkeypatch, [], left_out=((5, _head(push), "success", [TEST]),))

    assert (land(push), _logged()) == ("", [])
    assert f"/commits/{_head(push)}/check-runs" in reads[1]
    assert not [read for read in reads if read.endswith("/99")]


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_pushed_commit_that_names_no_run_refuses(push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch) -> None:
    _git(push, "update-ref", "refs/remotes/origin/eng/one", "HEAD")
    _github(monkeypatch, [])

    assert refuse(push).startswith("::error::no green run")


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "changed", ["scripts/feature_checks/fresh.py", "scripts/swarm/fresh_checks.py", "scripts/swarm/lab_room_check.py"]
)
def test_a_green_run_of_an_older_change_is_stale(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    proven = _head(push)
    _commit(push, {changed: "F = 1\n"}, "the code of a check")
    _github(monkeypatch, [(3, proven, "success", [TEST]), (2, "0" * 40, "success", [TEST])])

    said = refuse(push)

    assert said.startswith(f"::error::stale run {RUNS}/3 of {TEST}: it held another change to the checks;")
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

    assert (land(push), _logged(), len(reads)) == ("", [], 4)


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
    assert (land(push), len(reads)) == ("", 4)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_run_that_has_not_ended_refuses_with_the_wait_for_it_and_no_second_run(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [(3, _head(push), None, [])])

    said = refuse(push)

    assert f"{RUNS}/3 has not ended" in said
    assert said.endswith(f"agentihooks swarm probe wait --on checks {RUNS}/3")
    assert "gh workflow run" not in said


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_changes_a_fresh_check_and_a_tick_step_waits_for_the_fresh_test_alone(
    push: Path, land: Land, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(push, {"scripts/tick/steps/reap.py": "STEP = 1\n"}, "a step too")
    _github(monkeypatch, [])
    assert refuse(push).endswith(f"-f tests='{TEST} {TICK}'")

    _github(monkeypatch, [(3, _head(push), "success", [TEST])])

    assert land(push).endswith(f"-f tests={TICK}")
    assert [row["kind"] for row in _logged()] == ["deny", "observe"]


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


def _instead(root: Path, files: dict[str, str]) -> None:
    """Have the branch change these files alone."""
    _git(root, "reset", "-q", "--hard", "base")
    _commit(root, files, "another change")


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    ("name", "text", "test"),
    [
        ("scripts/swarm/publish.py", REFUSES, HOLDS),
        ("scripts/tick/steps/reap.py", "STEP = 1\n", TICK),
        ("docs/reference/tick-step-catalogue.md", "| reap |\n", TICK),
        ("tests/test_secrets.py", "def test_one():\n    assert 1\n", LOCKED),
        ("tests/LOCKED_MANIFEST.json", "{}\n", LOCKED),
        ("scripts/swarm_ledger/ledger_tasks.py", 'UPDATABLE = (\n    "review_readers",\n)\n', FIELDS),
    ],
    ids=["hold", "tick step", "tick page", "locked test", "locked manifest", "task field"],
)
def test_a_landing_that_changes_a_list_is_told_its_test_and_goes_silent_once_it_ran_green(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, name: str, text: str, test: str
) -> None:
    _instead(push, {name: text})
    _github(monkeypatch, [])

    said = land(push)

    assert said.startswith(f"::warning::no green run of {test} on the branch")
    assert said.endswith(f"gh workflow run proofs.yml --ref eng/one -f proof=tests -f tests={test}")
    assert len(_logged()) == 1
    _github(monkeypatch, [(3, _head(push), "success", [test])])
    assert (land(push), len(_logged())) == ("", 1)


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_landing_that_changes_two_lists_is_told_one_run_of_the_tests_it_still_lacks(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _instead(push, {"scripts/swarm/publish.py": REFUSES, "scripts/tick/steps/reap.py": "STEP = 1\n"})
    reads = _github(monkeypatch, [])

    said = land(push)

    assert said.count("gh workflow run") == 1
    assert len(reads) == 2
    assert said.endswith(f"-f tests='{HOLDS} {TICK}'")
    _github(monkeypatch, [(3, _head(push), "success", [HOLDS])])
    assert land(push).endswith(f"-f tests={TICK}")
    _github(monkeypatch, [(4, _head(push), "success", [TICK]), (3, _head(push), "success", [HOLDS])])
    assert land(push) == ""


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize(
    "line",
    [
        "    raise SwarmError(task)",
        "        raise _Refused(task)",
        '    return f"task {task} waits"',
        '    return "the task waits"',
        "    return PROTECTION_REFUSAL",
        "        or planted(task)",
        "    if full := places.refusal(task):",
        "    steps.extend(_planted_step(root))",
        '    "planted": HoldSpec("planted", MERGED, UP, GITHUB),',
        '    Enforcement("planted"),',
    ],
)
def test_a_hold_is_seen_in_each_way_it_is_written(push: Path, line: str) -> None:
    _instead(push, {"scripts/swarm/publish.py": f"{line}\n"})

    assert fresh_checks_proof.needed(push, "base", ["scripts/swarm/publish.py"]) == [HOLDS]


@pytest.mark.feature("prepush-fresh-checks-proof")
@pytest.mark.parametrize("name", ["scripts/swarm/publish.py", "scripts/swarm_ledger/ledger_tasks.py"])
def test_an_ordinary_edit_of_a_file_that_holds_a_list_asks_nothing(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    reads = _github(monkeypatch, [])
    _instead(push, {name: "LIMIT = 1\n"})

    assert (land(push), _logged(), reads) == ("", [], [])


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_places_exist_and_hold_every_entry_the_hold_test_reads() -> None:
    root = hold_discovery.ROOT
    places = {row.test: row.places for row in fresh_checks_proof.LISTS}
    entries = {entry.module.replace(".", "/") for entry in hold_discovery.ENTRIES}
    files = {f"{name}/__init__.py" if (root / name).is_dir() else f"{name}.py" for name in entries}

    assert [place for row in places.values() for place in row if not any(root.glob(place))] == []
    assert [test for test in places if not (root / test).is_file()] == []
    assert sorted(files - set(places[HOLDS])) == []
