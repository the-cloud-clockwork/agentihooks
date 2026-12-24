from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import copy, deepcopy
from math import floor
from typing import Any, cast

from scripts import quota_state
from scripts.swarm import capacity, dispatcher, preempt, quota_notice, timing
from scripts.tick import cpu_worker, quota_compute
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict

ACCOUNT_ROWS = {"observations": "name", "seats": "account"}
RESET_TIMES = frozenset({"week_resets_at", "five_resets_at", "spend_before"})
RESET_JITTER_S = 60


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


def page_percent(value: float) -> int:
    whole = floor(value)
    return whole + int(value - whole >= 0.5)


def snapshot_authority(found: dict[str, Any]) -> dict[str, Any]:
    details = {key: value for key, value in found["details"].items() if key != "host"}
    if "autoscale" in details:
        details["autoscale"] = {
            key: value
            for key, value in details["autoscale"].items()
            if key not in {"host", "reason", "pending_raise", "pace"}
        }
    numeric = dict(found["numeric"])
    if "observations" in numeric:
        numeric["observations"] = [
            {
                key: page_percent(value) if key in {"five_left", "week_left"} and value is not None else value
                for key, value in row.items()
                if key != "observed_at"
            }
            for row in numeric["observations"]
        ]
    return {
        "numeric": numeric,
        "heads": found["heads"],
        "reservations": found["reservations"],
        "details": details,
    }


def placement_authority(found: dict[str, Any]) -> dict[str, Any]:
    snapshot = snapshot_authority(found)
    numeric = snapshot["numeric"]
    moving = {
        "configured",
        "busy",
        "shared",
        "seats",
        "demand",
        "urgent",
        "requirements",
        "accounts",
        "warned",
        "observations",
    }
    fixed = {key: value for key, value in numeric.items() if key not in moving}
    if "observations" in numeric:
        fixed["observations"] = [
            {
                key: value
                for key, value in row.items()
                if key not in {"five_left", "week_left", "sessions", "cap", "unreserved_cap", *RESET_TIMES}
            }
            for row in numeric["observations"]
        ]
    return {
        "numeric": fixed,
        "details": {key: value for key, value in snapshot["details"].items() if key not in {"autoscale", "held"}},
    }


def children(field: str, value: Any) -> dict[Any, Any] | None:
    """The parts of a snapshot value by key: account rows by harness and account name while those are unique, any other
    list by index, None for a plain value."""
    if isinstance(value, dict):
        return cast(dict[Any, Any], value)
    if not isinstance(value, list):
        return None
    rows = cast(list[Any], value)
    if field in ACCOUNT_ROWS:
        named: dict[Any, Any] = {f"{row['harness']} {row[ACCOUNT_ROWS[field]]}": row for row in rows}
        if len(named) == len(rows):
            return named
    return dict(enumerate(rows))


def same_reset(field: str, before: Any, after: Any) -> bool:
    return field in RESET_TIMES and None not in (before, after) and abs(before - after) <= RESET_JITTER_S


def differing(before: Any, after: Any, path: str = "", field: str = "") -> list[str]:
    """The path of every value that differs between two snapshots, with both values only when both are numbers or
    unknown, since a text value can carry a task or a reason."""
    if before == after or same_reset(field, before, after):
        return []
    old, new = children(field, before), children(field, after)
    if old is None or new is None:
        numbers = all(value is None or isinstance(value, (int, float)) for value in (before, after))
        return [f"{path} {before} to {after}" if numbers else path]
    found: list[str] = []
    for key in sorted({*old, *new}, key=str):
        name = f"{path}.{key}" if path else str(key)
        if key in old and key in new:
            found += differing(old[key], new[key], name, str(key))
        else:
            found.append(f"{name} {'removed' if key in old else 'added'}")
    if not found and isinstance(before, list) and list(old) != list(new):
        return [f"{path} order"]
    return found


def new_window(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether a closed account opened together with a moved reset time, as a spent account does at its new week."""
    return (before.get("state"), after.get("state")) == (quota_state.CLOSED, quota_state.OPEN) and any(
        None not in (before.get(field), after.get(field)) and not same_reset(field, before[field], after[field])
        for field in ("week_resets_at", "five_resets_at")
    )


def placement_change(found: dict[str, Any], fresh: dict[str, Any]) -> list[str]:
    """The placement authority that differs between two snapshots, less the reservation and state of an account whose
    reservation appeared or went, since a reservation closes the account by itself, and less the state of an account
    that opened with a new window."""
    before, after = placement_authority(found), placement_authority(fresh)
    old, new, read, reread = (
        children("observations", side.get("numeric", {}).get("observations", [])) or {}
        for side in (before, after, found, fresh)
    )
    for key in old.keys() & new.keys():
        reserved = bool(old[key].get("reserved")) != bool(new[key].get("reserved"))
        if reserved or new_window(read[key], reread[key]):
            for row in (old[key], new[key]):
                row.pop("state", None)
                if reserved:
                    row.pop("reserved", None)
    return differing(before, after)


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
    retried = False
    while True:
        if deadline.expired:
            raise cpu_worker.Expired("quota computation deadline ended")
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
            changed = differing(snapshot_authority(found), snapshot_authority(fresh))
            if changed:
                if retried or placement_change(found, fresh):
                    raise RevisionConflict(f"quota inputs changed while computing: {'; '.join(changed)}")
                found = fresh
                retried = True
                continue
            if deadline.expired:
                raise cpu_worker.Expired("quota application deadline ended")
            timing.keep()
            prepared = fresh["prepared"]
            prepared["decision"] = runtime.quota_accept(read_at(reply.value, fresh["numeric"]), fresh["details"])
            return capacity.apply(slug, config, store, ledger, runtime, now_ms, prepared) + quota_notice.notices(
                slug, store, now_ms
            )
