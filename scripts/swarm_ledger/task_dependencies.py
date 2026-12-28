from typing import Any

from scripts.swarm_ledger import ledger_kinds, ports

LANDS = ("code", "ci", "ops", "tune")


def ready(task: dict[str, Any], rows: dict[str, Any], slug: str = "") -> bool:
    dependencies = task.get("depends_on") or []
    measured = [dep for dep in dependencies if measures(task, rows.get(dep, {}))]
    finish = (task.get("parked_on") or []) + (dependencies if task.get("pr_url") else measured)
    if refuted(task, rows) or any(rows.get(dep, {}).get("state") != "done" for dep in finish):
        return False
    return all(stackable(rows.get(dep, {}), task, slug) for dep in dependencies)


def refuted(task: dict[str, Any], rows: dict[str, Any]) -> list[str]:
    """The dependencies done as refuted of a task that would land a change."""
    if ledger_kinds.kind(task) not in LANDS:
        return []
    named = [dep for dep in task.get("depends_on") or [] if rows.get(dep, {}).get("state") == "done"]
    return [dep for dep in named if ledger_kinds.refuted(rows[dep])]


def measures(task: dict, dependency: dict) -> bool:
    return task.get("kind") == "tune" and not ledger_kinds.read_only(dependency)


def stackable(dependency: dict[str, Any], task: dict[str, Any], slug: str = "") -> bool:
    return dependency.get("state") == "done" or (
        dependency.get("state") in ("claimed", "pr")
        and ports.swarm().dependency_branches.published(dependency, task, slug)
    )


def held(task: dict[str, Any], op: dict[str, Any], tasks: list[dict[str, Any]], slug: str = "") -> bool:
    fields = op["fields"]
    claiming = (
        op["by"] == "swarm"
        and task.get("state", "open") == "open"
        and fields.get("state") in ("claimed", "pr")
        and bool(fields.get("claimed_by"))
    )
    return claiming and not ready(task, {row["id"]: row for row in tasks}, slug)
