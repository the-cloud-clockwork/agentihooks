import json
from typing import Any

import fakeredis
import pytest

from scripts.swarm import fresh_proof, merge_queue, store
from scripts.swarm_ledger import ledger_tasks

PULL = "https://github.com/example/project/pull/42"
COMMIT = "https://github.com/example/project/commit/" + "a" * 40


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> fakeredis.FakeRedis:
    client = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(store, "connect", lambda environ=None: store.RedisStore(client))
    return client


def files(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, str]]) -> None:
    def read(path: str, run: Any) -> Any:
        return {"files": rows} if "/commits/" in path else rows

    monkeypatch.setattr(merge_queue, "rest", read)


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("url", [PULL, COMMIT])
@pytest.mark.parametrize("ledger", [False, True])
def test_unmarked_runtime_landing_requires_a_named_fresh_check(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis, url: str, ledger: bool
) -> None:
    files(monkeypatch, [{"filename": "scripts/swarm/done_gate.py"}])
    task = {"id": "t1", "pr_url": url}
    refusal = ledger_tasks.fresh_refusal("s", task) if ledger else fresh_proof.require(redis, "s", task)
    assert "registered fresh session check" in refusal
    assert fresh_proof.FIELD in refusal
    assert "fresh-receipt-rule" in refusal


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("url", [PULL, COMMIT])
def test_documentation_and_tests_only_landings_remain_exempt(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis, url: str
) -> None:
    files(
        monkeypatch,
        [
            {"filename": "docs/reference/guide.md"},
            {"filename": "README.md"},
            {"filename": "tests/swarm/test_done_gate.py"},
            {"filename": "feature-map.d/entry.json"},
        ],
    )
    task = {"id": "t1", "pr_url": url}
    assert fresh_proof.require(redis, "s", task) == ""
    assert ledger_tasks.fresh_refusal("s", task) == ""
    assert redis.hlen(fresh_proof.PENDING) == 0


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    "row",
    [
        {"filename": "profiles/engineer/CLAUDE.md"},
        {"filename": "settings.base.json"},
        {"filename": "docs/old.py", "previous_filename": "scripts/old.py", "status": "renamed"},
        {"filename": "scripts/old.py", "status": "removed"},
    ],
)
def test_runtime_text_and_removed_or_renamed_code_require_proof(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis, row: dict[str, str]
) -> None:
    files(monkeypatch, [{"filename": "docs/guide.md"}, row])
    assert "registered fresh session check" in fresh_proof.require(redis, "s", {"id": "t1", "pr_url": COMMIT})


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("url", [PULL, COMMIT])
def test_runtime_change_after_the_first_file_page_is_checked(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis, url: str
) -> None:
    reads = []

    def read(path: str, run: Any) -> Any:
        reads.append(path)
        rows = [{"filename": f"docs/{n}.md"} for n in range(100)]
        if "page=2" in path:
            rows = [{"filename": "hooks/hook_manager.py"}]
        return {"files": rows} if "/commits/" in path else rows

    monkeypatch.setattr(merge_queue, "rest", read)
    assert "registered fresh session check" in fresh_proof.require(redis, "s", {"id": "t1", "pr_url": url})
    assert len(reads) == 2


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("ledger", [False, True])
def test_unreadable_landed_evidence_refuses_completion(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis, ledger: bool
) -> None:
    def unavailable(path: str, run: Any) -> Any:
        raise store.SwarmError("GitHub unavailable")

    monkeypatch.setattr(merge_queue, "rest", unavailable)
    task = {"id": "t1", "pr_url": COMMIT}
    refusal = ledger_tasks.fresh_refusal("s", task) if ledger else fresh_proof.require(redis, "s", task)
    assert "landed changes" in refusal
    assert "GitHub unavailable" in refusal


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_inferred_requirement_uses_the_existing_pending_and_receipt_contract(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis
) -> None:
    files(monkeypatch, [{"filename": "hooks/hook_manager.py"}])
    task = {"id": "t1", "pr_url": COMMIT, "fresh_check": "fresh-receipt-rule"}
    assert "waits for a session started after its release" in fresh_proof.require(redis, "s", task)
    assert json.loads(redis.hget(fresh_proof.PENDING, "s/t1"))["pr_url"] == COMMIT
    receipt = {"passed": True, "check": task["fresh_check"], "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    redis.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps(receipt))
    assert fresh_proof.require(redis, "s", task) == ""
    assert ledger_tasks.fresh_refusal("s", task) == ""
