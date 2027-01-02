import json
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import landing_asks_writer_lock_proof
from scripts.swarm import landing, merge_queue
from scripts.swarm.store import SwarmError
from tests.swarm.test_landing import Bench, bench, commit, git

__all__ = ["bench"]

pytestmark = pytest.mark.unit
RUN = "https://github.com/team/repo/actions/runs/19"


@pytest.fixture
def writer(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> tuple[Bench, list[dict[str, Any]], list[str]]:
    declared = {"writer-lock": {"paths": ["scripts", "tests/swarm_ledger", "pyproject.toml"]}}
    (bench.other / ".github").mkdir()
    bench.move(".github/input-keys.json", json.dumps(declared))
    git(bench.root, "fetch", "-q", "origin", "dev")
    git(bench.root, "rebase", "-q", "origin/dev")
    runs: list[dict[str, Any]] = []
    asked: list[str] = []

    def read(path: str, run: Any) -> dict[str, Any]:
        asked.append(path)
        return {"workflow_runs": runs}

    monkeypatch.setattr(landing, "_asked", lambda root: None)
    monkeypatch.setattr(landing.publish_queue, "github", lambda remote: ("team", "repo"))
    monkeypatch.setattr(merge_queue, "rest", read)
    return bench, runs, asked


def _commit(root: Path, name: str, text: str) -> str:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    return commit(root, name, text)


def _green(bench: Bench) -> dict[str, Any]:
    return {
        "head_sha": git(bench.root, "rev-parse", "HEAD"),
        "head_branch": "engineer-test",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "html_url": RUN,
    }


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_changed_input_without_a_run_refuses_and_names_the_branch_command(writer: Any) -> None:
    bench, _, asked = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    before = bench.dev()
    with pytest.raises(SwarmError, match="gh workflow run writer-lock.yml --ref engineer-test"):
        bench.land()
    assert bench.dev() == before
    assert len(asked) == 1
    assert "repos/team/repo/actions/workflows/writer-lock.yml/runs" in asked[0]


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_a_green_writer_run_for_the_same_branch_and_content_lands(writer: Any) -> None:
    bench, runs, asked = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    runs.append(_green(bench))
    landed = bench.land()
    assert bench.dev() == landed["head"]
    assert len(asked) == 1


@pytest.mark.parametrize("name", ["notes.md", "scripts-other/notes.md", "tests/swarm_ledger_other/test.txt"])
@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_another_change_asks_for_no_writer_run(writer: Any, name: str) -> None:
    bench, _, asked = writer
    _commit(bench.root, name, "words\n")
    assert bench.land()["head"] == bench.dev()
    assert asked == []


@pytest.mark.parametrize(
    "change",
    [
        {"conclusion": "failure"},
        {"status": "in_progress", "conclusion": None},
        {"conclusion": "skipped"},
        {"conclusion": "cancelled"},
        {"head_branch": "other"},
        {"event": "push"},
    ],
)
@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_a_red_running_skipped_or_other_branch_run_refuses(writer: Any, change: dict[str, Any]) -> None:
    bench, runs, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    runs.append(_green(bench) | change)
    with pytest.raises(SwarmError, match="writer.lock"):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_an_input_change_after_the_green_run_refuses(writer: Any) -> None:
    bench, runs, _ = writer
    _commit(bench.root, "scripts/writer.txt", "first\n")
    runs.append(_green(bench))
    _commit(bench.root, "scripts/writer.txt", "second\n")
    with pytest.raises(SwarmError, match="writer.lock"):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_a_newer_red_run_does_not_reuse_an_old_green_run(writer: Any) -> None:
    bench, runs, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    green = _green(bench)
    runs.extend([green | {"conclusion": "failure"}, green])
    with pytest.raises(SwarmError, match=RUN):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_unrelated_development_content_preserves_the_green_input_proof(writer: Any) -> None:
    bench, runs, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    runs.append(_green(bench))
    bench.move("notes.md", "unrelated\n")
    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_rebased_writer_content_requires_another_green_run(writer: Any) -> None:
    bench, runs, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    runs.append(_green(bench))
    bench.move("scripts/other.txt", "rebase changes writer inputs\n")
    with pytest.raises(SwarmError, match="writer.lock"):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_unreadable_github_refuses_the_writer_landing(writer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    bench, _, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")

    def unavailable(*args: Any) -> None:
        raise SwarmError("GitHub unavailable")

    monkeypatch.setattr(merge_queue, "rest", unavailable)
    with pytest.raises(SwarmError, match="gh workflow run writer-lock.yml"):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_the_registered_check_sees_missing_green_and_unrelated_landings() -> None:
    from scripts.swarm import fresh_proof

    check = fresh_proof.CHECKS["landing-asks-writer-lock-proof"]
    assert check is landing_asks_writer_lock_proof.asks
    assert check()


@pytest.mark.feature("landing-asks-writer-lock-proof")
@pytest.mark.parametrize("refuse", [False, True])
def test_the_registered_check_rejects_always_pass_and_always_refuse(
    monkeypatch: pytest.MonkeyPatch, refuse: bool
) -> None:
    from scripts.ci_prepush import writer_lock_proof
    from scripts.swarm import fresh_proof

    def broken(root: Path, base: str) -> None:
        if refuse:
            raise SwarmError("always refuses")

    monkeypatch.setattr(writer_lock_proof, "require", broken)
    assert not fresh_proof.CHECKS["landing-asks-writer-lock-proof"]()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_deleting_the_registry_cannot_exempt_a_changed_writer_input(writer: Any) -> None:
    bench, _, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    git(bench.root, "rm", ".github/input-keys.json")
    git(bench.root, "commit", "-qm", "remove declarations")
    with pytest.raises(SwarmError, match="writer.lock"):
        bench.land()


@pytest.mark.feature("landing-asks-writer-lock-proof")
def test_narrowing_the_registry_cannot_exempt_a_changed_writer_input(writer: Any) -> None:
    bench, _, _ = writer
    _commit(bench.root, "scripts/writer.txt", "changed\n")
    _commit(bench.root, ".github/input-keys.json", json.dumps({"writer-lock": {"paths": ["profiles"]}}))
    with pytest.raises(SwarmError, match="writer.lock"):
        bench.land()
