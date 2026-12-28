"""Plans and slices: the ledger resources a phase and a task name as their parents."""

import re
from typing import Any

from scripts.swarm_ledger.op_context import OpContext

OPS = ("plan_add", "slice_add")
PLAN_RE = re.compile(r"^[A-Za-z][\w-]{0,63}$")
ANCHOR_RE = re.compile(r"^[\w.-]{1,64}$")
ADDRESS_RE = re.compile(r"^(?:ledgers/(?P<ledger>[^/\s]+)/)?(?P<kind>[^/\s]+)/(?P<id>[^/\s]+)$")
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
URL_RE = re.compile(r"^https?://[^\s]+$")
SOURCE_KEYS = {"harness", "session", "path", "sha256"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
LINKS = ("artifact", "url")
NOUNS = {"plans": "plan", "phases": "phase", "slices": "slice"}
PARENTS = (("phases", "plan"), ("tasks", "slice"))


def check(op: dict) -> None:
    if not isinstance(op.get("by"), str) or not AUTHOR_RE.fullmatch(op["by"]):
        raise ValueError(f"{op['op']} needs by, an agent name or operator")
    if op["op"] == "slice_add":
        if set(op) - {"op", "id", "by", "phase", "anchor"}:
            raise ValueError("slice_add takes only phase anchor")
        anchor = op.get("anchor")
        if not isinstance(op.get("phase"), str) or not isinstance(anchor, str) or not ANCHOR_RE.fullmatch(anchor):
            raise ValueError("slice_add needs phase and an anchor")
        return
    if set(op) - {"op", "id", "by", "plan", "title", "source", *LINKS}:
        raise ValueError("plan_add takes only plan title artifact url source")
    if not isinstance(op.get("plan"), str) or not PLAN_RE.fullmatch(op["plan"]):
        raise ValueError("plan_add needs plan, an id of letters, digits, _ and -")
    if not isinstance(op.get("title"), str) or not op["title"].strip():
        raise ValueError("plan_add needs a title")
    check_links(op)
    check_source(op)


def check_links(fields: dict) -> None:
    for key in LINKS:
        value = fields.get(key, "")
        if not isinstance(value, str) or value and not URL_RE.fullmatch(value):
            raise ValueError(f"{key} must be an http or https link")


def check_source(op: dict[str, object]) -> None:
    if "source" not in op:
        return
    source: object = op["source"]
    if (
        not isinstance(source, dict)
        or set(source) != SOURCE_KEYS
        or not all(isinstance(value, str) and value for value in source.values())
    ):
        raise ValueError("source needs harness, session, path and sha256, each a non-empty string")
    if not SHA256_RE.fullmatch(source["sha256"]):
        raise ValueError("source.sha256 must be 64 lowercase hex characters")


def validate(doc: dict) -> None:
    for name in ("plans", "slices"):
        items = doc.get(name, [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError(f"{name} must be a list of objects")
        ids = [item.get("id") for item in items]
        if not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError(f"every {name} item needs a unique id")
    for plan in doc.get("plans", []):
        check_links(plan)
    for name, field in PARENTS:
        for item in doc.get(name, []):
            if not isinstance(item.get(field, ""), str):
                raise ValueError(f"{name}/{item['id']}/{field} must be str")
    refusals = [
        *(slice_refusal(doc, row) for row in doc.get("slices", [])),
        *(phase_refusal(doc, row) for row in doc.get("phases", [])),
        *(task_refusal(doc, row) for row in doc.get("tasks", [])),
    ]
    for refusal in filter(None, refusals):
        raise ValueError(refusal)


def find(doc: dict, address: str) -> dict:
    kind, item = address.split("/")
    return next(row for row in doc[kind] if row.get("id") == item)


def parent_refusal(doc: dict, owner: str, address: object, kind: str) -> str:
    match = ADDRESS_RE.fullmatch(address) if isinstance(address, str) else None
    if match and match["ledger"]:
        where = f"{owner} names {address} on ledger {match['ledger']}"
        return f"{where}: a parent lives on the same ledger, named as {kind}/<id>"
    if match is None or match["kind"] != kind:
        return f"{owner} needs a {NOUNS[kind]} as its parent, not {address}"
    if not any(row.get("id") == match["id"] for row in doc.get(kind, [])):
        return f"{owner} names an unknown {NOUNS[kind]} {address}"
    return ""


def slice_refusal(doc: dict, row: dict) -> str:
    return parent_refusal(doc, f"slice {row.get('anchor')}", row.get("phase"), "phases")


def phase_refusal(doc: dict, phase: dict) -> str:
    address = phase.get("plan")
    if not address:
        return ""
    owner = f"phase {phase['id']}"
    if refusal := parent_refusal(doc, owner, address, "plans"):
        return refusal
    prefix = f"{address.split('/')[1]}."
    if stale := [
        row["id"]
        for row in doc.get("slices", [])
        if row.get("phase") == f"phases/{phase['id']}" and not row["id"].startswith(prefix)
    ]:
        return f"{owner} holds slices of another plan: {', '.join(stale)}"
    plan = find(doc, address)
    links = [plan[key] for key in LINKS if plan.get(key)]
    legacy = (("plan_url", phase.get("plan_url")), ("plan_ref", (phase.get("plan_ref") or {}).get("artifact")))
    for key, link in legacy:
        if link and links and link not in links:
            return f"{owner} {key} {link} is not a link of {address}"
    return ""


def stale_refusal(phase: dict, fields: dict) -> str:
    moving = phase.get("plan") and fields.get("plan", phase["plan"]) != phase["plan"]
    if not moving or "plan_ref" in fields or not (phase.get("plan_ref") or phase.get("plan_url")):
        return ""
    return (
        f"phase {phase['id']} moves to {fields['plan']} without a new plan_ref: "
        "publish the plan for the phase to move it"
    )


def check_move(phase: dict, fields: dict) -> None:
    if refusal := stale_refusal(phase, fields):
        raise ValueError(refusal)


def atomic(ops: list[dict]) -> bool:
    return any(op["op"] == "plan_add" for op in ops)


def task_refusal(doc: dict, task: dict) -> str:
    address = task.get("slice")
    if not address:
        return ""
    owner = f"task {task['id']}"
    if refusal := parent_refusal(doc, owner, address, "slices"):
        return refusal
    row = find(doc, address)
    if row.get("phase") != f"phases/{task.get('phase')}":
        return (
            f"{owner} is in phase {task.get('phase') or 'none'} but its slice {address} belongs to {row.get('phase')}"
        )
    if task.get("plan_slice") and task["plan_slice"] != row.get("anchor"):
        return f"{owner} plan_slice {task['plan_slice']} differs from its slice anchor {row.get('anchor')}"
    if task.get("plan_lines") and row.get("lines") and task["plan_lines"] != row["lines"]:
        return f"{owner} plan_lines {task['plan_lines']} differ from its slice lines {row['lines']}"
    return ""


def with_plan_slice(doc: dict, fields: dict) -> dict:
    if fields.get("plan_slice") == "none":
        return {
            **{key: value for key, value in fields.items() if key not in ("plan_slice", "slice")},
            "follow_up": True,
        }
    row = next((s for s in doc.get("slices", []) if f"slices/{s.get('id')}" == fields.get("slice")), {})
    if not row.get("lines") or "plan_slice" in fields:
        return fields
    return {**fields, "plan_slice": row["anchor"]}


def with_slice(doc: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    phases: list[dict[str, Any]] = doc.get("phases", [])
    slices: list[dict[str, Any]] = doc.get("slices", [])
    phase = next((p for p in phases if p.get("id") == fields.get("phase")), {})
    if "slice" in fields or not fields.get("plan_slice") or not phase.get("plan"):
        return fields
    if names_other_plan(doc, phase["plan"], fields.get("plan_url", "")):
        return fields
    named = slice_id(phase["plan"].split("/")[1], fields["plan_slice"])
    if not any(row.get("id") == named for row in slices):
        return fields
    return {**fields, "slice": f"slices/{named}"}


def names_other_plan(doc: dict[str, Any], phase_plan: str, link: str) -> bool:
    """True when the link names published plans and the phase's plan is not one of them: two publishes can share an
    issue."""
    plans: list[dict[str, Any]] = doc.get("plans", [])
    named = {f"plans/{row['id']}" for row in plans if link and link in [row.get(key) for key in LINKS]}
    return bool(named) and phase_plan not in named


def plan_id(file_id: str) -> str:
    return f"plan-{file_id[:12]}"


def slice_id(plan: str, anchor: str) -> str:
    return f"{plan}.{anchor}"


def moved(doc: dict, phase: dict) -> dict:
    address = f"phases/{phase['id']}"
    plan = next((row for row in doc["plans"] if f"plans/{row['id']}" == phase.get("plan")), None)
    held = {f"slices/{row['id']}": row["anchor"] for row in doc["slices"] if row.get("phase") == address}
    if plan is None or all(name.startswith(f"slices/{plan['id']}.") for name in held):
        return {}
    from scripts.swarm_ledger import plan_ranges

    fresh = {
        anchor: {
            "id": slice_id(plan["id"], anchor),
            "phase": address,
            "anchor": anchor,
            "lines": slice_lines(doc, phase, plan, anchor),
        }
        for anchor in plan_ranges.anchors(doc, phase)
    }
    slices = [row for row in doc["slices"] if row.get("phase") != address] + list(fresh.values())
    return {"slices": slices, "tasks": [_follow(task, held, fresh) for task in doc["tasks"]]}


def _follow(task: dict, held: dict, fresh: dict) -> dict:
    if task.get("slice") not in held:
        return task
    row = fresh.get(held[task["slice"]])
    if row is None:
        return {key: value for key, value in task.items() if key not in ("slice", "plan_slice", "plan_lines")}
    return {**task, "slice": f"slices/{row['id']}", "plan_lines": row["lines"]}


def settle(doc: dict, view: dict, by: str, ctx: OpContext) -> None:
    before = {task["id"]: task.get("slice") for task in doc["tasks"]}
    doc.update(view)
    for task in view.get("tasks", []):
        if task.get("slice") != before[task["id"]]:
            kind = "slice changed" if task.get("slice") else "slice cleared"
            ctx.record(by, kind, f"tasks/{task['id']}")


def drop_unused(doc: dict, address: object, ctx: OpContext) -> None:
    added = [event for event in ctx.events if event["kind"] == "added" and event["target"] == address]
    if not added or any(phase.get("plan") == address for phase in doc["phases"]):
        return
    doc["plans"] = [row for row in doc["plans"] if f"plans/{row['id']}" != address]
    ctx.events[:] = [event for event in ctx.events if event not in added]


def drop_refused(doc: dict, ops: list[dict], rejected: list[str], ctx: OpContext) -> None:
    for op in ops:
        if op["op"] in ("phase_add", "phase_update") and op["id"] in rejected:
            drop_unused(doc, op.get("fields", op).get("plan"), ctx)


def resliced(before: list[dict], after: list[dict]) -> dict:
    held = {task["id"]: task.get("slice") for task in before if task.get("slice")}
    changed = [task for task in after if task["id"] in held and task.get("slice") != held[task["id"]]]
    return {
        "changed": [task["id"] for task in changed if task.get("slice")],
        "cleared": [task["id"] for task in changed if not task.get("slice")],
    }


def apply(doc: dict, op: dict, ctx: OpContext) -> bool:
    if op["op"] == "plan_add":
        refusal = add_plan(doc, op, ctx)
    else:
        refusal = add_slice(doc, op, ctx)
    if refusal:
        ctx.refused.append(refusal)
    return not refusal


def add_plan(doc: dict, op: dict, ctx: OpContext) -> str:
    plans = doc.setdefault("plans", [])
    plan = {
        "id": op["plan"],
        "title": op["title"].strip(),
        **{key: op.get(key, "") for key in LINKS},
        **({"source": op["source"]} if "source" in op else {}),
    }
    if existing := next((row for row in plans if row["id"] == plan["id"]), None):
        return "" if existing == plan else f"plan {plan['id']} already exists"
    from scripts.plans import retention

    if plan.get("artifact") and plans:
        try:
            text = retention.stored(doc, plan)
        except (ValueError, OSError) as exc:
            return f"plan {plan['id']} cannot be read: {exc}"
        if refusal := retention.revision_refusal(doc, text, plan["title"], [], op["by"]):
            return refusal
    plans.append(plan)
    ctx.record(op["by"], "added", f"plans/{plan['id']}", text=plan["title"])
    return ""


def add_slice(doc: dict, op: dict, ctx: OpContext) -> str:
    if refusal := parent_refusal(doc, f"slice {op['anchor']}", op["phase"], "phases"):
        return refusal
    phase = find(doc, op["phase"])
    if not phase.get("plan"):
        return f"phase {phase['id']} has no plan: link it to a plan before adding a slice"
    plan = find(doc, phase["plan"])
    slices = doc.setdefault("slices", [])
    row = {"id": slice_id(plan["id"], op["anchor"]), "phase": op["phase"], "anchor": op["anchor"]}
    if existing := next((item for item in slices if item["id"] == row["id"]), None):
        return "" if existing["phase"] == row["phase"] else f"slice {row['id']} already belongs to {existing['phase']}"
    try:
        row["lines"] = slice_lines(doc, phase, plan, op["anchor"])
    except ValueError as exc:
        return str(exc)
    slices.append(row)
    ctx.record(op["by"], "added", f"slices/{row['id']}", text=op["anchor"])
    return ""


def slice_lines(doc: dict, phase: dict, plan: dict, anchor: str) -> str:
    if not (phase.get("plan_ref") or plan.get("artifact")):
        return ""
    from scripts.swarm_ledger import plan_ranges

    return plan_ranges.task_slice(doc, phase, anchor, plan["artifact"])
