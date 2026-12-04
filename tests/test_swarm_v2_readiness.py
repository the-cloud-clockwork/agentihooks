import threading
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis import TimeoutError as RedisTimeoutError

from scripts.swarm_v2.api import health, readiness

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_is_open_and_reports_redis_without_deep_diagnostics(available: bool) -> None:
    from scripts.swarm_v2.api import readiness

    checker = Mock()
    checker.store.redis = Mock()
    api = health.HealthAPI(checker, deep=False)
    with pytest.MonkeyPatch.context() as patch:
        ping = Mock(return_value=available)
        patch.setattr(readiness, "available", ping)
        assert api.route("GET", "/v2/health/ready", "None", None) == (
            200 if available else 503,
            {"redis": "ok" if available else "unavailable"},
        )
    ping.assert_called_once_with(checker.store.redis)
    checker.diagnose.assert_not_called()


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_redis_uses_bounded_sockets_without_retries(failure: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    import redis

    from scripts.swarm_v2.api import readiness

    pool = Mock()
    factory = Mock(return_value=pool)
    bounded = Mock()
    if failure:
        bounded.ping.side_effect = redis.TimeoutError("private connection details")
    else:
        bounded.ping.return_value = True
    client_factory = Mock(return_value=bounded)
    monkeypatch.setattr(redis, "ConnectionPool", factory)
    monkeypatch.setattr(redis, "Redis", client_factory)
    source = SimpleNamespace(
        connection_pool=SimpleNamespace(connection_class=object, connection_kwargs={"host": "redis"})
    )

    assert readiness.available(source) is (not failure)

    options = factory.call_args.kwargs
    assert options["connection_class"] is object
    assert options["host"] == "redis"
    assert options["socket_timeout"] == 2
    assert options["socket_connect_timeout"] == 2
    assert options["retry"].get_retries() == 0
    failure_callback = Mock()
    assert options["retry"].call_with_retry(lambda: True, failure_callback) is True
    failure_callback.assert_not_called()
    assert options["health_check_interval"] == 0
    assert options["retry_on_timeout"] is False
    assert options["retry_on_error"] == []
    client_factory.assert_called_once_with(connection_pool=pool)
    bounded.ping.assert_called_once_with()
    pool.disconnect.assert_called_once_with()


@pytest.mark.parametrize(("coordination", "remaining", "elapsed"), [(1.5, 2.5, 4), (3.75, 0.25, 4)])
@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_deadline_covers_stalled_setup_without_spawning_more_checks(
    monkeypatch: pytest.MonkeyPatch, coordination: float, remaining: float, elapsed: float
) -> None:
    clock = [0.0]
    workers: list["Worker"] = []
    immediate = [False]

    class Worker:
        def __init__(self, *, target: Callable[[], None], daemon: bool) -> None:
            assert daemon is True
            self.target = target
            self.alive = False
            self.waits: list[float] = []
            workers.append(self)

        def start(self) -> None:
            self.alive = True
            if immediate[0]:
                self.target()
                self.alive = False

        def is_alive(self) -> bool:
            return self.alive

        def join(self, *, timeout: float) -> None:
            self.waits.append(timeout)
            clock[0] += timeout

    monkeypatch.setattr(readiness, "threading", SimpleNamespace(Lock=threading.Lock, Thread=Worker))
    monkeypatch.setattr(readiness, "monotonic", lambda: clock[0])
    ping = Mock(return_value=True)
    monkeypatch.setattr(readiness, "available", ping)
    checker = Mock()
    api = health.HealthAPI(checker)
    running = api.readiness.running

    def acquire(*, timeout: float) -> bool:
        assert timeout == 4
        clock[0] += coordination
        return running.acquire(timeout=timeout)

    monkeypatch.setattr(api.readiness, "running", SimpleNamespace(acquire=acquire, release=running.release))
    assert api.route("GET", health.READY_PATH, "", None) == (503, {"redis": "unavailable"})
    assert clock[0] == elapsed
    assert len(workers) == 1
    assert workers[0].waits == [remaining]
    assert api.route("GET", health.READY_PATH, "", None) == (503, {"redis": "unavailable"})
    assert clock[0] == elapsed * 2
    assert len(workers) == 1
    assert workers[0].waits == [remaining, remaining]
    ping.assert_not_called()
    assert api.route("GET", health.LIVE_PATH, "", None)[0] == 200

    workers[0].target()
    ping.assert_called_once_with(checker.store.redis)
    assert api.route("GET", health.READY_PATH, "", None) == (503, {"redis": "unavailable"})
    assert len(workers) == 1
    assert workers[0].waits == [remaining, remaining, remaining]
    workers[0].alive = False
    immediate[0] = True

    assert api.route("GET", health.READY_PATH, "", None) == (200, {"redis": "ok"})
    assert len(workers) == 2
    assert ping.call_count == 2


@pytest.mark.parametrize("outcome", [True, False, RedisTimeoutError("unavailable")])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.feature("controller-busy-node-probes")
def test_overlapping_readiness_calls_share_one_ping(
    monkeypatch: pytest.MonkeyPatch, outcome: bool | RedisTimeoutError, direct: bool
) -> None:
    import redis

    started = threading.Event()
    release = threading.Event()
    joined_or_returned = threading.Event()
    second_returned = threading.Event()
    responses: dict[int, object] = {}
    active = 0
    maximum = 0
    tracking = threading.Lock()

    def ping() -> bool:
        nonlocal active, maximum
        with tracking:
            active += 1
            maximum = max(maximum, active)
        started.set()
        try:
            assert release.wait(10)
            if isinstance(outcome, RedisTimeoutError):
                raise outcome
            return outcome
        finally:
            with tracking:
                active -= 1

    class Worker:
        def __init__(self, *, target: Callable[[], None], daemon: bool) -> None:
            self.thread = threading.Thread(target=target, daemon=daemon)

        def start(self) -> None:
            self.thread.start()

        def is_alive(self) -> bool:
            return self.thread.is_alive()

        def join(self, *, timeout: float) -> None:
            if threading.current_thread() is second:
                joined_or_returned.set()
            self.thread.join(timeout)

    monkeypatch.setattr(
        readiness, "threading", SimpleNamespace(Lock=threading.Lock, Thread=Worker, Event=threading.Event)
    )
    pool = Mock()
    pool_factory = Mock(return_value=pool)
    redis_client = Mock()
    redis_client.ping.side_effect = ping
    monkeypatch.setattr(redis, "ConnectionPool", pool_factory)
    monkeypatch.setattr(redis, "Redis", Mock(return_value=redis_client))
    checker = Mock()
    checker.store.redis.connection_pool.connection_kwargs = {}
    api = health.HealthAPI(checker)

    def request(index: int) -> None:
        responses[index] = api.readiness.check() if direct else api.route("GET", health.READY_PATH, "", None)
        if index == 1:
            second_returned.set()
            joined_or_returned.set()

    first = threading.Thread(target=request, args=(0,), daemon=True)
    second = threading.Thread(target=request, args=(1,), daemon=True)
    first.start()
    try:
        assert started.wait(10)
        second.start()
        assert joined_or_returned.wait(10)
        assert not second_returned.is_set(), responses
    finally:
        release.set()
        first.join(10)
        if second.ident is not None:
            second.join(10)

    expected: object = outcome is True
    if not direct:
        expected = (200, {"redis": "ok"}) if outcome is True else (503, {"redis": "unavailable"})
    assert not first.is_alive()
    assert not second.is_alive()
    assert responses == {0: expected, 1: expected}
    assert maximum == 1
    assert active == 0
    redis_client.ping.assert_called_once_with()
    pool_factory.assert_called_once()
    pool.disconnect.assert_called_once_with()
    checker.diagnose.assert_not_called()


@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_checks_start_a_fresh_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_v2.api import readiness

    available = Mock(side_effect=[True, False, True])
    monkeypatch.setattr(readiness, "available", available)
    client = Mock()
    probe = readiness.Probe(client)

    assert probe.check() is True
    assert probe.check() is False
    assert probe.check() is True
    assert available.call_args_list == [((client,),), ((client,),), ((client,),)]


@pytest.mark.feature("controller-busy-node-probes")
def test_independent_readiness_probes_do_not_share_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_v2.api import readiness

    entered = threading.Event()
    release = threading.Event()
    first_client = object()
    second_client = object()
    results: list[bool] = []

    def ping(client: object) -> bool:
        if client is first_client:
            entered.set()
            assert release.wait(10)
            return True
        assert client is second_client
        return False

    available = Mock(side_effect=ping)
    monkeypatch.setattr(readiness, "available", available)
    first = readiness.Probe(first_client)
    second = readiness.Probe(second_client)
    caller = threading.Thread(target=lambda: results.append(first.check()), daemon=True)
    caller.start()
    try:
        assert entered.wait(10)
        assert second.check() is False
        assert available.call_count == 2
        assert caller.is_alive()
    finally:
        release.set()
        caller.join(10)

    assert not caller.is_alive()
    assert results == [True]


@pytest.mark.feature("controller-busy-node-probes")
def test_overlapping_readiness_deadlines_keep_the_worker_until_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()
    workers: list[threading.Thread] = []
    results: dict[int, object] = {}

    def ping(client: object) -> bool:
        workers.append(threading.current_thread())
        entered.set()
        assert release.wait(10)
        return True

    available = Mock(side_effect=ping)
    monkeypatch.setattr(readiness, "available", available)
    checker = Mock()
    api = health.HealthAPI(checker)

    def request(index: int) -> None:
        if index == 1:
            second_entered.set()
        results[index] = api.route("GET", health.READY_PATH, "", None)

    first = threading.Thread(target=request, args=(0,), daemon=True)
    second = threading.Thread(target=request, args=(1,), daemon=True)
    first.start()
    try:
        assert entered.wait(10)
        second.start()
        assert second_entered.wait(10)
        first.join(10)
        second.join(10)
        assert not first.is_alive()
        assert not second.is_alive()
        assert results == {0: (503, {"redis": "unavailable"}), 1: (503, {"redis": "unavailable"})}
        available.assert_called_once_with(checker.store.redis)
        assert workers[0].is_alive()
        assert workers[0].daemon is True
        assert api.route("GET", health.LIVE_PATH, "", None)[0] == 200
    finally:
        release.set()
        first.join(10)
        if second.ident is not None:
            second.join(10)
        for worker in workers:
            worker.join(10)

    available.side_effect = None
    available.return_value = True
    assert api.route("GET", health.READY_PATH, "", None) == (200, {"redis": "ok"})
    assert available.call_count == 2


@pytest.mark.parametrize(("now", "timeout"), [(11, 3), (13.75, 0.25), (15, 0)])
@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_coordination_wait_uses_the_request_deadline(
    monkeypatch: pytest.MonkeyPatch, now: float, timeout: float
) -> None:
    probe = readiness.Probe(Mock())
    running = Mock()
    running.acquire.return_value = False
    monkeypatch.setattr(probe, "running", running)
    monkeypatch.setattr(readiness, "monotonic", Mock(side_effect=[10, now]))
    threads = Mock()
    monkeypatch.setattr(readiness, "threading", SimpleNamespace(Thread=threads))

    assert probe.check() is False
    running.acquire.assert_called_once_with(timeout=timeout)
    running.release.assert_not_called()
    threads.assert_not_called()


@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_waiter_keeps_its_generation_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    workers: list["Worker"] = []
    available = Mock(return_value=True)
    monkeypatch.setattr(readiness, "available", available)
    monkeypatch.setattr(readiness, "monotonic", lambda: 0.0)

    class Worker:
        def __init__(self, *, target: Callable[[], None], daemon: bool) -> None:
            self.target = target
            workers.append(self)

        def start(self) -> None:
            self.target()

        def is_alive(self) -> bool:
            return False

        def join(self, *, timeout: float) -> None:
            assert timeout == 4
            if len(workers) == 1:
                available.return_value = False
                assert probe.check() is False

    monkeypatch.setattr(readiness, "threading", SimpleNamespace(Lock=threading.Lock, Thread=Worker))
    probe = readiness.Probe(Mock())
    assert probe.check() is True
    assert len(workers) == 2
    assert available.call_count == 2


@pytest.mark.feature("controller-busy-node-probes")
def test_readiness_worker_setup_failure_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    available = Mock(side_effect=ValueError("invalid pool setup"))
    monkeypatch.setattr(readiness, "available", available)
    monkeypatch.setattr(readiness, "monotonic", lambda: 0.0)

    class Worker:
        def __init__(self, *, target: Callable[[], None], daemon: bool) -> None:
            self.target = target

        def start(self) -> None:
            with pytest.raises(ValueError, match="invalid pool setup"):
                self.target()

        def is_alive(self) -> bool:
            return False

        def join(self, *, timeout: float) -> None:
            assert timeout == 4

    monkeypatch.setattr(readiness, "threading", SimpleNamespace(Lock=threading.Lock, Thread=Worker))
    probe = readiness.Probe(Mock())
    assert probe.check() is False
    available.assert_called_once_with(probe.client)
