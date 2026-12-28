import os
import time
from pathlib import Path
from typing import Any

from hooks import state_file


def queued(payload: dict[str, Any]) -> None:
    if os.environ.get("AGENTIHOOKS_SWARM") and os.environ.get("AGENTIHOOKS_AGENT_NAME"):
        state_file.update(
            "hive-join-pending", payload.get("session_id", ""), 60, lambda state: state.update(active=True)
        )


def finished(payload: dict[str, Any]) -> None:
    state_file.drop("hive-join-pending", payload.get("session_id", ""))


def run(payload: dict[str, Any], event: str, started_ms: int | None = None) -> None:
    slug = os.environ.get("AGENTIHOOKS_SWARM")
    name = os.environ.get("AGENTIHOOKS_AGENT_NAME")
    if not (slug and name):
        return
    from hooks.targets import current_target
    from scripts.hive import join_checks, join_report
    from scripts.profiles.binding import HOMES
    from scripts.swarm.commands import hive_id
    from scripts.swarm.store import connect

    session = payload.get("session_id", "")
    if event == "tool" and state_file.read("hive-join-pending", session, 60):
        return
    at = int(time.time() * 1000) if started_ms is None else started_ms
    if event == "end":
        ending = {"reason": payload.get("reason", "unknown"), "status": payload.get("exit_status", "ended"), "at": at}
        state_file.update("hive-join-end", session, 120, lambda state: state.update(ending))
    hive = os.environ.get("AGENTIHOOKS_HIVE_ID") or hive_id()
    store = connect()
    agent = next((a for a in store.agents_named(slug, [name]) if join_report.host(a) == hive), None)
    if event == "end":
        executions = {r["execution_id"] for r in join_report.listing(store.redis, hive) if r["session_id"] == session}
        if agent and agent.execution_id:
            executions.add(agent.execution_id)
        for execution in executions:
            join_report.end(
                store.redis,
                hive,
                execution,
                session,
                payload.get("reason", "unknown"),
                payload.get("exit_status", "ended"),
                at,
            )
        return
    if agent is None:
        return
    current = join_report.read(store.redis, agent)
    if event == "tool" and current:
        join_report.retry_ledger(store.redis, agent, session, at)
        return
    if current.get("session_id") == session or current.get("started_at", 0) > at:
        return
    transcript = payload.get("transcript_path")
    harness = agent.harness or current_target()
    context = {
        "home": os.environ.get(HOMES.get(harness, ""), ""),
        "profile": agent.profile or os.environ.get("AGENTIHOOKS_PROFILE", ""),
        "harness": harness,
        "pane": os.environ.get("HERDR_PANE_ID", agent.pane_id),
        "transcript_dir": str(Path(transcript).parent) if transcript else "",
        "headed": join_checks.headed(store.redis, hive),
    }
    report = {"agent": name, "slug": slug, "execution_id": agent.execution_id, "started_at": at, "context": context}
    checks = join_checks.startup(store.redis, report)
    join_report.start(store.redis, slug, agent, session, checks, context, at)
    if ended := state_file.read("hive-join-end", session, 120):
        join_report.end(store.redis, hive, agent.execution_id, session, ended["reason"], ended["status"], ended["at"])
