"""A push that changes Python without a green type proof of its tree is told so once, and goes."""

import json
import time
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import type_proof
from scripts.swarm import merge_queue, run_wait
from scripts.swarm.store import SwarmError
from tests.test_ci_prepush import GITHUB, _commit, _git, _Runner, repo

__all__ = ["repo"]

RUNS = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs"
COMMAND = "gh workflow run proofs.yml --ref eng/one -f proof=type-gate"
OTHER = "0" * 40


@pytest.fixture
def push(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "probe")
    _git(repo, "remote", "add", "origin", GITHUB)
    _git(repo, "switch", "-q", "-c", "eng/one")
    _commit(repo, {"scripts/alpha.py": "A = 2\n"}, "change")
    return repo


def _tree(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD^{tree}")


def _proof(number: int, tree: str, conclusion: str | None, branch: str = "eng/one") -> dict[str, Any]:
    job = {"status": "COMPLETED" if conclusion else "IN_PROGRESS", "conclusion": conclusion}
    suite = {"branch": {"name": branch}, "commit": {"tree": {"oid": tree}}, "checkRuns": {"nodes": [job]}}
    return {"url": f"{RUNS}/{number}", "checkSuite": suite}


def _github(monkeypatch: pytest.MonkeyPatch, answer: list[dict[str, Any]] | SwarmError | None) -> list[dict[str, str]]:
    """Have GitHub answer with these proof runs, newest first, with no such workflow or not at all."""
    reads: list[dict[str, str]] = []

    def graphql(query: str, variables: dict[str, str], timeout: float) -> dict[str, Any]:
        reads.append(variables)
        if isinstance(answer, SwarmError):
            raise answer
        return {"resource": None if answer is None else {"runs": {"nodes": answer}}}

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(run_wait, "static_findings", lambda target, caller: ("", []))
    return reads


def _warned(root: Path, capfd: pytest.CaptureFixture[str], landing: bool = False) -> list[str]:
    """The warnings of a check that lets the push go."""
    assert ci_prepush.run(root, "base", _Runner(), landing=landing) == 0
    assert ci_prepush.passed(root)
    return [line for line in capfd.readouterr().out.splitlines() if line.startswith("::warning::")]


def _logged() -> list[dict[str, Any]]:
    kept = Path.home() / ".agentihooks/swarm/probe/gates/log.jsonl"
    return [json.loads(line) for line in kept.read_text().splitlines()] if kept.exists() else []


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_python_push_with_no_proof_is_told_the_command_after_one_question(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [_proof(1, OTHER, "SUCCESS", "eng/two")])

    assert _warned(push, capfd) == [
        f"::warning::no type proof of tree {_tree(push)[:12]}; run it and land on green: {COMMAND}"
    ]
    assert reads == [{"url": "https://github.com/the-cloud-clockwork/agentihooks/actions/workflows/proofs.yml"}]


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_green_proof_of_the_same_tree_is_silent_whatever_its_branch(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [_proof(2, _tree(push), "SUCCESS", "eng/two"), _proof(1, _tree(push), "FAILURE")])

    assert _warned(push, capfd) == []
    assert (len(reads), _logged()) == (1, [])


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_finding_of_the_proof_is_warned_of_while_its_file_stands_as_graded(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    named = "scripts/alpha.py:1: planted-rule: Say why."
    graded = _git(push, "rev-parse", "HEAD")
    _github(monkeypatch, [_proof(1, _tree(push), "SUCCESS")])
    found = (graded, [("scripts/alpha.py", named)])
    monkeypatch.setattr(run_wait, "static_findings", lambda target, caller: found)

    assert _warned(push, capfd) == [f"::warning::the type proof {RUNS}/1 holds the landing: {named}"]

    _commit(push, {"scripts/alpha.py": "A = 3\n"}, "repair")
    [line] = _warned(push, capfd)
    assert line.startswith("::warning::earlier type proof")


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_green_type_gate_beside_a_static_job_still_going_reads_unfinished(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def going(target: str, caller: str) -> tuple[str, list[tuple[str, str]]]:
        raise run_wait.Unfinished(target)

    _github(monkeypatch, [_proof(1, _tree(push), "SUCCESS")])
    monkeypatch.setattr(run_wait, "static_findings", going)

    [line] = _warned(push, capfd)
    assert line.startswith(f"::warning::unfinished type proof of tree {_tree(push)[:12]}, {RUNS}/1")


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_red_proof_newer_than_a_green_one_warns_with_its_link(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [_proof(2, _tree(push), "FAILURE"), _proof(1, _tree(push), "SUCCESS")])

    assert _warned(push, capfd) == [
        f"::warning::red type proof of tree {_tree(push)[:12]}, {RUNS}/2; run it and land on green: {COMMAND}"
    ]


@pytest.mark.feature("prepush-type-proof-notice")
@pytest.mark.parametrize(
    ("conclusion", "said"),
    [(None, "unfinished type proof of tree {tree}, {runs}/2"), ("SKIPPED", "red type proof of tree {tree}, {runs}/1")],
)
def test_a_running_proof_is_named_and_a_run_of_another_proof_counts_for_nothing(
    push: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    conclusion: str | None,
    said: str,
) -> None:
    runs = [_proof(2, _tree(push), conclusion)]
    _github(monkeypatch, [*runs, _proof(1, _tree(push), "FAILURE")])

    told = said.format(tree=_tree(push)[:12], runs=RUNS)
    assert _warned(push, capfd) == [f"::warning::{told}; run it and land on green: {COMMAND}"]

    ci_prepush.stamp_path(push).unlink()
    _github(monkeypatch, [*runs, _proof(1, _tree(push), "SUCCESS")])
    assert _warned(push, capfd) == []


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_landing_whose_branch_was_green_before_its_rebase_is_told_apart(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(type_proof, "landing_kind", lambda: "type-gate")
    _github(monkeypatch, [_proof(3, OTHER, "SUCCESS", "eng/two"), _proof(2, OTHER, "SUCCESS")])

    assert _warned(push, capfd, landing=True) == [
        f"::warning::earlier type proof of tree {_tree(push)[:12]}, {RUNS}/2; run it and land on green: {COMMAND}"
    ]
    row = next(row for row in _logged() if row["gate"] == "type-proof")
    head = _git(push, "rev-parse", "HEAD")
    assert (row["gate"], row["kind"], row["tool"]) == ("type-proof", "observe", "landing")
    assert row["reason"] == f"earlier head={head} tree={_tree(push)} branch=eng/one {RUNS}/2"


@pytest.mark.feature("landing-proof")
def test_a_landing_is_told_of_its_failed_combined_proof_beside_a_green_type_job(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    proof = _proof(1, _tree(push), "SUCCESS")
    proof["checkSuite"]["landingChecks"] = {"nodes": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}
    _github(monkeypatch, [proof])

    assert _warned(push, capfd) == []
    ci_prepush.stamp_path(push).unlink()
    assert _warned(push, capfd, landing=True) == [
        f"::warning::red landing proof of tree {_tree(push)[:12]}, {RUNS}/1; run it and land on green: "
        "gh workflow run proofs.yml --ref eng/one -f proof=landing"
    ]
    assert [row["gate"] for row in _logged()] == ["landing-proof"]


@pytest.mark.feature("prepush-type-proof-notice")
def test_only_a_check_that_passes_leaves_its_one_line(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [])

    assert ci_prepush.run(push, "base", _Runner({"ruff"})) == 1
    assert "::warning::" not in capfd.readouterr().out
    assert _logged() == []

    assert len(_warned(push, capfd)) == 1
    assert [row["tool"] for row in _logged()] == ["push"]


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_log_that_cannot_be_written_holds_nothing(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [])
    swarm = Path.home() / ".agentihooks/swarm/probe"
    swarm.parent.mkdir(parents=True, exist_ok=True)
    swarm.write_text("no folder\n")

    assert len(_warned(push, capfd)) == 1
    assert swarm.is_file()


@pytest.mark.feature("prepush-type-proof-notice")
@pytest.mark.parametrize(
    "answer",
    [SwarmError("GitHub API: timed out"), None, [{"url": RUNS, "checkSuite": None}]],
    ids=["no-answer", "no-such-workflow", "half-an-answer"],
)
def test_github_not_answering_warns_of_nothing_and_holds_nothing(
    push: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    answer: list[dict[str, Any]] | SwarmError | None,
) -> None:
    reads = _github(monkeypatch, answer)

    assert _warned(push, capfd) == []
    assert (len(reads), _logged()) == (1, [])


@pytest.mark.feature("prepush-type-proof-notice")
@pytest.mark.wall_clock
def test_a_slow_github_is_waited_for_no_longer_than_two_seconds(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    held = Event()
    monkeypatch.setattr(merge_queue, "graphql", lambda *_, **__: {"resource": None} if held.wait(60) else {})

    asked = type_proof.Asked(type_proof.Push(("team", "repo"), "head", "tree", "eng/one", False))
    began = time.monotonic()
    assert asked.warning() == ""
    assert 1.9 < time.monotonic() - began < 10
    assert _warned(push, capfd) == []
    held.set()


@pytest.mark.feature("prepush-type-proof-notice")
def test_a_push_without_python_or_to_another_host_asks_nothing(
    push: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    reads = _github(monkeypatch, [])
    _git(push, "remote", "set-url", "origin", "https://example.com/team/repo.git")
    assert _warned(push, capfd) == []

    _git(push, "remote", "set-url", "origin", GITHUB)
    _git(push, "reset", "-q", "--hard", "base")
    _commit(push, {"README.md": "words\n"}, "words")
    assert _warned(push, capfd) == []

    assert reads == []
