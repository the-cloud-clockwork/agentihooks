import hashlib
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, Protocol

from scripts.events.bus import Bus, Delivery, StateConflict
from scripts.events.config import QueuePolicy
from scripts.events.dead import dead_letter
from scripts.events.envelope import Envelope
from scripts.hive import (
    account_slots,
    admission,
    dispatch,
    execution_events,
    headroom,
    launch_steps,
    pod_identity,
    presence,
)
from scripts.hive.lane_places import Places
from scripts.hive.process_table import TABLE
from scripts.swarm import capacity, launch_check, offer_quota, readiness
from scripts.swarm_v2.runtime.base import NamedRuntime, SpawnRequest, Status

ASKED = "asked"
TRAILING_MS = 60_000
IDLE = {
    "busy": "a claim is held",
    "uncertain": "a launch is unsettled",
    ASKED: "the hub has not answered its admit ask",
    admission.HELD: "the hub holds the offer",
}


class SpawnUnavailable(RuntimeError):
    """A spawn refused for want of room or a seat, or as unsupported naming no harness; ``reason`` is the refusal."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def refusal(error: Exception) -> str:
    """The runtime refusal a failed spawn carries, empty for any other failure."""
    return error.reason if isinstance(error, SpawnUnavailable) else ""


class Tasks(Protocol):
    def request(self, event: Envelope) -> SpawnRequest | None:
        """The task carries admitted execution_id, execution_generation and claim_generation."""
        ...

    def reopen(self, event: Envelope, refused: str = "") -> None:
        """Asks the hub to reopen a task whose launch failed; ``refused`` is the runtime's refusal, which holds the
        task off this hive until its capacity changes."""
        ...

    def dead_lettered(self, event: Envelope) -> None:
        """Asks the hub to reopen a dead lettered offer, which advances its task's claim generation when no
        admission is held, so the next offer carries a fresh claim key."""
        ...

    def failed(self, event: Envelope, harness: str, reason: str) -> None: ...

    def launched(self, event: Envelope, placed: Any) -> None: ...


@dataclass(frozen=True)
class SlotsLeft:
    """How many more agents the hive's max agents leaves: for a task only the root hive takes, and for any other."""

    root_only: int
    other: int
    detail: str


@dataclass(frozen=True)
class SpokeConfig:
    swarm: Any
    lane: str
    hive: str
    policy: QueuePolicy = QueuePolicy()
    fit: Callable[[Envelope], bool] = readiness.anywhere
    accounts: Callable[..., list[capacity.Account]] | None = None
    room_at_launch: bool = True
    committed: "Committed | None" = None
    swarm_room: Callable[[str], tuple[int, int]] | None = None
    alone: Callable[[], bool] = lambda: True
    slots_left: Callable[[dict[str, Any] | None], SlotsLeft | None] | None = None
    places: Callable[[], Places] | None = None


def claim_key(event: Envelope) -> str:
    return hashlib.sha256(json.dumps([event.swarm, event.key, event.version]).encode()).hexdigest()


def reservation_key(named: list[str], pod: str) -> str:
    return hashlib.sha256(json.dumps([*named, pod] if pod else named).encode()).hexdigest()


def _holds(spoke: "Spoke") -> bool:
    """Whether a sibling spoke holds an offer, true when its pending read fails, after logging the failure."""
    try:
        return spoke.holding()
    except Exception as exc:
        print(
            f"hive spoke pending read failed ({type(exc).__name__}: {exc}); counted as one held offer", file=sys.stderr
        )
        return True


def _pod_shown(measured: dict[str, Any] | None) -> str:
    """The pod load a launch reading judged and, when the hive's trailing window gave one, that figure and its span."""
    if measured is None or "pod_load" not in measured:
        return "no pod load"
    shown = f"pod load {measured['pod_load']:.2f}"
    if "pod_load_since" not in measured:
        return shown
    seconds = (measured["measured_at"] - measured["pod_load_since"]) / 1000
    return f"{shown}, trailing {measured['trailing_pod_load']:.2f} over {seconds:.0f} s"


class Committed:
    """What the spokes of one hive have committed that their readings may not show yet: the offers each spoke the hive
    polls holds between its take and its launch, the clock times of the launches the hive started, and the pod CPU
    samples every spoke's readings left, which give the pod load over the trailing minute; ``count`` is the count of
    the hive's agents the lanes of a pass share, and ``ticks`` the node's CPU ticks at each sample."""

    def __init__(self) -> None:
        self.count: Any = None
        self.spokes: list[Spoke] = []
        self.launches: list[int] = []
        self.samples: list[tuple[int, int]] = []
        self.ticks: dict[int, list[int]] = {}

    def held(self, spoke: "Spoke") -> int:
        """The offers the hive's other spokes hold, taken and not yet launched or given back; a spoke whose pending
        read fails, such as another swarm's state stream mid migration, counts as holding one."""
        return sum(1 for other in self.spokes if other is not spoke and _holds(other))

    def since(self, checked: int) -> int:
        """The launches the hive started at or after a spoke's previous reading."""
        return sum(1 for launched in self.launches if launched >= checked)

    def pending(self, spoke: "Spoke", take: bool, start: int | None = None) -> int:
        """What a spoke's reading may not show yet: the launches still starting, those since the start of the trailing
        window the reading carries or else since the spoke's previous reading, and before a take also the offers the
        hive's other spokes hold."""
        return self.since(spoke.checked if start is None else start) + (self.held(spoke) if take else 0)

    def launched(self, at: int) -> None:
        """Records a launch and drops those every spoke has read since and the trailing minute no longer holds."""
        oldest = min(min((spoke.checked for spoke in self.spokes), default=at), at - TRAILING_MS)
        self.launches = [launched for launched in self.launches if launched >= oldest] + [at]

    def trailing(self, measured: dict[str, Any] | None) -> dict[str, Any] | None:
        """The reading with its pod load raised to the pod load since the newest of the hive's pod CPU samples at least
        a minute old, or else the oldest one, and the start of that window, which spans more than a minute only when no
        reading fell inside the last minute; a reading with no pod CPU counter, or with no older sample left once a
        backward clock or a restarted counter has dropped the samples ahead of it, keeps its own pod load. The node's
        CPUs used are those of the same window, so a take and the launch after it judge the same minute."""
        if measured is None or "pod_cpu_usec" not in measured:
            return measured
        at, usec = measured["measured_at"], measured["pod_cpu_usec"]
        kept = [sample for sample in self.samples if sample[0] < at and sample[1] <= usec]
        aged = [sample for sample in kept if at - sample[0] >= TRAILING_MS]
        self.samples = aged[-1:] + [sample for sample in kept if at - sample[0] < TRAILING_MS] + [(at, usec)]
        since, base = self.samples[0]
        self.ticks = {seen: ticks for seen, ticks in self.ticks.items() if since <= seen < at}
        if ticks := measured.get("cpu_ticks"):
            self.ticks[at] = ticks
        if since == at:
            return measured
        load = (usec - base) / (1000 * (at - since))
        own = measured.get("pod_load", load)
        trailing = {"pod_load": max(own, load), "trailing_pod_load": load, "pod_load_since": since}
        return {**measured, **self._node(measured, since), **trailing}

    def _node(self, measured: dict[str, Any], since: int) -> dict[str, float]:
        """The CPUs the node used since that sample; empty when the ticks of either end are missing or no later than
        the first."""
        prior, ticks = self.ticks.get(since), measured.get("cpu_ticks")
        used = headroom.used_since(prior, ticks, measured["cpus"]) if prior and ticks else None
        return {} if used is None else {"used_cpus": used}


class Spoke:
    def __init__(
        self,
        config: SpokeConfig,
        bus: Bus,
        runtime: NamedRuntime,
        tasks: Tasks,
        measure: Callable[[], dict | None] | None = None,
        clock: Callable[[], int] | None = None,
        view: Callable[[], readiness.Snapshot] | None = None,
    ) -> None:
        self.config, self.bus, self.runtime, self.tasks = config, bus.for_swarm(config.swarm.slug), runtime, tasks
        self.committed = config.committed
        self.checked = 0
        self._previous = None
        self._claimed_seen: tuple[int, int] | None = None
        self._timed: tuple[str, launch_steps.Steps] | None = None
        self._others: dict[str, int] = {}
        self._root_only = False
        self._left_to: frozenset[str] | None = None
        self._screened = False
        self._offer_room = True
        self._refused = False
        self._why = ("", "")
        self._told = ("", "")
        self.measure = measure or self._measure
        self.clock = clock or presence.now_ms
        source = readiness.Source()
        self.view = view or (lambda: source.snapshot(config.swarm.slug))
        named = [config.swarm.slug, config.lane, config.hive]
        self._pending_key = reservation_key(named, pod_identity.name())
        self._unnamed_key = reservation_key(named, "") if pod_identity.enabled() else ""

    def _measure(self) -> dict | None:
        sample = headroom.measure(time.time_ns() // 1_000_000, previous=self._previous)
        if sample is not None:
            self._previous = sample
        return sample

    def holding(self) -> bool:
        """True while this spoke holds a taken offer it has not launched or given back."""
        entry = self.bus.state("spoke-pending").get(self._pending_key)
        return entry is not None and bool(json.loads(entry.value))

    def _room(self, take: bool, launching: str = "") -> admission.Room:
        """The room this spoke's reading allows less, for a spoke sharing its hive's count, the launches still starting
        and before a take also the offers the hive's other spokes hold, with the pod load judged over the hive's
        trailing minute; that spoke's reading right before a spawn is logged. A swarm at its max agents leaves no room,
        counted without ``launching``, the agent admission already recorded, and before a take so does the hive at its
        own max agents."""
        measured: dict[str, Any] | None = self.measure()
        pending = 0
        if self.committed:
            measured = self.committed.trailing(measured)
            pending = self.committed.pending(self, take, measured.get("pod_load_since") if measured else None)
        self.checked = self.clock()
        running, ceiling = self.config.swarm_room(launching) if self.config.swarm_room else (0, 0)
        found = admission.room(measured, pending=pending, swarm_running=running, swarm_max_agents=ceiling)
        if take and found.room:
            found = self._capped(found, measured)
        if self.committed and not take:
            swarm, lane = self.config.swarm.slug, self.config.lane
            print(
                f"hive spoke for swarm {swarm} lane {lane} launch reading {_pod_shown(measured)}, {pending} launches "
                f"still starting, room {found.room} ({found.reason}: {found.detail})",
                file=sys.stderr,
            )
        return found

    def _capped(self, found: admission.Room, measured: dict[str, Any] | None) -> admission.Room:
        """The room within the places of the lane and the slots the hive's max agents leaves. A full lane leaves none,
        or lets the next take fit only the tasks its last places are kept for; when the hub keeps the last slots on the
        root hive, the next take fits only the tasks no other hive may run."""
        lane = self.config.places() if self.config.places else None
        full = lane.refusal() if lane else ""
        self._left_to = lane.left if lane and full else None
        if full and not self._left_to:
            return admission.Room(0, admission.MAX_AGENTS, full)
        left = self.config.slots_left(measured) if self.config.slots_left else None
        self._root_only = left is not None and left.other < 1
        if left is None or left.root_only >= found.room:
            return found
        return admission.Room(left.root_only, admission.MAX_AGENTS, left.detail)

    def poll(self, timeout_ms: int = 0) -> str:
        try:
            with presence.Heartbeat(self.bus, self.config.hive, self.clock) as heartbeat:
                self._why = ("", "")
                return self._tell(self._poll(timeout_ms, heartbeat))
        except Exception:
            return self._failed()

    def _tell(self, outcome: str) -> str:
        """Logs why the spoke took no offer when that differs from the last reason told; an empty queue tells nothing,
        since an offer handed back is away for some polls."""
        if outcome == "started":
            self._told = ("", "")
        reason, detail = self._why if self._why[0] else (IDLE.get(outcome, ""), "")
        if not reason:
            return outcome
        swarm, lane = self.config.swarm, self.config.lane
        told = (reason, offer_quota.harness(swarm, lane))
        if told != self._told:
            self._told = told
            print(
                f"hive spoke for swarm {swarm.slug} lane {lane}, which may run {told[1]}, takes no offer: "
                f"{reason}{detail}",
                file=sys.stderr,
            )
        return outcome

    def _failed(self) -> str:
        exc = sys.exception()
        swarm, lane = self.config.swarm.slug, self.config.lane
        print(f"hive spoke for swarm {swarm} lane {lane} poll failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        return "retry"

    def _poll(self, timeout_ms: int, heartbeat: presence.Heartbeat) -> str:
        recovered = self._recover(heartbeat)
        if recovered in ("busy", "uncertain", ASKED):
            return recovered
        heartbeat.check()
        found = self._room(take=True)
        if found.room < 1:
            self._why = ("no room", f" ({found.reason}: {found.detail})")
            return recovered or "held"
        self._screened, self._offer_room, self._refused = TABLE.serving, True, False
        fit = offer_quota.Fit(self.config.swarm, self.config.lane, self._fits, self.config.accounts)
        if not fit.free():
            self._why = ("no account is open", "")
            return recovered or "held"
        try:
            queue = self.bus.queue(readiness.queue_name(self.config.swarm.slug, self.config.lane), self.config.policy)
            delivery = readiness.take(queue, self.view, timeout_ms, fit)
        except Exception:
            return self._failed()
        if delivery is None:
            if fit.held:
                self._why = ("no open account for the offer", "")
            elif self._refused:
                self._why = ("the offer does not fit this hive now", "")
            return recovered or ("held" if fit.held else "empty")
        try:
            heartbeat.check()
            with dispatch.launching():
                return self._apply(delivery, heartbeat)
        except Exception:
            self._failed()
            return self._retry(delivery)

    def _retry(self, delivery: Delivery) -> str:
        try:
            if delivery.attempt >= self.config.policy.max_deliver:
                return self._exhaust(delivery)
        except Exception:
            self._failed()
        steps = self.config.policy.backoff_ms or (self.config.policy.ack_wait_ms,)
        delivery.nak(steps[min(delivery.attempt - 1, len(steps) - 1)])
        return "retry"

    def _reserve(self, delivery: Delivery) -> int:
        pending = self.bus.state("spoke-pending")
        entry = pending.get(self._pending_key)
        if entry and json.loads(entry.value):
            raise StateConflict
        value = json.dumps({"event": delivery.event.to_dict(), "attempt": delivery.attempt}).encode()
        return (
            pending.update(self._pending_key, value, entry.revision)
            if entry
            else pending.create(self._pending_key, value)
        )

    def _clear_pending(self, revision: int) -> None:
        self.bus.state("spoke-pending").update(self._pending_key, b"{}", revision)

    def _waiting(self, event: Envelope, prior: dict[str, Any]) -> str | None:
        state = prior.get("state")
        if state not in ("claimed", "launching", ASKED):
            return None
        hive, now = prior.get("owner"), self.clock()
        if presence.lost(self.bus, hive, now):
            return None
        if state == "launching":
            return "uncertain"
        pod = pod_identity.named(prior)
        if pod and presence.pod_lost(self.bus, hive or "", pod, now):
            return None
        if now - prior.get("at", 0) < self.config.policy.ack_wait_ms or self._reserved(event, prior):
            return "busy"
        swarm, lane = self.config.swarm.slug, self.config.lane
        print(
            f"hive spoke for swarm {swarm} lane {lane} ends the claim hive {hive} left on {event.key} "
            "with no reservation",
            file=sys.stderr,
        )
        return None

    def _reserved(self, event: Envelope, prior: dict[str, Any]) -> bool:
        """Whether the hive that wrote the claim still holds the reservation it recovers that claim from, under its key
        without a pod or that of the pod on the claim or of the pod that beat last, which may have adopted it. The key
        without a pod is read first, because an adoption writes the pod's key before it clears that one."""
        hive: str = prior.get("owner") or ""
        beat = self.bus.state(presence.BUCKET).get(hive)
        last: dict[str, Any] = json.loads(beat.value) if beat else {}
        named = [self.config.swarm.slug, self.config.lane, hive]
        pending = self.bus.state("spoke-pending")
        for pod in sorted({"", *(str(record.get(pod_identity.FIELD) or "") for record in (prior, last))}):
            entry = pending.get(reservation_key(named, pod))
            held = json.loads(entry.value) if entry else {}
            if held and claim_key(Envelope.from_dict(held["event"])) == claim_key(event):
                return True
        return False

    def _own(self, claim: dict[str, Any]) -> bool:
        """Whether this pod wrote the claim, or its hive did before it named its pods."""
        return claim.get("owner") == self.config.hive and pod_identity.named(claim) in ("", pod_identity.name())

    def _adopt_unnamed(self) -> None:
        """Moves the launch this hive left pending before it named its pods to this pod, once no other pod is live."""
        if not self._unnamed_key:
            return
        pending = self.bus.state("spoke-pending")
        left = pending.get(self._unnamed_key)
        if left is None or not json.loads(left.value):
            self._unnamed_key = ""
            return
        held = pending.get(self._pending_key)
        if (held and json.loads(held.value)) or not self.config.alone():
            return
        if held:
            pending.update(self._pending_key, left.value, held.revision)
        else:
            pending.create(self._pending_key, left.value)
        pending.update(self._unnamed_key, b"{}", left.revision)
        self._unnamed_key = ""

    def _end_leftover(self, name: str) -> bool:
        found = self.runtime.find(name)
        return found.ok and (found.value is None or self.runtime.reap(name).ok)

    def _first_seen(self, revision: int) -> int:
        """Records the clock time this spoke first sees its own claimed claim under a pending reservation and returns
        it for every later sight of that reservation, so recovery can wait out one admit ask timeout, the bound on the
        ask that wrote the claim, before it asks the hub again."""
        if self._claimed_seen is None or self._claimed_seen[0] != revision:
            self._claimed_seen = (revision, self.clock())
        return self._claimed_seen[1]

    def _recover(self, heartbeat: presence.Heartbeat) -> str | None:
        self._adopt_unnamed()
        pending = self.bus.state("spoke-pending").get(self._pending_key)
        if pending is None or not (record := json.loads(pending.value)):
            return None
        event = Envelope.from_dict(record["event"])
        entry = self.bus.state("spoke-work").get(claim_key(event))
        state = json.loads(entry.value)
        status = state["state"]
        own = self._own(state)
        if status in (ASKED, "claimed") and state.get("owner") == self.config.hive:
            if (
                own
                and status == "claimed"
                and self.clock() - self._first_seen(pending.revision) < account_slots.REQUEST_TIMEOUT_MS
            ):
                return "busy"
            if own:
                with dispatch.launching():
                    return self._ask_again(event, record["attempt"], entry.revision, pending.revision, heartbeat)  # pyright: ignore[reportOptionalMemberAccess]
        if status == "launching" and own:
            if not self._end_leftover(state["name"]):
                return "uncertain"
            if record["attempt"] < self.config.policy.max_deliver:
                self.tasks.reopen(event)
            self.bus.state("spoke-work").update(
                claim_key(event), json.dumps({"state": "ready"}).encode(), entry.revision
            )
            status = "ready"
        if status == "started":
            self._publish(Envelope.from_dict(state["event"]))
            self._report_launch(event, state.get("launch"))
        elif status == "dead_pending" or (status == "ready" and record["attempt"] >= self.config.policy.max_deliver):
            self._finish_dead(event, record["attempt"])
            status = "dead"
        elif status == "launching":
            return "uncertain"
        elif status == "claimed":
            return "busy"
        self._clear_pending(pending.revision)
        return None if status in ("ready", ASKED) else status

    def _apply(self, delivery: Delivery, heartbeat: presence.Heartbeat) -> str:
        event = delivery.event
        claims = self.bus.state("spoke-work")
        key = claim_key(event)
        entry = claims.get(key)
        prior = json.loads(entry.value) if entry else {}
        if prior.get("state") == "started":
            self._publish(Envelope.from_dict(prior["event"]))
            self._clear_current(event)
            delivery.ack()
            self._report_launch(event, json.loads(entry.value).get("launch") if entry else None)
            return "started"
        if waiting := self._waiting(event, prior):
            delivery.nak(self.config.policy.ack_wait_ms)
            return waiting
        if prior.get("state") == "dead":
            return self._ended(delivery)
        if prior.get("state") == "dead_pending":
            return self._exhaust(delivery)
        if entry and prior["state"] not in ("ready", "claimed", "launching", ASKED, "withdrawn"):
            delivery.nak(self.config.policy.ack_wait_ms)
            return "busy"
        mark = {"owner": self.config.hive, **pod_identity.own(), "state": "claimed", "at": self.clock()}
        value = json.dumps(mark).encode()
        steps = launch_steps.Steps()
        self._timed = (key, steps)
        try:
            revision = claims.update(key, value, entry.revision) if entry else claims.create(key, value)
        except StateConflict:
            delivery.nak(self.config.policy.ack_wait_ms)
            return "busy"
        steps.mark("claim")
        try:
            pending_revision = self._reserve(delivery)
        except Exception:
            claims.update(key, json.dumps({"state": "ready"}).encode(), revision)
            raise
        steps.mark("reserve")
        try:
            with launch_steps.on(steps):
                spawned = self._spawn(event, key, revision, heartbeat)
        except (admission.Unanswered, admission.Held) as unsettled:
            self._hand_back(delivery, unsettled)
            return self._unsettled(unsettled, pending_revision)
        except Exception as error:
            self._give_back(event, key, pending_revision, delivery.attempt, error)
            raise
        if spawned is None:
            self._clear_pending(pending_revision)
            delivery.term()
            return "withdrawn"
        started, launch = spawned
        self._publish(started)
        self._clear_pending(pending_revision)
        delivery.ack()
        self._report_launch(event, launch)
        return "started"

    def _hand_back(self, delivery: Delivery, unsettled: admission.Unanswered | admission.Held) -> None:
        """Returns an offer the hub admitted nobody for. One it keeps for another hive goes back at once with its
        delivery unspent, so that hive can take it, and this spoke leaves it alone until its wait ends."""
        wait_ms = unsettled.wait_ms if isinstance(unsettled, admission.Held) else 0
        if not wait_ms:
            delivery.nak(self.config.policy.ack_wait_ms)
            return
        now = self.clock()
        self._others = {offer: until for offer, until in self._others.items() if until > now}
        self._others[delivery.event.id] = now + wait_ms
        queue = self.bus.queue(readiness.queue_name(self.config.swarm.slug, self.config.lane), self.config.policy)
        queue.release(delivery, readiness.UNFIT_NAK_MS)

    def _fits(self, event: Envelope) -> bool:
        fits = self._allowed(event) and self._room_anew() and self._allowed(event)
        self._refused = self._refused or not fits
        return fits

    def _room_anew(self) -> bool:
        """The room for the first offer at hand of a poll that found it on readings the lanes share, judged again on
        readings made anew, so an offer is taken on none older than the poll."""
        if self._screened:
            self._screened = False
            if self.committed and self.committed.count:
                self.committed.count.renew()
            with TABLE.anew():
                self._offer_room = self._room(take=True).room > 0
        return self._offer_room

    def _allowed(self, event: Envelope) -> bool:
        if self._root_only and not readiness.root_only(event.data):
            return False
        if self._left_to is not None and event.key not in self._left_to:
            return False
        return self._others.get(event.id, 0) <= self.clock() and self.config.fit(event)

    def _ended(self, delivery: Delivery) -> str:
        """Terms an offer whose claim at this generation is dead after asking the hub to advance the task's claim
        generation, so a task whose offer dead lettered unadmitted is offered again under a fresh claim key."""
        self.tasks.dead_lettered(delivery.event)
        delivery.term()
        return "dead"

    def _ask_again(
        self, event: Envelope, attempt: int, revision: int, pending_revision: int, heartbeat: presence.Heartbeat
    ) -> str:
        """Asks the hub again for the admission an unanswered admit ask left pending, or an admission wait that ended
        with its claim still claimed, and launches it, with no wait for a redelivery of the offer the hub readiness
        pass withdraws once that admission claims the task; an ask still unanswered keeps the offer pending for the
        next poll, a held answer returns it and a refusal withdraws it."""
        key = claim_key(event)
        steps = self._timed[1] if self._timed and self._timed[0] == key else launch_steps.Steps()
        steps.mark("wait")
        try:
            with launch_steps.on(steps):
                spawned = self._spawn(event, key, revision, heartbeat)
        except (admission.Unanswered, admission.Held) as unsettled:
            return self._unsettled(unsettled, pending_revision)
        except Exception as error:
            self._give_back(event, key, pending_revision, attempt, error)
            raise
        if spawned is None:
            self._clear_pending(pending_revision)
            return "withdrawn"
        started, launch = spawned
        self._publish(started)
        self._clear_pending(pending_revision)
        self._report_launch(event, launch)
        return "started"

    def _unsettled(self, unsettled: admission.Unanswered | admission.Held, pending_revision: int) -> str:
        """An admit ask the hub left unanswered keeps the offer as this hive's pending admission, asked again on the
        next poll; a held answer drops it so another hive may take the offer."""
        if isinstance(unsettled, admission.Held):
            self._clear_pending(pending_revision)
            return admission.HELD
        self._failed()
        return ASKED

    def _give_back(self, event: Envelope, key: str, pending_revision: int, attempt: int, error: Exception) -> None:
        """Asks the hub to reopen an offer whose launch failed and left its claim ready while the offer has deliveries
        left, carrying the runtime's refusal when there is one; the final delivery is dead lettered instead. One line
        names the task and why its start ended."""
        print(
            f"hive: start swarm={event.swarm} task={event.key} hive={self.config.hive} ended without a launch "
            f"({type(error).__name__}: {error})",
            file=sys.stderr,
        )
        refused = refusal(error)
        current = json.loads(self.bus.state("spoke-work").get(key).value)
        if current["state"] == "ready" and attempt < self.config.policy.max_deliver:
            self._clear_pending(pending_revision)
            if refused:
                self.tasks.reopen(event, refused)
            else:
                self.tasks.reopen(event)

    def _report_launch(self, event: Envelope, launch: dict[str, Any] | None) -> None:
        """Reports the stored launch decision to the hub once the started event is out; a refused or slow report is
        logged and never undoes the start, and a claim stored without one reports nothing."""
        if launch is None:
            return
        try:
            self.tasks.launched(event, SimpleNamespace(**launch))
        except Exception as exc:
            swarm, lane = self.config.swarm.slug, self.config.lane
            print(
                f"hive spoke for swarm {swarm} lane {lane} launch report failed ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )

    def _spawn(
        self, event: Envelope, key: str, revision: int, heartbeat: presence.Heartbeat
    ) -> tuple[Envelope, dict[str, Any]] | None:
        claims = self.bus.state("spoke-work")
        try:
            request = self.tasks.request(event)
            launch_steps.mark("request")
            if request is not None:
                execution_id = request.task["execution_id"]
                generation = request.task["execution_generation"]
                task_generation = request.task["claim_generation"]
            heartbeat.check()
            launch_steps.mark("beat")
        except Exception as error:
            asked = isinstance(error, admission.Unanswered)
            if asked:
                launch_steps.mark("unanswered")
            owner = {"owner": self.config.hive, **pod_identity.own()}
            unsettled = {"state": ASKED, **owner} if asked else {"state": "ready"}
            claims.update(key, json.dumps(unsettled).encode(), revision)
            raise
        if request is None:
            claims.update(key, json.dumps({"state": "withdrawn"}).encode(), revision)
            return None
        with TABLE.anew():
            refused = admission.refusal(self._room(False, request.name)) if self.config.room_at_launch else ""
        if refused:
            claims.update(key, json.dumps({"state": "ready"}).encode(), revision)
            raise SpawnUnavailable(f"spawn refused: {refused}", "")
        launch_steps.mark("room")
        intent = {"state": "launching", "owner": self.config.hive, **pod_identity.own(), "name": request.name}
        revision = claims.update(key, json.dumps(intent).encode(), revision)
        launch_steps.mark("intent")
        request = replace(
            request,
            task={
                **request.task,
                "claim_fence": {"key": key, "revision": revision},
                "account_slot_hive": self.config.hive,
            },
        )
        execution_events.prepare(self.bus, event.swarm, request.name, generation)
        launch_steps.mark("prepare")
        outcome, timed = launch_steps.spawn(self.runtime, request, self.config.hive)
        if not outcome.ok:
            claims.update(key, json.dumps({"state": "ready"}).encode(), revision)
            harness = outcome.value.get("harness", "") if isinstance(outcome.value, dict) else ""
            if outcome.status is Status.UNAVAILABLE or (outcome.status is Status.UNSUPPORTED and not harness):
                raise SpawnUnavailable(f"spawn {outcome.status}: {outcome.detail}", outcome.detail)
            self.tasks.failed(event, harness, outcome.detail)
            raise RuntimeError(f"spawn {outcome.status}: {outcome.detail}")
        if self.committed:
            self.committed.launched(self.clock())
        placed = outcome.value
        started = Envelope(
            id=f"started:{key}",
            type="execution.started",
            swarm=event.swarm,
            entity="execution",
            key=execution_id,
            version=generation,
            time=time.time_ns() // 1_000_000,
            author=self.config.hive,
            data={
                "task": event.key,
                "task_generation": task_generation,
                "claim_key": key,
                "claim_revision": revision,
                "generation": generation,
                "lane": self.config.lane,
                "hive": self.config.hive,
                "name": request.name,
                "pane_id": placed.pane_id,
                "launched_at": placed.launched_at or self.clock(),
                "harness": placed.harness,
                "account": placed.account,
                "conversation_id": getattr(placed, "conversation_id", ""),
                "overlays": list(getattr(placed, "overlays", ())),
                **pod_identity.own(),
            },
            cause=event.id,
        )
        launch: dict[str, Any] = {field: getattr(placed, field, "") for field in account_slots.LAUNCH_DECISION}
        if hasattr(placed, "overlays"):
            overlays = list(placed.overlays)
            declared = launch_check.declared(launch["profile"], overlays)
            launch["overlays"] = overlays
            launch["profile_decision"] = {**placed.profile_decision, launch_check.HOST_OVERLAYS: declared}
        if timed:
            launch["launch_timings"] = timed
        claims.update(
            key,
            json.dumps(
                {"state": "started", "claim_revision": revision, "event": started.to_dict(), "launch": launch}
            ).encode(),
            revision,
        )
        return started, launch

    def _publish(self, event: Envelope) -> None:
        execution_events.started(self.bus, event)

    def _clear_current(self, event: Envelope) -> None:
        pending = self.bus.state("spoke-pending").get(self._pending_key)
        if pending and json.loads(pending.value).get("event") == event.to_dict():
            self._clear_pending(pending.revision)

    def _finish_dead(self, event: Envelope, attempt: int) -> None:
        claims = self.bus.state("spoke-work")
        key = claim_key(event)
        entry = claims.get(key)
        prior = json.loads(entry.value)
        if prior["state"] == "dead_pending":
            letter = Envelope.from_dict(prior["event"])
            revision = entry.revision
        elif prior["state"] == "ready":
            letter = dead_letter(event, readiness.queue_name(event.swarm, self.config.lane), attempt)
            value = json.dumps({"state": "dead_pending", "event": letter.to_dict()}).encode()
            revision = claims.update(key, value, entry.revision)
        else:
            raise StateConflict
        self.bus.dead.publish(f"dead.{event.swarm}", letter)
        self.tasks.dead_lettered(event)
        claims.update(key, json.dumps({"state": "dead"}).encode(), revision)

    def _exhaust(self, delivery: Delivery) -> str:
        self._finish_dead(delivery.event, delivery.attempt)
        self._clear_current(delivery.event)
        delivery.term()
        return "dead"
