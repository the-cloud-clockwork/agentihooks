import json
import time
from collections.abc import Callable

from scripts.events.bus import Bus, StateConflict
from scripts.hive import boot_clock, pod_identity
from scripts.scheduler import process_interval

BUCKET = "hive-presence"
TTL_MS = 45_000
HIVE_LOST_MS = 150_000
ROLL_MS = HIVE_LOST_MS - TTL_MS
BEAT_SECONDS = 15
BEAT_LIMIT_S = 12.0
CLOSE_LIMIT_S = 2.0


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def pod_key(hive: str, pod: str) -> str:
    return f"{hive}/{pod}"


def machine_fields() -> dict[str, str | int]:
    """This machine's name, boot second and, while the kernel names it, its boot, for a hive's own record; empty
    while the boot second cannot be read."""
    found, named = boot_clock.read(), boot_clock.boot_id()
    if not found:
        return {}
    return {"machine": found[0], "booted_s": found[1]} | ({"boot_id": named} if named else {})


def beat(bus: Bus, hive: str, at_ms: int) -> int:
    """Renews the hive's record and, while pods are named, the record of this pod, which the hive's then names as the
    last to beat. The hive's record also carries this machine's name and boot second, while they can be read."""
    own = pod_identity.own()
    if own:
        _renew(bus, pod_key(hive, own[pod_identity.FIELD]), at_ms, {})
    return _renew(bus, hive, at_ms, {**own, **machine_fields()})


def _renew(bus: Bus, key: str, at_ms: int, named: dict[str, str | int]) -> int:
    """Renews one record; a conflict means another beat of it landed first, so the record is as fresh."""
    store = bus.state(BUCKET)
    entry = store.get(key)
    value = json.dumps({"heartbeat_ms": at_ms, "expires_ms": at_ms + TTL_MS, **named}).encode()
    try:
        return store.update(key, value, entry.revision) if entry else store.create(key, value)
    except StateConflict:
        landed = store.get(key)
        if landed is None:
            raise
        return landed.revision


def lost(bus: Bus, hive: str | None, at_ms: int) -> bool:
    if not hive:
        return False
    entry = bus.state(BUCKET).get(hive)
    return entry is not None and json.loads(entry.value)["expires_ms"] <= at_ms


def pod_lost(bus: Bus, hive: str, pod: str, at_ms: int) -> bool:
    """Whether the pod's own record lapsed while another pod keeps the hive's: only a beat that names another pod tells
    a quiet pod from a hive that names none, so a hive of one pod is judged by ``lost`` alone."""
    store = bus.state(BUCKET)
    shared, own = store.get(hive), store.get(pod_key(hive, pod))
    if not pod or shared is None or own is None:
        return False
    last: object = json.loads(shared.value).get(pod_identity.FIELD)
    return bool(last) and last != pod and json.loads(own.value)["expires_ms"] <= at_ms


class Heartbeat:
    def __init__(self, bus: Bus, hive: str, clock: Callable[[], int]):
        self.bus, self.hive, self.clock = bus, hive, clock
        self._interval = process_interval.Interval(self._renew, every=BEAT_SECONDS)

    def __enter__(self) -> "Heartbeat":
        self._renew()
        self._interval.start()
        return self

    def _renew(self) -> None:
        beat(self.bus, self.hive, self.clock())

    def check(self) -> None:
        self._interval.check()

    def __exit__(self, *_args: object) -> None:
        self._interval.close()
