import contextlib
import json
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import github_reads, run_wait
from tests.swarm.test_run_wait_rate_limit import GRAPHQL_RESET, NOW, RESET, RUN, github  # noqa: F401

pytestmark = pytest.mark.unit


def _together(monkeypatch: pytest.MonkeyPatch, target: str, writes: Sequence[Callable[[], object]]) -> list[Any]:
    """The body each of the writes moved onto target, once every one of them had staged its own."""
    real, staged, moved = os.replace, Barrier(len(writes), timeout=10), []

    def replace(source: str | Path, destination: str | Path) -> None:
        if Path(destination).name == target:
            staged.wait()
            moved.append(json.loads(Path(source).read_text()))
            staged.wait()
        real(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    with ThreadPoolExecutor(len(writes)) as threads:
        for write in [threads.submit(write) for write in writes]:
            write.result()
    return moved


def _refuse_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    def replace(source: str | Path, destination: str | Path) -> None:
        raise OSError(f"no move onto {destination}")

    monkeypatch.setattr(os, "replace", replace)


@pytest.mark.feature("github-reads-staging-per-write")
def test_two_threads_writing_one_cache_entry_each_move_their_own_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    runs = [{"status": "queued"}, {"status": "in_progress", "name": "long " * 5_000}]
    entry = github_reads.home() / f"{github_reads._key(RUN)}.json"
    writes = [lambda found=found: github_reads.run(RUN, NOW, lambda: found) for found in runs]
    moved = _together(monkeypatch, entry.name, writes)
    assert sorted((body["run"] for body in moved), key=len) == runs
    assert json.loads(entry.read_text()) in moved
    assert list(entry.parent.iterdir()) == [entry]


@pytest.mark.feature("github-reads-staging-per-write")
def test_two_threads_holding_the_backoff_each_move_their_own_record(
    github: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.graphql["reset"] = GRAPHQL_RESET
    monkeypatch.setattr(run_wait, "file_lock", lambda path, blocking: contextlib.nullcontext())
    writes = [lambda endpoint=endpoint: run_wait.hold(endpoint) for endpoint in (RUN, "graphql")]
    moved = _together(monkeypatch, "github-backoff.json", writes)
    assert sorted(body["until"] for body in moved) == [RESET, GRAPHQL_RESET]
    assert run_wait._held_until() in (RESET, GRAPHQL_RESET)
    assert {path.name for path in github.home.glob("*github-backoff.json*")} == {
        "github-backoff.json",
        "github-backoff.jsonl",
    }


@pytest.mark.feature("github-reads-staging-per-write")
def test_a_failed_move_leaves_no_staging_file(
    github: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "a token")
    _refuse_moves(monkeypatch)
    assert github_reads.run(RUN, NOW, lambda: {"status": "queued"}) == {"status": "queued"}
    assert run_wait.hold(RUN) == RESET
    with pytest.raises(OSError, match="no move onto"):
        github_reads.job_log(f"{RUN}/logs", lambda: "the log")
    left = [*github_reads.home().iterdir(), *github.home.glob("*github-backoff.json*")]
    assert [path.name for path in left if path.suffix not in (".lock", ".jsonl")] == []
