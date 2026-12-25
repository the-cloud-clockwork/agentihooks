import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from tests.hive.test_daemon_checkout_restart import _connect, _hive
from tests.hive.test_orders import setup as setup

pytestmark = pytest.mark.unit


def place(setup: SimpleNamespace, **fields: Any) -> Any:
    from scripts.hive import starts
    from scripts.hive.orders import Start

    start = Start(**{**asdict(setup.order), **fields})
    setup.redis.hset(setup.store.key(start.slug, starts.STARTS), start.task, json.dumps(asdict(start)))
    return start


@pytest.fixture
def hub(setup: SimpleNamespace) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hub import slots

    bus: Any = open_bus(BusConfig(scoped=True))
    admitter: Any = SimpleNamespace(store=setup.store)
    slots.serve(bus, admitter=admitter)
    yield bus
    bus.close()


def claimer(setup: SimpleNamespace, bus: Any, launch: Callable[[Any], Any], pod: str = "pod-a", hive: str = "host"):
    from scripts.hive.starts import Claimer

    setup.redis.set(setup.orders.pod(hive, pod), "1")
    return Claimer(setup.store, bus, hive, pod, launch)


def running(start: Any) -> Any:
    return SimpleNamespace(poll=lambda: None)


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_hive_launches_a_start_placed_on_it_once_while_its_launch_runs(setup: SimpleNamespace, hub: Any) -> None:
    start = place(setup)
    launch = Mock(side_effect=running)
    hive = claimer(setup, hub, launch)
    hive.claim_placed()
    hive.claim_placed()
    launch.assert_called_once_with(start)


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_two_pods_of_one_hive_launch_a_start_once(setup: SimpleNamespace, hub: Any) -> None:
    start = place(setup)
    first, second = Mock(side_effect=running), Mock(side_effect=running)
    claimer(setup, hub, first).claim_placed()
    claimer(setup, hub, second, pod="pod-b").claim_placed()
    first.assert_called_once_with(start)
    second.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_hive_leaves_the_starts_of_another_hive(setup: SimpleNamespace, hub: Any) -> None:
    place(setup, hive="other")
    launch = Mock(side_effect=running)
    claimer(setup, hub, launch).claim_placed()
    launch.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_an_answered_start_is_not_launched_again(setup: SimpleNamespace, hub: Any) -> None:
    from scripts.hive.orders import Ack

    start = place(setup)
    setup.redis.hset(setup.orders.receipt(start), "ack", Ack("failed", {}, "refused").encode())
    launch = Mock(side_effect=running)
    claimer(setup, hub, launch).claim_placed()
    launch.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_launch_that_ended_without_an_answer_is_tried_again_one_beat_later(
    setup: SimpleNamespace, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import starts
    from scripts.swarm import lease

    now = [setup.order.expires_at - 50_000]
    monkeypatch.setattr(lease, "now_ms", lambda store: now[0])
    place(setup)
    launch = Mock(return_value=SimpleNamespace(poll=lambda: 1))
    hive = claimer(setup, hub, launch)
    hive.claim_placed()
    now[0] += starts.AGAIN_MS - 1
    hive.claim_placed()
    assert launch.call_count == 1
    now[0] += 1
    hive.claim_placed()
    assert launch.call_count == 2


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_hub_that_does_not_answer_holds_no_other_start(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    place(setup)
    place(setup, task="second", execution_id="second-execution")
    bus = Mock()
    bus.for_swarm.return_value.request.side_effect = TimeoutError("no answer")
    launch = Mock()
    claimer(setup, bus, launch).claim_placed()
    launch.assert_not_called()
    assert bus.for_swarm.return_value.request.call_count == 2
    assert "hive start of task in swarm fixture not claimed (TimeoutError: no answer)" in capsys.readouterr().err


@pytest.mark.feature("hive-claims-its-placed-starts")
@pytest.mark.parametrize("row", ["not json", "[]", '{"task": "broken"}', '{"unknown": 1}'])
def test_a_row_that_reads_as_no_start_is_named_once_and_holds_no_other_start(
    setup: SimpleNamespace,
    hub: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    row: str,
) -> None:
    from scripts.hive import starts

    monkeypatch.setattr(starts, "_LEFT_OUT", set())
    setup.redis.hset(setup.store.key("fixture", starts.STARTS), "broken", row)
    start = place(setup)
    launch = Mock(side_effect=running)
    hive = claimer(setup, hub, launch)
    hive.claim_placed()
    hive.claim_placed()
    launch.assert_called_once_with(start)
    assert capsys.readouterr().err.count("start of broken in swarm fixture left out") == 1


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_start_still_launching_holds_no_later_start(setup: SimpleNamespace, hub: Any) -> None:
    launch = Mock(side_effect=running)
    hive = claimer(setup, hub, launch)
    first = place(setup)
    hive.claim_placed()
    second = place(setup, task="second", execution_id="second-execution")
    hive.claim_placed()
    assert launch.call_args_list == [call(first), call(second)]


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_start_begun_twice_by_one_pod_launches_once(setup: SimpleNamespace) -> None:
    from scripts.swarm import lease

    start = place(setup)
    begun = {"started": str(lease.now_ms(setup.store)), "pod": setup.consumer.pod}
    setup.redis.hset(setup.orders.receipt(start), mapping=begun)
    setup.consumer.begin(start)
    assert setup.orders.ack(start) is None
    setup.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_claimed_start_binds_a_live_session_through_the_launch_checks(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import starts
    from scripts.hive.orders import Consumer
    from scripts.swarm import store as swarm_store

    start = place(setup)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "host")
    monkeypatch.setattr(swarm_store, "redis_client", lambda: setup.redis)
    monkeypatch.setattr(setup.redis, "close", lambda: None)
    monkeypatch.setattr(Consumer, "local", lambda redis, hive: setup.consumer)
    starts.run("host", "fixture", "task", start.execution_id, "pod-a")
    ack = setup.orders.ack(start)
    assert ack.status == "live"
    assert ack.target == {"host_id": "host", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    assert ack.execution["pane_id"] == "pane"
    assert setup.redis.hget(setup.orders.receipt(start), "pod") == "pod-a"
    starts.run("host", "fixture", "task", start.execution_id, "pod-a")
    starts.run("host", "fixture", "task", "another-execution", "pod-a")
    setup.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_start_whose_pod_died_mid_launch_is_answered_restarted_by_the_next_pod(setup: SimpleNamespace) -> None:
    start = place(setup)
    setup.redis.hset(setup.orders.receipt(start), mapping={"started": "1", "pod": "pod-gone"})
    setup.consumer.begin(start)
    assert setup.orders.ack(start).failure == "restarted"
    setup.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_retired_start_launches_nothing(setup: SimpleNamespace) -> None:
    start = place(setup)
    setup.redis.hset(setup.orders.receipt(start), "retired", "1")
    setup.consumer.begin(start)
    assert setup.orders.ack(start).failure == "retired"
    setup.runtime.spawn.assert_not_called()


@pytest.mark.parametrize("why", ["draining", "fenced"])
@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_pod_told_to_drain_or_with_a_fenced_execution_claims_nothing(
    setup: SimpleNamespace, hub: Any, why: str
) -> None:
    from scripts.hive import registry
    from scripts.swarm import master_move

    place(setup)
    launch = Mock(side_effect=running)
    hive = claimer(setup, hub, launch)
    if why == "fenced":
        setup.redis.hset(master_move.fenced("host"), "execution", "{}")
    else:
        registry.join(setup.redis, "host", registry.member_name(), 1)
        registry.leave(setup.redis, "host", registry.member_name(), registry.Drain("test", "roll"))
    hive.claim_placed()
    launch.assert_not_called()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_hive_reports_when_it_last_looked_for_starts_and_nothing_while_it_never_did(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import registry, starts

    monkeypatch.setattr(starts, "_LOOKED", {})
    assert starts.reported() == {}
    starts.looked(7, None)
    assert starts.reported() == {starts.FIELD: 7, starts.SWARMS: ["*"]}
    starts.looked(9, frozenset({"two", "one"}))
    assert starts.reported() == {starts.FIELD: 9, starts.SWARMS: ["one", "two"]}
    assert starts.FIELD in registry.INT_FIELDS
    assert registry.JSON_FIELDS[starts.SWARMS] is list


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_a_running_launch_of_a_start_holds_the_restart_of_its_hive(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon, starts

    monkeypatch.setattr(starts, "_RUNNING", [])
    process = Mock()
    process.poll.return_value = None
    popen = Mock(return_value=process)
    start = place(setup)
    with monkeypatch.context() as spawn:
        spawn.setattr(starts.subprocess, "Popen", popen)
        assert starts.launch(start, "pod-a") is process
    assert popen.call_args.args[0][1:] == [
        "-m",
        "scripts.hive.starts",
        "host",
        "fixture",
        "task",
        start.execution_id,
        "pod-a",
    ]

    def launch_ends(*args: object, **kwargs: object) -> None:
        process.poll.return_value = 0

    roots, beats = _hive(monkeypatch, ["loaded", "moved"], Mock(side_effect=launch_ends))
    daemon.run(_connect())
    assert beats == ["root", "root"]
    assert len(roots) == 2


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_the_start_loop_begins_again_after_a_failed_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import starts

    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(starts, "_loop", Mock(side_effect=RuntimeError("bus closed")))
    with pytest.raises(KeyboardInterrupt):
        starts.keep({}, wait)
    assert waits == [starts.RETRY_S] * 2
    assert "hive starts stopped (RuntimeError: bus closed); starting again" in capsys.readouterr().err


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_the_start_loop_looks_for_starts_every_two_seconds_and_closes_its_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events import factory
    from scripts.events.config import BusConfig
    from scripts.hive import lanes, starts
    from scripts.swarm import commands, store

    steps: list[object] = []
    bus, whole, own = Mock(), Mock(), Mock()
    opened, scoped = Mock(return_value=bus), Mock(return_value=own)
    looking = Mock()
    looking.return_value.claim_placed.side_effect = lambda: steps.append("claim")

    def wait(delay: float, timeout: float | None = None) -> None:
        steps.append((delay, timeout))
        if len(steps) == 6:
            raise RuntimeError("bus closed")

    monkeypatch.setattr(factory, "open_bus", opened)
    monkeypatch.setattr(lanes, "scoped", scoped)
    monkeypatch.setattr(store, "connect", lambda: whole)
    monkeypatch.setattr(commands, "hive_id", lambda: "host")
    monkeypatch.setattr(starts, "Claimer", looking)
    monkeypatch.setattr(lanes, "scope", {"the login": frozenset({"one"})}.get)
    monkeypatch.setattr(starts, "looked", lambda at, swarms: steps.append(("looked", at, swarms)))
    monkeypatch.setattr(starts.registry, "wall_ms", lambda: 7)
    monkeypatch.setattr(starts, "scheduled_wait", wait)
    login = tmp_path / "login"
    login.write_text("the login")
    given = {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": "nats://hub",
        "AGENTIHOOKS_BUS_CREDENTIALS": str(login),
    }
    with pytest.raises(RuntimeError, match="bus closed"):
        starts._loop(given)
    opened.assert_called_once_with(
        BusConfig(backend="nats", url="nats://hub", credentials="the login", provision=False)
    )
    scoped.assert_called_once_with(whole, "the login")
    looking.assert_called_once_with(own, bus, "host")
    assert steps == ["claim", ("looked", 7, frozenset({"one"})), (2.0, 3.0)] * 2
    bus.close.assert_called_once_with()


@pytest.mark.feature("hive-claims-its-placed-starts")
def test_the_start_loop_runs_in_a_named_thread_that_never_holds_the_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    from threading import current_thread

    from scripts.hive import starts

    ran: list[tuple[object, str, bool]] = []
    monkeypatch.setattr(
        starts, "keep", lambda environ: ran.append((environ, current_thread().name, current_thread().daemon))
    )
    given = {"ONE": "1"}
    thread = starts.serve(given)
    thread.join(10)
    assert ran == [(given, "hive-starts", True)]
    assert not thread.is_alive()
