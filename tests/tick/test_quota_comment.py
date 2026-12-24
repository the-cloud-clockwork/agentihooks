import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import capacity, quota_notice, tick, timing
from scripts.swarm.ledger_client import LedgerUnreachable
from scripts.tick import cpu_worker, quota_path
from scripts.tick.deadline import Deadline
from tests.tick.test_quota_integration import inline
from tests.tick.test_quota_integration import real_parent as quota_parent
from tests.tick.test_quota_integration import store as quota_store

store = quota_store
real_parent = quota_parent


@pytest.fixture
def parent(real_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    real_parent.lock = threading.Lock()
    monkeypatch.setattr(tick, "PLACING", real_parent.lock)
    monkeypatch.setattr(cpu_worker.WORKER, "run", inline)
    return real_parent


def refresh(parent: SimpleNamespace, now_ms: int, runtime: Any = None) -> list[str]:
    config = parent.store.config("sw")
    found = runtime or parent.runtime
    return quota_path.refresh("sw", config, parent.store, parent.ledger, found, now_ms, Deadline.after(60))


@pytest.mark.feature("quota-comment-after-placement-lock")
@pytest.mark.parametrize("path", ["worker", "inline"])
def test_one_change_sends_one_comment_with_the_lock_free_and_the_decision_stored(
    parent: SimpleNamespace, path: str
) -> None:
    sent: list[tuple[bool, int, str]] = []

    def comment(slug: str, task_id: str, text: str, by: str) -> None:
        sent.append((parent.lock.locked(), capacity.read(parent.store, slug)["at"], text))

    parent.ledger.comment = comment
    runtime = SimpleNamespace(quota_capacity=parent.runtime.quota_capacity) if path == "inline" else None

    actions = refresh(parent, 1000, runtime)
    refresh(parent, 2000, runtime)

    text = capacity.status_line(capacity.read(parent.store, "sw"))
    assert text in actions
    assert sent == [(False, 1000, text)]


@pytest.mark.feature("quota-comment-after-placement-lock")
@pytest.mark.parametrize("error", [LedgerUnreachable, RuntimeError])
def test_a_failed_comment_keeps_the_actions_and_the_stored_decision(
    parent: SimpleNamespace, capsys: pytest.CaptureFixture[str], error: type[Exception]
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise error("no answer")

    parent.ledger.comment = fail

    actions = refresh(parent, 1000)

    stored = capacity.read(parent.store, "sw")
    assert stored["at"] == 1000
    assert capacity.status_line(stored) in actions
    assert "quota comment dropped, the step goes on: no answer\n" in capsys.readouterr().err
    assert not parent.lock.locked()


@pytest.mark.feature("quota-comment-after-placement-lock")
def test_a_failed_notice_still_sends_the_comment_of_the_stored_decision(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any) -> list[str]:
        raise TimeoutError("inbox gave no answer")

    monkeypatch.setattr(quota_notice, "notices", fail)

    with pytest.raises(TimeoutError, match="^inbox gave no answer$"):
        refresh(parent, 1000)

    assert [text for _, text, _ in parent.ledger.comments] == [capacity.status_line(capacity.read(parent.store, "sw"))]


@pytest.mark.feature("quota-comment-after-placement-lock")
def test_the_pass_record_times_the_comment_only_when_one_is_sent(
    parent: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    def comments_timed(now_ms: int) -> int:
        with timing.tick("sw"):
            refresh(parent, now_ms)
        rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
        return sum(row.get("step") == "quota comment" and row["phase"] == "finished" for row in rows)

    assert [comments_timed(1000), comments_timed(2000)] == [1, 0]
