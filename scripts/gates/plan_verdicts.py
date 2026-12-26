"""The intent verdict of a task's plan, kept beside its task in the swarm's shared store.

Each machine keeps the verdicts it judged in files of its own. The verdict of a plan also goes to the store, where every
other machine reads it before it uses an older refusal of its own, so a ruling judged on one machine counts on all.
"""

import json
from pathlib import Path
from typing import Any

from scripts.gates import log
from scripts.gates.base import Who
from scripts.gates.verdicts import Verdicts
from scripts.storage.errors import StoreError, StoreGone

KEY = "plan-verdict"
KEPT_S = 30 * 24 * 3600
JUDGED = ("planned", "inputs", "phase")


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
    if home is not None:
        return
    try:
        store = _store()
        store.redis.set(store.key(slug, KEY, who.task), json.dumps(record), ex=KEPT_S)
    except StoreError as exc:
        reason = f"the plan verdict stays on this machine: {type(exc).__name__}: {exc}"
        log.append(slug, log.Row.of("intent", "count", who, reason=reason))


def newest(state: Any, task: str, own: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the verdict that counts for the plan of ``task``: ``own`` of this machine, or the shared one that
    replaces it, which this machine then keeps too."""
    if state.home is not None:
        return own
    try:
        store = _store()
        raw = store.redis.get(store.key(state.slug, KEY, task))
    except StoreError:
        return own
    shared: dict[str, Any] | None = json.loads(raw) if raw else None
    if shared is None or (own is not None and not _replaces(shared, own)):
        return own
    fields = {key: value for key, value in shared.items() if key not in ("verdict", "reason", "at")}
    kept: Verdicts = state
    return kept.write(task, shared["verdict"], shared["reason"], shared["at"], **fields)


def _replaces(shared: dict[str, Any], own: dict[str, Any]) -> bool:
    """Return whether the newer ``shared`` verdict was judged on another plan or text than ``own``, or on a ruling
    ``own`` was not judged on: a coverage ruling, or a scope ruling where the fault of ``own`` is one it clears."""
    if shared["at"] <= own["at"]:
        return False
    if any(shared.get(field) != own.get(field) for field in JUDGED):
        return True
    firm = own.get("weakened") or own.get("missing_work")
    rulings = ("covered",) if firm else ("covered", "ruled")
    return any(shared.get(ruling) != own.get(ruling) for ruling in rulings)
