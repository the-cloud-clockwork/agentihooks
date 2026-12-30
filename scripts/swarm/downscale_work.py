from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from scripts.handoff import envelope, transfers
from scripts.hive import reports
from scripts.swarm import master_retire, snapshot
from scripts.swarm.naming import plain
from scripts.swarm.store import AgentRecord, RedisStore

REASON = "forced downscale"


def local(store: RedisStore, slug: str, agent: AgentRecord) -> dict[str, Any]:
    request = master_retire.request(store, slug, agent)
    names = [agent.name, *([request["branch"]] if request.get("branch") else [])]
    try:
        trees = cast(Any, snapshot).worktrees(store.config(slug).repo, names)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    root = next((trees.get(name) for name in names if trees.get(name)), "")
    if not root:
        return no_source(store, slug, agent, names)
    if not Path(root).is_dir():
        return {}
    branch = next(plain(name) for name in names if trees.get(name) == root)
    kept = {"worktree": root, "branch": branch, "head": "unknown", "pushed": False}
    try:
        head = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return kept
    if head.returncode == 0:
        kept["head"] = head.stdout.strip()
    return kept


def no_source(store: RedisStore, slug: str, agent: AgentRecord, names: list[str]) -> dict[str, Any]:
    from scripts.swarm_ledger.ledger_workspace import folder

    try:
        scan = subprocess.run(
            ["git", "-C", store.config(slug).repo, "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    branches = {
        line.removeprefix("branch refs/heads/")
        for line in scan.stdout.splitlines()
        if line.startswith("branch refs/heads/")
    }
    if scan.returncode or not scan.stdout.startswith("worktree ") or branches.intersection(map(plain, names)):
        return {}
    workspace = folder(slug, agent.task)
    return {
        "source": "none",
        "scan": "complete",
        "worktree": "none",
        "head": "none",
        "branch": "none",
        "workspace": str(workspace) if workspace.is_dir() else "none",
    }


def remote(store: RedisStore, slug: str, agent: AgentRecord, host: str, at: int) -> dict[str, Any]:
    report = reports.Reports(store.redis).read(host) or {}
    if not 0 <= at - report.get("observed_at", 0) <= 60_000:
        return {}
    row = report.get("executions", {}).get(agent.execution_id) or report.get("admitted", {}).get(agent.execution_id, {})
    if (row.get("slug"), row.get("name"), row.get("generation")) != (slug, agent.name, agent.generation):
        return {}
    kept = row.get("work", {})
    return {**kept, "host": host} if kept.get("worktree") else {}


def reported(redis: Any, slug: str, agent: AgentRecord) -> dict[str, Any]:
    store = RedisStore(redis)
    if master_retire.request(store, slug, agent).get("reason") != REASON:
        return {}
    kept = local(store, slug, agent)
    return {"work": kept, "slug": slug, "name": agent.name} if kept else {}


def save(store: RedisStore, slug: str, agent: AgentRecord, row: dict[str, Any], kept: dict[str, Any], at: int) -> None:
    identity = {"started_at": agent.started_at, "execution_id": agent.execution_id, "generation": agent.generation}
    previous: dict[str, Any] = cast(Any, store).handoff_envelope(slug, agent.task) or {}
    existing = cast(Any, store).handoff(slug, agent.task)
    marker = previous.get("recovery", {})
    if existing and previous.get("agent") == agent.name and all(marker.get(k) == v for k, v in identity.items()):
        record_transfer(store, slug, agent, existing, at)
        return
    text = recovery_text(slug, agent, kept)
    request = master_retire.request(store, slug, agent)
    try:
        written = int(datetime.fromisoformat(previous.get("time", "")).timestamp() * 1000)
    except ValueError:
        written = 0
    if (
        existing
        and previous.get("agent") == agent.name
        and previous.get("task") == agent.task
        and written >= max(agent.started_at, request.get("at", at))
    ):
        text = existing
    elif agent.lane == "expert":
        from scripts.swarm import expert_lineage, expert_seat

        lineage = expert_lineage.get(store, slug, agent.task)
        text = cast(Any, expert_seat)._recovery(slug, store, lineage, agent.name)
    built: dict[str, Any] = cast(Any, envelope).build(
        store, slug, agent, "operator", [row] if row.get("id") else None, at
    )
    built.update({key: kept[key] for key in ("worktree", "branch") if kept.get(key)})
    if kept.get("host") or kept.get("source") == "none":
        built.update(remote_branch="unknown", remote_head="unknown", continue_from="unknown")
    built["recovery"] = {
        "kind": REASON,
        "claim_generation": store.claim_generation(slug, agent.task),
        **kept,
        **identity,
    }
    cast(Any, store).put_handoff(slug, agent.task, text, seat=agent.seat, envelope=built)
    record_transfer(store, slug, agent, text, at)


def record_transfer(store: RedisStore, slug: str, agent: AgentRecord, text: str, at: int) -> None:
    previous: dict[str, Any] = cast(Any, transfers).latest_for_seat(store, slug, agent.task, agent.seat) or {}
    request = master_retire.request(store, slug, agent)
    if (
        previous.get("predecessor") != agent.name
        or previous.get("handoff") != text
        or previous.get("at", 0) < request.get("at", at)
    ):
        cast(Any, transfers).record(store, slug, agent, "operator", text, at)


def recovery_text(slug: str, agent: AgentRecord, kept: dict[str, Any]) -> str:
    observed = (
        "a complete source scan found no assigned worktree; the task workspace is retained if present"
        if kept.get("source") == "none"
        else f"runtime kept the worktree and recorded commit {kept.get('head', 'unknown')}"
    )
    return (
        "# Handoff v2\n## Intent\nContinue the assigned task after forced downscale.\n"
        f"## Done\n- Observed: {observed}.\n"
        "## Stopped at\nThe runtime wrote this recovery handoff after the twenty five minute departure deadline. "
        "Uncommitted work and pending promises are unknown; inspect the retained worktree and task proof.\n"
        "## Decisions and promises\nKeep all retained changes until inspected because the agent did not hand over.\n"
        "## Next\nInspect the retained work and task proof; complete when its state is reconciled.\n"
        f"## Read first\n- ledger:{slug}/tasks/{agent.task} - What work remains assigned?\n"
        "<!-- handoff complete -->"
    )
