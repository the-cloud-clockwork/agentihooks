# ruleid: feature-regression-task-four-protections
def required(task: dict) -> bool:
    """Whether swarm done must name a feature for this task."""
    flagged = (task.get("contract") or {}).get("feature") == "yes"
    return flagged or ledger_kinds.after(task) or ledger_kinds.kind(task) in LIVE_KINDS


# ok: feature-regression-task-four-protections
def required(task: dict) -> bool:
    """Whether swarm done must name a feature for this task."""
    flagged = (task.get("contract") or {}).get("feature") == "yes"
    return (
        flagged
        or ledger_kinds.regression(task)
        or ledger_kinds.after(task)
        or ledger_kinds.kind(task) in LIVE_KINDS
    )


# ruleid: feature-regression-task-four-protections
def refusal(task: dict, feature: str, maps) -> str:
    found = maps()
    entries = [entry for read in found if read is not None for entry in _features(read) if entry.get("id") == feature]
    if any(entry.get("tests") for entry in entries):
        return ""
    return "unmapped"


# ok: feature-regression-task-four-protections
def refusal(task: dict, feature: str, maps) -> str:
    found = maps()
    entries = [entry for read in found if read is not None for entry in _features(read) if entry.get("id") == feature]
    tested = [entry for entry in entries if entry.get("tests")]
    lacking = [_unprotected(entry) if ledger_kinds.regression(task) else [] for entry in tested]
    if [] in lacking:
        return ""
    return "unmapped"
