"""The tick's hive sweep: an ephemeral hive quiet past the registry window is drained, then its records removed."""

from functools import partial
from typing import Any

from scripts.hive import hive_state, master_notice, purge, registry

OWNER = "tick"
REASON = "quiet past the hive sweep window"
RETURNED = "the hive beat again during the hive sweep"


def swept(record: dict[str, Any], now_ms: int) -> bool:
    """An ephemeral hive that hosts no operator interface and has gone quiet is due for removal."""
    return record.get("ephemeral") == "yes" and record.get("ui") != "yes" and registry.quiet(record, now_ms)


def latest_drain(record: dict[str, Any]) -> Any:
    """The newest drain flag change the record keeps, or None when it keeps none."""
    drains: list[Any] = record.get("drains") or [None]
    return drains[-1]


def still_due(record: dict[str, Any], now_ms: int, drain: Any) -> bool:
    """The hive is still quiet past the window and still held by the drain the sweep acted on."""
    return swept(record, now_ms) and record.get("draining") == "yes" and latest_drain(record) == drain


def kept(redis: Any, hive_id: str, now_ms: int) -> str:
    """Keep a hive that changed during the scan, and lift the sweep's own drain once the hive beats again; the lift
    is itself re-checked against the record it writes, so a race that redrains the hive first is never undone."""

    def live(record: dict[str, Any]) -> bool:
        drain: dict[str, Any] = latest_drain(record) or {}
        return record.get("draining") == "yes" and drain.get("owner") == OWNER and not registry.quiet(record, now_ms)

    if registry.undrain_claimed(redis, hive_id, OWNER, RETURNED, live):
        return f"kept and undrained hive {hive_id}: it beat again while the sweep scanned its agents"
    if registry.show(redis, hive_id) is None:
        return f"kept hive {hive_id}: its record was removed while the sweep scanned its agents"
    return f"kept hive {hive_id}: its record changed while the sweep scanned its agents"


def indexed(redis: Any) -> list[str]:
    """The hive ids the state index holds, read in one call without the legacy index set."""
    ids: list[str] = hive_state.read(hive_state.records(redis, hive_state.INDEX), hive_state.INDEX) or []
    return ids


def sweep(store: Any, now_ms: int) -> list[str]:
    """Drain each due hive, then delete its registry records once no agent record still runs on it."""
    lines: list[str] = []
    for hive_id in indexed(store.redis):
        record: dict[str, Any] | None = hive_state.read(hive_state.records(store.redis, hive_id), hive_id)
        if record is None or not swept(record, now_ms):
            continue
        if record.get("draining") != "yes":
            record = registry.update(store.redis, hive_id, ["draining=yes"], drain=registry.Drain(OWNER, REASON))
            master_notice.drained(store, hive_id, record)
            lines.append(f"drained quiet ephemeral hive {hive_id}")
        if running := purge.hosted(store, hive_id):
            lines.append(f"kept quiet hive {hive_id} while {len(running)} agent records still run on it")
            continue
        due = partial(still_due, now_ms=now_ms, drain=latest_drain(record))
        if not purge.claim(store.redis, hive_id, due):
            lines.append(kept(store.redis, hive_id, now_ms))
            continue
        lines += purge.forget(store.redis, hive_id, claimed=True)
    return lines


def notify_drains(store: Any) -> None:
    """Tell the master of each swarm with a live agent on an indexed draining hive of that drain, once per drain."""
    for hive_id in indexed(store.redis):
        record: dict[str, Any] | None = hive_state.read(hive_state.records(store.redis, hive_id), hive_id)
        if record is not None:
            master_notice.drained(store, hive_id, record)
