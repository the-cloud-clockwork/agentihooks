"""Worker leases over the lab queue: long poll grants, heartbeats, completion and reaping."""

import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from threading import Lock

from scripts.ci_lab import lease_times, requirements
from scripts.ci_lab.outcomes import COMPLETED, CRASH_CHARS, UNBUILT, key_list
from scripts.ci_lab.pass_times import part, step
from scripts.ci_lab.pods import PodImages, Pods, unmanaged, unread
from scripts.ci_lab.queue import RETENTION_MS, Job, Queue
from scripts.ci_lab.requirements import SOLO
from scripts.ci_lab.scan_timing import BASELINE
from scripts.ci_lab.units import Unit

__all__ = ["REQUEUES", "SOLO", "Grant", "Leases", "Manifests", "ReapHold", "Room", "release", "solo", "unstored"]

REQUEUES = 1
ROOM_MS = 15_000

Manifests = Callable[[Unit], str]


def unstored(unit: Unit) -> str:
    """The manifests port where no object store holds batch manifests: a lease carries none."""
    return ""


def _allocated(job: Job, free_slots: int) -> Job:
    if job.unit.kind != "static" or job.unit.members != (BASELINE,):
        return job
    slots = min(free_slots, max(job.requirement.slots, 3))
    return replace(job, requirement=replace(job.requirement, slots=slots))


def unwanted() -> str:
    """The image port where nothing names a wanted worker image: no worker is stale."""
    return ""


def solo(unit: Unit) -> bool:
    """Whether a worker runs one such unit at a time: a unit of a kind and job whose step fills gigabytes of memory,
    the job being what the unit's first member names before its first slash."""
    return requirements.solo(unit.kind, unit.members)


@dataclass(frozen=True)
class Grant:
    job: str
    token: str
    head: str
    unit: Unit
    slots: int
    expires_ms: int
    base: str = ""
    grader: str = ""
    graded_commit: str = ""
    memory_bytes: int = 0


@dataclass
class Room:
    """The one worker that takes no unit queued behind a heavy one until its memory can hold that one; its room lapses
    ROOM_MS after the last lease poll that kept it."""

    worker: str = ""
    until_ms: int = 0
    lock: Lock = field(default_factory=Lock)

    def keep(self, worker: str, now_ms: int) -> bool:
        """Keep room on the worker, or renew it, unless another worker's room has not lapsed."""
        with self.lock:
            if worker != self.worker and now_ms < self.until_ms:
                return False
            self.worker, self.until_ms = worker, now_ms + ROOM_MS
            return True

    def leave(self, worker: str) -> None:
        """End the worker's room, if it is the one that keeps it."""
        with self.lock:
            if worker == self.worker:
                self.until_ms = 0


@dataclass
class Leases:
    queue: Queue
    ttl_ms: int
    clock: Callable[[], int]
    sleep: Callable[[int], None]
    poll_ms: int
    pods: Pods = unmanaged
    manifests: Manifests = unstored
    image: Callable[[], str] = unwanted
    images: PodImages = unread
    retention_ms: int = RETENTION_MS
    room: Room = field(default_factory=Room)

    @step("stale")
    def stale(self, worker: str) -> bool:
        """Whether the worker's pod runs a floating image other than the one the lab wants."""
        _, _, wanted = self.image().partition("@")
        if not wanted:
            return False
        found = self.images(worker)
        if found is None or "@" in found.declared:
            return False
        return not found.running.endswith(f"@{wanted}")

    def lease(
        self,
        worker: str,
        free_slots: int,
        capabilities: frozenset[str],
        wait_ms: int,
        free_memory_bytes: int = requirements.UNBOUNDED,
        memory_bytes: int = requirements.UNBOUNDED,
    ) -> list[Grant]:
        """Grant fitting pending jobs, polling until some are granted, the wait ends or the wanted image changes, so a
        worker found fresh before the change takes no unit keyed after it. The wait counts from the call, and the walks
        end as long before it as the offer took, for the last read of the store to end inside it, but get half of it
        behind a slow offer. The worker's offer is the free slots its free memory can fill while it waits and what its
        grants leave once it returns, and a poll that grants marks its pod busy. A worker that holds a solo unit is
        granted no other one, so its memory never holds two; the test reads the unit when the lease is taken, whenever
        the job was enqueued."""
        began = self.clock()
        self.queue.offer(worker, requirements.slots_for(free_slots, free_memory_bytes), began)
        now = self.clock()
        left_ms = max(wait_ms - 2 * (now - began), (wait_ms + 1) // 2)
        grants = self._poll(worker, free_slots, capabilities, left_ms, free_memory_bytes, memory_bytes)
        if grants:
            slots = free_slots - sum(grant.slots for grant in grants)
            memory = free_memory_bytes - sum(grant.memory_bytes for grant in grants)
            self.queue.offer(worker, requirements.slots_for(slots, memory), self.clock())
            with part("pod"):
                self.pods(worker, True)
        return grants

    def _poll(
        self,
        worker: str,
        free_slots: int,
        capabilities: frozenset[str],
        wait_ms: int,
        free_memory_bytes: int,
        memory_bytes: int,
    ) -> list[Grant]:
        deadline = self.clock() + wait_ms
        wanted = self.image()
        began = self.clock()
        while not (
            grants := self._take(
                worker, free_slots, capabilities, free_memory_bytes, memory_bytes, deadline if wait_ms > 0 else None
            )
        ):
            now = self.clock()
            left = deadline - now
            pause = min(self.poll_ms, left)
            if left <= 0 or left - pause < now - began:
                return []
            self.sleep(pause)
            began = self.clock()
            if self.image() != wanted:
                lease_times.current().ended = "another image"
                return []
        return grants

    def _take(
        self,
        worker: str,
        free_slots: int,
        capabilities: frozenset[str],
        free_memory_bytes: int = requirements.UNBOUNDED,
        memory_bytes: int = requirements.UNBOUNDED,
        deadline: int | None = None,
    ) -> list[Grant]:
        """Claim fitting pending jobs in lease order. The walk stops at a job the worker keeps room for, and only a walk
        that met none to its end gives the room up, as a worker does whose free memory no unit fits."""
        grants: list[Grant] = []
        if requirements.slots_for(free_slots, free_memory_bytes) <= 0:
            self.room.leave(worker)
            return grants
        held: bool | None = None
        call = lease_times.current()
        call.walks, call.ended = call.walks + 1, "the deadline"
        for job_id, read in self.queue.waiting():
            if deadline is not None and self.clock() >= deadline:
                break
            call.past += 1
            job = read()
            if job is None or job.requirement.slots > free_slots or not job.requirement.capabilities <= capabilities:
                call.left_out["unfit"] += 1
                continue
            if job.requirement.memory_bytes > free_memory_bytes:
                if self._keeps_room(job, worker, free_memory_bytes, memory_bytes):
                    call.left_out["room"] += 1
                    call.ended = "room for a large unit"
                    break
                call.left_out["memory"] += 1
                continue
            token = secrets.token_hex(16)
            now = self.clock()
            expires_ms = now + self.ttl_ms
            if solo(job.unit) and (held := self._holds_solo(worker) if held is None else held):
                call.left_out["solo"] += 1
                continue
            if deadline is not None and self.clock() >= deadline:
                break
            with part("manifest"):
                unit = replace(job.unit, manifest=self.manifests(job.unit))
            if deadline is not None and self.clock() >= deadline:
                break
            job = _allocated(job, free_slots)
            if not self.queue.claim(job, worker, token, expires_ms, now, memory_bytes):
                call.left_out["refused"] += 1
                continue
            grants.append(
                Grant(
                    job_id,
                    token,
                    job.head,
                    unit,
                    job.requirement.slots,
                    expires_ms,
                    job.base,
                    job.grader,
                    job.graded_commit,
                    job.requirement.memory_bytes,
                )
            )
            call.grant(job.rank, job.unit, job.requirement.memory_bytes)
            held = True if solo(job.unit) else held
            free_slots -= job.requirement.slots
            free_memory_bytes -= job.requirement.memory_bytes
            if requirements.slots_for(free_slots, free_memory_bytes) <= 0:
                call.ended = "full slots"
                break
        else:
            call.ended = "the end of the list"
            self.room.leave(worker)
        return grants

    def _keeps_room(self, job: Job, worker: str, free_memory_bytes: int, memory_bytes: int) -> bool:
        """Whether the worker keeps room for a job its free memory cannot hold: its whole memory could, it has memory a
        small unit would take, it runs no solo unit beside a solo job, and no other worker keeps room."""
        if job.requirement.memory_bytes > memory_bytes or free_memory_bytes < requirements.LEAST:
            return False
        if solo(job.unit) and self._holds_solo(worker):
            return False
        return self.room.keep(worker, self.clock())

    @step("solo")
    def _holds_solo(self, worker: str) -> bool:
        """Whether the worker holds a live lease on a solo unit, read from the records of every leased job."""
        leased = self.queue.jobs(self.queue.leased())
        return any(job is not None and job.worker == worker and solo(job.unit) for job in leased)

    def owns(self, job: str, token: str) -> bool:
        """Whether the token is the live lease token of the job."""
        stored = self.queue.token(job)
        return bool(stored) and hmac.compare_digest(stored.encode(), token.encode())

    def heartbeat(self, job: str, token: str) -> int | None:
        now_ms = self.clock()
        expires_ms = now_ms + self.ttl_ms
        return expires_ms if self.queue.extend(job, token, expires_ms, now_ms) else None

    def complete(self, job: str, token: str, outcome: str) -> bool:
        """Record the outcome of a job whose live lease the token holds, refusing an outcome no worker reports."""
        return outcome in COMPLETED and self._end(job, token, outcome)

    def _end(self, job: str, token: str, outcome: str) -> bool:
        record = self.queue.job(job)
        if record is None or not self.queue.finish(record, token, outcome, self.retention_ms):
            return False
        release(self.queue, self.pods, record.worker)
        return True

    def crash(self, job: str, token: str, reason: str, missing: Sequence[str] = ()) -> bool:
        """Keep why the worker of a live lease raised, cut to CRASH_CHARS whatever its worker sent; the lease stays and
        still reaps. A worker that names the packages the lab's cache lacks ends the lease at once as unbuilt instead,
        with their names kept as the reason."""
        kept = key_list(missing) if missing else reason
        if not self.queue.crash(job, token, kept.encode(errors="replace").decode()[:CRASH_CHARS]):
            return False
        return not missing or self._end(job, token, UNBUILT)

    def reap(self, now_ms: int) -> list[tuple[str, str]]:
        """Requeue each expired lease once; a job that expires again is lost."""
        reaped: list[tuple[str, str]] = []
        for job in self.queue.expired(now_ms):
            record = self.queue.job(job)
            if record is not None and (state := self.queue.reap(record, now_ms, REQUEUES, self.retention_ms)):
                reaped.append((job, state))
                if state == "lost" and (ended := self.queue.job(job)) is not None:
                    print(f"ci-lab lost {job}: lease_history={json.dumps(ended.lease_history)}")
                release(self.queue, self.pods, record.worker)
        return reaped


def release(queue: Queue, pods: Pods, worker: str) -> None:
    """Clear the deletion cost of the worker's pod once the worker holds no live lease, and mark it busy again when a
    grant landed while the clear was in flight."""
    if not queue.holds(worker):
        pods(worker, False)
        if queue.holds(worker):
            pods(worker, True)


@dataclass
class ReapHold:
    """The time from a scheduler's first pass in which it reaps nothing, so a worker whose heartbeats no scheduler
    answered renews its expired lease first; no time at all unless one is given."""

    ms: int = 0
    until_ms: int | None = None
    ended: bool = False

    def over(self, now_ms: int) -> bool:
        """Whether the hold, which starts at the first call, has ended; an ended hold stays so if the clock steps
        back."""
        if self.until_ms is None:
            self.until_ms = now_ms + self.ms
        self.ended = self.ended or now_ms >= self.until_ms
        return self.ended
