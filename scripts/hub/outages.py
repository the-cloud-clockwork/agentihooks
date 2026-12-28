"""Watches when a hive's machine, or the hub's own machine, booted again after a power loss, and tells the master seat
of every swarm the hub serves once each outage settles: for information once every hive the outage touched has beaten
again, as work, naming the ones still silent, once the newest boot of the outage is ``WORK_AFTER_S`` seconds old.

A hive that was drained, removed or scaled away on purpose plays no part: ``registry.hives`` lists only the hives the
hub still wants, and a hive that drains mid outage drops out of it on the next poll."""

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from scripts.events.bus import Bus, OpensOneStore, StateConflict, StateEntry, StateStore
from scripts.hive import boot_clock, master_notice, presence, registry
from scripts.hub import lease
from scripts.hub.reconciler import event_slugs
from scripts.hub.registry import Polled, Reactor
from scripts.swarm import store as swarm_store

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

BUCKET = "hub-outages"
INDEX = "outages"
HUB = "_hub"
KEEPER_KEY = "_keeper"
POLL_MS = 30_000
GROUP_WINDOW_S = 900
WORK_AFTER_S = 600
NO_REPAIR = "The stream keeper left no repair lines."


def read_keeper(store: "RedisStore") -> bytes | None:
    """The stream keeper's last repair lines, raw, the way the code base already reads the swarm's gate outside the
    keeper: from the swarm's records, which hold both."""
    return store.redis.store.records.get(KEEPER_KEY).value


def _stamp(boot_s: int) -> str:
    return datetime.fromtimestamp(boot_s, tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _at_s(at: object) -> float | None:
    if not isinstance(at, str):
        return None
    try:
        return datetime.fromisoformat(at).timestamp()
    except ValueError:
        return None


def _again(known: dict[str, Any], boot_s: int, named: str) -> bool:
    """Whether a reading is a boot after the known one: another name of the kernel for its boot where both sides
    name one, since a step of the clock moves the boot second of one boot; else a later boot second."""
    if named and known.get("boot_id"):
        return bool(named != known["boot_id"])
    return bool(boot_s > known["booted_s"])


def _record(entry: StateEntry | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    try:
        found: Any = json.loads(entry.value)
    except ValueError:
        return None
    return cast(dict[str, Any], found) if isinstance(found, dict) else None


def _beat_ms(data: dict[str, Any] | None) -> int:
    at = (data or {}).get("heartbeat_ms")
    return at if isinstance(at, int) else -1


class Outages(Polled):
    def __init__(self, bus: Bus, clock: lease.Clock = lease.wall_ms, store: "RedisStore | None" = None) -> None:
        self._bus = bus
        self._clock = clock
        self._store = store
        self._state = bus.state(BUCKET)
        self._due = 0

    def reactor(self) -> Reactor:
        return Reactor("outages", "swarm.*.outages.requested", lambda _: None, singleton=True, poll=self.poll)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now < self._due or not guard():
            return
        self._due = now + POLL_MS
        try:
            store = self._store = self._store or swarm_store.connect()
            self._edit(lambda rows: self._advance(store, rows, now))
        except (swarm_store.SwarmError, *swarm_store.store_errors()) as exc:
            print(f"hub: outages kept its last state; a read or send failed ({exc})", file=sys.stderr)

    def _hives(self, store: "RedisStore") -> list[str]:
        """Every hive the hub still wants: drained, removed and scaled away hives play no part in an outage."""
        return [record["id"] for record in registry.hives(store.redis) if record.get("draining") != "yes"]

    def _beats(self, slug: str) -> StateStore:
        """The store the hives beat into for one swarm, without its view where the bus can: the hub closes the view of
        a stopped swarm, and opening it again here would undo that at every poll."""
        if isinstance(self._bus, OpensOneStore):
            return self._bus.swarm_state(slug, presence.BUCKET)
        return self._bus.for_swarm(slug).state(presence.BUCKET)

    def _presence(self, store: "RedisStore", hives: list[str]) -> dict[str, dict[str, Any] | None]:
        """Each hive's newest beat among the swarms the hub serves, since a hive beats into each swarm's own scope. A
        swarm that does not answer is left out; the poll fails only when none does."""
        newest: dict[str, dict[str, Any] | None] = dict.fromkeys(hives)
        slugs, failures = event_slugs(store), list[Exception]()
        for slug in slugs:
            try:
                beats = self._beats(slug)
                read = {hive_id: _record(beats.get(hive_id)) for hive_id in hives}
            except Exception as exc:
                print(f"hub: outages read no beats of swarm {slug}; {type(exc).__name__}: {exc}", file=sys.stderr)
                failures.append(exc)
                continue
            for hive_id, data in read.items():
                if data is not None and _beat_ms(data) >= _beat_ms(newest[hive_id]):
                    newest[hive_id] = data
        if failures and len(failures) == len(slugs):
            raise failures[0]
        return newest

    def _readings(self, presence_by_hive: dict[str, dict[str, Any] | None]) -> list[tuple[str, str, int, str]]:
        readings: list[tuple[str, str, int, str]] = []
        own = boot_clock.read()
        if own is not None:
            readings.append((HUB, own[0], own[1], boot_clock.boot_id()))
        for hive_id, data in presence_by_hive.items():
            machine, boot_s = (data or {}).get("machine"), (data or {}).get("booted_s")
            named = (data or {}).get("boot_id")
            if isinstance(machine, str) and machine and isinstance(boot_s, int):
                readings.append((hive_id, machine, boot_s, named if isinstance(named, str) else ""))
        return readings

    def _joined(
        self,
        store: "RedisStore",
        open_: dict[str, Any] | None,
        boots: dict[str, dict[str, Any]],
        hives: list[str],
        reading: tuple[str, str, int],
        seen_ms: tuple[int, int],
    ) -> dict[str, Any]:
        """The open outage with one more boot in it: `seen_ms` is when the hub saw the boot and when its source beat
        with it, which is when a hive that reports its own boot counts as back."""
        (source, machine, boot_s), (now, beat_ms) = reading, seen_ms
        if open_ is not None and boot_s - open_["first_boot_s"] > GROUP_WINDOW_S:
            self._close(store, open_, boots)
            open_ = None
        if open_ is None:
            open_ = {"first_boot_s": boot_s, "newest_boot_s": boot_s, "opened_ms": now, "machines": {}, "hives": {}}
        open_["machines"][machine] = boot_s
        open_["newest_boot_s"] = max(open_["newest_boot_s"], boot_s)
        for hive_id in hives:
            if boots.get(hive_id, {}).get("machine") == machine:
                open_["hives"].setdefault(hive_id, None)
        if source in open_["hives"]:
            open_["hives"][source] = beat_ms
        return open_

    def _settled(
        self,
        store: "RedisStore",
        open_: dict[str, Any],
        boots: dict[str, dict[str, Any]],
        hives: list[str],
        presence_by_hive: dict[str, dict[str, Any] | None],
        now: int,
    ) -> dict[str, Any] | None:
        open_["hives"] = {hive_id: back for hive_id, back in open_["hives"].items() if hive_id in hives}
        for hive_id, back in open_["hives"].items():
            if back is not None:
                continue
            data = presence_by_hive.get(hive_id)
            beat_ms = (data or {}).get("heartbeat_ms")
            if isinstance(beat_ms, int) and beat_ms >= open_["opened_ms"]:
                open_["hives"][hive_id] = beat_ms
        resolved = all(back is not None for back in open_["hives"].values())
        overdue = now - open_["newest_boot_s"] * 1000 >= WORK_AFTER_S * 1000
        if resolved or overdue:
            self._close(store, open_, boots)
            return None
        return open_

    def _advance(self, store: "RedisStore", state: dict[str, Any], now: int) -> bool:
        boots: dict[str, dict[str, Any]] = dict(state.get("boots") or {})
        open_: dict[str, Any] | None = dict(state["open"]) if state.get("open") else None
        hives = self._hives(store)
        presence_by_hive = self._presence(store, hives)

        changed = False
        for source, machine, boot_s, named in self._readings(presence_by_hive):
            known = boots.get(source)
            moved = known is not None and known["machine"] != machine
            if known is not None and not moved and not _again(known, boot_s, named):
                if named and not known.get("boot_id"):
                    boots[source] = known | {"boot_id": named}
                    changed = True
                continue
            boots[source] = {"machine": machine, "booted_s": boot_s, "boot_id": named}
            changed = True
            if known is None or moved:
                continue
            beat = (presence_by_hive.get(source) or {}).get("heartbeat_ms")
            seen = (now, beat if isinstance(beat, int) else now)
            open_ = self._joined(store, open_, boots, hives, (source, machine, boot_s), seen)

        if open_ is not None:
            open_ = self._settled(store, open_, boots, hives, presence_by_hive, now)
            changed = True

        state["boots"], state["open"] = boots, open_
        return changed

    def _close(self, store: "RedisStore", open_: dict[str, Any], boots: dict[str, Any]) -> None:
        pending = sorted(hive_id for hive_id, back in open_["hives"].items() if back is None)
        text, first = self._text(store, open_, boots), open_["first_boot_s"]
        for slug in store.slugs():
            master_notice.send(store.redis, slug, text, master_notice.once("outage", slug, first), fyi=not pending)

    def _text(self, store: "RedisStore", open_: dict[str, Any], boots: dict[str, Any]) -> str:
        lines = [f"Outage at {_stamp(open_['first_boot_s'])}."]
        for machine in sorted(open_["machines"]):
            lines.append(f"Machine {machine} booted at {_stamp(open_['machines'][machine])}.")
        for hive_id in sorted(open_["hives"]):
            back = open_["hives"][hive_id]
            if back is None:
                lines.append(f"Hive {hive_id} is not back.")
                continue
            boot_s = boots.get(hive_id, {}).get("booted_s", open_["first_boot_s"])
            seconds = max(0, round(back / 1000 - boot_s))
            lines.append(f"Hive {hive_id} beat again {seconds} seconds after its machine booted.")
        lines.append(self._keeper_text(store, open_["first_boot_s"]))
        return " ".join(lines)

    def _keeper_lines(self, store: "RedisStore") -> list[Any] | None:
        try:
            raw = read_keeper(store)
        except (*swarm_store.store_errors(), AttributeError) as exc:
            print(f"hub: outages read no repair lines; the records store failed ({exc})", file=sys.stderr)
            return None
        if raw is None:
            return None
        try:
            lines: Any = json.loads(raw)
        except ValueError:
            return None
        return cast(list[Any], lines) if isinstance(lines, list) else None

    def _keeper_text(self, store: "RedisStore", since_s: int) -> str:
        told = [cast(dict[str, Any], line) for line in self._keeper_lines(store) or [] if isinstance(line, dict)]
        kept = [line for line in told if (at := _at_s(line.get("at"))) is not None and at >= since_s]
        if not kept:
            return NO_REPAIR
        said = "; ".join(
            f"{line.get('stream', '?')} {line.get('step', '?')}"
            + (f" ({line['details']})" if line.get("details") else "")
            for line in kept
        )
        return f"Stream keeper: {said}."

    def _edit(self, change: Callable[[dict[str, Any]], bool]) -> None:
        for _ in range(8):
            entry = self._state.get(INDEX)
            rows: dict[str, Any] = json.loads(entry.value) if entry else {}
            if not change(rows):
                return
            value = json.dumps(rows).encode()
            try:
                if entry:
                    self._state.update(INDEX, value, entry.revision)
                else:
                    self._state.create(INDEX, value)
                return
            except StateConflict:
                continue
        raise StateConflict("outages index remained contended")
