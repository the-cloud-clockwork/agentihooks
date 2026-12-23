"""Every controller replica answers a quota refresh request on its wake, beside the passes and not inside one."""

import threading
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import command_runner, commands, controller, quota_refresh
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm.test_quota_refresh import SIX, answered, decide, fake_quota, led_elsewhere, six_accounts


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig("sw", ".", 0, 0, state="paused"))
    return saved


def pressed_while_waiting(store: RedisStore, stop: threading.Event, heard: list[str]) -> Any:
    """A subscription on which the arrow is pressed during the second wait and the controller stops at the third;
    ``heard`` takes the type of what each wait ended on, which is None when it only timed out."""
    client: Any = store.redis
    pubsub = client.pubsub()
    receive, waits = pubsub.get_message, []

    def get_message(timeout: float) -> Any:
        waits.append(timeout)
        if len(waits) == 3:
            stop.set()
            return None
        if len(waits) == 2:
            quota_refresh.request(store, "sw")
        message = receive(timeout=timeout)
        heard.append(message and message["type"])
        return message

    pubsub.get_message = get_message
    return pubsub


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_press_is_answered_by_the_wait_it_ends_while_another_host_leads(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_quota(monkeypatch)
    led_elsewhere(store)
    decide(store, six_accounts(100.0, 60.0))
    stop = threading.Event()
    heard: list[str] = []
    monkeypatch.setattr(store.redis, "pubsub", Mock(return_value=pressed_while_waiting(store, stop, heard)))
    quota_refresh.listen(store, lambda slug, row: command_runner.execute(store, slug, row), stop)
    assert heard == ["subscribe", "message"]
    assert answered(store) == [(name.replace("-", "_"), 40.0) for _, name in SIX]
    assert [row["state"] for row in commands.rows(store, "sw")] == ["acknowledged"]


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_the_listener_subscribes_again_after_a_failure(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from redis.exceptions import ConnectionError

    stop = threading.Event()
    subscriptions = Mock(side_effect=[ConnectionError("connection lost"), pressed_while_waiting(store, stop, [])])
    monkeypatch.setattr(quota_refresh, "RETRY_S", 0)
    monkeypatch.setattr(store.redis, "pubsub", subscriptions)
    quota_refresh.listen(store, lambda slug, row: "", stop)
    assert subscriptions.call_count == 2
    assert [row["state"] for row in commands.rows(store, "sw")] == ["acknowledged"]
    assert "connection lost" in capsys.readouterr().err


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_stopped_listener_does_not_subscribe_again(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()

    def refused() -> None:
        stop.set()
        raise OSError("gone")

    subscriptions = Mock(side_effect=refused)
    monkeypatch.setattr(store.redis, "pubsub", subscriptions)
    quota_refresh.listen(store, lambda slug, row: "", stop)
    assert subscriptions.call_count == 1


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
@pytest.mark.parametrize(("argv", "listening"), [(["run"], True), (["run", "--once"], False)])
def test_a_controller_listens_before_it_stands_by(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, argv: list[str], listening: bool
) -> None:
    import signal

    from scripts import operator_env
    from scripts.swarm import replica
    from scripts.swarm_v2 import control_service, proof_swarm

    heard, started = [], threading.Event()
    executed = Mock(return_value="ran")

    def listen(at: RedisStore, execute: Any, stop: threading.Event) -> None:
        heard.append((at, execute("sw", {"command": "quota"}), stop, threading.current_thread().daemon))
        started.set()

    def lead(*args: Any) -> None:
        assert not listening or started.wait(30)

    monkeypatch.setattr(controller, "STOPPING", threading.Event())
    monkeypatch.setattr(controller, "DRAINING", threading.Event())
    monkeypatch.setenv(replica.REPLICA_ENV, "pod-a")
    monkeypatch.setattr(operator_env, "fill", lambda env: None)
    monkeypatch.setattr(operator_env, "classifier", lambda env: [])
    monkeypatch.setattr(controller, "connect", lambda: store)
    monkeypatch.setattr(signal, "signal", lambda number, handler: "previous")
    monkeypatch.setattr(proof_swarm, "run", lambda env, at: None)
    monkeypatch.setattr(control_service, "host", lambda env, at, hive: None)
    monkeypatch.setattr(command_runner, "execute", executed)
    monkeypatch.setattr(quota_refresh, "listen", listen)
    monkeypatch.setattr(controller, "_lead", lead)
    monkeypatch.setattr(controller, "_passes", lambda *args: 0)
    assert controller.main(argv) == 0
    assert heard == ([(store, "ran", controller.STOPPING, True)] if listening else [])
    if listening:
        executed.assert_called_once_with(store, "sw", {"command": "quota"})
