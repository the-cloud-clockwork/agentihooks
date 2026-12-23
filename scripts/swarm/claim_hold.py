"""The one answer to why an open task may not be claimed.

The operator kept four holds on 14 December: an unfinished dependency, asked here, and the lane cap, the hive room and
the file overlap order, which act where a seat is given. Three more follow a later order of his: a focus he wrote or
that carries his words, since 22 December when his doc became the list of work, and the receipt a fix waits for and the
restriction on new features, both item 13 of that doc. A phase out of scope keeps its tasks unclaimed.
"""

from typing import Any

from scripts.swarm import change_class, freeze, fresh_proof, thin_task
from scripts.swarm_ledger import task_dependencies

FOCUS = "a focus elsewhere holds it"
SCOPE = "its phase {} is out of scope"
LANE = "eng"
THIN_LANES = ("eng", "ci")
THIN = "it waits for its enhancement plan task {}"
SETTLED = "its enhancement target {} is done"


def hold(
    task: dict[str, Any], rows: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix: str, slug: str = ""
) -> str:
    return (
        fresh_proof.reason(task)
        or scoped(task, doc)
        or focused(task, doc, graph, fix)
        or waits(task, rows, slug)
        or change_class.reason(task, doc)
    )


def holds(
    task: dict[str, Any],
    rows: dict[str, Any],
    doc: dict[str, Any],
    graph: dict[str, Any],
    fix: str,
    admitted_queue: Any = freeze.UNCACHED,
    slug: str = "",
) -> bool:
    """Whether ``hold`` names a reason, over a focus queue the caller already read."""
    return (
        bool(fresh_proof.reason(task) or scoped(task, doc))
        or freeze.claim_gate(task, doc, graph, fix, admitted_queue)
        or bool(waits(task, rows, slug) or change_class.reason(task, doc))
    )


def scoped(task: dict[str, Any], doc: dict[str, Any]) -> str:
    phases: list[dict[str, Any]] = doc.get("phases") or []
    phase = next((row for row in phases if row["id"] == task.get("phase")), None)
    return SCOPE.format(phase.get("title") or phase["id"]) if phase and phase.get("out_of_scope") else ""


def focused(task: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix: str) -> str:
    return FOCUS if freeze.claim_gate(task, doc, graph, fix) else ""


def thin(task: dict[str, Any]) -> str:
    """Why the thin check holds an eng or ci task back: it needs enhancement until its plan task closes and marks it
    planned, even once the planner has given it a plan slice, unless it carries a pull request link of earlier work."""
    if task.get("enhancement") != "needed" or task.get("pr_url") or task.get("lane", LANE) not in THIN_LANES:
        return ""
    return THIN.format(thin_task.ENHANCE.format(task["id"]))


def grading(task: dict[str, Any]) -> list[str]:
    eligible = task.get("lane", LANE) in THIN_LANES and not task.get("out_of_scope") and not task.get("done")
    if not eligible or task.get("state", "open") != "open" or task.get("branch") or task.get("pr_url"):
        return []
    return thin_task.thin({"description": "", **task})  # pragma: no mutate


def settled(task: dict[str, Any], rows: dict[str, Any]) -> str:
    target = task.get("enhances")
    if not target:
        return ""
    row = rows.get(target, {})
    if not (
        task.get("out_of_scope")
        or row.get("out_of_scope")
        or row.get("done")
        or row.get("state") == "done"
        or row.get("enhancement") in ("planned", "skipped")
    ):
        return ""
    return SETTLED.format(target)


def urgent(
    task: dict[str, Any], rows: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix: str, slug: str = ""
) -> str:
    return scoped(task, doc) or focused(task, doc, graph, fix) or waits(task, rows, slug)


def waits(task: dict[str, Any], rows: dict[str, Any], slug: str = "") -> str:
    if task_dependencies.ready(task, rows, slug):
        return ""
    named = dict.fromkeys((task.get("parked_on") or []) + (task.get("depends_on") or []))
    open_ = [dep for dep in named if rows.get(dep, {}).get("state") != "done"]
    return f"it waits on task {open_[0]}" if len(open_) == 1 else f"it waits on tasks {', '.join(open_)}"
