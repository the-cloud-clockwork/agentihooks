import builtins
import sys
import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from nats import errors
from nats.js.errors import BadRequestError, NoStreamResponseError, ServiceUnavailableError

from scripts.events import state
from scripts.hive import daemon, daemon_failures, hive_state, registry
from scripts.storage import errors as exceptions
from scripts.swarm import name_state

pytestmark = pytest.mark.unit

PUBLISH_HEADROOM = daemon.publish_headroom

OUTAGES = [
    pytest.param(ServiceUnavailableError(code=503, err_code=10008), id="unavailable"),
    pytest.param(NoStreamResponseError(), id="no-stream-answer"),
    pytest.param(errors.NoRespondersError(), id="no-responders"),
    pytest.param(errors.TimeoutError(), id="timeout"),
    pytest.param(builtins.TimeoutError("handshake"), id="connect-timeout"),
    pytest.param(errors.ConnectionClosedError(), id="closed"),
    pytest.param(errors.ConnectionReconnectingError(), id="reconnecting"),
    pytest.param(errors.OutboundBufferLimitError(), id="unsent-buffer-full"),
    pytest.param(errors.NoServersError(), id="no-servers"),
    pytest.param(errors.StaleConnectionError(), id="stale"),
    pytest.param(builtins.ConnectionError("first connect"), id="connect-refused"),
]
OTHERS = [
    pytest.param(ValueError("wrong value"), id="value"),
    pytest.param(FileNotFoundError("gone"), id="missing-file"),
    pytest.param(BadRequestError(code=400), id="bad-request"),
    pytest.param(errors.BadSubjectError(), id="bad-subject"),
]


@pytest.fixture
def lost(monkeypatch: pytest.MonkeyPatch) -> list[Exception]:
    """The errors the daemon loop backed off from, with everything around its steps stubbed."""
    found: list[Exception] = []

    def back_off(error: Exception, failures: int) -> None:
        found.append(error)

    monkeypatch.setattr(daemon, "_back_off", back_off)
    monkeypatch.setattr(daemon, "BEAT_SECONDS", 0)
    monkeypatch.setattr(daemon, "fill_operator_env", Mock())
    monkeypatch.setattr(daemon, "carry_lab", Mock())
    monkeypatch.setattr(daemon, "hive_id", lambda: "member")
    monkeypatch.setattr(daemon, "revision", Mock())
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon, "_keep_helpers", Mock())
    monkeypatch.setattr(daemon.quota_refresh, "refresh", Mock())
    monkeypatch.setattr(daemon.quota_refresh, "start", Mock(return_value=(None, 0)))
    monkeypatch.setattr(daemon.master_login_recovery, "start", Mock(return_value=(None, 0)))
    monkeypatch.setattr(daemon.github_app_cli, "renew", Mock())
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", Mock())
    monkeypatch.setattr(registry, "beat", Mock(return_value={}))
    monkeypatch.setattr(daemon, "beat", Mock())
    monkeypatch.setattr(daemon, "scheduled_wait", Mock())
    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    return found


def _connect() -> tuple[Any, Any]:
    return Mock(), Mock()


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize("error", OUTAGES)
def test_an_unanswered_step_is_recorded_and_waits_its_recovery_time(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    stop = Mock()
    monkeypatch.setattr(daemon_failures, "time", SimpleNamespace(monotonic=lambda: 10.0))
    writes = daemon_failures.WriteFailures()
    for count in (1, 2):
        assert not writes.step("beat", Mock(side_effect=error), daemon_failures.RecoveryWait(stop, 13))
        assert writes.active["beat"]["count"] == count
        assert writes.active["beat"]["error"].startswith(type(error).__name__)
        assert writes.transport is error
    assert [call.args for call in stop.wait.call_args_list] == [(3,), (3,)]
    assert writes.step("beat", lambda: None)
    assert not writes.active and writes.transport is None


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize("step", ["beat", "scheduled_wait"])
@pytest.mark.parametrize("error", OUTAGES)
def test_the_daemon_goes_on_after_an_unanswered_step(
    monkeypatch: pytest.MonkeyPatch, lost: list[Exception], step: str, error: Exception
) -> None:
    action = Mock(side_effect=[error, None, KeyboardInterrupt])
    monkeypatch.setattr(daemon, step, action)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect)
    assert action.call_count == 3
    assert lost == [error]


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize("error", OUTAGES)
def test_the_daemon_goes_on_after_an_unanswered_failure_report(
    monkeypatch: pytest.MonkeyPatch, lost: list[Exception], error: Exception
) -> None:
    refused = exceptions.StoreRefused("refused")
    report = Mock(side_effect=[error, {}])
    monkeypatch.setattr(registry, "beat", report)
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=[refused, refused, KeyboardInterrupt]))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect)
    assert lost == [error]
    assert [call.args[2]["daemon_write_failures"][0]["count"] for call in report.call_args_list] == [1, 2]


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize("step", ["beat", "scheduled_wait"])
@pytest.mark.parametrize("error", OTHERS)
def test_another_error_still_ends_the_daemon(
    monkeypatch: pytest.MonkeyPatch, lost: list[Exception], step: str, error: Exception
) -> None:
    monkeypatch.setattr(daemon, step, Mock(side_effect=error))
    with pytest.raises(type(error)) as ended:
        daemon.run(_connect)
    assert ended.value is error
    assert lost == []


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], list[object]]]:
    """Reads the message server stores the process keeps for hive records and names."""

    def connection(config: object, opener: object) -> SimpleNamespace:
        return SimpleNamespace(state=lambda bucket: object(), close=lambda: None)

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "hives,names")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.setattr(state, "opened", connection)
    monkeypatch.setattr(hive_state, "_OPENED", {})
    monkeypatch.setattr(name_state, "_OPENED", {})
    state._root.cache_clear()  # pyright: ignore[reportPrivateUsage]

    def read() -> list[object]:
        return [
            state._root(state.BusConfig()),  # pyright: ignore[reportPrivateUsage]
            hive_state.records(Mock(), "member"),
            name_state.shared_store(Mock()),
        ]

    yield read
    state._root.cache_clear()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize(
    ("error", "anew"),
    [
        pytest.param(errors.ConnectionClosedError(), True, id="closed"),
        pytest.param(ServiceUnavailableError(code=503), False, id="unavailable"),
        pytest.param(exceptions.StoreGone("lost"), False, id="redis"),
    ],
)
def test_only_a_client_closed_for_good_is_opened_anew(
    monkeypatch: pytest.MonkeyPatch,
    lost: list[Exception],
    opened: Callable[[], list[object]],
    error: Exception,
    anew: bool,
) -> None:
    before = opened()
    assert all(kept is held for kept, held in zip(opened(), before, strict=True))
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=[error, KeyboardInterrupt]))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect)
    assert lost == [error]
    assert [new is not held for new, held in zip(opened(), before, strict=True)] == [anew] * 3


@pytest.mark.feature("hive-survives-store-outage")
@pytest.mark.parametrize("error", OUTAGES)
def test_the_readiness_marker_is_refreshed_again_after_an_unanswered_headroom_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    from scripts.hive import headroom, orders

    stop = threading.Event()
    waits: list[float] = []

    def wait(delay: float, timeout: float) -> None:
        waits.append(delay)
        if len(waits) == 3:
            stop.set()

    refreshed = Mock()
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    monkeypatch.setattr(daemon, "emit_presence", Mock())
    monkeypatch.setattr(daemon, "refresh_ready", refreshed)
    monkeypatch.setattr(headroom, "publish", Mock())
    monkeypatch.setattr(orders, "alive", Mock())
    monkeypatch.setattr(registry, "touch", Mock(side_effect=[error, None]))
    PUBLISH_HEADROOM(Mock(), Mock(), "member", stop)
    refreshed.assert_called_once_with()
    assert f"hive headroom publish failed ({type(error).__name__}: " in capsys.readouterr().err


@pytest.mark.feature("hive-survives-store-outage")
def test_a_hive_without_the_message_server_client_still_reconnects_to_redis(
    monkeypatch: pytest.MonkeyPatch, lost: list[Exception]
) -> None:
    error = exceptions.StoreGone("lost")
    monkeypatch.setitem(sys.modules, "nats", None)
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=[error, KeyboardInterrupt]))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(_connect)
    assert lost == [error]
