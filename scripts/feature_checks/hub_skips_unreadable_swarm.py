import asyncio
import io
import threading
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from contextlib import redirect_stderr
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

OPEN_S, LATE_S, ROOM_S = 0.2, 0.25, 10.0
PACE = {True: (OPEN_S, LATE_S), False: (ROOM_S, 0.0)}


def _listed(late: dict[str, float]) -> Callable[[Any], Coroutine[Any, Any, list[str]]]:
    async def discover(js: Any) -> list[str]:
        await asyncio.sleep(late["listing"])
        return ["blocked", "served", "ended"]

    return discover


def _chosen(run: Callable[[Coroutine[Any, Any, Any]], Any], late: dict[str, float]) -> Any:
    def choose(swarms: list[str]) -> list[str]:
        run(asyncio.sleep(late["choice"]))
        return [swarm for swarm in swarms if swarm != "ended"]

    return SimpleNamespace(select=choose)


def _silent_choice_ends(receive: Callable[[], set[str]], late: dict[str, float]) -> bool:
    from scripts.events import nats

    late["choice"] = 1
    with patch.object(nats, "SWARM_SELECT_S", 0.03):
        try:
            receive()
        except TimeoutError:
            late["choice"] = 0
            return True
    return False


def _open_served(root: Any, silent: bool) -> None:
    """Opens the healthy swarm ahead of the silent pass, whose round always lasts its whole short limit."""
    if silent:
        root.for_swarm("served")


def _opening_isolated(silent: bool) -> bool:
    from scripts.events import memory, nats, nats_scope
    from scripts.events.bus import CALLS_UNTIL, Bus
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.events.scope import RoutedLog
    from scripts.events.subjects import subject

    config = BusConfig(scoped=True)
    backend = memory.open_bus(config)
    root = cast(Any, object.__new__(nats.NatsBus))
    root._config, root._lock, root._scan_lock = config, threading.Lock(), threading.Lock()
    root._views = dict[str, Future[Bus]]()
    root._skipped_views, root._open_causes = {}, {}
    legacy = memory.open_bus(BusConfig())
    root._js, root._legacy_events = Mock(), legacy.events

    def run(coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run(asyncio.wait_for(coro, min(10, CALLS_UNTIL.get() - time.monotonic())))

    root._loop = Mock(closed=False, run=run)
    open_s, late_s = PACE[silent]
    late = {"listing": late_s, "choice": late_s}
    root._readers = _chosen(run, late)
    log = RoutedLog(lambda swarm: root.for_swarm(swarm).events, lambda: root._logs("events"), config.queue)
    consumer = log.consumer("isolation", "swarm.*.execution.started")
    released = threading.Event()
    attempts: list[str] = []
    mode = ["silent" if silent else "refused"]

    def build(parent: Any, swarm: str) -> Any:
        attempts.append(swarm)
        if swarm == "blocked" and mode[0] == "silent":
            released.wait(10)
        elif mode[0] == "all" or swarm == "blocked" and mode[0] == "refused":
            raise RuntimeError("no quorum")
        return SimpleNamespace(events=backend.for_swarm(swarm).events, select_readers=Mock())

    def receive() -> set[str]:
        deliveries = consumer.fetch(10, 200)
        for delivery in deliveries:
            delivery.ack()
        late.update(listing=0, choice=0)
        return {delivery.event.swarm for delivery in deliveries}

    said = io.StringIO()
    try:
        with (
            patch.object(nats_scope, "discover_swarms", _listed(late)),
            patch.object(nats_scope, "NatsScopedBus", build),
            patch.object(nats, "SWARM_OPEN_S", open_s),
            redirect_stderr(said),
        ):
            _open_served(root, silent)
            backend.events.publish(
                subject("served", "execution", "started"),
                Envelope("served", "execution.started", "served", "execution", "work", 1, 0, "probe", {}),
            )
            if receive() != {"served"} or receive() or attempts.count("blocked") != 1:
                return False
            told_once = said.getvalue().count("swarm 'blocked' skipped:") == 1
            if not told_once or "ended" in attempts or not _silent_choice_ends(receive, late):
                return False
            mode[0] = "ok"
            released.set()
            with patch.object(nats, "SWARM_RETRY_S", 0), patch.object(nats, "SWARM_OPEN_S", ROOM_S):
                root.for_swarm("blocked")
                backend.events.publish(
                    subject("blocked", "execution", "started"),
                    Envelope("recovered", "execution.started", "blocked", "execution", "work", 1, 0, "probe", {}),
                )
                if receive() != {"blocked"}:
                    return False
                root._views.clear()
                mode[0] = "all"
                try:
                    receive()
                except RuntimeError as error:
                    return str(error) == "no quorum"
    except Exception:
        return False
    finally:
        released.set()
        backend.close()
        legacy.close()
    return False


def serves_the_others() -> bool:
    from scripts.hub import reconciler
    from scripts.storage.errors import StoreSilent

    store = Mock()
    store.slugs.return_value = ["blocked", "served"]
    refusal = Mock(side_effect=[StoreSilent("no answer"), ""])
    skipped: dict[str, str] = {}
    with patch.object(reconciler.restore_parts, "refusal", refusal):
        try:
            partial = reconciler.event_slugs(store, skipped) == ["served"] and "blocked" in skipped
            refusal.side_effect = StoreSilent("store unavailable")
            try:
                reconciler.event_slugs(store)
            except StoreSilent:
                return partial and _opening_isolated(False) and _opening_isolated(True)
        except Exception:
            return False
    return False
