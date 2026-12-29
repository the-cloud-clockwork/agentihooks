import re

from scripts.swarm_ledger import ledger_plans, ledger_swarm_lane
from scripts.swarm_ledger.op_context import OpContext

OPS = ("phase_add", "phase_update", "phase_append")
FIELDS = ("title", "description", "depends_on", "release", "plan_url", "plan_ref", "plan", "swarm_lane")
STORED = (*FIELDS, "not_duplicate")
DROPPED = "planning"
URL_RE = re.compile(r"^https?://[^\s]+$")
ID_RE = re.compile(r"^[A-Za-z][\w.-]{0,63}$")
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
ITEM_RE = re.compile(r"^phases/[A-Za-z][\w.-]{0,63}$")


def check_fields(fields: dict) -> None:
    from scripts.swarm_ledger import plan_ranges

    if "plan_ref" in fields:
        plan_ranges.check_ref(fields["plan_ref"])
    ledger_swarm_lane.check_fields(fields)
    for key in ("title", "description", "plan"):
        if key in fields and not isinstance(fields[key], str):
            raise ValueError(f"{key} must be a string")
    if "depends_on" in fields and (
        not isinstance(fields["depends_on"], list)
        or not all(isinstance(value, str) and value for value in fields["depends_on"])
    ):
        raise ValueError("depends_on must be a list of nonempty phase ids")
    if "release" in fields and type(fields["release"]) is not bool:
        raise ValueError("release must be a boolean")
    if "plan_url" in fields and not (isinstance(fields["plan_url"], str) and URL_RE.match(fields["plan_url"])):
        raise ValueError("plan_url must be an http or https link")


def validate(phases: list[dict]) -> None:
    graph = {phase["id"]: phase.get("depends_on", []) for phase in phases}
    for phase in phases:
        check_fields(phase)
        unknown = [value for value in phase.get("depends_on", []) if value not in graph]
        if unknown:
            raise ValueError(f"phase {phase['id']} depends on unknown phases: {', '.join(unknown)}")
    visited = set()
    for phase in graph:
        _visit(phase, graph, [], visited)


def _visit(phase: str, graph: dict, chain: list[str], visited: set) -> None:
    if phase in chain:
        raise ValueError(f"phase dependency cycle: {' -> '.join(chain[chain.index(phase) :] + [phase])}")
    if phase in visited:
        return
    for dependency in graph[phase]:
        _visit(dependency, graph, [*chain, phase], visited)
    visited.add(phase)


def check(op: dict) -> None:
    """Refuse a malformed phase op; ``planning`` passes and is dropped, because an older client still sends it."""
    by = op.get("by")
    if not isinstance(by, str) or not AUTHOR_RE.fullmatch(by):
        raise ValueError("phase ops need by, an agent name or operator")
    if op["op"] == "phase_append":
        return check_append(op)
    if op["op"] == "phase_add":
        if not isinstance(op.get("phase"), str) or not ID_RE.fullmatch(op["phase"]):
            raise ValueError("phase_add needs a phase id")
        if not isinstance(op.get("title"), str) or not op["title"].strip():
            raise ValueError("phase_add needs a title")
        check_reason(op)
        fields = {k: v for k, v in op.items() if k not in ("op", "id", "by", "phase", "not_duplicate")}
    else:
        if not ITEM_RE.fullmatch(str(op.get("item"))):
            raise ValueError("phase ops need item phases/<id>")
        fields = op.get("fields")
    if not isinstance(fields, dict) or not fields or set(fields) - {*FIELDS, DROPPED}:
        raise ValueError(f"phase fields may set only {FIELDS}")
    check_fields(fields)


def check_reason(op: dict) -> None:
    if "not_duplicate" in op and not (isinstance(op["not_duplicate"], str) and op["not_duplicate"].strip()):
        raise ValueError("not_duplicate must say in plain words why the phase differs from the one it resembles")


def check_append(op: dict) -> None:
    phases = op.get("phases")
    if not isinstance(phases, list) or not phases:
        raise ValueError("phase_append needs a list of phases")
    seen = set()
    for entry in phases:
        if not isinstance(entry, dict):
            raise ValueError("each appended phase is an object")
        check({**entry, "op": "phase_add", "by": op["by"]})
        if entry["phase"] in seen:
            raise ValueError(f"phase {entry['phase']} appears twice in the plan")
        seen.add(entry["phase"])


def append(doc: dict, op: dict, ctx: OpContext) -> bool:
    ids = {phase["id"] for phase in doc["phases"]}
    taken = [f"phase id {entry['phase']} is already taken" for entry in op["phases"] if entry["phase"] in ids]
    if taken:
        ctx.refused.extend(taken)
        return False
    laned = any("swarm_lane" in entry for entry in op["phases"])
    if laned and (refused := ledger_swarm_lane.refusal(op["by"], "phase")):
        ctx.refused.append(refused)
        return False
    added = [
        {
            "id": entry["phase"],
            "description": "",
            "done": False,
            **{k: entry[k] for k in STORED if k in entry},
            "added_by": op["by"],
        }
        for entry in op["phases"]
    ]
    try:
        validate(doc["phases"] + added)
        for refusal in filter(None, (ledger_plans.phase_refusal(doc, phase) for phase in added)):
            raise ValueError(refusal)
        from scripts.swarm_ledger import plan_ranges

        for phase in added:
            if "plan_ref" in phase:
                plan_ranges.check_phase_ref(doc, phase)
    except ValueError as exc:
        ctx.refused.append(str(exc))
        return False
    for phase in added:
        doc["phases"].append(phase)
        ctx.record(op["by"], "added", f"phases/{phase['id']}", text=phase["title"])
        if "swarm_lane" in phase:
            ledger_swarm_lane.note(f"phases/{phase['id']}", phase["swarm_lane"], op["by"], ctx)
    return True


def apply(doc: dict, op: dict, ctx: OpContext) -> bool:
    if op["op"] == "phase_append":
        return append(doc, op, ctx)
    phases = doc["phases"]
    phase_id = op["phase"] if op["op"] == "phase_add" else op["item"].split("/")[1]
    phase = next((phase for phase in phases if phase["id"] == phase_id), None)
    if op["op"] == "phase_add" and phase is not None:
        return True
    if op["op"] != "phase_add" and phase is None:
        return False
    fields = {k: v for k, v in (op if phase is None else op["fields"]).items() if k in STORED}
    if "swarm_lane" in fields and (refused := ledger_swarm_lane.refusal(op["by"], "phase")):
        ctx.refused.append(refused)
        return False
    after = {**(phase or {"id": phase_id, "description": "", "done": False, "comments": []}), **fields}
    try:
        validate([after if p["id"] == phase_id else p for p in phases] + ([after] if phase is None else []))
        ledger_plans.check_move(phase or {}, fields)
        if "plan_ref" in fields:
            from scripts.swarm_ledger import plan_ranges

            plan_ranges.check_phase_ref(doc, after)
        from scripts.plans import retention

        if refusal := retention.replacement_refusal(doc, phase or {}, after, op["by"]):
            raise ValueError(refusal)
        view = ledger_plans.moved(doc, after)
        if refusal := ledger_plans.phase_refusal({**doc, **view}, after):
            raise ValueError(refusal)
    except ValueError as exc:
        ctx.refused.append(str(exc))
        return False
    ledger_plans.settle(doc, view, op["by"], ctx)
    target = f"phases/{phase_id}"
    if phase is None:
        phases.append(after)
        ctx.record(op["by"], "added", target, text=after["title"])
        changed = {k: v for k, v in fields.items() if k == "swarm_lane"}
    else:
        changed = {k: v for k, v in fields.items() if phase.get(k) != v}
        phase.update(changed)
        for key in [key for key in changed if key != "swarm_lane"]:
            ctx.stamp(f"{target}/{key}", op["by"])
            ctx.record(op["by"], f"{key} changed", target)
    if "swarm_lane" in changed:
        ledger_swarm_lane.note(target, changed["swarm_lane"], op["by"], ctx)
    return True
