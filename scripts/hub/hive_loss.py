import json
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from scripts.events.bus import Bus, StateConflict
from scripts.events.envelope import Envelope
from scripts.hive import execution_events, master_notice, pod_identity, pod_owner, presence
from scripts.hub import lease
from scripts.hub.reconciler import event_slugs
from scripts.hub.registry import Reactor
from scripts.swarm import store as swarm_store
from scripts.swarm.store import RedisStore

BUCKET = "hub-hive-loss"
INDEX = "started"
REASON = "hive-lost"
PRUNE_MS = 60_000
# A hive is judged lost only after this hub watched presence for a full TTL without a gap longer than one beat.
GAP_MS = presence.BEAT_SECONDS * 1000


class HiveLoss:
    def __init__(self, bus: Bus, clock: lease.Clock = lease.wall_ms, store: RedisStore | None = None) -> None:
        self._bus = bus
        self._store = store
        self._entered: dict[str, int] | None = None
        self._quiet: dict[tuple[str, str, str], int] = {}
        self._state = bus.state(BUCKET)
        self._clock = clock
        self._emit = execution_events.emit
        self._pruned = self._watching = self._polled = clock()

    def reactor(self) -> Reactor:
        return Reactor("hive-loss", "swarm.*.execution.started", self.handle, singleton=True, poll=self.poll)

    def handle(self, event: Envelope) -> None:
        key = event.data.get("claim_key")
        if event.type != "execution.started" or not key or not event.data.get("hive"):
            return

        def add(rows: dict[str, Any]) -> bool:
            if key in rows and rows[key]["data"]["claim_revision"] >= event.data["claim_revision"]:
                return False
            rows[key] = event.to_dict()
            return True

        self._edit(add)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now - self._polled > GAP_MS:
            self._watching = now
        self._polled = now
        entry = self._state.get(INDEX)
        prune = now >= self._pruned + PRUNE_MS
        by_pod = defaultdict(list)
        for key, raw in (json.loads(entry.value) if entry else {}).items():
            data = raw["data"]
            by_pod[(raw["swarm"], data["hive"], pod_identity.named(data))].append((key, Envelope.from_dict(raw)))
        self._observe(now, entry is not None)
        done: list[str] = []
        losses: dict[tuple[str, str], list[Envelope]] = defaultdict(list)
        for (swarm, hive, pod), starts in by_pod.items():
            if not guard():
                break
            lost = self._lost(swarm, hive, pod, now)
            if lost or prune:
                reason = "" if lost and lost != hive and self._replaced(hive, pod) else REASON
                settled, exits = self._settle(starts, bool(lost), now, reason)
                done += settled
                if exits and reason:
                    losses[swarm, lost] += exits
        else:
            if prune:
                self._pruned = now
        if done:

            def drop(rows: dict[str, Any]) -> bool:
                found = [key for key in done if key in rows]
                for key in found:
                    del rows[key]
                return bool(found)

            self._edit(drop)
            self._report([(swarm, lost, exits) for (swarm, lost), exits in losses.items()])

    def _lost(self, swarm: str, hive: str, pod: str, now: int) -> str:
        """The lost hive, or its one lost pod while another keeps the hive beating; empty while neither is lost. A pod
        is lost only once it stayed quiet for one beat more, since after a bus outage its sibling may beat first."""
        bus = self._bus.for_swarm(swarm)
        if not self._judged(swarm, now):
            return ""
        if presence.lost(bus, hive, now - presence.ROLL_MS):
            return hive
        if not pod or presence.lost(bus, hive, now) or not presence.pod_lost(bus, hive, pod, now):
            self._quiet.pop((swarm, hive, pod), None)
            return ""
        return f"{hive} pod {pod}" if now - self._quiet.setdefault((swarm, hive, pod), now) >= GAP_MS else ""

    def _replaced(self, hive: str, pod: str) -> bool:
        """Whether the quiet ``pod`` of the beating hive left its one place to a new pod, which can resume its agents:
        their exit then names no reason, since the hub orders no resume for one that does."""
        return self._store is not None and pod_owner.one_place(self._store.redis, hive, pod)

    def _observe(self, now: int, watching: bool) -> None:
        """Record since when each swarm has been on the events engine, keeping the last record when the store fails."""
        if not watching:
            return
        try:
            self._store = self._store or swarm_store.connect()
            events = event_slugs(self._store)
        except (swarm_store.SwarmError, *swarm_store.store_errors()) as exc:
            print(f"hub: hive loss kept its last events swarms; the store read failed ({exc})", file=sys.stderr)
            return
        start = self._watching if self._entered is None else now
        seen = self._entered or {}
        self._entered = {swarm: seen.get(swarm, start) for swarm in events}

    def _judged(self, swarm: str, now: int) -> bool:
        """A swarm is judged once this hub has watched it on the events engine for a full presence TTL."""
        since = (self._entered or {}).get(swarm)
        return since is not None and now - max(self._watching, since) >= presence.TTL_MS

    def _settle(
        self, starts: list[tuple[str, Envelope]], lost: bool, now: int, reason: str
    ) -> tuple[list[str], list[Envelope]]:
        done: list[str] = []
        exits: list[Envelope] = []
        for key, start in starts:
            claim = self._bus.for_swarm(start.swarm).state("spoke-work").get(key)
            value = json.loads(claim.value) if claim else {}
            running = value.get("state") == "started" and value.get("claim_revision") == start.data["claim_revision"]
            if running and not lost:
                continue
            if running:
                exited = replace(
                    start,
                    id=f"exited:{start.id}",
                    type="execution.exited",
                    time=now,
                    cause=start.id,
                    data={**start.data, **({"reason": reason} if reason else {})},
                )
                self._emit(self._bus, exited)
                exits.append(exited)
            done.append(key)
        return done, exits

    def _report(self, losses: list[tuple[str, str, list[Envelope]]]) -> None:
        """Log every lost hive with the executions it ended, then tell the master of each swarm once, logging a send
        the store refused and going on to the next swarm."""
        for swarm, hive, exits in losses:
            print(f"hub: hive {hive} of swarm {swarm} lost; exited {master_notice.ended(exits)}", file=sys.stderr)
        if self._store is not None:
            for swarm, hive, exits in losses:
                try:
                    master_notice.lost(self._store.redis, swarm, hive, exits)
                except swarm_store.store_errors() as exc:
                    print(f"hub: hive {hive} of swarm {swarm} lost; its master item failed ({exc})", file=sys.stderr)

    def _edit(self, change: Callable[[dict[str, Any]], bool]) -> None:
        for _ in range(8):
            entry = self._state.get(INDEX)
            rows = json.loads(entry.value) if entry else {}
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
        raise StateConflict("hive loss index remained contended")
