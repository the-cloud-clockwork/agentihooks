from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import downscale_work
from tests.swarm.test_forced_downscale import NOW, SLUG, seeded


@pytest.mark.feature("forced-downscale")
def test_retention_keeps_the_commit_and_uncommitted_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, _ = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    source = tmp_path / "work.txt"
    source.write_text("committed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "work.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=Proof",
            "-c",
            "user.email=proof@example.invalid",
            "commit",
            "-m",
            "work",
        ],
        check=True,
        capture_output=True,
    )
    head = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    source.write_text("uncommitted\n")
    monkeypatch.setattr(downscale_work.snapshot, "worktrees", lambda *a: {agent.name: str(tmp_path)})
    kept = downscale_work.local(store, SLUG, agent)
    assert kept["head"] == head
    assert source.read_text() == "uncommitted\n"
    assert kept["worktree"] == str(tmp_path)


@pytest.mark.feature("forced-downscale")
def test_recovery_retries_an_interrupted_transfer_without_losing_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    store, ledger, _ = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    kept = {"worktree": "/kept", "head": "abc", "pushed": False}
    record = transfers.record

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("interrupted before transfer")

    monkeypatch.setattr(transfers, "record", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        downscale_work.save(store, SLUG, agent, ledger.rows["t4"], kept, NOW)
    text = store.handoff(SLUG, agent.task)
    assert text
    monkeypatch.setattr(transfers, "record", record)
    downscale_work.save(store, SLUG, agent, ledger.rows["t4"], kept, NOW)
    found = transfers.latest_for_seat(store, SLUG, agent.task, agent.seat)
    assert found["handoff"] == text
    downscale_work.save(store, SLUG, agent, ledger.rows["t4"], kept, NOW)
    assert transfers.latest_for_seat(store, SLUG, agent.task, agent.seat)["id"] == found["id"]
