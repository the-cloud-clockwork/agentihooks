import re
from typing import Any

from scripts.swarm_ledger import ledger_relay, plan_ranges

SOURCE = re.compile(r"<!--\s*(?:source-plan|replaces|revises):\s*(\S+)\s*-->")
FOLD = re.compile(r"<!--\s*fold:\s*(\S+)\s*->\s*(\S+)\s*-->")
CUT = re.compile(r"<!--\s*cut:\s*(\S+)\s*\|\s*(.+?)\s*-->")


def directives(text: str) -> tuple[set[str], dict[str, str], dict[str, str]]:
    sources, folds, cuts = set(), {}, {}
    for _, _, line in plan_ranges.sections(text):
        if source := SOURCE.fullmatch(line.strip()):
            sources.add(source[1].removeprefix("plans/"))
        elif fold := FOLD.fullmatch(line.strip()):
            folds[fold[1]] = fold[2]
        elif cut := CUT.fullmatch(line.strip()):
            cuts[cut[1]] = cut[2]
    return sources, folds, cuts


def content(text: str) -> str:
    lines = [
        line
        for line in text.splitlines()
        if not any(pattern.fullmatch(line.strip()) for pattern in (plan_ranges.ANCHOR, SOURCE, FOLD, CUT))
    ]
    return " ".join(re.sub(r"(?m)^\s*#{1,6}\s+", "", "\n".join(lines)).split())


def bodies(text: str, lines: str = "") -> dict[str, str]:
    span = lines or f"1-{max(1, len(text.splitlines()))}"
    names = plan_ranges.slice_anchors(text, span)
    result = {}
    for name in names:
        start, end = plan_ranges.bounds(plan_ranges.slice_lines(text, name, span))
        result[name] = content("\n".join(text.splitlines()[start - 1 : end]))
    return result


def predecessors(doc: dict[str, Any], text: str, title: str, phases: list[str]) -> list[dict[str, Any]]:
    sources, _, _ = directives(text)
    selected = [phase for phase in doc.get("phases", []) if phase["id"] in phases]
    parents = {phase.get("plan", "").removeprefix("plans/") for phase in selected}
    links = {
        link
        for phase in selected
        for link in (phase.get("plan_url"), phase.get("plan_ref", {}).get("artifact"))
        if link
    }
    held = {
        row["id"]: row
        for row in doc.get("plans", [])
        if row["id"] in sources | parents
        or (title.strip() and " ".join(row.get("title", "").split()).casefold() == " ".join(title.split()).casefold())
        or row.get("artifact") in links
        or row.get("url") in links
    }
    unknown = sources - held.keys()
    if unknown:
        raise ValueError(f"unknown source plans: {', '.join(sorted(unknown))}")
    artifacts = {row.get("artifact") for row in held.values()}
    for phase in selected:
        ref = phase.get("plan_ref")
        if ref and ref["artifact"] not in artifacts:
            held[f"phase-{phase['id']}"] = {
                "id": f"phase-{phase['id']}",
                "artifact": ref["artifact"],
                "lines": ref["lines"],
            }
    return list(held.values())


def stored(doc: dict[str, Any], plan: dict[str, Any]) -> str:
    try:
        return plan_ranges.stored_text({"artifact": plan.get("artifact", ""), "lines": "1-1"}, doc)
    except (ValueError, OSError) as exc:
        raise ValueError(f"plan {plan['id']} cannot be read: {exc}") from None


def disposition(
    name: str,
    plan: str,
    required: str,
    fresh: dict[str, str],
    folds: dict[str, str],
    cuts: dict[str, str],
    by: str,
) -> str:
    keys = (f"plans/{plan}#{name}", f"{plan}#{name}", name)
    for key in keys:
        if key in cuts and ledger_relay.verified(by, cuts[key]):
            return "cut"
        target = folds.get(key, "")
        if target in fresh and required and f" {required} " in f" {fresh[target]} ":
            return target
    return ""


def revision_refusal(doc: dict[str, Any], text: str, title: str, phases: list[str], by: str) -> str:
    try:
        previous = predecessors(doc, text, title, phases)
        if not previous:
            return ""
        fresh = bodies(text)
        _, folds, cuts = directives(text)
        missing = []
        cache: dict[str, str] = {}
        for plan in previous:
            artifact = plan.get("artifact", "")
            if artifact not in cache:
                cache[artifact] = stored(doc, plan)
            old = cache[artifact]
            if old == text:
                continue
            for name, required in bodies(old, plan.get("lines", "")).items():
                if required and f" {required} " in f" {fresh.get(name, '')} ":
                    continue
                if not disposition(name, plan["id"], required, fresh, folds, cuts, by):
                    missing.append(f"plans/{plan['id']}#{name}")
        return (
            "missing earlier plan slices: "
            + ", ".join(missing)
            + "; retain their whole text, name <!-- fold: old -> new --> with the whole text, "
            + "or <!-- cut: old | recorded operator words -->"
            if missing
            else ""
        )
    except (ValueError, OSError) as exc:
        return f"plan revision cannot compare earlier slices: {exc}"


def phase_refusal(doc: dict[str, Any], phase: dict[str, Any], by: str) -> str:
    plan = next((row for row in doc.get("plans", []) if f"plans/{row['id']}" == phase.get("plan")), {})
    ref = phase.get("plan_ref")
    if not ref and not plan.get("artifact"):
        return ""
    try:
        text = plan_ranges.stored_text(ref or {"artifact": plan["artifact"], "lines": "1-1"}, doc)
        expected = bodies(text, ref["lines"] if ref else "")
        _, folds, cuts = directives(text)
        rows = {f"slices/{row['id']}": row for row in doc.get("slices", [])}
        covered = {
            task.get("plan_slice") or rows.get(task.get("slice", ""), {}).get("anchor")
            for task in doc.get("tasks", [])
            if task.get("phase") == phase["id"]
        }
        missing = []
        for name, required in expected.items():
            target = disposition(name, plan.get("id", ""), required, expected, folds, cuts, by)
            if name not in covered and target != "cut" and target not in covered:
                missing.append(name)
        return f"phase {phase['id']} has uncovered plan slices: {', '.join(missing)}" if missing else ""
    except (ValueError, OSError) as exc:
        return f"phase {phase['id']} plan slices cannot be checked: {exc}"


def replacement_refusal(doc: dict[str, Any], before: dict[str, Any], after: dict[str, Any], by: str) -> str:
    if not before or all(before.get(key) == after.get(key) for key in ("plan", "plan_ref", "plan_url")):
        return ""
    plan = next((row for row in doc.get("plans", []) if f"plans/{row['id']}" == after.get("plan")), {})
    ref = after.get("plan_ref")
    if not ref and not plan.get("artifact"):
        return "cannot replace a plan without its stored slice text" if before.get("plan_ref") else ""
    try:
        text = plan_ranges.stored_text(ref or {"artifact": plan["artifact"], "lines": "1-1"}, doc)
        return revision_refusal(doc, text, plan.get("title", ""), [before["id"]], by)
    except (ValueError, OSError) as exc:
        return f"plan revision cannot compare earlier slices: {exc}"
