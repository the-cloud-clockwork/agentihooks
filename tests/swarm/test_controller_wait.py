from unittest.mock import Mock, call

import fakeredis
import pytest
from nats.errors import TimeoutError
from nats.js.errors import ServiceUnavailableError
from redis.exceptions import ConnectionError

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import process_timer
from scripts.scheduler.core import ABANDONED_S
from scripts.swarm import controller, replica


@pytest.mark.feature("controller-bus-wait-survives")
@pytest.mark.parametrize("state_backend", ["bus", "redis", ""], ids=["bus", "redis", "unset"])
@pytest.mark.parametrize(
    "failure",
    [ServiceUnavailableError(code=503, err_code=10008), TimeoutError()],
    ids=["service-unavailable", "timeout"],
)
def test_tick_wait_finishes_on_the_local_clock_after_bus_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception, state_backend: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", "bus")
    if state_backend:
        monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", state_backend)
    else:
        monkeypatch.delenv("AGENTIHOOKS_STATE_BACKEND", raising=False)
    timer = Mock(side_effect=[failure, None])
    local_wait = Mock()
    monkeypatch.setattr(controller, "scheduled_wait", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    controller._tick_wait(2.5)
    controller._tick_wait(3.5)

    assert timer.call_args_list == [call(2.5), call(3.5)]
    local_wait.assert_called_once_with(2.5)
    assert capsys.readouterr().err.count("waiting on the local clock") == 1


@pytest.mark.feature("controller-bus-wait-survives")
def test_tick_wait_uses_the_scheduler_when_it_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = Mock()
    local_wait = Mock()
    monkeypatch.setattr(controller, "scheduled_wait", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    controller._tick_wait(2.5)

    timer.assert_called_once_with(2.5)
    local_wait.assert_not_called()


@pytest.mark.feature("controller-bus-wait-survives")
def test_tick_wait_survives_retiring_a_dropped_abandoned_timer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    timer_state = RedisStateStore(fakeredis.FakeRedis(decode_responses=True), "scheduler")
    real_timer = process_timer.Timer
    timers: list[process_timer.Timer] = []
    local_wait = Mock()

    def timer(delay: float, *, state: object = None) -> process_timer.Timer:
        assert state is None
        result = real_timer(delay, state=timer_state)
        timers.append(result)
        result.entry.scheduler.update(result.entry.id, lambda entry: entry.update(state="fired"))
        if len(timers) == 1:
            result.entry.scheduler.run_due(now=result.entry.record["due"] + ABANDONED_S + 1)
            assert result.entry.scheduler.records() == []
        return result

    monkeypatch.setattr(process_timer.service, "ensure_running", Mock(return_value=True))
    monkeypatch.setattr(process_timer, "Timer", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    controller._tick_wait(2.5)
    controller._tick_wait(3.5)

    assert len(timers) == 2
    assert timers[1].entry.state == "cancelled"
    local_wait.assert_called_once_with(2.5)
    assert capsys.readouterr().err.count("waiting on the local clock") == 1


@pytest.mark.feature("controller-bus-wait-survives")
def test_tick_wait_keeps_redis_fallback_with_a_bus_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    timer = Mock(side_effect=ConnectionError("redis unavailable"))
    local_wait = Mock()
    monkeypatch.setattr(controller, "scheduled_wait", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    controller._tick_wait(2.5)

    timer.assert_called_once_with(2.5)
    local_wait.assert_called_once_with(2.5)


@pytest.mark.feature("controller-bus-wait-survives")
@pytest.mark.parametrize("failure", [ValueError("unexpected"), SystemExit(0)], ids=["unexpected", "stop"])
def test_tick_wait_propagates_other_failures(monkeypatch: pytest.MonkeyPatch, failure: BaseException) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    local_wait = Mock()
    monkeypatch.setattr(controller, "scheduled_wait", Mock(side_effect=failure))
    monkeypatch.setattr(controller, "sleep", local_wait)

    with pytest.raises(type(failure)) as raised:
        controller._tick_wait(2.5)

    assert raised.value is failure
    local_wait.assert_not_called()


@pytest.mark.feature("controller-bus-wait-survives")
@pytest.mark.parametrize(
    ("scheduler_backend", "state_backend", "failure", "falls_back"),
    [
        pytest.param("redis", "bus", ConnectionError("redis unavailable"), True, id="redis-override-redis-error"),
        pytest.param(
            "redis",
            "bus",
            ServiceUnavailableError(code=503, err_code=10008),
            False,
            id="redis-override-nats-unavailable",
        ),
        pytest.param("redis", "bus", TimeoutError(), True, id="redis-override-nats-timeout"),
        pytest.param("redis", "bus", RuntimeError("unexpected"), False, id="redis-override-runtime-error"),
        pytest.param(None, "redis", ConnectionError("redis unavailable"), True, id="inherited-redis-redis-error"),
        pytest.param(
            None,
            "redis",
            ServiceUnavailableError(code=503, err_code=10008),
            False,
            id="inherited-redis-nats-unavailable",
        ),
        pytest.param(None, "redis", TimeoutError(), True, id="inherited-redis-nats-timeout"),
        pytest.param(None, "redis", RuntimeError("unexpected"), False, id="inherited-redis-runtime-error"),
        pytest.param(None, "bus", ConnectionError("redis unavailable"), True, id="inherited-bus-redis-error"),
        pytest.param(
            None, "bus", ServiceUnavailableError(code=503, err_code=10008), True, id="inherited-bus-nats-unavailable"
        ),
        pytest.param(None, "bus", TimeoutError(), True, id="inherited-bus-nats-timeout"),
        pytest.param(None, "bus", RuntimeError("unexpected"), True, id="inherited-bus-runtime-error"),
    ],
)
def test_tick_wait_selects_errors_from_the_effective_scheduler_backend(
    monkeypatch: pytest.MonkeyPatch,
    scheduler_backend: str | None,
    state_backend: str,
    failure: Exception,
    falls_back: bool,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", state_backend)
    if scheduler_backend is None:
        monkeypatch.delenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", scheduler_backend)
    timer = Mock(side_effect=failure)
    local_wait = Mock()
    monkeypatch.setattr(controller, "scheduled_wait", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    if falls_back:
        controller._tick_wait(2.5)

        local_wait.assert_called_once_with(2.5)
    else:
        with pytest.raises(type(failure)) as raised:
            controller._tick_wait(2.5)

        assert raised.value is failure
        local_wait.assert_not_called()
    timer.assert_called_once_with(2.5)


@pytest.mark.feature("controller-bus-wait-survives")
@pytest.mark.parametrize(
    "failure",
    [ServiceUnavailableError(code=503, err_code=10008), TimeoutError()],
    ids=["service-unavailable", "timeout"],
)
def test_standby_retries_after_bus_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    lock = Mock(spec=replica.ReplicaLock, owner="standby")
    lock.take.side_effect = [False, True]
    lock.holder.return_value = "leader"
    lock.lead.side_effect = failure
    wait = Mock()

    assert controller._took_the_lead(lock, wait) is False
    assert controller._took_the_lead(lock, wait) is True

    assert lock.take.call_count == 2
    lock.lead.assert_called_once_with(wait)
    wait.assert_called_once_with(replica.POLL_S)
    assert capsys.readouterr().err == (
        f"controller: replica standby stands by through a bus error, "
        f"trying again after {replica.POLL_S:.0f}s: {failure}\n"
    )
