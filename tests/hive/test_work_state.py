import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive.orders import Ack, CommandOrder
from scripts.swarm import lease
from tests.hive.test_orders import setup as setup


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Worker",
            "-c",
            "user.email=worker@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def tree(setup: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    remote = tmp_path / "origin.git"
    primary = tmp_path / "primary"
    primary.mkdir()
    git(tmp_path, "init", "--bare", str(remote))
    git(primary, "init", "-b", "dev")
    (primary / "work.txt").write_text("published\n")
    git(primary, "add", "work.txt")
    git(primary, "commit", "-m", "Published work")
    git(primary, "remote", "add", "origin", str(remote))
    git(primary, "push", "-u", "origin", "dev")
    root = tmp_path / "worktrees"
    path = root / "repo" / setup.agent.name.replace("@", "-")
    path.parent.mkdir(parents=True)
    git(primary, "worktree", "add", "-b", "worker", str(path))
    monkeypatch.setenv("WORKTREE_ROOT", str(root))
    return path


def ask(setup: SimpleNamespace, **changes: Any) -> Ack:
    agent = setup.agent
    order = CommandOrder("work-state-probe", "work_state", "fixture", agent.name, agent.execution_id, agent.generation)
    order = replace(order, **changes)
    assert setup.orders.command("host", order) is None
    assert setup.consumer.poll_commands() == 1
    answer = setup.orders.command("host", order)
    assert answer is not None
    setup.runtime.terminate.assert_not_called()
    return answer


@pytest.mark.parametrize("state", ["clean", "dirty", "unpushed"])
@pytest.mark.feature("seat-priority-work-safety")
def test_the_own_hive_reads_actual_worker_work_instead_of_the_requested_path(
    setup: SimpleNamespace, tree: Path, state: str
) -> None:
    if state != "clean":
        (tree / "work.txt").write_text("private work\n")
    if state == "unpushed":
        git(tree, "add", "work.txt")
        git(tree, "commit", "-m", "Unpublished work")
    before = lease.now_ms(setup.store)

    answer = ask(setup, text=str(tree.parent / "somebody-else"))

    assert answer.status == "done"
    state_read = getattr(answer, "work_state", {})
    assert state_read == {
        "execution_id": setup.agent.execution_id,
        "generation": setup.agent.generation,
        "observed_at": state_read.get("observed_at"),
        "known": True,
        "dirty": state == "dirty",
        "unpushed": state == "unpushed",
    }
    assert before <= state_read["observed_at"] <= lease.now_ms(setup.store)
    assert "private work" not in answer.encode()


@pytest.mark.feature("seat-priority-work-safety")
def test_a_missing_worker_worktree_is_an_unknown_answer(
    setup: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "missing"))

    answer = ask(setup)

    assert answer.status == "done"
    assert getattr(answer, "work_state", {}).get("known") is False


@pytest.mark.parametrize("changed", ["name", "generation", "hive"])
@pytest.mark.feature("seat-priority-work-safety")
def test_a_work_probe_cannot_read_another_worker_or_a_replaced_execution(
    setup: SimpleNamespace, tree: Path, changed: str
) -> None:
    agent = setup.agent
    order = CommandOrder("work-state-probe", "work_state", "fixture", agent.name, agent.execution_id, agent.generation)
    if changed == "name":
        order = replace(order, name="another")
    elif changed == "generation":
        order = replace(order, generation=agent.generation + 1)
    else:
        setup.consumer.hive = "elsewhere"

    answer = setup.consumer.command(order)

    assert answer.status == "failed"
    assert not getattr(answer, "work_state", {})
    setup.runtime.terminate.assert_not_called()


@pytest.mark.feature("seat-priority-work-safety")
def test_a_queued_work_probe_past_its_live_window_reads_no_work(
    setup: SimpleNamespace, tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import COMMAND_LIVE_MS

    agent = setup.agent
    order = CommandOrder("stale-work", "work_state", "fixture", agent.name, agent.execution_id, agent.generation)
    sent = 1_000_000
    server = sent + COMMAND_LIVE_MS + 1
    setup.redis.xadd(setup.orders.commands("host"), {"order": order.encode()}, id=f"{sent}-0")
    monkeypatch.setattr(setup.redis, "time", lambda: (server // 1_000, (server % 1_000) * 1_000))
    monkeypatch.setattr(lease, "now_ms", lambda store: server - 900_000)

    assert setup.consumer.poll_commands() == 1

    answer = setup.orders.command_ack("host", order.id)
    assert answer is not None and answer.failure == "expired"
    assert not getattr(answer, "work_state", {})
    setup.runtime.terminate.assert_not_called()


@pytest.mark.parametrize("marker", ["index.lock", "MERGE_HEAD", "locked"])
@pytest.mark.feature("seat-priority-work-safety")
def test_an_unfinished_git_operation_protects_the_worker(setup: SimpleNamespace, tree: Path, marker: str) -> None:
    from hooks.lifecycle.lease import admin_dir

    admin = admin_dir(tree)
    assert admin is not None
    (admin / marker).write_text("held")

    answer = ask(setup)

    assert getattr(answer, "work_state", {}).get("known") is False
