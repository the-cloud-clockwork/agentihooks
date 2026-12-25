"""A session whose store did not answer at its start records its fix proofs once the store answers."""

import json
import pickle
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import hook_manager
from scripts.swarm import fresh_proof
from scripts.swarm import store as stores
from tests.store_double import StoreDouble

FIX = {"id": "t1", "change": "fix", "fresh_check": "probe", "pr_url": "https://github.com/o/r/pull/12"}
STARTED = 1_000_000.25


class Session:
    """One session of this host, its clock and the store it reaches."""

    def __init__(self) -> None:
        self.now = STARTED
        self.answers = False
        self.connects = 0
        self.published_ms = int(STARTED - 100) * 1000
        self.redis: Any = StoreDouble()
        self.jobs: list[Callable[[], Any]] = []

    def connect(self, environ: Any = None) -> stores.RedisStore:
        self.connects += 1
        if not self.answers:
            raise stores.Unreachable("Redis is unreachable")
        return stores.RedisStore(self.redis)

    def fork(self, func: Callable[..., Any], *args: Any, task_name: str = "", **options: Any) -> None:
        if task_name == "fresh-receipt":
            sent, values = pickle.loads(pickle.dumps((func, args)))
            self.jobs.append(lambda: sent(*values))

    def start(self, source: str = "startup") -> None:
        hook_manager._fresh_receipt({"session_id": "sess", "source": source})

    def tool_call(self, after: float = 0) -> int:
        """The tries one tool call starts, ``after`` seconds later."""
        self.now += after
        before = len(self.jobs)
        hook_manager.EVENT_HANDLERS["PostToolUse"]({"session_id": "sess", "tool_name": "Read", "tool_input": {}})
        return len(self.jobs) - before

    def detached(self) -> None:
        """Run the started tries to their end, as their own processes would."""
        while self.jobs:
            try:
                self.jobs.pop()()
            except stores.SwarmError:
                pass

    def receipt(self) -> dict[str, Any]:
        return json.loads(self.redis.hget(fresh_proof.RECEIPTS, "s/t1") or "{}")


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Session:
    made = Session()
    monkeypatch.setitem(fresh_proof.CHECKS, "probe", lambda: True)
    monkeypatch.setattr(
        fresh_proof, "runtime", lambda source, run: fresh_proof.Runtime("o/r", "a" * 40, made.published_ms)
    )
    monkeypatch.setattr(fresh_proof, "contains", lambda *args: True)
    monkeypatch.setattr(stores, "connect", made.connect)
    monkeypatch.setattr("hooks._async.fork_and_call", made.fork)
    monkeypatch.setattr("hooks.context.fresh_receipt.time", SimpleNamespace(time=lambda: made.now))
    assert fresh_proof.require(made.redis, "s", FIX)
    return made


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_store_that_answers_late_gets_the_proof_with_the_original_start(session: Session) -> None:
    session.start()
    assert session.receipt() == {}

    session.answers = True
    assert session.tool_call(after=70) == 1
    session.detached()

    receipt = session.receipt()
    assert (receipt["passed"], receipt["session"], receipt["started_ms"]) == (True, "sess", int(STARTED) * 1000)
    assert fresh_proof.passed(session.redis, "s", FIX)
    assert [session.tool_call(after=3600) for _ in range(3)] == [0, 0, 0]
    assert session.connects == 2


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_tool_call_starts_a_due_try_once_and_never_opens_the_store(session: Session) -> None:
    session.start()
    assert session.tool_call(after=5) == 0
    assert session.tool_call(after=60) == 1
    assert session.tool_call() == 0
    assert session.connects == 1


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_store_that_stays_away_is_tried_three_times(session: Session) -> None:
    session.start()
    tries = 0
    for _ in range(10):
        tries += session.tool_call(after=3600)
        session.detached()
    assert tries == 3
    assert session.connects == 4


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_checkout_that_moved_after_the_start_proves_nothing_late(session: Session) -> None:
    session.start()
    session.answers = True
    session.published_ms = int(STARTED) * 1000
    assert session.tool_call(after=70) == 1
    session.detached()
    assert session.connects == 2
    assert session.receipt() == {}


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(("source", "answers"), [("startup", True), ("resume", False), ("compact", False)])
def test_an_answered_or_resumed_start_is_never_tried_again(session: Session, source: str, answers: bool) -> None:
    session.answers = answers
    session.start(source)
    assert session.tool_call(after=3600) == 0
    assert session.connects == 1
