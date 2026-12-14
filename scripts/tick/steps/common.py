"""Helpers the tick steps and the swarm tick module share: skip wrappers, claim drops, rebinding and task ends."""

# pyright: reportUnusedFunction=false

import json
import sys
from collections.abc import Callable
from dataclasses import replace
from importlib import import_module
from typing import Any

from scripts.swarm import claim_lost, expert_lineage

DROP_REFUSED = ", the store refused its drop, retrying next pass"


def skip_refused(function: Callable[..., Any], *args: Any) -> Any:
    from redis.exceptions import TimeoutError as RedisTimeoutError

    try:
        return tick.timing.call(function, *args)
    except tick.LedgerRefused as exc:
        name = f"{function.__module__}.{function.__qualname__}"
        print(f"{name} skipped, the ledger refused its write: {exc}", file=sys.stderr)
        return [f"skipped {name}: the ledger refused its write"]
    except RedisTimeoutError as exc:
        name = f"{function.__module__}.{function.__qualname__}"
        print(f"{name} skipped, its Redis read timed out: {exc}", file=sys.stderr)
        return [f"skipped {name}: its Redis read timed out"]


def skip_dropped(function: Callable[..., Any], *args: Any) -> Any:
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError

    for _ in range(2):
        try:
            return tick.timing.call(function, *args) or []
        except (RedisConnectionError, RedisTimeoutError) as exc:
            dropped = exc
    name = f"{function.__module__}.{function.__qualname__}"
    print(f"{name} skipped, its Redis connection dropped or timed out twice: {dropped}", file=sys.stderr)  # pyright: ignore[reportPossiblyUnboundVariable]
    return [f"skipped {name}: its Redis connection dropped or timed out twice"]


def _operator_line(item: Any) -> bool:
    return item.sender == "operator" and not (item.fyi and item.ref.startswith(tick.control_notifications.CONTROL_REF))


def _collected(slug: str, store: Any, ledger: Any, rows: dict[str, Any], agent: Any) -> str:
    if agent.lane == tick.MASTER:
        store.redis.set(store.key(slug, "master-retired-tasks"), json.dumps(list(rows)))
    return tick._drop(slug, store, ledger, rows, agent)


def _drop(slug: str, store: Any, ledger: Any, rows: dict[str, Any], agent: Any, refund: bool = False) -> str:
    row = rows.get(agent.task, {})
    held = row.get("state") in tick.ACTIVE and row.get("claimed_by") == agent.name
    stranded = held and _stranded(row, agent)
    held = held and (stranded or not tick.awaiting_merge(row))
    merging = _merge_wait(store, slug, row, agent.name) if held and not stranded else None
    held = held and merging is None
    expected = {"claimed_by": agent.name, "claim_generation": row.get("claim_generation", 0)}
    refund = refund and held and store.claims(slug, agent.task) > 0
    generation = store.claim_generation(slug, agent.task)
    if refund and tick._still_held(ledger.task(slug, agent.task), expected):
        store.refund_held_claim(slug, agent.task, agent.name, generation)
    store.release(slug, agent.task, agent.name)
    if store.drop_agent(slug, agent.name) is False:
        return DROP_REFUSED
    handed = _merge_hand_over(slug, store, ledger, rows, agent, merging, expected) if merging else ""
    reopen = held and _reopen_held(slug, store, ledger, rows, agent, expected, stranded)
    _settle_exit(store, agent.name, agent.seat if reopen or expert_lineage.goes_on(store, slug, agent) else "")
    return handed or (f", task {agent.task} reopened" if reopen else "")


def _merge_wait(store: Any, slug: str, row: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The declared wait of holder ``name`` when it waits on the merge of its pr task's own pull request and that pull
    request is not read open and outside the merge queue, else None."""
    if row.get("state") != "pr":
        return None
    # nosemgrep: semgrep-incidents.idle-count-trusts-unended-checked-wait
    held: dict[str, Any] = tick.idle_state.wait(store.redis, slug, name) or {}
    on: dict[str, Any] = held.get("on") or {}
    if on.get("kind") != "merge" or on.get("target") != row.get("pr_url"):
        return None
    return None if _unqueued(row) else held


def _stranded(row: dict[str, Any], agent: Any) -> bool:
    """True for a row awaiting merge whose holder was lost before its swarm ready release finished it, while the
    row's pull request reads open and outside the merge queue."""
    return bool(tick.awaiting_merge(row)) and agent.state != "finished" and _unqueued(row)


def _unqueued(row: dict[str, Any]) -> bool:
    """True when the pull request of pr task ``row`` reads open and outside the merge queue; an unread one is not."""
    url = row.get("pr_url") or ""
    pull = tick.ledger_events.view(url) if url else None
    return pull is not None and pull.state == "OPEN" and not pull.queued


def _reopen_held(
    slug: str, store: Any, ledger: Any, rows: dict[str, Any], agent: Any, expected: dict[str, Any], stranded: bool
) -> bool:
    """Reopen the task of dropped holder ``agent`` and keep its seat; a ``stranded`` task also leaves the merge pass,
    its awaiting cleared and its ready record forgotten."""
    reopen = tick._reopen(slug, ledger, rows, agent.task, expected, {"awaiting": ""} if stranded else None)
    if reopen and stranded:
        import_module("scripts.swarm.ready").forget(store, slug, agent.task)
    if reopen and agent.seat:
        store.keep_seat(slug, agent.task, agent.seat)
    return reopen


def _merge_hand_over(
    slug: str, store: Any, ledger: Any, rows: dict[str, Any], agent: Any, held: dict[str, Any], expected: dict[str, Any]
) -> str:
    """Leaves the pr task of a dropped holder to the merge pass as swarm ready would: awaiting merge under the holder's
    claim, then a ready record naming its pull request and holder once the ledger takes it."""
    ready: Any = import_module("scripts.swarm.ready")
    url = rows[agent.task]["pr_url"]
    live = ledger.update_task(slug, agent.task, {"awaiting": ready.AWAITING}, if_state=("pr",), if_match=expected)
    rows[agent.task].update(live)
    if not ready.awaiting(live):
        return ""
    found = {"url": url, "head": "", "worktree": "", "agent": agent.name, "at": held["at"], "on": held["on"]}
    ready.save(store, slug, agent.task, {**found, "queued_at": held["at"]})
    return f", task {agent.task} left to the merge of {url}"


def _stop_hive(slug: str, store: Any, agent: Any, reason: str, dropped: str) -> str:
    """Sends the execution stop for a retired agent to the hive that recorded its start, naming ``reason``, once the
    store took its drop, and returns the drop's action text ``dropped``."""
    from scripts.hub.reconciler import stop_dropped

    if dropped != DROP_REFUSED:
        stop_dropped(store, slug, agent, reason)
    return dropped


def _retire_or_stop(slug: str, runtime: Any, agent: Any, reason: str, store: Any) -> bool:
    """True once the runtime retires the agent or its hive stop is accepted for delivery."""
    from scripts.hive import execution_stop
    from scripts.hub.reconciler import stop_admitted

    if runtime.retire(agent, homes=tick.reaper.scratch_homes(slug, agent.task)):
        return True
    return stop_admitted(slug, agent, reason, store=store) in {execution_stop.SENT, execution_stop.PENDING}


def _settle_exit(store: Any, name: str, seat: str) -> None:
    from scripts.tick.adapters.calls import SpawnStoreCalls

    if isinstance(store, SpawnStoreCalls):
        store.settle_exit(name, seat, "stopped")
    else:
        tick.exits.settle(tick.InboxStore(store.redis), name, seat, "stopped")


def _still_held(row: dict[str, Any] | None, expected: dict[str, Any]) -> bool:
    row = row or {}
    return (
        row.get("state") in tick.ACTIVE
        and row.get("claimed_by") == expected["claimed_by"]
        and row.get("claim_generation", 0) == expected["claim_generation"]
    )


def _follow(slug: str, store: Any, runtime: Any, agent: Any, pid: int | None) -> tuple[Any, list[str]]:
    if pid is None:
        return agent, []
    if (rebound := tick._rebind(slug, store, runtime, agent, pid)) is None:
        return None, [f"held {agent.name} until one pane holds its resumed process {pid}"]
    return rebound, [f"rebound {agent.name} to its resumed process {pid} in pane {rebound.pane_id}"]


def _rebind(slug: str, store: Any, runtime: Any, agent: Any, pid: int) -> Any:
    found: Any = (runtime.conversations() or {}).items()  # pyright: ignore[reportUnknownVariableType]
    panes = [p for p, c in found if c and c == agent.conversation_id and "/" not in p]
    if len(panes) != 1:
        return None
    validation = {**agent.profile_decision.get("validation", {}), "pid": pid}
    rebound = replace(agent, pane_id=panes[0], profile_decision={**agent.profile_decision, "validation": validation})
    store.put_agent(slug, rebound)
    return rebound


def _ended(agent: Any, rows: dict[str, Any]) -> bool:
    task = rows.get(agent.task, {})
    ended = agent.lane != tick.MASTER and (
        task.get("done")
        or task.get("state") in {"done", "blocked", "handoff"}
        or (task.get("awaiting") == "verify" and not task.get("claimed_by"))
        or (not _current_owner(agent, task) and _on_hive(agent))
    )
    return agent.state == "finished" or bool(ended)


def _current_owner(agent: Any, row: dict[str, Any]) -> bool:
    return not claim_lost.lost(agent.name, row, _on_hive(agent))


def _on_hive(agent: Any) -> bool:
    """True for an agent another hive runs, whose emptied claim the tick never restores."""
    from scripts.swarm.commands import hive_id

    return (
        agent.runtime_backend != "local"
        or bool(tick.reports.host(agent))
        or (bool(agent.hive) and agent.hive != hive_id())
    )


def _reopen(
    slug: str,
    ledger: Any,
    rows: dict[str, Any],
    task_id: str,
    expected: dict[str, Any] | None = None,
    cleared: dict[str, Any] | None = None,
) -> bool:
    guard = {"if_match": expected} if expected is not None else {}
    fields = {"state": "open", "claimed_by": "", **(cleared or {})}
    live = ledger.update_task(slug, task_id, fields, if_state=tick.ACTIVE, **guard)
    rows[task_id].update(live)
    return live["state"] == "open"


tick: Any = import_module("scripts.swarm.tick")
