"""The stale tick watcher: a process apart from the tick, alerting every seat once per stale episode."""

import hashlib
import json
import sys
import time
from collections.abc import Callable
from threading import Event, Lock, Thread
from typing import Any

from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import blockers, panic, restore_parts, scheduled_tick, sd_notify, tick_heartbeat, timing
from scripts.swarm.store import RedisStore
from scripts.swarm_v2 import front_door

KEY = "tick-watch"
SENDER = "swarm"
STALE_TICK = "stale tick"
PASS_S = 60
SLUG_PASS_S = 120
BEAT_S = 30
DAY_MS = 86_400_000
BLOCKED_LIMIT = 5
REPAIR_S = SLUG_PASS_S - 20
RESTART_S = scheduled_tick.STOP_S + 5
WATCHDOG = "WATCHDOG=1"
ALERT = (
    "The tick of swarm {slug} is stale: {evidence}. Until it recovers no swarm alert, nudge, merge or spawn happens; "
    "keep working your own task and do not wait on the tick. The watchdog restarts the tick, and a resolved notice "
    "follows when a fresh pass completes."
)
RESOLVED = (
    "The tick of swarm {slug} runs again: a fresh pass completed at {at}, ending the stale stretch since {since}."
)
UNWATCHED = "Swarm {slug} stopped at {at}, so its tick, stale since {since}, is no longer watched."


def recipients(store: RedisStore, slug: str) -> list[str]:
    seats = {front_door.seat(slug)}
    seats.update(agent.seat or agent.name for agent in store.agents(slug) if agent.state != "finished")
    return sorted(seats)


class Guard:
    """One swarm's checks decide one at a time, and a check older than the last decision is dropped.

    A check stuck while it decides holds the later ones back until the blocked limit exits the watcher.
    """

    def __init__(self):
        self.lock, self.decided, self.stuck = Lock(), None, []


def watch_pass(
    store: RedisStore,
    slug: str,
    now: int,
    since: int,
    repair: Callable[[str, int], list[str]] | None = None,
    guard: Guard | None = None,
) -> list[str]:
    if refused := restore_parts.refusal(store, slug):
        return _tell_half(store, slug, now, refused)
    guard = guard or Guard()
    judged = store.config(slug).state in tick_heartbeat.JUDGED
    beat = tick_heartbeat.read(store, slug)
    evidence = tick_heartbeat.stale(beat, now, None if beat else since)
    with guard.lock:
        if guard.decided is not None and now < guard.decided:
            return []
        guard.decided = now
        episode = _read(store, slug)
        if not judged:
            return _resolve(store, slug, now, episode, UNWATCHED, "is no longer watched") if episode else []
        if not evidence:
            return _resolve(store, slug, now, episode, RESOLVED, "runs again") if episode else []
        told = _alert(store, slug, now, episode, evidence)
        if not repair or tick_heartbeat.halted(store, slug):
            return told
        print(f"{slug}: repairing the stale tick on: {'; '.join(evidence)}", file=sys.stderr)
        return told + repair(slug, now)


class Repair:
    """The scheduler serves every swarm on the machine, so it restarts at most once per stale window.

    The restart runs under its own bound and the respawn under what is left of the repair bound, so a hung herdr
    read or spawn returns the repair inside the pass deadline and never counts as a blocked pass.
    """

    def __init__(
        self,
        restart: Callable[[], str],
        respawn: Callable[[str], list[str]],
        bounds: tuple[float, float] = (RESTART_S, REPAIR_S),
    ) -> None:
        self.restart, self.respawn, self.restarted, self.lock = restart, respawn, None, Lock()
        self.bounds = bounds

    def __call__(self, slug: str, now: int) -> list[str]:
        with self.lock:
            due = self.restarted is None or now - self.restarted >= tick_heartbeat.LIMIT_MS
            if due:
                self.restarted = now
        deadline = time.monotonic() + self.bounds[1]
        actions = bounded(lambda: [self.restart()], min(self.bounds), "the scheduler restart") if due else []
        left = max(deadline - time.monotonic(), 0)
        return actions + bounded(lambda: self.respawn(slug), left, "the master respawn")


def bounded(call: Callable[[], list[str]], limit_s: float, step: str) -> list[str]:
    """Return the actions of one repair step, or the plain words of its timeout when it outlasts ``limit_s``.

    A step left running finishes on its own thread while the repair goes on, so the next step can overlap it,
    and an error it raises after its bound is reported on stderr.
    """
    done: list[list[str]] = []
    failed: list[Exception] = []
    abandoned = Event()

    def work() -> None:
        try:
            done.append(call())
        except Exception as exc:
            if abandoned.is_set():
                timing.emit(sys.stderr, f"{step} failed after its bound: {type(exc).__name__}: {exc}")
            failed.append(exc)

    worker = Thread(target=work, daemon=True)
    worker.start()
    worker.join(limit_s)
    abandoned.set()
    if failed:
        raise failed[0]
    return done[0] if done else [f"left {step} running after {limit_s:.1f} seconds"]


def _tell_half(store: RedisStore, slug: str, now: int, refused: str) -> list[str]:
    """No tick runs on a swarm that is restored or half restored, so it is not judged. The master hears of a restore
    that ended part way once a day, and nothing of one that runs."""
    if refused == restore_parts.RUNNING.format(slug=slug):
        return []
    address = front_door.seat(slug)
    try:
        InboxStore(store.redis).send(SENDER, address, refused, item_id=_item_id(slug, now // DAY_MS, address, "half"))
    except DuplicateItem:
        return []
    return [f"told {address} that a restore ended part way"]


def _alert(store: RedisStore, slug: str, now: int, episode: dict[str, Any] | None, evidence: list[str]) -> list[str]:
    episode = episode or {"since": now, "told": []}
    fresh = [address for address in recipients(store, slug) if address not in episode["told"]]
    text = ALERT.format(slug=slug, evidence="; ".join(evidence))
    for address in fresh:
        _send(store, address, text, _item_id(slug, episode["since"], address, "alert"))
    _save(store, slug, {**episode, "told": sorted([*episode["told"], *fresh])})
    blockers.record(store, slug, STALE_TICK, "; ".join(evidence), now)
    panic.count_error(store, slug, STALE_TICK, now)
    return [f"told {address} the tick is stale" for address in fresh]


def _resolve(store, slug, now, episode, template, told) -> list[str]:
    text = template.format(slug=slug, at=tick_heartbeat.clock(now), since=tick_heartbeat.clock(episode["since"]))
    for address in episode["told"]:
        _send(store, address, text, _item_id(slug, episode["since"], address, "resolved"))
    store.redis.delete(store.key(slug, KEY))
    return [f"told {address} the tick {told}" for address in episode["told"]]


def _send(store, address, text, item_id) -> None:
    try:
        InboxStore(store.redis).send(SENDER, address, text, fyi=True, item_id=item_id)
    except DuplicateItem:
        return


def _item_id(slug, since, address, kind) -> str:
    return hashlib.sha256(f"{KEY}:{slug}:{since}:{address}:{kind}".encode()).hexdigest()[:12]


def _read(store, slug) -> dict:
    raw = store.redis.get(store.key(slug, KEY))
    return json.loads(raw) if raw else {}


def _save(store, slug, episode) -> None:
    store.redis.set(store.key(slug, KEY), json.dumps(episode))


def run(
    store: RedisStore, now: Callable[[], int], repair=None, wait=None, passes: int | None = None, beat=None
) -> None:
    beat = beat or _watchdog
    since, done, held = now(), 0, {}
    while passes is None or done < passes:
        beat()
        for slug in store.slugs():
            _judge(store, slug, now(), since, repair, held, beat)
            beat()
        done += 1
        (wait or time.sleep)(PASS_S)


def _judge(store, slug, now, since, repair, held, beat) -> None:
    guard = held[slug] = held.get(slug) or Guard()
    worker = Thread(target=_pass, args=(store, slug, now, since, repair, guard), daemon=True)
    worker.start()
    guard.stuck = [thread for thread in guard.stuck if thread.is_alive()]
    if _awaited(worker, beat):
        return
    guard.stuck.append(worker)
    if len(guard.stuck) >= BLOCKED_LIMIT:
        raise RuntimeError(f"the pass of {slug} stayed blocked through {BLOCKED_LIMIT} passes; the watcher exits")
    timing.emit(sys.stderr, f"{slug}: its pass is still blocked after {SLUG_PASS_S} seconds; the watch goes on")


def _pass(store, slug, now, since, repair, guard) -> None:
    try:
        for action in watch_pass(store, slug, now, since, repair, guard):
            timing.emit(sys.stdout, f"{slug}: {action}")
    except Exception as exc:
        timing.emit(sys.stderr, f"{slug}: {type(exc).__name__}: {exc}")


def _awaited(worker: Thread, beat: Callable[[], None]) -> bool:
    deadline = time.monotonic() + SLUG_PASS_S
    while True:
        worker.join(min(BEAT_S, deadline - time.monotonic()))
        if not worker.is_alive() or time.monotonic() >= deadline:
            return not worker.is_alive()
        beat()


def _watchdog() -> None:
    sd_notify.notify(WATCHDOG)
