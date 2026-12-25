import os
import shutil
import subprocess
import time
from collections.abc import Callable
from functools import partial
from typing import Any

from scripts.swarm import commands, lifecycle, quota_refresh
from scripts.swarm.status import status_report
from scripts.swarm.store import RedisStore
from scripts.swarm_ledger import ledger_workspace


def run(argv: list[str], env: dict) -> str:
    exe = shutil.which("agentihooks")
    if not exe:
        return "agentihooks is not on PATH"
    try:
        timeout = 120 if argv[0] == "quota" else 60
        done = subprocess.run([exe, *argv], capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return "" if done.returncode == 0 else (done.stderr or done.stdout).strip() or "swarm command failed"


def execute(store: RedisStore, slug: str, row: dict) -> str:
    command, argv = row["command"], row["argv"]
    env = {
        **os.environ,
        "AGENTIHOOKS_AGENT_NAME": "operator",
        "AGENTIHOOKS_SWARM": "",
        "AGENTIHOOKS_CONTROL_SOURCE": "page",
    }
    if command == "quota":
        from scripts import agents_quota

        error = agents_quota.refresh_page_quota(lambda: run(["quota", "--refresh", "--json"], env))
        return error or _stored(partial(quota_refresh.store_page, store, slug, time.time()))
    if command == "swarm" and argv[0] == "terminate":
        if not any(agent.name == argv[1] for agent in store.agents(slug)):
            return "agent is not in this swarm"
        target = ["terminate-agent", argv[1], "--type", "any", "--now"]
        return run([*target, "--dry-run"], env) or run(target, env)
    if command == lifecycle.COMMAND:
        return lifecycle.execute(store, slug, row, lambda argv: run(argv, env))
    if command not in {"swarm", "doctor"}:
        return "unknown control command"
    return run([command, slug, *argv], env)


def consume(store: RedisStore, slug: str) -> list[str]:
    """Run the queue inside a controller pass, which answers a quota request nobody took without probing an account."""

    def run_row(row: dict[str, Any]) -> str:
        if row["command"] != quota_refresh.COMMAND:
            return execute(store, slug, row)
        return _stored(partial(quota_refresh.store_decided_page, store, slug))

    return commands.consume(store, slug, commands.hive_id(), run_row)


def _stored(store_answer: Callable[[], None]) -> str:
    try:
        store_answer()
    except Exception as exc:
        return f"the quota answer was not stored: {exc}"
    return ""


def publish(
    store: RedisStore,
    slug: str,
    ledger: dict[str, Any],
    view: Callable[[str], Any] | None = None,
    found: list[dict[str, Any]] | None = None,
) -> None:
    """Mirror the ledger workspace and publish the status report, reusing the pass's ``found`` health findings."""
    ledger_workspace.mirror(store, slug, ledger)
    report = status_report(store, slug, ledger, None, view, found, commands.TRANSFERS_PUBLISHED)
    commands.publish(store, slug, report, ledger_workspace.published(store, slug, ledger))
