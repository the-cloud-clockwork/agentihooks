from copy import deepcopy
from typing import Any

from scripts.swarm import capacity, dispatcher, quota_notice, timing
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
    }


def authority(found: dict[str, Any]) -> tuple[Any, ...]:
    host = found["details"]["host"]
    return (
        found["numeric"],
        found["prepared"],
        found["heads"],
        tuple(host.get(key) for key in ("room", "limit", "held", "granted_at", "last")),
    )


def refresh(
    slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int, deadline: Deadline
) -> list[str]:
    from scripts.swarm import tick

    with tick.PLACING:
        if deadline.expired:
            raise cpu_worker.Expired("quota snapshot deadline ended")
        if not hasattr(runtime, "quota_capacity"):
            return quota_notice.notices(slug, store, now_ms)
        found = gather(slug, config, store, ledger, runtime, now_ms)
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
        if authority(fresh) != authority(found):
            raise RevisionConflict("quota inputs changed while computing")
        deadline.live()
        timing.keep()
        prepared = fresh["prepared"]
        prepared["decision"] = runtime.quota_accept(reply.value, fresh["details"])
        return capacity.apply(slug, config, store, ledger, runtime, now_ms, prepared) + quota_notice.notices(
            slug, store, now_ms
        )
