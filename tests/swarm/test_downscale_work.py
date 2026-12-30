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
    subprocess.run(["git", "init", "--initial-branch=proof-base", str(tmp_path)], check=True, capture_output=True)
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
    assert found is not None
    assert found["handoff"] == text
    downscale_work.save(store, SLUG, agent, ledger.rows["t4"], kept, NOW)
    repeated = transfers.latest_for_seat(store, SLUG, agent.task, agent.seat)
    assert repeated is not None
    assert repeated["id"] == found["id"]


@pytest.mark.feature("forced-downscale")
def test_a_successful_empty_source_scan_differs_from_an_unreadable_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    subprocess.run(["git", "init", "--initial-branch=proof-base", str(tmp_path)], check=True, capture_output=True)
    store.update(SLUG, repo=str(tmp_path))
    monkeypatch.setattr(downscale_work.snapshot, "worktrees", lambda *a: {})
    kept = downscale_work.local(store, SLUG, agent)
    assert kept["source"] == "none"
    assert kept["scan"] == "complete"
    store.update(SLUG, repo=str(tmp_path / "unreadable"))
    assert not downscale_work.local(store, SLUG, agent)


@pytest.mark.feature("forced-downscale")
def test_replacement_during_runtime_retirement_keeps_its_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    assert store.claim(SLUG, agent.task, agent.name, 60_000)
    store.redis.hset(store.key(SLUG, "started-lives"), agent.task, 1)
    replacement = replace(agent, generation=2, execution_id="replacement")
    dropped: list[str] = []

    def retire(*args: Any, **kwargs: Any) -> bool:
        monkeypatch.setattr(store, "agents_named", lambda *a: [replacement])
        return True

    monkeypatch.setattr(runtime, "retire", retire)
    monkeypatch.setattr(store, "drop_agent", lambda *a, **kw: dropped.append(agent.name))
    downscale.retire(store, SLUG, agent, ledger.rows, NOW, ledger, runtime)
    assert not dropped
    assert store.claimant(SLUG, agent.task) == agent.name
    assert store.redis.hget(store.key(SLUG, "started-lives"), agent.task) == "1"


@pytest.mark.feature("forced-downscale")
@pytest.mark.parametrize("deadline", [False, True])
def test_forced_departures_refund_the_started_claim(deadline: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    assert store.claim(SLUG, agent.task, agent.name, 60_000)
    store.redis.hset(store.key(SLUG, "started-lives"), agent.task, 1)
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    if deadline:
        monkeypatch.setattr(downscale, "preserve", lambda *a: {"worktree": "/kept", "head": "abc"})
        downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000, ledger, runtime)
    else:
        store.put_handoff(SLUG, agent.task, "cooperative handoff", envelope={"reason": "operator"})
        downscale.retire(store, SLUG, agent, ledger.rows, NOW, ledger, runtime)
    assert store.redis.hget(store.key(SLUG, "started-lives"), agent.task) == "0"
    assert not store.claimant(SLUG, agent.task)
    assert ledger.rows[agent.task]["state"] == "open"


@pytest.mark.feature("forced-downscale")
def test_a_reserved_but_unsent_departure_is_delivered_once_on_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import downscale
    from tests.swarm.test_forced_downscale import asks

    store, ledger, _ = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    send = InboxStore.send

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("interrupted before inbox write")

    monkeypatch.setattr(InboxStore, "send", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    request = downscale.requests(store, SLUG)["engineer-4"]
    monkeypatch.setattr(InboxStore, "send", send)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW + 1)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW + 2)
    assert [item.id for item in asks(store)] == [request["item"]]


@pytest.mark.feature("forced-downscale")
def test_same_cap_cancellation_during_selection_sends_no_departure(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale
    from tests.swarm.test_forced_downscale import asks

    store, ledger, _ = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    select = downscale.select

    def cancelled(*args: Any) -> Any:
        downscale.cancel(store, SLUG)
        return select(*args)

    monkeypatch.setattr(downscale, "select", cancelled)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    assert not asks(store)


@pytest.mark.feature("forced-downscale")
def test_expert_recovery_retains_the_mission_and_transfer(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from scripts.swarm import expert_lineage, expert_seat

    store, _, _ = seeded()
    expert = replace(store.agents_named(SLUG, ["engineer-4"])[0], lane="expert")
    monkeypatch.setattr(expert_lineage, "get", lambda *a: object())
    mission = downscale_work.recovery_text(SLUG, expert, {"head": "abc"}).replace("assigned task", "expert mission")
    monkeypatch.setattr(expert_seat, "_recovery", lambda *a: mission)
    downscale_work.save(store, SLUG, expert, {}, {"worktree": "/kept", "head": "abc"}, NOW)
    assert store.handoff(SLUG, expert.task) == mission
    transfer = transfers.latest_for_seat(store, SLUG, expert.task, expert.seat)
    assert transfer is not None
    assert transfer["handoff"] == mission
    assert transfer["next"]


@pytest.mark.feature("forced-downscale")
def test_only_active_forced_requests_publish_retained_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    kept = {"worktree": "/kept", "head": "abc"}
    monkeypatch.setattr(downscale_work, "local", lambda *a: kept)
    assert downscale_work.reported(store.redis, SLUG, agent) == {}
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    assert downscale_work.reported(store.redis, SLUG, agent) == {"work": kept, "slug": SLUG, "name": agent.name}
    downscale.cancel(store, SLUG)
    assert downscale_work.reported(store.redis, SLUG, agent) == {}
