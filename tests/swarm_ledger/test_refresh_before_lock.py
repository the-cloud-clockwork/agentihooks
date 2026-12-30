from typing import Any

import pytest

from tests.swarm_ledger.test_copy_before_lock import SECOND, STAMPS, STORE, Held
from tests.swarm_ledger.test_copy_before_lock import repo as repo
from tests.swarm_ledger.test_repository_outbox import CHAT

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("at_lock", [False, True])
@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
def test_preparation_catches_a_second_writer_before_locking_and_keeps_the_final_delta(
    repo: Any, monkeypatch: pytest.MonkeyPatch, at_lock: bool
) -> None:
    other = STORE(repo.path)
    current = repo.current
    pending = ["before"]

    def overtaken(slug: str) -> Any:
        entry = current(slug)
        if pending:
            name = pending.pop()
            other.apply_ops(slug, ops=[{**CHAT, "id": name, "text": name}])
        return entry

    monkeypatch.setattr(repo, "current", overtaken)
    lock = type(repo.domain.LOCK.ledger("ledger"))
    acquire = lock.acquire
    last: list[str] = []
    prepare = repo._prepare

    def prepared(slug: str) -> Any:
        ready = prepare(slug)
        if at_lock:
            last.append("at lock")
        return ready

    monkeypatch.setattr(repo, "_prepare", prepared)

    def acquired(ledger: Any) -> bool:
        if last:
            name = last.pop()
            other.apply_ops("ledger", ops=[{**CHAT, "id": name, "text": name}])
        return acquire(ledger)

    monkeypatch.setattr(lock, "acquire", acquired)
    held = Held(monkeypatch, repo)
    refreshed = repo._refreshed
    deltas: list[int] = []

    def refreshing(connection: Any, slug: str, cached: Any, generation: int) -> Any:
        if held.holder:
            deltas.append(generation - cached.generation)
        return refreshed(connection, slug, cached, generation)

    monkeypatch.setattr(repo, "_refreshed", refreshing)
    repo.apply_ops("ledger", ops=[SECOND])
    assert deltas == ([1] if at_lock else [])
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]] == [
        "before",
        *(["at lock"] if at_lock else []),
        "again",
    ]
    assert stored == repo.get_document("ledger") == STAMPS.cached(repo).writer


@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
def test_a_writer_continuously_overtaken_during_preparation_still_commits(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = STORE(repo.path)
    current = repo.current
    preparations: list[str] = []

    def overtaken(slug: str) -> Any:
        entry = current(slug)
        name = f"rival-{len(preparations)}"
        preparations.append(name)
        assert len(preparations) <= 5, "preparation must be bounded"
        other.apply_ops(slug, ops=[{**CHAT, "id": name, "text": name}])
        return entry

    monkeypatch.setattr(repo, "current", overtaken)
    repo.apply_ops("ledger", ops=[SECOND])
    assert 1 < len(preparations) <= 5
    monkeypatch.setattr(repo, "current", current)
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]] == [*preparations, "again"]
    assert stored == repo.get_document("ledger") == STAMPS.cached(repo).writer
