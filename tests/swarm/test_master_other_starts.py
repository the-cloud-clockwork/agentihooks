import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.proc import Process
from scripts.handoff import transfers
from scripts.swarm import commands, master_launch, master_lock, reboot, snapshot, take_master
from scripts.swarm.store import MASTER, SwarmError
from tests.swarm import test_master_resume_lock as shared
from tests.swarm.test_cli import env  # noqa: F401
from tests.swarm.test_master_launch import stored_master_login, up  # noqa: F401
from tests.swarm.test_master_resume_lock import HELD, NOW, Swarm, once

swarm = shared.swarm

pytestmark = pytest.mark.unit
PATHS = ("restore", "reboot", "take")


@pytest.fixture
def starts(swarm: Swarm, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Callable[[], Any]]:
    store, runtime = swarm.store, swarm.runtime
    source = tmp_path / "snapshot.json"
    source.write_text(json.dumps({"state": store.export("sw"), "ledger": None, "worktrees": {}}))
    monkeypatch.setattr(snapshot, "ledger_source", lambda _slug: swarm.ledger)
    monkeypatch.setattr(reboot, "recorded", lambda *_: {swarm.front})
    monkeypatch.setattr(reboot, "local", lambda _agent: True)
    monkeypatch.setattr(reboot, "start_server", lambda: [])
    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    store.redis.set(store.key("sw", "boot", "workstation"), "boot-1")
    monkeypatch.setattr(take_master, "hive_of", lambda: "")
    monkeypatch.setattr(take_master, "agent_pid", lambda: 4242)
    monkeypatch.setattr(take_master, "harness_of", lambda _pid: "codex")
    monkeypatch.setattr(take_master, "argv_of", lambda _pid: ())
    monkeypatch.setattr(take_master, "PROC", tmp_path / "no-proc")
    monkeypatch.setattr(take_master, "live_session_ids", lambda _pid: [])
    monkeypatch.setattr(take_master.process, "local_namespace", lambda: "boot/pidns")
    monkeypatch.setattr(
        take_master, "processes", lambda: {4242: Process(4242, 1, 4242, 4242, 100, "S", "codex", ("codex",))}
    )
    monkeypatch.setattr(take_master, "name_session", lambda *_: True)
    monkeypatch.setattr(take_master, "pin", lambda *_: None)
    return {
        "restore": lambda: snapshot.restore(store, "sw", set(), source, runtime, now_ms=NOW),
        "reboot": lambda: reboot.boot_pass("sw", store, swarm.ledger, runtime, NOW, current="boot-2"),
        "take": lambda: take_master.take(store, "sw", "", runtime, NOW),
    }


@pytest.mark.feature("master-other-starts-take-lock")
@pytest.mark.parametrize("path", PATHS)
def test_each_start_refuses_beside_a_manual_start(
    swarm: Swarm, starts: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    answers = once(monkeypatch, swarm.runtime, "resume", starts[path])
    swarm.by_hand(master_launch.LAST)
    assert len(swarm.sessions()) == 1
    assert "master launch lock" in str(answers[0])
    assert len(swarm.store.agents("sw")) == 1


@pytest.mark.feature("master-other-starts-take-lock")
@pytest.mark.parametrize("path", PATHS)
def test_a_manual_start_refuses_beside_each_other_start(
    swarm: Swarm, starts: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    owner, method = (take_master, "name_session") if path == "take" else (swarm.runtime, "resume")
    answers = once(monkeypatch, owner, method, lambda: swarm.by_hand(master_launch.LAST))
    starts[path]()
    assert "master launch lock" in str(answers[0])
    assert len(swarm.sessions()) == (0 if path == "take" else 1)


@pytest.mark.feature("master-other-starts-take-lock")
@pytest.mark.parametrize("path", PATHS)
def test_a_held_lock_refuses_before_changing_handoff_or_seat(
    swarm: Swarm, starts: dict[str, Callable[[], Any]], path: str
) -> None:
    store = swarm.store
    store.put_handoff("sw", MASTER, "handoff to retain")
    agent = store.agents("sw")[0]
    transfer = transfers.record(store, "sw", agent, "context", "handoff to retain", NOW)
    before = store.redis.hgetall(store.key("sw", "transfers"))
    with master_lock.held(store, "sw", "manual start"):
        try:
            answer = starts[path]()
        except SwarmError as exc:
            answer = str(exc)
        assert HELD.format("manual start") in str(answer)
        assert store.handoff("sw", MASTER) == "handoff to retain"
        assert store.redis.hgetall(store.key("sw", "transfers")) == before
        assert store.seats.occupant(agent.seat).occupant == agent.name
        assert store.agents("sw") == [agent]
        assert transfer["id"]
    assert not swarm.sessions()


@pytest.mark.feature("master-other-starts-take-lock")
def test_snapshot_replacement_keeps_the_current_lease_and_discards_a_saved_one(
    swarm: Swarm, starts: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = swarm.store
    state = store.export("sw")
    key = master_lock.key(store, "sw")
    state["keys"][key] = {"type": "string", "value": "dead saved starter token"}
    for in_parts in (False, True):
        monkeypatch.setattr("scripts.swarm.restore_parts._fits_one_step", lambda *_: not in_parts)
        with master_lock.held(store, "sw", "restore"):
            token = store.redis.get(key)
            assert key not in store.export("sw")["keys"]
            store.restore("sw", state, "throwaway snapshot")
            assert store.redis.get(key) == token
        assert store.redis.get(key) is None


@pytest.mark.feature("master-other-starts-take-lock")
@pytest.mark.parametrize("path", PATHS)
def test_a_dead_holder_blocks_only_until_the_existing_lease_ends(
    swarm: Swarm, starts: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    import tests.store_double_client as clock

    at = [2_000_000_000.0]
    monkeypatch.setattr(clock.time, "time", lambda: at[0])
    key = master_lock.key(swarm.store, "sw")
    swarm.store.redis.set(key, "dead starter token", px=master_lock.LEASE_MS)
    at[0] += master_lock.LEASE_MS / 1000 - 0.001
    try:
        refused = starts[path]()
    except SwarmError as exc:
        refused = str(exc)
    assert HELD.format("dead starter") in str(refused)
    at[0] += 0.002
    starts[path]()
    assert swarm.store.redis.get(key) is None
    assert len(swarm.sessions()) == (0 if path == "take" else 1)


@pytest.mark.feature("master-other-starts-take-lock")
def test_the_fresh_check_detects_each_start_bypassing_the_existing_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import master_other_starts
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["master-other-starts-take-lock"] is master_other_starts.locked
    assert master_other_starts.locked(None, "", "")
    for module, public in ((snapshot, "restore"), (reboot, "boot_pass"), (take_master, "take")):
        with monkeypatch.context() as change:
            change.setattr(module, public, lambda *_given, **_named: [])
            assert not master_other_starts.locked(None, "", "")
