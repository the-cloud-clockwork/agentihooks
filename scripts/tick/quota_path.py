from copy import deepcopy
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
        details["autoscale"] = {key: value for key, value in details["autoscale"].items() if key != "host"}
    return {
        "numeric": found["numeric"],
        "heads": found["heads"],
        "reservations": found["reservations"],
        "details": details,
    }


def _print_diff(before: dict[str, Any], after: dict[str, Any]) -> None:
    import sys
    from typing import cast

    def walk(path: str, old: object, new: object) -> None:
        if old == new:
            return
        if isinstance(old, dict) and isinstance(new, dict):
            old_map = cast(dict[str, object], old)
            new_map = cast(dict[str, object], new)
            for key in sorted(set(old_map) | set(new_map)):
                walk(f"{path}.{key}", old_map.get(key), new_map.get(key))
            return
        if isinstance(old, list) and isinstance(new, list):
            old_list = cast(list[object], old)
            new_list = cast(list[object], new)
            if len(old_list) == len(new_list):
                for index, (item_old, item_new) in enumerate(zip(old_list, new_list)):
                    walk(f"{path}[{index}]", item_old, item_new)
                return
        print(f"DIFFCHECK quota-recheck-diff key={path} before={old!r} after={new!r}", file=sys.stderr)

    walk("authority", before, after)


def refresh(
    slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int, deadline: Deadline
) -> list[str]:
    from scripts.swarm import tick

    with tick.PLACING:
        if deadline.expired:
            raise cpu_worker.Expired("quota snapshot deadline ended")
        if not hasattr(runtime, "quota_snapshot"):
            return capacity.apply(slug, config, store, ledger, runtime, now_ms) + quota_notice.notices(
                slug, store, now_ms
            )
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
        before, after = snapshot_authority(found), snapshot_authority(fresh)
        if before != after:
            _print_diff(before, after)
            raise RevisionConflict("quota inputs changed while computing")
        deadline.live()
        timing.keep()
        prepared = fresh["prepared"]
        prepared["decision"] = runtime.quota_accept(reply.value, fresh["details"])
        return capacity.apply(slug, config, store, ledger, runtime, now_ms, prepared) + quota_notice.notices(
            slug, store, now_ms
        )
