"""Lane work admission the hub answers for hive spokes: a member's login cannot claim a task, mint an agent name
or occupy a seat, and a remote hive makes no service ledger reads."""

import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import get_native_id
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from packaging.version import InvalidVersion, Version

from scripts import seat_priority, session_bands, updater
from scripts.events.bus import SERVE_WAITED_MS
from scripts.handoff import envelope, transfers
from scripts.hive import account_slots, agent_hives, pod_identity, pod_owner
from scripts.hive import admission as hive_admission
from scripts.hive.registry import KEPT_SLOTS_MS
from scripts.hub import admission_keys, admission_seats, branch_heads, lease, release
from scripts.hub.admission_keys import CLAIM_REFUSED, REFUSAL_HOLD
from scripts.hub.admission_keys import claiming as claiming_key
from scripts.inbox import record_waits, store_calls
from scripts.inbox.record_step import Moved, as_one
from scripts.routing import master_account
from scripts.swarm import admission_view, agent_lists, effort_range, offer_quota, readiness, successor_fill
from scripts.swarm.capacity import Account
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused
from scripts.swarm.master_start import DEADLINE_MS
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError, connect
from scripts.swarm_ledger.ledger_workspace import WORK_FOLDER

if TYPE_CHECKING:
    from scripts.hub.seat_eligibility import Eligibility

ADMITTED = "spoke-admission"
# Long enough for every redelivery of one offer; a reopen raises the claim generation, so a new offer has a new key.
ADMITTED_MS = 24 * 60 * 60 * 1000
ANSWER_MS = account_slots.REQUEST_TIMEOUT_MS - 2_000
TURN_MS, TURN_TRIES, TURN_WAIT_S = 30_000, 40, 0.05  # pragma: no mutate
WAITING_KEPT_MS = KEPT_SLOTS_MS
BUSY = "another admission for the hive is in progress"
SWARM_TURN = "admitting"
SWARM_TURN_S, SWARM_WAIT_S = 30, 5  # pragma: no mutate
SWARM_BUSY = "another admission for the swarm is in progress"
SWARM_LAPSED = "the swarm's admission lock lapsed before the agent was recorded, claim undone"
ACCOUNT_HOLD = "no permitted harness has a free account seat"
ROOM_FOR = "room for"
NO_HARNESS = "the lane agent, required harness and profile permit no harness"
REFUSAL_HELD = "a spawn on the asking hive refused this task"
HOLD_MS = 24 * 60 * 60 * 1000
CLAIM_REFUSAL = "the ledger refused its last claim"
CLAIM_RETRY_MS = 10 * 60 * 1000
CLAIM_REFUSED_MS = 60 * 60 * 1000
CLAIM_FIELDS = (
    "phase",
    "lane",
    "kind",
    "change",
    "repairs",
    "territory",
    "intended_files",
    "ordered",
    "pr_url",
    "branch",
    "awaiting",
    "depends_on",
    "parked_on",
)
NAMED_REFUSALS = Version("2.17.1293")
ENDED_ROWS = 100  # pragma: no mutate
SIBLING_MS = 60_000
READS_ASIDE = 16  # pragma: no mutate
THREAD_SCHEDULED = Path("/proc/thread-self/schedstat")


def release_key(text: str) -> Version | None:
    """The PEP 440 release a version string names; None for an unreported or unparsable one."""
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _epoch_ms(stamp: object) -> int:
    """The epoch milliseconds of an ISO time; zero for a missing or unreadable one."""
    try:
        return int(datetime.fromisoformat(str(stamp)).timestamp() * 1000)
    except ValueError:
        return 0


def _thread_ns() -> tuple[int, ...]:
    """The nanoseconds the calling thread ran so far and those it was ready and stood in line for a processor, the
    second left out where the system does not count it."""
    ran = time.thread_time_ns()
    try:
        return ran, int(THREAD_SCHEDULED.read_text().split()[1])
    except (OSError, ValueError, IndexError):
        return (ran,)


class _StepTimer:
    """Milliseconds since the previous mark, one instance per admit call so concurrent calls on one Admission
    never share timing state, and the record store requests of the open count since that mark."""

    def __init__(self, clock: lease.Clock, started: int) -> None:
        self._clock, self._last = clock, started
        self._thread = _thread_ns()
        self._count = store_calls.CURRENT.get() or store_calls.Count()
        self._seen = (0, 0, 0.0)
        self.marks: dict[str, int] = {}
        self._requests: dict[str, tuple[int, int, float]] = {}
        self._waits: dict[str, dict[str, tuple[float, int]]] = {}

    def mark(self, step: str) -> None:
        now = self._clock()
        self.marks[step] = self.marks.get(step, 0) + now - self._last
        self._last = now
        self._ask(step)

    def _ask(self, step: str) -> None:
        seen = (self._count.calls, self._count.in_row, self._count.in_row_s)
        calls, in_row, waited = (new - old for new, old in zip(seen, self._seen))
        self._seen = seen
        if calls:
            before = self._requests.get(step, (0, 0, 0.0))
            self._requests[step] = (int(before[0] + calls), int(before[1] + in_row), before[2] + waited)
        if totals := record_waits.TOTALS.get():
            phase = self._waits.setdefault(step, {})
            for name, (seconds, samples) in totals.items():
                before, count = phase.get(name, (0.0, 0))
                phase[name] = before + seconds, count + samples
            totals.clear()

    def line(self) -> str:
        """Each step's milliseconds, then the milliseconds this thread ran and stood in line for a processor, then for
        each step that asked the record store its requests, those its own thread made one after another and the
        milliseconds it waited on these; rest names those since the last mark."""
        self._ask("rest")
        marks = " ".join(f"{step}={ms}" for step, ms in self.marks.items())
        spent = "".join(
            f" {name}={(now - before) // 1_000_000}"
            for name, before, now in zip(("cpu", "runqueue"), self._thread, _thread_ns())
        )
        asked = "".join(
            f" {step}={calls}/{in_row}/{round(1000 * waited)}"
            for step, (calls, in_row, waited) in self._requests.items()
        )
        identity = f" process_id={os.getpid()} native_thread_id={get_native_id()}"
        line = f"{marks}{spent}{identity} requests{asked}" if asked else f"{marks}{spent}{identity}"
        if self._waits:
            waits = {
                step: {
                    **{name: [round(1000 * seconds), samples] for name, (seconds, samples) in totals.items()},
                    "unclassified_ms": (self.marks[step] if step in self.marks else self._clock() - self._last)
                    - round(1000 * self._requests.get(step, (0, 0, 0.0))[2]),
                }
                for step, totals in self._waits.items()
            }
            line += f" request_waits={json.dumps(waits, separators=(',', ':'))}"
        return line


def refused(slug: str, request: dict[str, Any], reason: str) -> None:
    """Prints the one line naming the member hive, the task and the reason a lane admission is refused."""
    print(
        f"hub: events admission swarm={slug} task={request['task']} hive={request['hive']} refused: {reason}",
        file=sys.stderr,
    )


def turn_key(hive: str) -> str:
    """The Redis key every hub pod holds while it admits a launch for the hive."""
    from scripts.hive import registry

    return f"{registry.key(hive)}:admitting"


class SwarmTurn:
    """The swarm's admission lock, shared by every hub pod: taken to count the swarm's live workers and held until the
    admitted agent is recorded as starting, which the next count then sees."""

    def __init__(self, store: RedisStore, slug: str) -> None:
        self._store, self._slug = store, slug
        self._lock: Any = None

    def __enter__(self) -> "SwarmTurn":
        return self

    def __exit__(self, *_: object) -> None:
        self.leave()

    def busy(self) -> str:
        """Why the swarm is not counted now: another admission keeps the lock past the wait. Empty with the lock held;
        a cap of zero takes no lock."""
        if not self._store.config(self._slug).max_agents:
            return ""
        key = self._store.key(self._slug, SWARM_TURN)
        redis: Any = self._store.redis
        lock = redis.lock(key, timeout=SWARM_TURN_S, blocking_timeout=SWARM_WAIT_S)
        if not lock.acquire():
            return SWARM_BUSY
        self._lock = lock
        return ""

    def full(self) -> str:
        """Why the swarm takes no agent now: its live workers across every hive reach its max agents. Empty below the
        cap and for a cap of zero."""
        from scripts.hive import lanes

        live, cap = lanes.swarm_room(self._store, self._slug, None)
        return f"{live} of {cap} agents in the swarm" if cap and live >= cap else ""

    def leave(self) -> bool:
        """Lets the lock go once. False when it had lapsed, since another admission may have counted the swarm without
        this one's agent; the lock then stays with whoever took it."""
        from scripts.storage.errors import LockLost

        lock, self._lock = self._lock, None
        try:
            if lock is not None:
                lock.release()
        except LockLost:
            return False
        return True


@dataclass(frozen=True)
class _Offered:
    """What the checks of one offer found: the view its claim starts from with the root slots kept beside it, or why
    the offer is withdrawn, or the answer that ends the admission."""

    view: admission_view.View | None = None
    kept_slots: Future[int] | None = None
    slugs: tuple[str, ...] = ()
    withdrawn: str = ""
    answer: dict[str, Any] | None = None


class Admission:
    def __init__(
        self,
        store: RedisStore | None = None,
        ledger: LedgerClient | None = None,
        source: readiness.Source | None = None,
        clock: lease.Clock = lease.wall_ms,
    ) -> None:
        self._store, self.ledger, self.clock = store, ledger or LedgerClient(service=True), clock
        self.source = source or readiness.Source(store, self.ledger)
        self.view = admission_view.Narrow(lambda: self.store, self.ledger)
        self.seats: Callable[[], Any] | None = None
        self._readers = ThreadPoolExecutor(READS_ASIDE, "admission-read")
        self._waiting: tuple[int, int] | None = None
        self.copy_times: dict[str, tuple[int, int]] = {}

    def _aside[T](self, read: Callable[[], T]) -> Future[T]:
        """Starts a read beside the admission; its error is raised where the answer is taken, and an admission that
        ends before that leaves the read to finish alone."""
        return self._readers.submit(copy_context().run, read)

    @property
    def store(self) -> RedisStore:
        self._store = self._store or connect()
        return self._store

    def copy(self) -> None:
        """Reads every events swarm's ledger, seat notes and ended agents as an admission does, so no admission on this
        pod is the first to load them. A read that fails leaves one line and never raises: an admission then loads
        them itself."""
        self.copy_times = dict.fromkeys(("gate", "notes", "history"), (0, 0))
        try:
            for slug in self.source.slugs():
                self._copied(slug)
        except (Exception, SystemExit) as exc:
            print(f"hub: ledger copies not read: {type(exc).__name__}: {exc}", file=sys.stderr)

    def _copied(self, slug: str) -> None:
        try:
            for name, read in (
                ("gate", lambda: self.view.copy(slug)),
                ("notes", lambda: self.store.memory.scoped(slug, "")),
                ("history", lambda: self.store.earlier_lives(slug, "")),
            ):
                began = time.monotonic_ns()
                try:
                    read()
                finally:
                    count, elapsed = self.copy_times[name]
                    self.copy_times[name] = count + 1, elapsed + (time.monotonic_ns() - began) // 1_000_000
        except (Exception, SystemExit) as exc:
            print(f"hub: ledger copy swarm={slug} not read: {type(exc).__name__}: {exc}", file=sys.stderr)

    def count_waiting(self) -> None:
        """Counts the root slots kept for the waiting tasks only the root hive takes, so a claim for the root hive waits
        for no count of its own, and records the count on the root hive, whose spokes leave those slots to such tasks.
        A count or record that fails leaves one line and never raises: the last one is used until it is
        WAITING_KEPT_MS old. The rooms kept for waiting experts are recorded beside it."""
        from scripts.hive import registry

        begun, failed = self.clock(), "waiting root tasks not counted"
        try:
            count = self._counted(self.source.slugs())
            self._waiting, failed = (count, begun), "kept root slots not recorded on the root hive"
            registry.keep_slots(self.store.redis, readiness.ROOT, count, begun)
        except (Exception, SystemExit) as exc:
            print(f"hub: {failed}: {type(exc).__name__}: {exc}", file=sys.stderr)
        self._record_expert_room(self._expert_rooms_kept)

    def _seat_eligibility(self, slugs: list[str] | None = None) -> "Eligibility":
        from scripts.hive import launch
        from scripts.hub.seat_eligibility import Eligibility

        hives = launch.loaded_hives(self.store)
        return Eligibility(
            self._accounts(slugs if slugs is not None else cast(list[str], self.store.slugs())),
            hives,
            launch.hosted_profiles(self.store.redis, hives),
            self.clock(),
            self.seats,
        )

    def priority_wait(self, slug: str, request: dict[str, Any]) -> bool:
        identity = seat_priority.Request(**request["priority"])
        if not identity.member.startswith(f"{slug}/") or not identity.identity.startswith(f"{slug}/"):
            raise PermissionError("priority wait belongs to another swarm")
        hive, harness = request["hive"], request["harness"]
        eligible = self._seat_eligibility()
        eligible = replace(
            eligible,
            hives=[row for row in eligible.hives if row["id"] == hive and identity.applies_to(f"hive:{hive}")],
        )
        task = {"profile": identity.profile, "hive": hive, "requires_harness": harness}
        qualified = identity.rank < 2 and bool(
            eligible.candidates(self.store.config(slug), identity.lane, task, harness)
        )
        if not request.get("dry_run"):
            for resource in (f"hive:{hive}", f"slots:{hive}"):
                if qualified:
                    seat_priority.remember(self.store.redis, resource, identity, request["reason"])
                else:
                    seat_priority.forget(self.store.redis, resource, identity.identity, expected_member=identity.member)
        return qualified

    def _expert_waiting(self, listed: agent_lists.Listed | None = None) -> dict[str, list[tuple[str, str]]]:
        from scripts.hive import registry
        from scripts.swarm import expert_launch, expert_lineage, profile_choice

        slugs = cast(list[str], self.store.slugs())
        expert_slugs = [slug for slug in slugs if expert_lineage.running(self.store, slug)]
        if listed is None:
            listed = agent_lists.everywhere(expert_slugs, self.store.execution_registry.agents)
        waiting = [
            (slug, lineage)
            for slug in expert_slugs
            if slug in listed.rows
            for lineage in expert_lineage.waiting(self.store, slug, listed.rows[slug])
        ]
        if not waiting:
            return {}
        eligibility = self._seat_eligibility(slugs)
        now = eligibility.now
        hosted = frozenset().union(*eligibility.advertised.values())
        selected: dict[str, list[tuple[str, str]]] = {}
        for slug, lineage in waiting:
            config = self.store.config(slug)
            task = {**expert_lineage.placement_task(lineage), "requires_harness": expert_launch.HARNESS}
            if expert_launch.waits(expert_lineage.launch_failures(self.store, slug).get(lineage.id, {}), now):
                continue
            try:
                profile = profile_choice.choose(config, expert_launch.LANE, task, dict(os.environ), hosted).profile
            except profile_choice.ProfileUnresolved:
                continue
            task["profile"] = profile
            eligible = replace(
                eligibility,
                hives=[hive for hive in eligibility.hives if expert_lineage.on_hive(self.store, [lineage], hive["id"])],
            )
            available = eligible.candidates(config, expert_launch.LANE, task, expert_launch.HARNESS)
            if available:
                chosen = min(
                    available,
                    key=lambda hive: (
                        not (
                            expert_lineage.hold_runs(self.store, slug, lineage.id, hive["id"], now)
                            or (hive.get(registry.EXPERT_ROOM) or {}).get("count", 0)
                        ),
                        hive["id"],
                    ),
                )
                selected.setdefault(chosen["id"], []).append((slug, lineage.id))
        return selected

    def _priority_waits(self, hive: str, listed: agent_lists.Listed | None = None) -> tuple[seat_priority.Wait, ...]:
        return tuple(
            seat_priority.Wait(
                seat_priority.Request(f"{slug}/{lineage}", "expert", hive=hive), self.clock(), "expert awaiting a place"
            )
            for slug, lineage in self._expert_waiting(listed).get(hive, [])
        )

    def _place_request(self, slug: str, request: dict[str, Any], row: dict[str, Any]) -> seat_priority.Request:
        profile = str((row.get("launch_assignment") or {}).get("profile", ""))
        return seat_priority.Request(f"{slug}/{request['task']}", request["lane"], profile)

    def _waiting_priority(self, slug: str) -> Future[dict[str, list[tuple[str, str]]]] | None:
        if not self.store.config(slug).max_agents:
            return None
        return self._aside(self._expert_waiting)

    def _swarm_priority(
        self,
        slug: str,
        request: seat_priority.Request,
        experts: Future[dict[str, list[tuple[str, str]]]] | None,
        task: str,
    ) -> str:
        from scripts.swarm import agent_reads, swarm_priority

        if experts is None:
            return ""
        with agent_reads.one_listing():
            live = self.store.agents(slug)
            running = {agent.task for agent in live if agent.lane == "expert" and agent.state not in TERMINAL_STATES}
            for places in experts.result().values():
                for swarm_slug, name in places:
                    if swarm_slug == slug and name not in running:
                        seat_priority.remember(
                            self.store.redis,
                            f"swarm:{slug}",
                            seat_priority.Request(f"{slug}/{name}", "expert"),
                            "expert awaiting a place",
                        )
            held = swarm_priority.hold(self.store, slug, request, self.clock(), task)
            if not held:
                swarm_priority.started(self.store, slug, request)
            return held

    def _expert_rooms_kept(self) -> dict[str, int]:
        from scripts.hive import registry

        waiting = self._expert_waiting()
        return {hive["id"]: len(set(waiting.get(hive["id"], ()))) for hive in registry.hives(self.store.redis)}

    def _record_expert_room(self, read: Callable[[], dict[str, int]]) -> None:
        from scripts.hive import registry

        try:
            for hive, kept in read().items():
                registry.keep_slots(self.store.redis, hive, kept, self.clock(), registry.EXPERT_ROOM)
        except (Exception, SystemExit) as exc:
            print(f"hub: kept expert room not recorded: {type(exc).__name__}: {exc}", file=sys.stderr)

    def _counted(self, slugs: Iterable[str]) -> int:
        capabilities = readiness.declared(self.store, readiness.ROOT)
        return sum(self.view.waiting(each, capabilities) for each in slugs)

    def _key(self, slug: str, request: dict) -> str:
        return self.store.key(slug, ADMITTED, request["task"], str(request["generation"]))

    @store_calls.counted
    @record_waits.claiming()
    def admit(self, slug: str, request: dict[str, Any]) -> dict[str, Any] | None:
        begun = self.clock()
        queued_ms = SERVE_WAITED_MS.get()
        started = begun - queued_ms
        timer = _StepTimer(self.clock, begun)
        if older := self._outdated(request["hive"]):
            refused(slug, request, older)
            return {hive_admission.HELD: older}
        timer.mark("release")
        try:
            answer = self._admitted(slug, request, started, timer)
        except Moved:
            refused(slug, request, SWARM_BUSY)
            return {hive_admission.HELD: SWARM_BUSY}
        if answer is None or hive_admission.HELD in answer:
            return answer
        return {**answer, **session_bands.ceiling_answer(os.environ)}

    def _admitted(self, slug: str, request: dict[str, Any], started: int, timer: _StepTimer) -> dict[str, Any] | None:
        offer, redis = self._key(slug, request), self.store.redis
        wanted = admission_keys.judged(self.store, slug, request, offer)
        found = as_one(redis, partial(self._offered, slug, request, offer, timer), wanted, checked=False)
        if found.withdrawn:
            return self._withdrawn(slug, request, offer, found.withdrawn)
        view, kept_slots = found.view, found.kept_slots
        if view is None or kept_slots is None:
            return found.answer
        lane, row = request["lane"], view.rows[request["task"]]
        accounts = self._aside(partial(self._accounts, found.slugs))
        heads = self._aside(partial(self._heads, slug, row))
        experts = self._waiting_priority(slug)
        reserved = kept_slots.result()
        identity = self._place_request(slug, request, row)
        with self._turn(request["hive"], offer) as busy, SwarmTurn(self.store, slug) as swarm:
            timer.mark("turn")

            def refusal() -> tuple[dict[str, Any] | None, str]:
                if not busy and (kept := self._kept(slug, request, offer)):
                    return kept, ""
                full = (
                    busy
                    or self._account_hold(slug, lane, row, accounts)
                    or self._full(request["hive"], reserved, identity)
                )
                return None, full

            counted = admission_keys.counted(self.store, found.slugs, request, offer)
            kept, full = as_one(redis, refusal, counted, checked=False)
            if kept:
                return kept
            if full := full or swarm.busy():
                refused(slug, request, full)
                if "kept for expert lineages" in full:
                    self._record_expert_room(self._expert_rooms_kept)
                return {hive_admission.HELD: full}
            timer.mark("full")
            held = self._swarm_priority(slug, identity, experts, request["task"])
            timer.mark("ranking")
            if held:
                refused(slug, request, held)
                return {hive_admission.HELD: held}
            view.rows[request["task"]] = {**row, **view.lane_line(request["task"])}
            with self._claiming(offer, request["hive"]):
                admitted = self._claim(slug, request, view.rows, view.doc, timer, swarm, heads)
        if admitted is None:
            refused(slug, request, "another holder took the claim")
            return None
        if hive_admission.HELD in admitted:
            refused(slug, request, admitted[hive_admission.HELD])
            return admitted
        return self._answered(slug, request, started, admitted, timer)

    def _offered(self, slug: str, request: dict[str, Any], offer: str, timer: _StepTimer) -> _Offered:
        """The checks of an offer before the hive's turn, which count nothing. The release is asked for again as that of
        the asking pod, which may be older than the hive's other one."""
        if older := self._outdated(request["hive"], pod_identity.named(request)):
            refused(slug, request, older)
            return _Offered(answer={hive_admission.HELD: older})
        admitted = self._held(offer)
        if admitted:
            live, own = self._active(slug, admitted), pod_owner.asked(admitted, request)
            if live and own:
                return _Offered(answer=admitted)
            if live:
                refused(slug, request, f"already admitted to hive {admitted['hive']}")
                return _Offered()
        timer.mark("held")
        task_id, lane, generation = request["task"], request["lane"], request["generation"]
        self._aside(partial(self._lists_ahead, slug))
        view = self.view.task(slug, task_id, timer.mark)
        kept_slots = self._aside(lambda: self._reserved(slug, view.rows[task_id], request["hive"]))
        if withdrawn := admission_view.withdrawal(
            SimpleNamespace(key=task_id, version=generation, data={"lane": lane}), view
        ):
            return _Offered(withdrawn=withdrawn)
        timer.mark("withdrawal")
        row, wait = self._first_refusal(slug, view.rows[task_id], request["hive"])
        if unplaceable := (
            self._unplaceable(row, request["hive"], *filter(None, [pod_identity.named(request)]))
            or self._seatless(slug, request, view.rows[task_id])
            or self._refusal_held(slug, request)
            or self._claim_refused(slug, view.rows[task_id], CLAIM_RETRY_MS)
        ):
            print(
                f"hub: events placement swarm={slug} task={task_id} hive={request['hive']}: refused, {unplaceable}",
                file=sys.stderr,
            )
            return _Offered(answer={hive_admission.HELD: unplaceable, **wait})
        timer.mark("placement")
        if self._unclaimable(slug, request, view.rows):
            return _Offered()
        timer.mark("cap")
        return _Offered(view, kept_slots, tuple(cast(list[str], self.store.slugs())))

    def _lists_ahead(self, slug: str) -> None:
        """Leaves this process a copy of the swarm's stored agent lists, which the later steps borrow while a list is
        unchanged. It asks for the stored records alone: ``store.agents`` creates the state of a new swarm, a write
        that would make a claim under way run its step again."""
        redis: Any = self.store.redis
        with redis.pipeline(transaction=False) as pipe:
            for key in admission_keys.listed(self.store, slug):
                pipe.hgetall(key)
            pipe.execute()

    def _unclaimable(self, slug: str, request: dict[str, Any], rows: dict[str, Any]) -> bool:
        """True, after printing why, when the task is refused before claim: its lane agent, required harness and
        profile permit no harness."""
        if not offer_quota.permitted(self.store.config(slug), request["lane"], rows[request["task"]]):
            refused(slug, request, NO_HARNESS)
            return True
        return False

    def _accounts(self, slugs: Iterable[str]) -> list[Account]:
        """The account rows of every hive, their records asked for together, the live masters looked up once for all
        of them."""
        redis: Any = self.store.redis  # pyright: ignore[reportUnknownMemberType]

        def rows() -> list[Account]:
            with master_account.one_reading():
                return offer_quota.accounts(dict(os.environ), time.time(), redis=redis)

        return as_one(redis, rows, admission_keys.accounts(self.store, slugs), checked=False)

    def _account_hold(self, slug: str, lane: str, task: dict[str, Any], accounts: Future[list[Account]]) -> str:
        config, rows = self.store.config(slug), accounts.result()
        return ACCOUNT_HOLD if not offer_quota.available(config, lane, task, rows, dict(os.environ)) else ""

    def _held(self, offer: str) -> dict[str, Any] | None:
        """The admission kept for the offer, whichever hive asked for it; None when none is kept."""
        held: str | None = self.store.redis.get(offer)  # pyright: ignore[reportUnknownMemberType]
        return json.loads(held) if held else None

    def _active(self, slug: str, admitted: dict[str, Any]) -> bool:
        if admitted["name"] in self.store.listed(slug):
            return True
        task = admitted["task"]
        occupant = self.store.execution_occupants(slug).get(task["seat"])
        return bool(
            occupant is not None
            and occupant.state == "starting"
            and not occupant.launched_at
            and (occupant.name, occupant.execution_id, occupant.generation)
            == (admitted["name"], task["execution_id"], task["execution_generation"])
            and cast(Any, self.store).claimant(slug, task["id"]) == admitted["name"]
        )

    def _kept(self, slug: str, request: dict[str, Any], offer: str) -> dict[str, Any] | None:
        """The asking hive's kept admission while its agent is listed or its unlaunched execution still holds the claim,
        and a held answer while that hive's own admission of the offer is still claiming."""
        claiming: object = self.store.redis.get(claiming_key(offer))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if claiming == request["hive"]:
            return {hive_admission.HELD: hive_admission.ADMITTING}
        admitted = self._held(offer)
        if admitted and pod_owner.asked(admitted, request) and self._active(slug, admitted):
            return admitted
        return None

    def _withdrawn(self, slug: str, request: dict[str, Any], offer: str, withdrawn: str) -> dict[str, Any] | None:
        """A repeat ask from the hive whose own admission claimed the offer: answered with that admission once it
        leaves the hive's turn and held while it outlasts the turn wait; any other ask is refused for the withdrawal."""
        if self._admitting(request["hive"], offer):
            with self._turn(request["hive"], offer) as busy:
                if busy == hive_admission.ADMITTING:
                    held: dict[str, str] = {hive_admission.HELD: busy}
                    return held
        if kept := self._kept(slug, request, offer):
            return kept
        refused(slug, request, f"the offer is withdrawn, {withdrawn}")
        return None

    def _answered(
        self, slug: str, request: dict[str, Any], started: int, admitted: dict[str, Any], timer: _StepTimer
    ) -> dict[str, Any]:
        """The admission for the asking hive, printed with its time and steps; one finished past the answer budget keeps
        its claim, so a hive still waiting gets it and a hive that stopped waiting gets the same admission when it asks
        again for the offer."""
        elapsed = self.clock() - started
        asked = f"hub: events admission swarm={slug} task={request['task']} hive={request['hive']}"
        if elapsed >= ANSWER_MS:
            print(
                f"{asked} late: finished after {elapsed} ms, past the {ANSWER_MS} ms answer budget, "
                f"claim kept {timer.line()}",
                file=sys.stderr,
            )
        else:
            print(f"{asked} in time: finished after {elapsed} ms {timer.line()}", flush=True)
        return admitted

    def _outdated(self, hive: str, pod: str | None = None) -> str:
        """The release below the hub release the hive, or its named pod, is refused for: the newest one a pod of the
        hive runs, a named pod's own, or the hive's where the record keeps none by pod. Empty when either release is
        unreported or the hive's own chart pinned it to its release."""
        from scripts.hive import registry

        record: Any = registry.show(self.store.redis, hive) or {}  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
        if record.get("pinned") == "yes":
            return ""
        pods: dict[str, dict[str, Any]] = record.get("members", {}) if pod_identity.enabled() else {}
        runs = {name: str(entry["version"]) for name, entry in pods.items() if entry.get("version")}
        own, hub = str(record.get("version")), updater.installed_version()
        newest = max((own, *runs.values()), key=lambda text: release_key(text) or Version("0"))
        member = newest if pod is None else runs.get(pod, own)
        reported, floor = release_key(member), release_key(hub)
        named = f"{member} of pod {pod}" if pod in runs else member
        return f"release {named} below hub release {hub}" if reported and floor and reported < floor else ""

    def _unplaceable(self, row: dict[str, Any], hive: str, pod: str = "") -> str:
        """Why a draining hive or asking pod, a hive whose record excludes the task's lane or the role it runs, a workstation task
        off the root hive, a task pinned to another hive or one needing what the hive lacks is never admitted; empty
        when the hive may take the task."""
        from scripts.hive import placement, registry
        from scripts.hive.launch import ROLE_PROFILES

        record: Any = registry.show(self.store.redis, hive) or {}  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
        if placement.YES in (record.get("draining"), record.get("members", {}).get(pod, {}).get("draining")):
            return "the hive is draining"
        lane = row.get("lane")
        excluded = set(record.get("excluded") or [])
        roles = [role for role, runs in ROLE_PROFILES.items() if runs == lane]
        if named := [name for name in (lane, *roles) if name in excluded]:
            return f"the hive excludes {named[0]}"
        if not readiness.placeable(row, hive, readiness.declared(self.store, hive)):
            return "the task is workstation off the root hive, pinned to another hive or needs what the hive lacks"
        return ""

    def refusal(self, slug: str, row: dict[str, Any], hive: str) -> str:
        """Why the hive takes no launch of the task whatever seats it has free; empty when only seats can refuse it."""
        return (
            self._outdated(hive)
            or self._unplaceable(row, hive)
            or self._refusal_held(slug, {"task": row["id"], "hive": hive})
            or self._claim_refused(slug, row, CLAIM_REFUSED_MS)
        )

    def _claim_refused(self, slug: str, row: dict[str, Any], within_ms: int) -> str:
        """The refusal the ledger gave the task's last claim less than within_ms ago; empty once a claim of it landed
        or a field the claim is judged by changed."""
        stored: str | None = cast(Any, self.store).redis.get(self.store.key(slug, CLAIM_REFUSED, row["id"]))
        if not stored:
            return ""
        kept = json.loads(stored)
        if self.clock() - kept["at"] >= within_ms or kept["judged"] != [row.get(name) or None for name in CLAIM_FIELDS]:
            return ""
        return f"{CLAIM_REFUSAL}: {kept['reason']}"

    def _seatless(self, slug: str, request: dict[str, Any], task: dict[str, Any]) -> str:
        from scripts.hive import registry

        record: Any = registry.show(self.store.redis, request["hive"])  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
        if record is None:
            return ""
        config, lane = self.store.config(slug), request["lane"]
        harnesses = offer_quota.permitted(config, lane, task)
        if admission_seats.available(record.get("slots"), harnesses, self.clock(), self.seats):
            return ""
        return "no free account seat on the asking hive" if harnesses else offer_quota.refusal(config, lane, task)

    def _refusal_held(self, slug: str, request: dict[str, Any]) -> str:
        """The spawn refusal that holds the task off the asking hive; empty once that hive's capacity or release or
        the swarm effort range changed."""
        redis: Any = cast(Any, self.store).redis
        key = self._hold_key(slug, request)
        stored = redis.get(key)
        if not stored:
            return ""
        hold = json.loads(stored)
        kept, now = hold["capacity"], self._capacity(slug, request["hive"])
        if now[1] is None:
            now[1] = kept[1]
        if kept != now:
            redis.delete(key)
            return ""
        return f"{REFUSAL_HELD}: {hold['reason']}"

    def _first_refusal(self, slug: str, row: dict[str, Any], asking: str) -> tuple[dict[str, Any], dict[str, int]]:
        """The row as the placement judges it, and how long an asker it is not for need not ask again. For SIBLING_MS
        after an agent on a stopping pod handed the task off the row is pinned to its hive, while another pod of that
        hive takes agents; any other row is as the ledger has it, with no wait."""
        from scripts.hive import registry

        store: Any = self.store
        saved: dict[str, Any] = (store.handoff_envelope(slug, row["id"]) or {}) if pod_identity.enabled() else {}
        handed = next(iter(store.execution_registry.newest(slug, [saved.get("agent")])), None) if saved else None
        if handed is None or not handed.member or row.get("hive") or handed.hive == asking:
            return row, {}
        now = self.clock()
        left = max(_epoch_ms(saved.get("time")), self._ended_at(slug, handed.name)) + SIBLING_MS - now
        record: dict[str, Any] = registry.show(store.redis, handed.hive) or {}
        pods: dict[str, dict[str, Any]] = dict(record.get("members", {}))
        leaving = pods.pop(handed.member, {}).get("draining", "yes") == "yes"
        if left <= 0 or not leaving or record.get("draining") == "yes" or not registry.serving(pods, now):
            return row, {}
        return {**row, "hive": handed.hive}, {hive_admission.WAIT_MS: min(left, SIBLING_MS)}

    def _ended_at(self, slug: str, name: str) -> int:
        """When the agent ended, read from the swarm's last ENDED_ROWS history rows; zero when none names it."""
        rows = cast(Any, self.store).redis.lrange(self.store.key(slug, "history"), -ENDED_ROWS, -1)
        return max((row["ended_at"] or 0 for row in map(json.loads, rows) if row["name"] == name), default=0)

    def _hold(self, slug: str, request: dict[str, Any], refused: str) -> None:
        """Holds the request's task off its hive until the hive's capacity or release or the swarm effort range
        changes, with HOLD_MS as the key's bound."""
        hold = {"reason": refused, "capacity": self._capacity(slug, request["hive"])}
        cast(Any, self.store).redis.set(self._hold_key(slug, request), json.dumps(hold), px=HOLD_MS)

    def _hold_key(self, slug: str, request: dict[str, Any]) -> str:
        return self.store.key(slug, REFUSAL_HOLD, request["task"], request["hive"])

    def _capacity(self, slug: str, hive: str) -> list[Any]:
        """The hive's reported account caps, session counts and release, the swarm's latest ended agent that had
        started and the swarm effort range, which a refusal hold waits to see change. The session counts are None while
        the hive's report cannot be read."""
        from scripts.hive import registry

        redis: Any = cast(Any, self.store).redis
        record: dict[str, Any] = registry.show(redis, hive) or {}
        sessions, readable = agent_lists.processes(redis, hive)
        slots: list[dict[str, Any]] = record.get("slots") or []
        caps = sorted([slot["harness"], slot["account"], slot.get("cap")] for slot in slots)
        reported = sorted([name, count] for name, count in (sessions or {}).items() if isinstance(count, int))
        counts = reported if readable else None
        return [caps, counts, self._ended(slug), list(effort_range.of(self.store.config(slug))), record.get("version")]

    def _ended(self, slug: str) -> list[Any]:
        """The name and end time of the newest of the swarm's last ENDED_ROWS history rows whose agent had started;
        a give back retires an agent still starting, so another task's refusal never lifts a hold."""
        redis: Any = cast(Any, self.store).redis
        rows = [json.loads(row) for row in redis.lrange(self.store.key(slug, "history"), -ENDED_ROWS, -1)]
        started = [row for row in rows if row["state"] != "starting"]
        return [started[-1]["name"], started[-1]["ended_at"]] if started else []

    def _reserved(self, slug: str, row: dict[str, Any], hive: str) -> int:
        """The root slots kept for the waiting tasks only the root hive takes of every events swarm, each read through
        its open pinned tasks, when this task could run on any hive; none for another hive or a task only the root hive
        takes. The count ``count_waiting`` kept last answers while it is fresh."""
        if hive != readiness.ROOT or readiness.root_only(row):
            return 0
        kept = self._waiting
        if kept is not None and self.clock() - kept[1] < WAITING_KEPT_MS:
            return kept[0]
        return self._counted([slug, *(each for each in self.source.slugs() if each != slug)])

    @contextmanager
    def _turn(self, hive: str, offer: str) -> Iterator[str]:
        """Holds the hive's admission key in Redis, shared by every hub pod, while its cap is counted and the task
        claimed, naming the offer it admits; yields ADMITTING when the hive's own admission of the same offer keeps it
        past the wait and BUSY when another admission for the hive does."""
        key, token = turn_key(hive), f"{offer} {uuid.uuid4().hex}"
        for _ in range(TURN_TRIES):
            if self.store.redis.set(key, token, nx=True, px=TURN_MS):
                break
            time.sleep(TURN_WAIT_S)
        else:
            yield hive_admission.ADMITTING if self._admitting(hive, offer) else BUSY
            return
        try:
            yield ""
        finally:
            if self.store.redis.get(key) == token:
                self.store.redis.delete(key)

    @contextmanager
    def _claiming(self, offer: str, hive: str) -> Generator[None]:
        """Clears the mark that names the hive whose admission of the offer is claiming, which the claim writes, once
        the claim returns or raises while the mark still names that hive."""
        key = claiming_key(offer)
        try:
            yield
        finally:
            if self.store.redis.get(key) == hive:  # pyright: ignore[reportUnknownMemberType]
                self.store.redis.delete(key)  # pyright: ignore[reportUnknownMemberType]

    def _admitting(self, hive: str, offer: str) -> bool:
        """True while the hive's admission key is held by an admission of this same offer."""
        holder: object = self.store.redis.get(turn_key(hive))  # pyright: ignore[reportUnknownMemberType]
        return str(holder).startswith(f"{offer} ")

    def _full(
        self, hive: str, reserved: int, request: seat_priority.Request | None = None, *, dry_run: bool = False
    ) -> str:
        from scripts.hive import headroom, registry, reports
        from scripts.swarm import lease as swarm_lease

        request = request or seat_priority.Request("hub", "eng")
        record: Any = registry.show(self.store.redis, hive) or {}
        cap = record.get("max_agents")
        slugs = cast(list[str], self.store.slugs())
        hosts = {hive, ""} if hive == readiness.ROOT else {hive}
        listed = agent_lists.everywhere(slugs, self.store.execution_registry.agents)
        live = agent_lists.unlisted(cast(Any, self.store).redis, hive, listed, cap or 0)
        live += sum(
            1
            for agents in listed.rows.values()
            for agent in agents
            if agent.hive in hosts and agent.state not in TERMINAL_STATES
        )
        if hive == readiness.ROOT:
            reading = headroom.read(self.store.redis, hive, swarm_lease.now_ms(self.store))
            live = max(live, reports.sessions_on(self.store, hive, reading))
        waits = self._priority_waits(hive, listed)
        limit = cap if cap is not None else 2**63 - 1
        if waits and request.rank > 1:
            measured = self._expert_room(hive)
            if measured is not None:
                limit = min(limit, live + reserved + max(0, measured))
        result = seat_priority.check(
            self.store.redis,
            request,
            seat_priority.Room(f"hive:{hive}", limit, live + reserved, waits=waits),
            dry_run=dry_run,
        )
        if result.allowed:
            return ""
        if dry_run:
            return result.reason
        kept = f" with {reserved} kept for tasks only the root hive takes" if reserved else ""
        capped = f"{live} of {cap} agents on the hive{kept}"
        if cap is not None and live + reserved >= cap:
            return capped
        if waits and request.rank > 1 and "waiting expert" in result.reason:
            waiting = [(wait.request.member.split("/", 1)[0], wait.request.member.split("/", 1)[1]) for wait in waits]
            return self._expert_hold(hive, waiting, None if cap is None else cap - live - reserved, capped)
        return result.reason

    def _expert_hold(self, hive: str, waiting: list[tuple[str, str]], free: int | None, capped: str) -> str:
        """Keep worker admission behind waiting experts until they sit or their lineages end."""
        from scripts.swarm import expert_lineage

        if not waiting:
            return ""
        room, now = self._expert_room(hive), self.clock()
        for slug, lineage in waiting:
            expert_lineage.room_held(self.store, slug, lineage, hive, now)
        held = len(waiting)
        if room is None:
            shown = capped if free is not None else f"{ROOM_FOR} waiting experts"
        else:
            shown = capped if free is not None and free <= held else f"{ROOM_FOR} {room} more on the hive"
        return f"{shown} with {held} kept for expert lineages waiting for an expert"

    def _expert_room(self, hive: str) -> int | None:
        """The room an expert launch reads on the hive; None without a fresh headroom reading."""
        from scripts.hive.launch import loaded_hives

        found = next((each for each in loaded_hives(self.store) if each["id"] == hive), None)
        return None if found is None else self._room_for_expert(found)

    def _room_for_expert(self, hive: dict[str, Any]) -> int | None:
        """The room an expert launch reads on that loaded hive; None without a fresh headroom reading."""
        from scripts.hive import headroom, placement
        from scripts.swarm import expert_launch
        from scripts.swarm import lease as swarm_lease

        if headroom.read(self.store.redis, hive["id"], swarm_lease.now_ms(self.store)) is None:
            return None
        room: int = hive[placement.FIRST_ROOM if placement.first(expert_launch.LANE, hive) else "room"]
        return room

    def _claim(
        self,
        slug: str,
        request: dict[str, Any],
        rows: dict[str, Any],
        doc: dict[str, Any],
        timer: _StepTimer,
        swarm: SwarmTurn,
        heads: Future[dict[str, str]],
    ) -> dict[str, Any] | None:
        from scripts.tick.steps import place

        task_id, now, offer = request["task"], self.clock(), self._key(slug, request)
        row, names, redis = rows[task_id], list[str](), cast(Any, self.store).redis
        committed = False
        try:
            taken = as_one(
                redis,
                partial(self._taken, slug, request, now, swarm, timer, names),
                admission_keys.claimed(self.store, slug, task_id, offer),
            )
            committed = True
            if taken is None or isinstance(taken, dict):
                return taken
            if not swarm.leave():
                raise SwarmError(SWARM_LAPSED)
        except Exception:
            if (
                names
                and (committed or not callable(getattr(redis, "run_as_one", None)))
                and cast(Any, self.store).claimant(slug, task_id) == names[-1]
            ):
                self._unclaim(slug, task_id, names[-1])
            raise
        agent, name = taken, taken.name
        timer.mark("execution")
        placed = self._aside(partial(agent_hives.place, self.store, slug, name, request["hive"]))
        memory = self._aside(partial(place.seat_memory, self.store, slug, agent.seat))
        seeds = self._aside(partial(self._seeds, slug, row, doc, name))
        asking = {"hive": request["hive"], **pod_owner.field(request.get("member", ""))}
        live = self._mark(slug, request, row, name)
        timer.mark("ledger")
        if live is None:
            return None

        started = {
            "seat": agent.seat,
            "execution_id": agent.execution_id,
            "admitted_execution_id": agent.execution_id,
            "execution_generation": agent.generation,
        }
        unreleased = {**asking, "name": name, "task": {**row, **started}}
        try:
            found = heads.result()
            timer.mark("heads")
            copied = seeds.result()
            timer.mark("copied")
            notes = memory.result()
            timer.mark("notes")
            placed.result()
            timer.mark("placed")
            beside = timer, found, copied, notes
            handed = partial(self._handed, slug, request, agent, {**row, **live}, rows, doc, beside)
            admitted = as_one(
                redis, handed, admission_keys.handed(self.store, slug, task_id, agent.seat, name, offer), checked=False
            )
            timer.mark("transfer")
        except Exception:
            self._release(slug, task_id, name, (offer, unreleased))
            redis.delete(offer)
            raise
        return admitted

    def _handed(
        self,
        slug: str,
        request: dict[str, Any],
        agent: AgentRecord,
        claimed: dict[str, Any],
        rows: dict[str, Any],
        doc: dict[str, Any],
        beside: tuple[_StepTimer, dict[str, str], dict[str, str], dict[str, Any]],
    ) -> dict[str, Any]:
        """The admission of a claimed agent: its spawn task primed and its seat, pending life and transfer written with
        the kept admission. beside holds the admission's timer, the branch heads, the claim seeds and the seat notes read ahead."""
        from scripts.hive import orders
        from scripts.swarm import preempt, profile_choice, prompt, tick
        from scripts.swarm_ledger import ledger_workspace

        task_id, name, now, offer = agent.task, agent.name, agent.started_at, self._key(slug, request)
        timer, heads, seeds, memory = beside
        redis = cast(Any, self.store).redis
        self.store.pend_life(slug, task_id, json.dumps([agent.execution_id, agent.generation]))
        self.store.seats.occupy(agent.seat, name, now)
        claimed = {**claimed, **self._continuation(slug, claimed, rows, lambda: heads)}
        timer.mark("continuation")
        claimed["overlaps"] = tick._sharing(claimed, rows, self.store.agents(slug))
        members: list[str] = claimed.get("group_members") or []
        claimed["group"] = [
            {key: rows[member][key] for key in ("id", "title", "description")} for member in members if member in rows
        ]
        claimed[orders.SEEDS] = {**seeds, "steering.md": ledger_workspace.steering(claimed, doc)}
        timer.mark("seeds")
        primed = tick.primed(self.store, slug, agent.seat, claimed, memory)
        task = prompt.carried(successor_fill.task(primed, self.store.config(slug), agent.lane))
        timer.mark("primed")
        task["stack_base"] = self._stack_base(slug, task, rows)
        identity = {
            "execution_id": agent.execution_id,
            "admitted_execution_id": agent.execution_id,
            "execution_generation": agent.generation,
            profile_choice.LEDGER_INTENT: profile_choice.carried(doc, task),
        }
        avoid = self.store.failed_harness(slug, task_id)
        task["transfer"] = transfers.attach(self.store, slug, agent)
        admitted = {
            "hive": request["hive"],
            **pod_owner.field(request.get("member", "")),
            "name": name,
            "task": {**task, **identity, **({"avoid_harness": avoid} if avoid else {})},
        }
        redis.set(offer, json.dumps(admitted), px=ADMITTED_MS)
        preempt.attempted(self.store, slug, task_id, now)
        if redis.get(claiming_key(offer)) == request["hive"]:
            redis.delete(claiming_key(offer))
        redis.delete(self.store.key(slug, CLAIM_REFUSED, task_id))
        return admitted

    def _taken(
        self, slug: str, request: dict[str, Any], now: int, swarm: SwarmTurn, timer: _StepTimer, names: list[str]
    ) -> AgentRecord | dict[str, Any] | None:
        """A held answer for a full swarm or a full lane, else what _recorded wrote in the same step as this count. A
        full lane's answer carries a wait, so the hive gives the offer back with its delivery unspent; with the lane
        hold off it is logged and the offer is admitted."""
        from scripts.hive import lane_places

        if full := swarm.full():
            return {hive_admission.HELD: full}
        lane, task_id = request["lane"], request["task"]
        places = lane_places.read(self.store, slug, lane, self.store.agents(slug), now, task_id)
        if full := places.refusal(task_id):
            if lane_places.HOLDS:
                return {hive_admission.HELD: full, hive_admission.WAIT_MS: readiness.UNFIT_NAK_MS}
            asked = f"swarm={slug} lane={lane} task={task_id} hive={request['hive']}"
            print(f"hub: lane cap log only {asked} would be held: {full}", file=sys.stderr)
        return self._recorded(slug, request, now, timer, names)

    def _recorded(
        self, slug: str, request: dict[str, Any], now: int, timer: _StepTimer, names: list[str]
    ) -> AgentRecord | None:
        """The claim of the task with its agent's name, its execution and the hub launch check that frees both when no
        hive starts it; None when another holder has the task."""
        from scripts.swarm import launch_check, tick

        task_id, lane = request["task"], request["lane"]
        redis = cast(Any, self.store).redis
        redis.set(claiming_key(self._key(slug, request)), request["hive"], px=tick.LEASE_MS)
        self.store.names.read_ahead(slug, self.store.config(slug).code, lane)
        name = self.store.next_name(slug, lane, now)
        if not self.store.claim(slug, task_id, name, tick.LEASE_MS):
            return None
        names.append(name)
        timer.mark("claim")
        occupants = cast(dict[str, AgentRecord], self.store.execution_occupants(slug))
        starting = {
            held
            for held, agent in occupants.items()
            if agent.state == "starting" and now - agent.started_at < DEADLINE_MS
        }
        taken = starting | {agent.seat for agent in self.store.agents(slug)}
        saved = redis.hget(self.store.key(slug, "launch-assignments"), task_id)
        preferred = cast(str, json.loads(saved)["seat"] if saved else self.store.handoff_seat(slug, task_id))
        seat = tick._free_seat(slug, lane, taken, preferred)
        hive, pod = request["hive"], pod_identity.named(request)
        record = AgentRecord(name, lane, task_id, seat=seat, state="starting", started_at=now, hive=hive, member=pod)
        previous = occupants.get(seat)
        timer.mark("seat")
        agent = self.store.start_execution(slug, record, previous.execution_id if previous else "")
        launch_check.begin(self.store, slug, agent, now, owner=launch_check.HUB)
        return agent

    def _stack_base(self, slug: str, task: dict, rows: dict) -> list[dict]:
        """The hub holds no checkout, so a stored repository origin stands in for the checkout's own."""
        from scripts.swarm import stack, tick

        config = self.store.config(slug)
        if config.repo_origin:
            return tick._stack_base(task, rows, config.repo_origin, stack.repo_key)
        return tick._stack_base(task, rows, config.repo)

    def _heads(self, slug: str, row: dict[str, Any]) -> dict[str, str]:
        """The remote heads of every branch a claim of the row may continue from, a protected branch left out as the
        claim clears it; empty when there is none or the swarm stores no repository origin."""
        from scripts.swarm import continuation

        config = self.store.config(slug)
        if not config.repo_origin:
            return {}
        recorded: str = "" if row.get("branch") in continuation.PROTECTED else row.get("branch") or ""
        lives: list[str] = [] if recorded else self.store.earlier_lives(slug, row["id"])
        return branch_heads.heads(config.repo_origin, envelope.candidates(lives, recorded))

    def _continuation(
        self, slug: str, task: dict[str, Any], rows: dict[str, Any], heads: Callable[[], Mapping[str, str]] = dict
    ) -> dict[str, Any]:
        """The handoff or the recorded branch a reclaimed task continues from, resolved on the claimed row so a cleared
        protected branch is never continued, with the heads read ahead; empty for a first life with no branch."""
        from scripts.swarm import continuation

        task_id: str = task["id"]
        handoff: str = self.store.handoff(slug, task_id)
        lives: list[str] = self.store.earlier_lives(slug, task_id)
        if not (handoff or lives or task.get("branch")):
            return {}
        config = self.store.config(slug)
        reclaim, origin = branch_heads.reclaimer(config, heads)
        repo = config.repo_origin or config.repo
        rows = {**self.view.branched(slug, envelope.candidates(lives, task.get("branch") or "")), **rows}
        if handoff:
            saved: dict[str, Any] = self.store.handoff_envelope(slug, task_id) or {}
            resolved = continuation.resolve(repo, task, rows, lives, saved, reclaim, origin)
            return {"handoff": handoff, "handoff_envelope": resolved}
        return {"reclaim": continuation.resolve(repo, task, rows, lives, {}, reclaim, origin)}

    def _seeds(self, slug: str, task: dict[str, Any], doc: dict[str, Any], name: str) -> dict[str, str]:
        """The files the hive writes into the task's work folder before the launch: steering from the task and the
        latest task copy synced by the hive that last launched the task, else the one synced by the hive of its
        previous agent, so a predecessor retired before this admission still hands over its lines."""
        from scripts.swarm_ledger import ledger_workspace

        earlier = [agent for agent in self.store.agents(slug) if agent.task == task["id"] and agent.name != name]
        previous = max(earlier, key=lambda agent: agent.started_at, default=None)
        redis = cast(Any, self.store).redis
        hives = (redis.get(self.store.key(slug, WORK_FOLDER, task["id"])), previous and previous.hive)
        copies = (redis.get(ledger_workspace.task_files_key(hive, slug, task["id"])) for hive in hives if hive)
        held = next(filter(None, copies), None)
        synced: dict[str, str] = json.loads(held) if held else {}
        return {**synced, "steering.md": ledger_workspace.steering(task, doc)}

    def _mark(self, slug: str, request: dict[str, Any], row: dict[str, Any], name: str) -> dict[str, Any] | None:
        """The ledger row once claimed by name with its portable work folder, a protected branch cleared and the lane
        kind; its claim generation is one past the offer's."""
        from scripts.swarm import continuation
        from scripts.swarm_ledger import ledger_workspace

        task_id: str = request["task"]
        expected = {
            "claimed_by": row.get("claimed_by", ""),
            "claim_generation": request["generation"],
            "awaiting": row.get("awaiting", ""),
        }
        try:
            fields = {
                "state": "pr" if row.get("pr_url") else "claimed",
                "claimed_by": name,
                "workspace": ledger_workspace.portable(slug, task_id),
            }
            if row.get("branch") in continuation.PROTECTED:
                fields["branch"] = ""
            kind: str = self.store.config(slug).lanes.get(request["lane"], {}).get("kind", "")
            if kind not in ("", "auto") and not row.get("kind"):
                fields["kind"] = kind
            live: dict[str, Any] = self.ledger.update_task(slug, task_id, fields, if_state=("open",), if_match=expected)
        except Exception as exc:
            self._unclaim(slug, task_id, name)
            if isinstance(exc, LedgerRefused) and str(exc).startswith(f"ledger {slug} refused: "):
                judged = [row.get(field) or None for field in CLAIM_FIELDS]
                refusal = {"reason": str(exc), "judged": judged, "at": self.clock()}
                key = self.store.key(slug, CLAIM_REFUSED, task_id)
                cast(Any, self.store).redis.set(key, json.dumps(refusal), px=CLAIM_REFUSED_MS)
            raise
        if live.get("claimed_by") != name:
            self._unclaim(slug, task_id, name)
            return None
        return live

    def _unclaim(self, slug: str, task_id: str, name: str) -> None:
        release.unclaim(self.store, slug, task_id, name, self.clock())

    def reopen(self, slug: str, request: dict[str, Any]) -> bool:
        """Reopens the task the asking hive's admission claimed and forgets that admission, answering True only then;
        with no admission held, a dead lettered offer advances its task's claim generation instead. A reopen that
        carries the hive's spawn refusal, or comes unnamed from a hive whose release never names one, also holds the
        task off that hive until the hive's capacity or release or the swarm effort range changes."""
        redis: Any = cast(Any, self.store).redis
        key = self._key(slug, request)
        held = redis.get(key)
        if not held:
            if request.get("dead"):
                self._advance(slug, request)
            return False
        admitted: dict[str, Any] = json.loads(held)
        if not pod_owner.asked(admitted, request):
            return False
        opened = self._release(slug, request["task"], admitted["name"])
        redis.delete(key)
        if refused := request.get("refused") or self._unnamed(request["hive"]):
            self._hold(slug, request, refused)
        return opened

    def _unnamed(self, hive: str) -> str:
        """The refusal a hive reporting a final release below NAMED_REFUSALS gives back unnamed, since its spoke reopens
        every failed spawn plainly; empty for a later release, a development build or an unreported release."""
        from scripts.hive import registry

        record: Any = registry.show(self.store.redis, hive) or {}  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
        member = str(record.get("version"))
        reported = release_key(member)
        if reported is None or reported.is_devrelease or reported >= NAMED_REFUSALS:
            return ""
        return f"release {member} gives its spawn refusals back unnamed"

    def _advance(self, slug: str, request: dict[str, Any]) -> None:
        """Raises the claim generation of an open, unclaimed task whose offer dead lettered with no admission held, so
        its next offer carries a fresh claim key; a task claimed or already past that generation is left as it is,
        and a ledger that refuses or cannot take the advance is logged, since the spoke asks again when a later
        delivery meets the dead claim."""
        generation: int = request["generation"]
        try:
            self.ledger.update_task(
                slug,
                request["task"],
                {"claim_generation": generation + 1},
                if_state=("open",),
                if_match={"claimed_by": "", "claim_generation": generation},
            )
        except SwarmError as exc:
            print(
                f"hub: events reopen swarm={slug} task={request['task']} generation={generation}: "
                f"claim generation not advanced, {exc}",
                file=sys.stderr,
            )

    def _release(
        self, slug: str, task_id: str, name: str, unreleased: tuple[str, dict[str, Any]] | None = None
    ) -> bool:
        """Opens the task again. A release that raises keeps the unreleased admission under its offer, so the reopen the
        hive sends frees the task."""
        try:
            return release.release(self.store, self.ledger, slug, task_id, name, self.clock())
        except Exception:
            if unreleased is not None:
                offer, admitted = unreleased
                cast(Any, self.store).redis.set(offer, json.dumps(admitted), px=ADMITTED_MS)
            raise

    def free(self, slug: str, agent: AgentRecord) -> bool:
        """Returns the claimed task of an admitted agent whose hive never started it to open, releasing its hive slot,
        claim and seat; False when the store refused to retire the agent, whose task then stays closed."""
        from scripts.hive.launch import release as release_slot

        release_slot(self.store, slug, agent)
        return self._release(slug, agent.task, agent.name)

    def unsent(self, slug: str, request: dict[str, Any], reason: str) -> dict[str, str]:
        """The held answer for an admission whose answer cannot reach the asking hive; that hive's own admission of the
        offer is freed and forgotten first, so its task reopens at once instead of after its launch check lapses."""
        key = self._key(slug, request)
        admitted = self._held(key)
        if admitted and admitted["hive"] == request["hive"]:
            agents = self.store.execution_registry.agents(slug)
            if agent := next((each for each in agents if each.name == admitted["name"]), None):
                self.free(slug, agent)
            cast(Any, self.store).redis.delete(key)  # pragma: no mutate
        refusal = f"the admission answer cannot cross the bus, {reason}"
        refused(slug, request, refusal)
        return {hive_admission.HELD: refusal}

    def failed(self, slug: str, request: dict) -> bool:
        key = self._key(slug, request)
        held = self.store.redis.get(key)
        admitted = json.loads(held) if held else None
        if not admitted or admitted["hive"] != request["hive"]:
            return False
        from scripts.hive.launch import ACCOUNT_FULL

        task_id, harness, reason = request["task"], request["harness"], request["reason"]
        refused_slot = account_slots.NO_SLOT in reason or account_slots.UNANSWERED in reason
        if refused_slot or reason.startswith(ACCOUNT_FULL):
            harness = ""
        self.store.note_launch_failure(slug, task_id, reason, harness)
        if harness:
            admitted["task"]["avoid_harness"] = harness
            self.store.redis.set(key, json.dumps(admitted), keepttl=True)
            print(f"hub: events steering swarm={slug} task={task_id} avoid={harness}: {reason}", file=sys.stderr)
        return True

    def launched(self, slug: str, request: dict[str, Any]) -> bool:
        """Writes the launch decision the admitted hive reports onto its agent's record, with the overlays and profile
        decision the hive placed, and records that hive as the holder of the task's work folder for the next agent's
        seeds; the hub launch check admission started stays as it is, so a late report never restarts a judged check.
        False when the hive holds no admission for the offer or another agent now occupies the admitted seat."""
        held = self.store.redis.get(self._key(slug, request))
        admitted = json.loads(held) if held else None
        if not admitted or admitted["hive"] != request["hive"]:
            return False
        occupant = self.store.execution_occupants(slug).get(admitted["task"]["seat"])
        if occupant is None or occupant.name != admitted["name"]:
            return False
        launch = request["launch"]
        decision = {field: launch[field] for field in account_slots.LAUNCH_DECISION}
        placed = {field: launch[field] for field in account_slots.LAUNCH_PLACEMENT if field in launch}
        if timings := placed.get("launch_timings"):
            placed["launch_timings"] = {**occupant.launch_timings, **timings}
        if pod := pod_identity.named(request):
            placed[pod_identity.FIELD] = pod
        if not self.store.execution_registry.set_launch(slug, occupant.execution_id, {**decision, **placed}):
            return False
        folder = self.store.key(slug, WORK_FOLDER, request["task"])
        cast(Any, self.store).redis.set(folder, request["hive"])
        cast(Any, self.store).redis.hdel(self.store.key(slug, "launch-assignments"), request["task"])
        return True


OPERATIONS = ("admit", "reopen", "failed", "launched", "priority_wait")
