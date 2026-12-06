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
    lacking = _lacking(task, entries)
    if [] in lacking:
        return ""
    return "unmapped"


# ruleid: feature-regression-task-four-protections
def _lacking(task, entries) -> list[list[str]]:
    tested = [entry for entry in entries if entry.get("tests")]
    return [[] for entry in tested]


# ok: feature-regression-task-four-protections
def _lacking(task, entries) -> list[list[str]]:
    flagged = ledger_kinds.regression(task)
    tested = [entry for entry in entries if entry.get("tests")]
    return [[field for field in PROTECTIONS if not entry.get(field)] if flagged else [] for entry in tested]
