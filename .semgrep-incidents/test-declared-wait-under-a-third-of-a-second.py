import time
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import idle
from scripts.swarm.idle import declare_wait
from scripts.swarm.store import SwarmError

NOW = 1_800_000_000_000


def test_a_short_wait_on_a_running_clock(redis: Any) -> None:
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 1_000_333, "checks", 1_000_000)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 300, "", 5, on={"kind": "reply", "target": "a"})
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", NOW + 200, "checks", NOW)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", until=100, reason="checks", at=7)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", at=7)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, reason="checks", at=7)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", NOW + 200, "checks", at=NOW)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    declare_wait(redis, "sw", "engineer", 100, "checks", 7)
    assert idle.wait(redis, "sw", "engineer") is not None


def test_short_waits_declared_in_a_loop_on_a_running_clock(redis: Any) -> None:
    for at, name in enumerate(["one", "two"], start=1):
        # ruleid: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", name, 100, "checks", at)


def test_a_clock_held_only_after_the_wait(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)
    monkeypatch.setattr("time.time", lambda: 100.0)


def test_another_clock_held(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)


def test_a_short_wait_on_a_held_clock(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: 100.0)
    for at, name in enumerate(["one", "two"], start=1):
        # ok: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", name, 100, "checks", at)
    with monkeypatch.context() as member:
        member.setenv("AGENTIHOOKS_HIVE_ID", "m1")
        # ok: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)


def test_a_clock_held_on_the_module(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: 100.0)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)


def test_a_clock_held_through_another_module(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(idle.time, "time", lambda: 100.0)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)


def test_a_clock_held_by_a_patch(redis: Any) -> None:
    with patch("time.time", return_value=100.0):
        # ok: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)
    # ruleid: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 100, "checks", 7)


def test_a_wait_of_a_third_of_a_second_or_more(redis: Any, at: int, until: int) -> None:
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 10_000_000, "", 1)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", 341, "checks", 7)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", NOW + 60_000, "checks", NOW)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", at + 60_000, "checks", at)
    # ok: test-declared-wait-under-a-third-of-a-second
    idle.declare_wait(redis, "sw", "engineer", until, "checks", NOW)


def test_a_wait_with_no_life_is_refused(redis: Any) -> None:
    with pytest.raises(SwarmError):
        # ok: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", "engineer", NOW, "", NOW)
    with pytest.raises(SwarmError):
        # ok: test-declared-wait-under-a-third-of-a-second
        idle.declare_wait(redis, "sw", "engineer", 5, "", 5)
