import json
from typing import Any

from scripts.ci_lab.head_index import HeadIndex

LIVE = "agentihooks-ci:live"
ORIGINS = "agentihooks-ci:origins"
HEAD_A = "a" * 40
HEAD_B = "b" * 40


def fake_redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def _index() -> HeadIndex:
    return HeadIndex(fake_redis(), LIVE, ORIGINS)


def _origin(head: str) -> str:
    return json.dumps({"tier": 0, "repo": "the-cloud-clockwork/agentihooks", "head": head, "ref": "refs/pull/1"})


def _join(index: HeadIndex, run: str, head: str, origin: str, lane: str) -> None:
    with index.client.pipeline() as pipe:
        index.join(pipe, run, head, origin, lane)
        pipe.execute()


def test_runs_returns_no_members_for_an_unseen_head() -> None:
    assert _index().runs(HEAD_A) == set()


def test_join_records_the_origin_live_set_head_set_and_lane() -> None:
    index = _index()
    origin = _origin(HEAD_A)
    _join(index, "run-1", HEAD_A, origin, "lane-key")
    assert index.client.hget(ORIGINS, "run-1") == origin
    assert index.client.smembers(LIVE) == {"run-1"}
    assert index.runs(HEAD_A) == {"run-1"}
    assert index.client.get("lane-key") == "run-1"


def test_join_keeps_every_run_of_a_shared_head() -> None:
    index = _index()
    _join(index, "run-1", HEAD_A, _origin(HEAD_A), "lane-1")
    _join(index, "run-2", HEAD_A, _origin(HEAD_A), "lane-2")
    assert index.runs(HEAD_A) == {"run-1", "run-2"}


def test_leave_removes_the_run_from_live_and_its_recorded_head() -> None:
    index = _index()
    _join(index, "run-1", HEAD_A, _origin(HEAD_A), "lane-key")
    pipe = index.client.pipeline()
    index.leave(pipe, "run-1")
    pipe.execute()
    assert index.client.smembers(LIVE) == set()
    assert index.runs(HEAD_A) == set()


def test_leave_only_touches_the_recorded_heads_run() -> None:
    index = _index()
    _join(index, "run-1", HEAD_A, _origin(HEAD_A), "lane-1")
    _join(index, "run-2", HEAD_B, _origin(HEAD_B), "lane-2")
    pipe = index.client.pipeline()
    index.leave(pipe, "run-1")
    pipe.execute()
    assert index.runs(HEAD_A) == set()
    assert index.runs(HEAD_B) == {"run-2"}


def test_leave_with_no_recorded_origin_only_leaves_the_live_set() -> None:
    index = _index()
    index.client.sadd(LIVE, "run-1")
    pipe = index.client.pipeline()
    index.leave(pipe, "run-1")
    pipe.execute()
    assert index.client.smembers(LIVE) == set()


def test_backfill_indexes_every_run_under_its_own_origins_head() -> None:
    index = _index()
    origins = {"run-1": {"head": HEAD_A}, "run-2": {"head": HEAD_B}, "run-3": {"head": HEAD_A}}
    index.backfill(origins)
    assert index.runs(HEAD_A) == {"run-1", "run-3"}
    assert index.runs(HEAD_B) == {"run-2"}
