"""Worker leases over the lab queue: long poll grants, heartbeats, completion and reaping."""

import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from scripts.ci_lab import requirements
from scripts.ci_lab.outcomes import COMPLETED, CRASH_CHARS, UNBUILT, key_list
from scripts.ci_lab.pods import PodImages, Pods, unmanaged, unread
from scripts.ci_lab.queue import RETENTION_MS, Queue
from scripts.ci_lab.units import Unit

__all__ = ["REQUEUES", "SOLO", "Grant", "Leases", "Manifests", "ReapHold", "release", "solo", "unstored"]

REQUEUES = 1

Manifests = Callable[[Unit], str]


def unstored(unit: Unit) -> str:
    """The manifests port where no object store holds batch manifests: a lease carries none."""
    return ""


def unwanted() -> str:
    """The image port where nothing names a wanted worker image: no worker is stale."""
    return ""


SOLO = frozenset({("static", "type-gate")})


def solo(unit: Unit) -> bool:
    """Whether a worker runs one such unit at a time: a unit of a kind and job whose step fills gigabytes of memory,
    the job being what the unit's first member names before its first slash."""
    return (unit.kind, requirements.job_of(unit.members)) in SOLO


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
        worker found fresh before the change takes no unit keyed after it; the worker's offer is the free
        slots its free memory can fill while it waits and what its grants leave once it returns, and a poll that grants
        marks its pod busy. A worker that holds a solo unit is granted no other one, so its memory never holds two; the
        test reads the unit when the lease is taken, whenever the job was enqueued."""
        self.queue.offer(worker, requirements.slots_for(free_slots, free_memory_bytes), self.clock())
        grants = self._poll(worker, free_slots, capabilities, wait_ms, free_memory_bytes, memory_bytes)
        slots = free_slots - sum(grant.slots for grant in grants)
        memory = free_memory_bytes - sum(grant.memory_bytes for grant in grants)
        self.queue.offer(worker, requirements.slots_for(slots, memory), self.clock())
        if grants:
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
        while not (
            grants := self._take(
                worker, free_slots, capabilities, free_memory_bytes, memory_bytes, deadline if wait_ms > 0 else None
            )
        ):
            left = deadline - self.clock()
            if left <= 0:
                return []
            self.sleep(min(self.poll_ms, left))
            if self.image() != wanted:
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
        grants: list[Grant] = []
        if free_slots <= 0:
            return grants
        held: bool | None = None
        for job_id, read in self.queue.waiting():
            if deadline is not None and self.clock() >= deadline:
                break
            job = read()
            if job is None or job.requirement.slots > free_slots or job.requirement.memory_bytes > free_memory_bytes:
                continue
            token = secrets.token_hex(16)
            now = self.clock()
            expires_ms = now + self.ttl_ms
            if not job.requirement.capabilities <= capabilities:
                continue
            if solo(job.unit):
                held = self._holds_solo(worker) if held is None else held
                if held:
                    continue
            if deadline is not None and self.clock() >= deadline:
                break
            unit = replace(job.unit, manifest=self.manifests(job.unit))
            if deadline is not None and self.clock() >= deadline:
                break
            if not self.queue.claim(job, worker, token, expires_ms, now, memory_bytes):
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
            held = True if solo(job.unit) else held
            free_slots -= job.requirement.slots
            free_memory_bytes -= job.requirement.memory_bytes
            if free_slots <= 0:
                break
        return grants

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
