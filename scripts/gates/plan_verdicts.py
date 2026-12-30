"""The intent verdict of a task's plan, kept beside its task in the swarm's shared store.

Each machine keeps the verdicts it judged in files of its own. The verdict of a plan also goes to the store, where every
other machine reads it before it uses an older refusal of its own, so a ruling judged on one machine counts on all.
"""

import json
from pathlib import Path
from typing import Any

from scripts.gates import log
from scripts.gates.base import Who
from scripts.storage.errors import StoreError, StoreGone
from scripts.swarm import trace_plan

KEY = "plan-verdict"
KEPT_S = 30 * 24 * 3600
JUDGED = ("planned", "inputs", "phase", "holder")


def _store() -> Any:
    """The swarm's store under the short limits of a hook; one that does not open raises a StoreError."""
    from scripts.swarm.hook_redis import client
    from scripts.swarm.store import RedisStore, SwarmError

    try:
        return RedisStore(client())
    except (SwarmError, ValueError) as exc:
        raise StoreGone(str(exc)) from exc


def share(slug: str, who: Who, record: dict[str, Any], home: Path | None = None) -> None:
    """Keep the plan verdict in ``record`` beside the task of ``who`` for the other machines; one the store does not
    take stays on this machine and is counted. A caller that names its home keeps its verdicts there."""
    if refused := put(slug, who.task, record, home):
        reason = f"the plan verdict stays on this machine: {refused}"
        gate_log: Any = log
        gate_log.append(slug, gate_log.Row.of("intent", "count", who, reason=reason))


def put(slug: str, task: str, record: dict[str, Any], home: Path | None = None) -> str:
    """Write ``record`` beside ``task`` in the shared store; return why the store did not take it, else ''."""
    if home is not None:
        return ""
    try:
        store = _store()
        store.redis.set(store.key(slug, KEY, task), json.dumps(record), ex=KEPT_S)
    except StoreError as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


def newest(state: Any, task: str, own: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the verdict that counts for the plan of ``task``: ``own`` of this machine, or the shared one that
    replaces it, which this machine then keeps too."""
    if state.home is not None:
        return own
    try:
        store = _store()
        shared: dict[str, Any] | None = json.loads(store.redis.get(store.key(state.slug, KEY, task)) or "null")
    except (StoreError, ValueError):
        return own
    if shared is None or (own is not None and not _replaces(shared, own)):
        return own
    fields = {key: value for key, value in shared.items() if key not in ("verdict", "reason", "at")}
    return state.write(task, shared["verdict"], shared["reason"], shared["at"], **fields)


def _replaces(shared: dict[str, Any], own: dict[str, Any]) -> bool:
    """Return whether ``shared`` counts in place of ``own``: the newer of two verdicts on another plan or text; on the
    same one never over a pass, and over a refusal only when judged on a newer ruling that can clear its fault. The
    ledger times the rulings, so the clocks of the machines never decide that."""
    if any(shared.get(field) != own.get(field) for field in JUDGED):
        return shared["at"] > own["at"]
    if own["verdict"] == trace_plan.PASS:
        return False
    if _settled(shared) > _settled(own):
        return True
    coverage_only = bool(own.get("weakened") or own.get("missing_work"))
    return _ruled(shared, coverage_only) > _ruled(own, coverage_only)


def _ruled(record: dict[str, Any], coverage_only: bool) -> int:
    """Return when the newest ruling ``record`` was judged on was made, 0 for one without a time, -1 for none."""
    covered: dict[str, Any] = record.get("covered") or {}
    times: list[int | None] = [covered.get("at"), None if coverage_only else record.get("ruled")]
    return max((at for at in times if at is not None), default=-1)


def _settled(record: dict[str, Any]) -> tuple[int, int, int]:
    """Return how far the rounds of a direct landing got in ``record``: the time of its judge's last word, then on a
    refusal the time of the question that waits for the next one and the commits noted. A pass counts by the word alone,
    so one given without a word clears no refusal."""
    word: dict[str, Any] = record.get("word") or {}
    asked: dict[str, Any] = record.get("asked") or {}
    if record["verdict"] != trace_plan.FAIL:
        return word.get("at", 0), 0, 0
    return word.get("at", 0), asked.get("at", 0), len(record.get("landed") or [])
