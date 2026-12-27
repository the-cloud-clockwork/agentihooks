"""The starts the controller places on a hive: the hive claims each from the hub and launches it in its own process, apart
from the lane spokes, whose launches can hold their loop for minutes."""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

from scripts.hive import account_slots, launch_steps, pod_owner, registry
from scripts.hive.orders import POD, Consumer, Orders, Start
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm import lease
from scripts.swarm.store import RedisStore

STARTS = "controller-starts"
OPERATION = "claim_start"
FIELD = "starts_claimed_at"
SWARMS = "starts_swarms"
EVERY = "*"
POLL_S = 2.0
RETRY_S = 30.0
AGAIN_MS = registry.BEAT_SECONDS * 1000
_LOOKED: dict[str, Any] = {}
_LEFT_OUT: set[tuple[str, str]] = set()
_RUNNING: "list[subprocess.Popen[bytes]]" = []

Launch = Callable[[Start], "subprocess.Popen[bytes]"]


def placed(store: RedisStore, slug: str) -> dict[str, Start]:
    """The starts placed in the swarm, by task; a row that reads as no start is named once and left out."""
    redis: Any = store.redis
    rows: dict[str, str] = redis.hgetall(store.key(slug, STARTS))
    found: dict[str, Start] = {}
    for task, raw in rows.items():
        try:
            found[task] = Start(**json.loads(raw))
        except (TypeError, ValueError) as exc:
            if (slug, raw) not in _LEFT_OUT:
                _LEFT_OUT.add((slug, raw))
                print(f"start of {task} in swarm {slug} left out ({type(exc).__name__}: {exc})", file=sys.stderr)
    return found


def claim_key(store: RedisStore, start: Start) -> str:
    return store.key(start.slug, "start-claim", start.execution_id, str(start.generation))


def held(redis: Any, hive: str) -> bool:
    """True while this pod may take no new agent: it was told to drain, or an execution fenced on the hive still runs
    that no live sibling pod owns."""
    return pod_owner.fenced(redis, hive) or registry.member_draining(redis, hive, registry.member_name())


def looked(at: int, swarms: frozenset[str] | None) -> None:
    _LOOKED.update({FIELD: at, SWARMS: [EVERY] if swarms is None else sorted(swarms)})


def reported() -> dict[str, Any]:
    """The hive record fields that say when this hive last looked for starts and of which swarms it may claim them; none
    while it never did."""
    return dict(_LOOKED)


def lists(hive: Mapping[str, Any], slug: str) -> bool:
    """Whether the hive may claim starts of the swarm; a hive on a release that names no swarms may."""
    return not {slug, EVERY}.isdisjoint(hive.get(SWARMS, [EVERY]))


def launch(start: Start, pod: str) -> "subprocess.Popen[bytes]":
    """Launch a claimed start in its own process, which holds the restart of this hive while it runs."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "scripts.hive.starts",
            start.hive,
            start.slug,
            start.task,
            start.execution_id,
            pod,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        env={**os.environ, launch_steps.CLAIMED_ENV: str(launch_steps.claimed())},
    )
    _RUNNING[:] = [*(running for running in _RUNNING if running.poll() is None), process]
    return process


def busy() -> bool:
    """Whether a launch of a start this hive began still runs."""
    return any(process.poll() is None for process in list(_RUNNING))


class Claimer:
    def __init__(self, store: RedisStore, bus: Any, hive: str, pod: str = POD, begin: Launch | None = None) -> None:
        self.store, self.bus, self.hive, self.pod = store, bus, hive, pod
        self.begin: Launch = begin or partial(launch, pod=pod)
        self.orders = Orders(store.redis)
        self._begun: dict[tuple[str, str], tuple[Any, int]] = {}

    def claim_placed(self) -> None:
        """Claims and launches every open start placed on this hive that this pod does not leave to a sibling; a launch
        that ended without an answer is tried again one beat after it began."""
        now = lease.now_ms(self.store)
        wanted: dict[tuple[str, str], Start] = {}
        for slug in self.store.slugs():
            for start in placed(self.store, slug).values():
                if start.hive == self.hive and now < start.expires_at and self.orders.ack(start) is None:
                    wanted[slug, start.execution_id] = start
        self._begun = {
            key: (process, at) for key, (process, at) in self._begun.items() if key in wanted or process.poll() is None
        }
        if not wanted or held(self.store.redis, self.hive):
            return
        for key, start in wanted.items():
            process, at = self._begun.get(key, (None, 0))
            if process is not None and (process.poll() is None or now - at < AGAIN_MS):
                continue
            if process is None and self.orders.left(start, now):
                continue
            with launch_steps.on(launch_steps.Steps()):
                if self._claimed(start):
                    self._begun[key] = (self.begin(start), now)

    def _claimed(self, start: Start) -> bool:
        request = {
            "op": OPERATION,
            "hive": self.hive,
            "pod": self.pod,
            "task": start.task,
            "execution": start.execution_id,
        }
        slots: Any = account_slots
        try:
            return slots.asker(self.bus.for_swarm(start.slug), start.slug, self.hive)(request) is not None
        except (account_slots.Unavailable, TimeoutError) as exc:
            print(
                f"hive start of {start.task} in swarm {start.slug} not claimed ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
            return False


def run(hive: str, slug: str, task: str, execution: str, pod: str) -> None:
    from scripts.hive.daemon import with_hosted_secret
    from scripts.swarm import store as swarm_store

    claimed = os.environ.pop(launch_steps.CLAIMED_ENV, "")
    steps = launch_steps.Steps(int(claimed) if claimed else None)
    steps.mark("boot")
    redis: Any = swarm_store.redis_client()
    try:
        start = placed(RedisStore(redis), slug).get(task)
        if start is None or start.execution_id != execution:
            return
        consumer = Consumer.local(redis, hive)
        consumer.pod = pod
        with launch_steps.on(steps):
            with_hosted_secret(hive, partial(consumer.begin, start))
    finally:
        redis.close()


def _loop(environ: Mapping[str, str]) -> None:
    from scripts.events import factory
    from scripts.events.config import BusConfig
    from scripts.hive.lanes import scope, scoped
    from scripts.swarm import commands
    from scripts.swarm.store import connect

    config = replace(BusConfig.from_environ(environ), provision=False)
    bus = factory.open_bus(config)
    try:
        store, hive = scoped(connect(), config.credentials), commands.hive_id()
        claimer, swarms = Claimer(store, bus, hive), scope(config.credentials)
        while True:
            claimer.claim_placed()
            looked(registry.wall_ms(), swarms)
            scheduled_wait(POLL_S, timeout=POLL_S + 1)
    finally:
        bus.close()


def keep(environ: Mapping[str, str], wait: Callable[[float], object] = time.sleep) -> None:
    while True:
        try:
            _loop(environ)
        except Exception as exc:
            print(f"hive starts stopped ({type(exc).__name__}: {exc}); starting again", file=sys.stderr)
            wait(RETRY_S)


def serve(environ: Mapping[str, str] = os.environ) -> threading.Thread:
    thread = threading.Thread(target=keep, args=(environ,), name="hive-starts", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    run(*sys.argv[1:])
