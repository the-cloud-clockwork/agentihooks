import sys
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from copy import copy
from typing import Any

from scripts.swarm import capacity, quota_notice, timing
from scripts.tick import cpu_worker, quota_compute
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict


def account_rows(runtime: Any, now: float) -> dict[str, Any]:
    if not hasattr(runtime, "quota_rows"):
        return {}
    with timing.step("quota account rows", report=False):
        return {"rows": runtime.quota_rows(now)}


def gather(slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int) -> dict[str, Any]:
    with ThreadPoolExecutor(1, thread_name_prefix="tick-quota-rows") as beside:
        reading = beside.submit(copy_context().run, account_rows, runtime, now_ms / 1000)
        with timing.step("quota prepare", report=False):
            found = capacity.prepare(slug, config, store, ledger, runtime, now_ms)
        with timing.step("quota accounts", report=False):
            numeric, details = runtime.quota_snapshot(
                config, found["agents"], now_ms / 1000, found["demand"], found["requirements"], **reading.result()
            )
    return {"prepared": found, "numeric": numeric, "details": details}


def owner(runtime: Any) -> Any:
    return getattr(runtime.quota_snapshot, "__self__", runtime)


def seated(store: Any, slug: str) -> set[tuple[str, str, str]]:
    return {(agent.name, agent.harness, agent.account) for agent in store.agents(slug)}


def gather_by(
    deadline: Deadline, slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int
) -> dict[str, Any]:
    """The quota inputs read by ``deadline``, with the runtime fields the reading set. It runs on a copy of the runtime,
    so the shared one keeps its fields until the decision is stored; a reading still running at the deadline is left to
    end alone, so the caller lets go of the placement lock at once."""
    if deadline.expired:
        raise cpu_worker.Expired("quota snapshot deadline ended")
    own = copy(owner(runtime))
    fields: dict[str, Any] = own.__dict__
    before = dict(fields)
    reader = ThreadPoolExecutor(1, thread_name_prefix="tick-quota-read")
    reading = reader.submit(copy_context().run, gather, slug, config, store, ledger, own, now_ms)
    reader.shutdown(wait=False)
    wait([reading], timeout=deadline.remaining)
    if not reading.done():
        raise cpu_worker.Expired("quota snapshot deadline ended")
    found = reading.result()
    changed = {name: value for name, value in fields.items() if before.get(name, own) is not value}
    return {**found, "fields": changed, "seated": seated(store, slug)}


@contextmanager
def comments_after() -> Generator[None, None, None]:
    """Hold back the ledger comments of the quota decisions stored in the block and send them once it ends, so a block
    that takes the placement lock lets go of it first. A comment that fails is printed and dropped."""
    later: list[Callable[[], None]] = []
    token = capacity.COMMENTS_LATER.set(later)
    try:
        yield
    finally:
        capacity.COMMENTS_LATER.reset(token)
        for comment in later:
            with timing.step("quota comment", report=False):
                try:
                    comment()
                except Exception as exc:  # noqa: BLE001
                    print(f"quota comment dropped, the step goes on: {exc}", file=sys.stderr)


@comments_after()
def refresh(
    slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int, deadline: Deadline
) -> list[str]:
    from scripts.swarm import tick

    if not hasattr(runtime, "quota_snapshot"):
        with tick.PLACING:
            if deadline.expired:
                raise cpu_worker.Expired("quota snapshot deadline ended")
            return capacity.apply(slug, config, store, ledger, runtime, now_ms) + quota_notice.notices(
                slug, store, now_ms
            )
    if deadline.expired:
        raise cpu_worker.Expired("quota snapshot deadline ended")
    authority = tick.panic.state(store, slug)
    with tick.PLACING:
        found = gather_by(deadline, slug, config, store, ledger, runtime, now_ms)
    while True:
        with timing.step("quota worker") as record:
            reply = cpu_worker.WORKER.run(quota_compute.JOB, found["numeric"], deadline)
            if record is not None:
                record.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
        with tick.PLACING:
            if deadline.expired:
                raise cpu_worker.Expired("quota application deadline ended")
            if store.config(slug) != config or tick.panic.state(store, slug) != authority:
                raise RevisionConflict("quota placement authority changed")
            if seated(store, slug) - found["seated"]:
                found = gather_by(deadline, slug, config, store, ledger, runtime, now_ms)
                continue
            timing.keep()
            owner(runtime).__dict__.update(found["fields"])
            prepared = found["prepared"]
            prepared["decision"] = runtime.quota_accept(reply.value, found["details"])
            return capacity.apply(slug, config, store, ledger, runtime, now_ms, prepared) + quota_notice.notices(
                slug, store, now_ms
            )
