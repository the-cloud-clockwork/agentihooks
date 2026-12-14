from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit

from hooks import config
from scripts.swarm import delivery_relations
from scripts.swarm.store import SwarmError

FENCE = (
    "state",
    "claimed_by",
    "claim_generation",
    "branch",
    "group_members",
    "merged_into",
    "territory",
    "repository_ids",
    "repositories",
    "doc_items",
    "doc_item",
    "seams",
    "phase",
    "plan_url",
    "plan_slice",
    "slice",
    "intended_files",
    "description",
    "contract",
)


def owner(task_id: str, rows: Mapping[str, Mapping[str, Any]]) -> str:
    for _ in range(len(rows)):
        if task_id not in rows:
            return ""
        parent = rows[task_id].get("merged_into")
        if not parent:
            return task_id
        if task_id not in rows.get(str(parent), {}).get("group_members", []):
            return ""
        task_id = str(parent)
    return ""


def intended(rows: Sequence[Mapping[str, Any]]) -> set[str] | None:
    files: set[str] = set()
    for row in rows:
        names = delivery_relations.strings(row, "intended_files")
        if not names or any(not delivery_relations.area(name) for name in names):
            return None
        files.update(map(delivery_relations.area, names))
    return files


def claim_view(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    lookup = delivery_relations.index(rows)
    states = {row["id"]: row.get("state") for row in rows}
    admitted: set[str] = set()
    visited: set[str] = set()
    for task_id in lookup.rows:
        if task_id in visited:
            continue
        component = lookup.component(task_id)
        visited.update(component)
        members = [
            member
            for member in component
            if all(states.get(dep) == "done" for dep in lookup.rows[member].get("depends_on") or ())
        ] or list(component)
        owners = {owner(member, lookup.rows) for member in members}
        files = intended([lookup.rows[member] for member in members])
        if len(owners) == 1 and "" not in owners and (len(members) == 1 or files is None or len(files) <= max_files()):
            admitted.update(owners)
    return admitted


class ClaimRows(dict[str, dict[str, Any]]):
    def __init__(self, rows: Mapping[str, dict[str, Any]]) -> None:
        super().__init__(rows)
        self.admitted = claim_view(list(rows.values()))


def held(task: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> bool:
    if (task.get("kind") or "code") not in ("code", "ci"):
        return False
    if isinstance(rows, ClaimRows) and task["id"] in rows:
        admitted = rows.admitted
    else:
        admitted = claim_view(list({**rows, task["id"]: task}.values()))
    return task["id"] not in admitted


IN_FLIGHT_STATES = ("claimed", "pr")
EXEMPT_LANES = ("review", "plan")


def exempt(task: Mapping[str, Any]) -> bool:
    return (
        task.get("lane") in EXEMPT_LANES
        or (task.get("kind") or "code") in EXEMPT_LANES
        or bool(task.get("covers_job"))
        or bool(task.get("critical"))
    )


def fold_target(task: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> str:
    if exempt(task):
        return ""
    combined = {**rows, task["id"]: task}
    lookup = delivery_relations.index(list(combined.values()))
    if task["id"] not in lookup.rows:
        return ""
    for member in sorted(lookup.component(task["id"]) - {task["id"]}):
        if lookup.rows[member].get("state") in IN_FLIGHT_STATES:
            return member
    return ""


def fold_message(subject: str, fold: str, state: str, verb: str) -> str:
    return (
        f"{subject} is related to tasks/{fold}, which is {state}: add this scope to tasks/{fold} "
        f"with an in scope comment instead of {verb}"
    )


def scope(group: Sequence[dict[str, Any]], known: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]] | None:
    included = {row["id"]: row for row in group}
    pending = list(included.values())
    while pending:
        for member in pending.pop().get("group_members", []):
            if member not in known:
                return None
            if member not in included:
                included[member] = known[member]
                pending.append(known[member])
    return list(included.values())


def fence(row: Mapping[str, Any]) -> dict[str, Any]:
    defaults: dict[str, Any] = {"state": "open", "claimed_by": "", "claim_generation": 0, "branch": ""}
    return deepcopy({key: row.get(key, defaults.get(key)) for key in FENCE})


def fenced(rows: Sequence[Mapping[str, Any]], expected: Mapping[str, Any]) -> bool:
    return set(expected) == {row["id"] for row in rows} and all(expected.get(row["id"]) == fence(row) for row in rows)


def secure_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    return url.scheme == "https" and bool(url.hostname) and not url.username and not url.password


def max_files() -> int:
    return config.CODEREVIEW_FILELIMIT


def outage(row: Mapping[str, Any], head: str, masters: Collection[str]) -> dict[str, Any]:
    value = row.get("batching_outage")
    if not isinstance(value, dict):
        return {}
    proof: dict[str, Any] = {**value}
    if set(proof) != {"incident", "evidence", "head", "approved_by"}:
        return {}
    if (
        proof["head"] != head
        or str(proof["approved_by"]) not in masters
        or not secure_url(proof["incident"])
        or not secure_url(proof["evidence"])
    ):
        return {}
    return dict(proof)


def oversize(row: Mapping[str, Any], head: str, size: int, masters: Collection[str]) -> dict[str, Any]:
    value = row.get("batching_oversize")
    if not isinstance(value, dict):
        return {}
    decision: dict[str, Any] = {**value}
    if set(decision) != {"head", "files", "approved_by"}:
        return {}
    if decision["head"] != head or decision["files"] != size or str(decision["approved_by"]) not in masters:
        return {}
    return decision


def decided(
    rows: Sequence[Mapping[str, Any]],
    subjects: Collection[str] | None,
    check: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    for row in rows:
        if subjects is not None and row["id"] not in subjects:
            continue
        if proof := check(row):
            return proof
    return {}


def admission(
    raw: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    subjects: Collection[str] | None = None,
    masters: Collection[str] = (),
) -> dict[str, Any]:
    size = raw.get("changedFiles")
    if type(size) is not int or size < 1:
        raise SwarmError("delivery size is unverified; read unique changed files on the observed pull request head")
    head = str(raw["headRefOid"])
    evidence: dict[str, Any] = {"head": raw["headRefOid"], "files": size}
    if size > max_files():
        if not (decision := decided(rows, subjects, lambda row: oversize(row, head, size, masters))):
            raise SwarmError(
                f"delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of {max_files()} changed files;"
                " send it to the master, whose checked decision for this head admits it"
            )
        evidence["oversize"] = decision
    if not rows:
        if size < config.DELIVERY_MIN_FILES:
            raise SwarmError("small delivery needs checked sibling evidence or an evidenced outage")
        return evidence
    if any(row.get("batching_unknown") or not delivery_relations.complete(row) for row in rows):
        raise SwarmError("sibling evidence is incomplete; missing identity cannot establish isolation")
    known = {row["id"]: row for row in rows if delivery_relations.active(row)}
    roots = {owner(task_id, known) for task_id in known}
    evidence["members"] = sorted(known)
    if len(roots) == 1 and "" not in roots:
        return evidence
    if proof := decided(list(known.values()), subjects, lambda row: outage(row, head, masters)):
        return {**evidence, "outage": proof}
    raise SwarmError("related sibling deliveries must fold under one checked owner before queueing")
