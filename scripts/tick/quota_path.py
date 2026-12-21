from copy import copy, deepcopy
from typing import Any

from scripts.swarm import capacity, dispatcher, preempt, quota_notice, timing
from scripts.tick import cpu_worker, quota_compute
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict


def gather(slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int) -> dict[str, Any]:
    found = capacity.prepare(slug, config, store, ledger, runtime, now_ms)
    numeric, details = runtime.quota_snapshot(
        config, found["agents"], now_ms / 1000, found["demand"], found["requirements"]
    )
    return {
        "prepared": deepcopy(found),
        "numeric": numeric,
        "details": details,
        "heads": store.redis.get(store.key(slug, dispatcher.HEAD)),
        "reservations": reservation_authority(store, slug),
    }


def reservation_authority(store: Any, slug: str) -> list[Any]:
    waiting = sorted(store.redis.smembers(store.key(slug, preempt.WAITING)))
    if not waiting:
        return []
    keys = [store.key(slug, field, task) for task in waiting for field in (preempt.EPISODE, preempt.LANE)]
    return [waiting, store.redis.mget(keys)]


def snapshot_authority(found: dict[str, Any]) -> dict[str, Any]:
    details = {key: value for key, value in found["details"].items() if key != "host"}
    if "autoscale" in details:
        details["autoscale"] = {
            key: value for key, value in details["autoscale"].items() if key not in {"host", "reason", "pending_raise"}
        }
    numeric = dict(found["numeric"])
    if "observations" in numeric:
        numeric["observations"] = [
            {key: value for key, value in row.items() if key != "observed_at"} for row in numeric["observations"]
        ]
    return {
        "numeric": numeric,
        "heads": found["heads"],
        "reservations": found["reservations"],
        "details": details,
    }


def read_at(decision: dict[str, Any], numeric: dict[str, Any]) -> dict[str, Any]:
    if "accounts" not in decision:
        return decision
    rows = [capacity.record(capacity.Account(**row)) for row in numeric["observations"]]
    return {**decision, "accounts": rows}


def isolated(runtime: Any) -> Any:
    return copy(getattr(runtime.quota_snapshot, "__self__", runtime))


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
    found = gather(slug, config, store, ledger, isolated(runtime), now_ms)
    authority = tick.panic.state(store, slug)
    with timing.step("quota worker") as record:
        reply = cpu_worker.WORKER.run(quota_compute.JOB, found["numeric"], deadline)
        if record is not None:
            record.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
    with tick.PLACING:
        if deadline.expired:
            raise cpu_worker.Expired("quota application deadline ended")
        if store.config(slug) != config or tick.panic.state(store, slug) != authority:
            raise RevisionConflict("quota placement authority changed")
        fresh = gather(slug, config, store, ledger, runtime, now_ms)
        if snapshot_authority(fresh) != snapshot_authority(found):
            raise RevisionConflict("quota inputs changed while computing")
        deadline.live()
        timing.keep()
        prepared = fresh["prepared"]
        prepared["decision"] = runtime.quota_accept(read_at(reply.value, fresh["numeric"]), fresh["details"])
        return capacity.apply(slug, config, store, ledger, runtime, now_ms, prepared) + quota_notice.notices(
            slug, store, now_ms
        )
