from typing import Any

from scripts.swarm_ledger import ledger_plans, ledger_relay, plan_ranges

ranges: Any = plan_ranges
relay: Any = ledger_relay


def directive(line: str) -> tuple[str, str]:
    line = line.strip()
    if not line.startswith("<!--") or not line.endswith("-->"):
        return "", ""
    key, separator, body = line[4:-3].strip().partition(":")
    return (key.strip(), body.strip()) if separator else ("", "")


def directives(text: str) -> tuple[set[str], dict[str, str], dict[str, str]]:
    sources, folds, cuts = set[str](), dict[str, str](), dict[str, str]()
    for _, _, line in ranges.sections(text):
        kind, body = directive(line)
        if kind in {"source-plan", "replaces", "revises"}:
            sources.add(body.removeprefix("plans/"))
        elif kind == "fold":
            name, separator, target = body.partition("->")
            if separator and name.strip() and target.strip():
                folds[name.strip()] = target.strip()
        elif kind == "cut":
            name, separator, quote = body.partition("|")
            if separator and name.strip() and quote.strip():
                cuts[name.strip()] = quote.strip()
    return sources, folds, cuts


def content(text: str) -> str:
    entries: dict[int, tuple[int, str]] = {n: (level, line) for n, level, line in ranges.sections(text)}
    result = list[str]()
    for n, line in enumerate(text.splitlines(), 1):
        level, heading = entries.get(n, (0, line))
        if n in entries and directive(line)[0] in {"slice", "source-plan", "replaces", "revises", "fold", "cut"}:
            continue
        result.append(heading if level else line.rstrip())
    return "\n".join(result).strip("\n")


def bodies(text: str, lines: str = "", names: list[str] | None = None) -> dict[str, str]:
    span = lines or f"1-{max(1, len(text.splitlines()))}"
    names = list(dict.fromkeys([*ranges.slice_anchors(text, span), *(names or [])]))
    result = dict[str, str]()
    for name in names:
        start, end = ranges.bounds(ranges.slice_lines(text, name, span))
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
                "phase": phase["id"],
            }
    return list(held.values())


def slice_names(doc: dict[str, Any], plan: dict[str, Any], phase: str = "") -> list[str]:
    return [
        row["anchor"]
        for row in doc.get("slices", [])
        if not phase or not row.get("phase") or row["phase"] == f"phases/{phase}"
        if row["id"].startswith(f"{plan.get('id', '')}.")
        or (phase and row.get("phase") == f"phases/{phase}")
        or (plan.get("phase") and row.get("phase") == f"phases/{plan['phase']}")
    ]


def stored(doc: dict[str, Any], plan: dict[str, Any]) -> str:
    try:
        return ranges.stored_text({"artifact": plan.get("artifact", ""), "lines": "1-1"}, doc)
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
        if key in cuts and relay.verified(by, cuts[key]):
            return "cut"
        target = folds.get(key, "")
        if target in fresh and required and f"\n{required}\n" in f"\n{fresh[target]}\n":
            return target
    return ""


def revision_refusal(doc: dict[str, Any], text: str, title: str, phases: list[str], by: str) -> str:
    try:
        previous = predecessors(doc, text, title, phases)
        if not previous:
            return ""
        fresh = bodies(text)
        _, folds, cuts = directives(text)
        missing = list[str]()
        cache: dict[str, str] = {}
        for plan in previous:
            artifact = plan.get("artifact", "")
            if artifact not in cache:
                cache[artifact] = stored(doc, plan)
            old = cache[artifact]
            if old == text:
                continue
            for name, required in bodies(old, plan.get("lines", ""), slice_names(doc, plan)).items():
                if required and f"\n{required}\n" in f"\n{fresh.get(name, '')}\n":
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
    plan = next((row for row in doc.get("plans", []) if f"plans/{row['id']}" == phase.get("plan")), dict[str, Any]())
    ref = phase.get("plan_ref")
    if not ref and not plan.get("artifact"):
        return ""
    try:
        text = ranges.stored_text(ref or {"artifact": plan["artifact"], "lines": "1-1"}, doc)
        expected = bodies(text, ref["lines"] if ref else "", slice_names(doc, plan, phase["id"]))
        _, folds, cuts = directives(text)
        rows = {f"slices/{row['id']}": row for row in doc.get("slices", [])}
        covered = {
            task.get("plan_slice") or rows.get(task.get("slice", ""), {}).get("anchor")
            for task in doc.get("tasks", [])
            if task.get("phase") == phase["id"]
            and not ledger_plans.names_other_plan(doc, phase.get("plan", ""), task.get("plan_url", ""))
        }
        missing = list[str]()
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
    if before.get("plan_ref") and before.get("plan_ref") == after.get("plan_ref"):
        return ""
    plan = next((row for row in doc.get("plans", []) if f"plans/{row['id']}" == after.get("plan")), dict[str, Any]())
    ref = after.get("plan_ref")
    if not ref and not plan.get("artifact"):
        return "cannot replace a plan without its stored slice text" if before.get("plan_ref") else ""
    try:
        text = ranges.stored_text(ref or {"artifact": plan["artifact"], "lines": "1-1"}, doc)
        return revision_refusal(doc, text, plan.get("title", ""), [before["id"]], by)
    except (ValueError, OSError) as exc:
        return f"plan revision cannot compare earlier slices: {exc}"
