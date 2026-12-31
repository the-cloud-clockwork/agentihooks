from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import idle, waits
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("install-ends-task-wait")
COMMIT = "a" * 40
REVISION = "b" * 40
TARGET = f"https://github.com/example/project/commit/{COMMIT}"
NAME = "engineer@123456-12345"


def receipt() -> dict[str, Any]:
    return {
        "started_at": "2026-12-31T01:00:00+00:00",
        "ended_at": "2026-12-31T01:00:09+00:00",
        "steps_seconds": {"repositories": 2.0, "packages": 3.0, "install_and_rules": 4.0},
        "missing": ["init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"],
        "revisions": {"/repo": REVISION},
        "repository_urls": {"/repo": "https://github.com/example/project"},
        "init": True,
    }


def rig(monkeypatch: pytest.MonkeyPatch) -> tuple[RedisStore, Mock]:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(slug="sw", repo="https://github.com/example/project", max_eng=1, max_ci=1))
    store.put_agent("sw", AgentRecord(name=NAME, lane="eng", task="t1", seat="eng-1@sw"))
    ledger = Mock()
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", lambda: ledger)
    return store, ledger


def hold(store: RedisStore, at: int = 1798678799000) -> dict[str, Any]:
    from scripts.swarm import install_wait

    on = waits.on("install", TARGET, task="t1")
    idle.declare_wait(store.redis, "sw", NAME, at + 86400000, "", at, on=on)
    held = idle.wait(store.redis, "sw", NAME)
    assert held is not None
    install_wait.register(store.redis, "sw", NAME, "t1", held)
    return held


def end(store: RedisStore) -> list[str]:
    return waits.end_pass(
        store,
        "sw",
        {"t1": {"id": "t1", "state": "claimed", "fresh_check": "still-needed"}},
        InboxStore(store.redis),
        lambda _: None,
        1798678810000,
        lambda _: None,
    )


@pytest.mark.feature("install-ends-task-wait")
def test_existing_task_and_time_wait_validation_stays_available() -> None:
    assert waits.target_problem("task", "other", "t1", {"other": {"state": "open"}}, None) == ""
    assert waits.on("time", "2026-12-31T01:00Z")["kind"] == "time"


@pytest.mark.feature("install-ends-task-wait")
def test_install_wait_requires_own_task_and_a_full_commit_url() -> None:
    assert waits.on("install", TARGET, task="t1")["task"] == "t1"
    assert waits.target_problem("install", TARGET, "t1", {}, None) == ""
    for bad in ["HEAD", "/repo", TARGET[:-1], TARGET.replace("/commit/", "/tree/")]:
        assert waits.target_problem("install", bad, "t1", {}, None)
    with pytest.raises(SwarmError):
        waits.on("install", TARGET)


@pytest.mark.feature("install-ends-task-wait")
def test_matching_install_records_exact_receipt_before_ending_only_its_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import install_wait

    store, ledger = rig(monkeypatch)
    hold(store)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    assert end(store) == []
    observed = receipt()
    install_wait.publish(observed, [Path("/repo")])
    assert ledger.comment_beside.call_count == 1
    args = ledger.comment_beside.call_args.args
    assert args[:2] == ("sw", "t1")
    assert json.loads(args[2].split("\n", 1)[1]) == observed
    assert len(end(store)) == 1
    assert idle.wait(store.redis, "sw", NAME) is None
    ledger.update_task.assert_not_called()
    install_wait.publish(observed, [Path("/repo")])
    assert end(store) == []
    assert ledger.comment_beside.call_count == 1


@pytest.mark.parametrize("change", ["failed", "no_install", "other_repo", "newer_request", "missing_revision"])
@pytest.mark.feature("install-ends-task-wait")
def test_nonmatching_or_unproven_install_keeps_the_wait(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    from scripts.swarm import install_wait

    store, ledger = rig(monkeypatch)
    hold(store, at=1798682400000 if change == "newer_request" else 1798678799000)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    observed = receipt()
    if change == "failed":
        observed["init"] = False
    elif change == "no_install":
        observed["init"] = None
    elif change == "other_repo":
        observed["repository_urls"]["/repo"] = "https://github.com/other/project"
    elif change == "missing_revision":
        observed["revisions"] = {}
    install_wait.publish(observed, [Path("/repo")])
    assert end(store) == []
    assert idle.wait(store.redis, "sw", NAME) is not None
    ledger.comment_beside.assert_not_called()


@pytest.mark.feature("install-ends-task-wait")
def test_an_unrelated_commit_never_ends_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import install_wait

    store, ledger = rig(monkeypatch)
    hold(store)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: False)
    install_wait.publish(receipt(), [Path("/repo")])
    assert end(store) == []
    ledger.comment_beside.assert_not_called()


@pytest.mark.feature("install-ends-task-wait")
def test_task_receipt_failure_leaves_the_wait_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import install_wait

    store, ledger = rig(monkeypatch)
    hold(store)
    ledger.comment_beside.side_effect = RuntimeError("record service unavailable")
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    install_wait.publish(receipt(), [Path("/repo")])
    assert end(store) == []
    assert idle.wait(store.redis, "sw", NAME) is not None


@pytest.mark.feature("install-ends-task-wait")
def test_receipt_for_a_replaced_wait_never_resolves_the_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import install_wait

    store, ledger = rig(monkeypatch)
    hold(store)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    ledger.comment_beside.side_effect = lambda *args: idle.declare_wait(
        store.redis,
        "sw",
        NAME,
        1798765200000,
        "other work",
        1798678810000,
        on=waits.on("task", "other"),
    )
    install_wait.publish(receipt(), [Path("/repo")])
    assert end(store) == []
    assert idle.wait(store.redis, "sw", NAME)["on"]["kind"] == "task"


@pytest.mark.feature("install-ends-task-wait")
def test_wait_command_registers_its_exact_declared_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import cli, install_wait

    store, ledger = rig(monkeypatch)
    monkeypatch.setattr(cli, "_me", lambda store, args: store.agents("sw")[0])
    monkeypatch.setattr(cli, "now_ms", lambda: 1798678799000)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    args = SimpleNamespace(slug="sw", final=False, inbox=False, on=[["install", TARGET]], minutes=None, reason="")
    cli.cmd_wait(store, args)
    assert end(store) == []
    install_wait.publish(receipt(), [Path("/repo")])
    assert len(end(store)) == 1
    assert ledger.comment_beside.call_count == 1


@pytest.mark.feature("install-ends-task-wait")
def test_commit_matching_uses_real_git_ancestry_without_fetching(tmp_path: Path) -> None:
    from scripts.swarm import install_wait
    from tests.lifecycle.test_reinstall import _commit, _origin_and_clone

    _, clone = _origin_and_clone(tmp_path)
    original = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True, check=True
    ).stdout.strip()
    _commit(clone, "second.txt", "second\n")
    installed = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert install_wait.contains(clone, original, installed)
    assert not install_wait.contains(clone, installed, original)
    assert not install_wait.contains(clone, "f" * 40, installed)
