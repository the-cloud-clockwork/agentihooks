"""An ended join report leaves the table a beat reads, and stays readable by its execution for a grace period."""

import json
from typing import Any

import pytest

from scripts.hive import join_report
from scripts.swarm.store import AgentRecord
from tests.hive.test_join_report import passing

HIVE = "worker"
AT = 1_800_000_000_000
DAY = 86_400_000


@pytest.fixture(autouse=True)
def _every_running_report_is_live(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        join_report,
        "running_executions",
        lambda redis, reports: {(report["slug"], report["execution_id"], report["generation"]) for report in reports},
    )


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def _agent(name: str) -> AgentRecord:
    return AgentRecord(name, "eng", "task", execution_id=name, hive=HIVE)


def _left(redis: Any, name: str, ended_at: int) -> dict[str, Any]:
    """The ended row an older release left in the table."""
    started = join_report.start(redis, "sw", _agent(name), "session", passing(), {}, AT - 2 * DAY)
    row = {**started, "ended_at": ended_at, "exit_reason": "logout", "status": "ended"}
    redis.hset(join_report.key(HIVE), name, json.dumps(row))
    return row


def _table(redis: Any) -> dict[str, Any]:
    return {name: json.loads(raw) for name, raw in redis.hgetall(join_report.key(HIVE)).items()}


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_an_ended_report_leaves_the_table_and_is_read_for_a_day(redis: Any) -> None:
    for name in ("ended", "open"):
        join_report.start(redis, "sw", _agent(name), "session", passing(), {}, AT)
    ended = join_report.end(redis, HIVE, "ended", "session", "logout", "exited", AT + 1)
    assert [report["agent"] for report in join_report.listing(redis, HIVE)] == ["open"]
    assert join_report.read(redis, _agent("ended")) == ended
    [kept] = redis.scan_iter(f"{join_report.key(HIVE)}:*")
    assert DAY - 60_000 < redis.pttl(kept) <= DAY


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_new_session_of_the_same_execution_is_read_before_its_ended_report(redis: Any) -> None:
    join_report.start(redis, "sw", _agent("one"), "old", passing(), {}, AT)
    join_report.end(redis, HIVE, "one", "old", "logout", 0, AT + 1)
    started = join_report.start(redis, "sw", _agent("one"), "new", passing(), {}, AT + 2)
    assert join_report.read(redis, _agent("one")) == started
    assert join_report.end(redis, HIVE, "one", "old", "late", 0, AT + 3) == {}
    assert join_report.read(redis, _agent("one")) == started


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_later_end_of_the_same_session_replaces_the_reason(redis: Any) -> None:
    join_report.start(redis, "sw", _agent("one"), "session", passing(), {}, AT)
    join_report.end(redis, HIVE, "one", "session", join_report.GONE, "ended", AT + 1)
    ended = join_report.end(redis, HIVE, "one", "session", "logout", 0, AT + 2)
    assert (ended["exit_reason"], ended["status"], ended["ended_at"]) == ("logout", 0, AT + 2)
    assert join_report.read(redis, _agent("one")) == ended


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_an_end_watches_the_table_and_the_ended_report_it_writes(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    join_report.start(redis, "sw", _agent("one"), "session", passing(), {}, AT)
    watched: list[tuple[str, ...]] = []
    opened = redis.pipeline

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = opened(*args, **kwargs)
        watch = pipe.watch

        def seen(*names: str) -> Any:
            watched.append(names)
            return watch(*names)

        pipe.watch = seen
        return pipe

    monkeypatch.setattr(redis, "pipeline", pipeline)
    join_report.end(redis, HIVE, "one", "session", "logout", 0, AT + 1)
    assert watched == [(join_report.key(HIVE), join_report.ended_key(HIVE, "one"))]


class _Pipe:
    def __init__(self) -> None:
        self.transactions: list[Any] = []
        self.sets: list[tuple[Any, ...]] = []

    def pipeline(self, transaction: Any = True) -> "_Pipe":
        self.transactions.append(transaction)
        return self

    def __enter__(self) -> "_Pipe":
        return self

    def __exit__(self, *error: object) -> None:
        pass

    def set(self, name: str, value: str, px: int, nx: Any = None) -> None:
        self.sets.append((name, value, px, nx))

    def execute(self) -> None:
        self.sets.append(("executed",))


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_moved_report_keeps_its_last_millisecond_and_never_replaces_a_newer_one() -> None:
    pipe: Any = _Pipe()
    rows = {"last": "row of last", "over": "row of over", "open": "row of open"}

    join_report.keep_ended(pipe, HIVE, rows, {"last": AT - DAY + 1, "over": AT - DAY, "open": None}, AT)

    assert pipe.sets == [(join_report.ended_key(HIVE, "last"), "row of last", 1, True), ("executed",)]
    [transaction] = pipe.transactions
    assert transaction is False


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_beat_clears_the_ended_rows_an_older_release_left_in_the_table(redis: Any) -> None:
    started = join_report.start(redis, "sw", _agent("open"), "session", passing(), {}, AT)
    recent = _left(redis, "recent", AT - DAY + 60_000)
    _left(redis, "old", AT - DAY)
    join_report.heartbeat(redis, HIVE, AT)
    assert _table(redis) == {"open": started}
    assert join_report.read(redis, _agent("recent")) == recent
    assert join_report.read(redis, _agent("old")) == {}
    [kept] = redis.scan_iter(f"{join_report.key(HIVE)}:*")
    assert 0 < redis.pttl(kept) <= 60_000


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_beat_clears_a_table_that_holds_ended_rows_only(redis: Any) -> None:
    recent = _left(redis, "recent", AT - 1)
    join_report.heartbeat(redis, HIVE, AT)
    assert _table(redis) == {}
    assert join_report.read(redis, _agent("recent")) == recent


@pytest.mark.feature("hive-beat-reads-open-join-reports")
def test_a_report_started_while_a_beat_clears_the_table_is_kept(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    recent = _left(redis, "recent", AT - 1)
    original = redis.pipeline
    raced: list[dict[str, Any]] = []
    injected = False

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def conflict(*args: Any, **kwargs: Any) -> Any:
            nonlocal injected
            if pipe.watching and not injected:
                injected = True
                raced.append(join_report.start(redis, "sw", _agent("late"), "session", passing(), {}, AT))
            return execute(*args, **kwargs)

        pipe.execute = conflict
        return pipe

    monkeypatch.setattr(redis, "pipeline", pipeline)
    join_report.heartbeat(redis, HIVE, AT)
    assert _table(redis) == {"recent": recent, "late": raced[0]}
    join_report.heartbeat(redis, HIVE, AT + 1)
    assert _table(redis) == {"late": raced[0]}
    assert join_report.read(redis, _agent("recent")) == recent
