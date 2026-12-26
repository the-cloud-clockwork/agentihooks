import pytest

from scripts.inbox import exits
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from tests.swarm.test_tick import FakeRuntime, tasks


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    s = RedisStore(StoreDouble())
    s.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    return s


def _dropping(drops, timeout=False):
    from scripts.storage.errors import StoreGone as RedisConnectionError
    from scripts.storage.errors import StoreSilent as RedisTimeoutError

    calls = []

    def sweep(*args):
        calls.append(args)
        if len(calls) <= drops:
            if timeout:
                raise RedisTimeoutError("Timeout reading from socket")
            raise RedisConnectionError("Connection closed by server.")

    sweep.__module__, sweep.__qualname__ = exits.__name__, "sweep"
    return sweep, calls


def test_a_dropped_connection_in_the_exit_sweep_is_retried_once(store, monkeypatch):
    sweep, calls = _dropping(1)
    monkeypatch.setattr(exits, "sweep", sweep)
    runtime = FakeRuntime()
    tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    assert len(calls) == 2
    assert [name for name, _ in runtime.masters] == ["master@a1b2c3-0001"]


def test_an_exit_sweep_that_keeps_dropping_logs_and_the_tick_still_spawns(store, monkeypatch, capsys):
    sweep, calls = _dropping(2)
    monkeypatch.setattr(exits, "sweep", sweep)
    runtime = FakeRuntime()
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    assert len(calls) == 2
    assert [name for name, _ in runtime.masters] == ["master@a1b2c3-0001"]
    assert (
        "scripts.inbox.exits.sweep skipped, its Redis connection dropped or timed out twice: Connection closed by server."
        in capsys.readouterr().err
    )
    assert "skipped scripts.inbox.exits.sweep: its Redis connection dropped or timed out twice" in actions


def test_a_read_timeout_in_the_exit_sweep_is_retried_once(store, monkeypatch):
    sweep, calls = _dropping(1, timeout=True)
    monkeypatch.setattr(exits, "sweep", sweep)
    runtime = FakeRuntime()
    tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    assert len(calls) == 2
    assert [name for name, _ in runtime.masters] == ["master@a1b2c3-0001"]


def test_an_exit_sweep_that_keeps_timing_out_logs_and_the_tick_still_spawns(store, monkeypatch, capsys):
    sweep, calls = _dropping(2, timeout=True)
    monkeypatch.setattr(exits, "sweep", sweep)
    runtime = FakeRuntime()
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    assert len(calls) == 2
    assert [name for name, _ in runtime.masters] == ["master@a1b2c3-0001"]
    assert (
        "scripts.inbox.exits.sweep skipped, its Redis connection dropped or timed out twice: Timeout reading from socket"
        in capsys.readouterr().err
    )
    assert "skipped scripts.inbox.exits.sweep: its Redis connection dropped or timed out twice" in actions
