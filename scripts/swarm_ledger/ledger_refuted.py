"""Refuted closes of troubleshoot tasks."""

import re
from typing import Any

from scripts.swarm_ledger import ledger_kinds, ports

Task = dict[str, Any]
JUDGED_BY = "judged_by"
CLEARED = (ledger_kinds.REFUTED, JUDGED_BY)
JUDGEMENT = re.compile(r"\s*cause (refuted|stands):(.*)", re.IGNORECASE | re.DOTALL)
AROUND = "<>()[]\"'`.,;:!?"
SENT = "the write names judged_by"
OTHER_KIND = "kind {kind}, not troubleshoot"
BESIDE = "refuted beside fix or filed"
UNJUDGED = "refuted with no judge"


def merged(task: Task, op: Task) -> Task:
    """The fields of a task update, a proof its merge names laid over the saved one. The saved judge is left out,
    since ``settled`` judges the proof again and refuses one that is sent."""
    fields: Task = op["fields"]
    if "proof" not in op.get("merge", ()):
        return fields
    saved: dict[str, str] = task.get("proof") or {}
    kept = {key: text for key, text in saved.items() if key != JUDGED_BY}
    return {**fields, "proof": {**kept, **fields["proof"]}}


def settled(task: Task, fields: Task) -> tuple[Task, str]:
    """The fields the ledger stores and the refusal."""
    if JUDGED_BY in (fields.get("proof") or {}):
        return fields, f"tasks/{task['id']} proof refused: {SENT}"
    after = {**task, **fields}
    if not ledger_kinds.refuted(after):
        return fields, ""
    if task.get("state") == "done" != after.get("state"):
        return {**fields, "proof": {key: text for key, text in after["proof"].items() if key not in CLEARED}}, ""
    if reason := conflict(after):
        return fields, f"tasks/{task['id']} cannot close as refuted: {reason}"
    if after.get("state") != "done" or ledger_kinds.unmet(after):
        return fields, ""
    link = after["proof"]["evidence"].strip()
    judge, reason = _judged(after.get("comments") or [], {task.get("claimed_by"), after.get("claimed_by")}, link)
    if reason:
        return fields, f"tasks/{task['id']} cannot close as refuted: {reason}"
    return {**fields, "proof": {**after["proof"], JUDGED_BY: judge}}, ""


def conflict(task: Task) -> str:
    """The refusal of a refuted proof on this task."""
    if not ledger_kinds.refuted(task):
        return ""
    if ledger_kinds.kind(task) != "troubleshoot":
        return OTHER_KIND.format(kind=ledger_kinds.kind(task))
    return BESIDE if any(str(task["proof"].get(key, "")).strip() for key in ("fix", "filed")) else ""


def check(task: Task) -> None:
    """Refuse a conflicting or unjudged stored task."""
    reason = conflict(task)
    if not reason and ledger_kinds.refuted(task) and task.get("state") == "done" and not task["proof"].get(JUDGED_BY):
        reason = UNJUDGED
    if reason:
        raise ValueError(f"tasks/{task.get('id')}: {reason}")


def _judged(thread: list[Task], holders: set[str | None], link: str) -> tuple[str, str]:
    """The judge of the newest judgement and the refusal."""
    lane_of = ports.swarm().naming.lane_of
    rewritable = any(lane_of(name or "") == "master" for name in holders)
    for entry in reversed(thread):
        by = entry["by"]
        said = None if entry.get("deleted") else JUDGEMENT.match(entry["text"])
        if said is None or {by, entry.get("relayed_by", by)} & holders:
            continue
        if by != "operator" and lane_of(by) not in ("master", "slave"):
            continue
        if said[1].lower() == "stands":
            return "", f"{by} said Cause stands:"
        if rewritable and "edited_at" in entry:
            continue
        if link not in {word.strip(AROUND) for word in said[2].split()} | set(said[2].split()):
            return "", f"{by} refuted it without the evidence link {link}"
        return by, ""
    return "", f"no judge said Cause refuted: {link}"
