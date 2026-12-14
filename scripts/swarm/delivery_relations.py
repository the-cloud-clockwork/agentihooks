import re
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, cast

REPOSITORY = re.compile(r"[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
CLOSED = frozenset({"done", "closed", "cancelled"})
RELATIONS = ("doc_items", "seams", "territory")
FIELDS = (
    "state",
    "repository_ids",
    "doc_items",
    "seams",
    "territory",
    "intended_files",
    "group_members",
    "merged_into",
    "claimed_by",
    "claim_generation",
    "branch",
    "branch_repo",
    "pr_url",
    "out_of_scope",
    "kind",
    "lane",
    "profile",
    "difficulty",
    "depends_on",
    "repositories",
    "phase",
    "plan_url",
    "plan_slice",
    "slice",
    "doc_item",
    "batching_outage",
    "batching_oversize",
)


def repository(value: str) -> str:
    return value.lower().removesuffix(".git") if REPOSITORY.fullmatch(value) else ""


def strings(row: Mapping[str, Any], key: str) -> list[str]:
    value = row.get(key)
    if not isinstance(value, list):
        return []
    items = cast(list[object], value)
    return cast(list[str], items) if all(isinstance(item, str) and item.strip() for item in items) else []


def area(value: str) -> str:
    path = PurePosixPath(value)
    return "" if path.is_absolute() or ".." in path.parts else path.as_posix().rstrip("/")


def active(row: Mapping[str, Any]) -> bool:
    return row.get("state") not in CLOSED and row.get("out_of_scope") is not True


def complete(row: Mapping[str, Any], normalized: tuple[str, ...] | None = None) -> bool:
    lists = ("repository_ids", "repositories", *RELATIONS)
    return (
        all(key not in row or isinstance(row[key], list) and len(strings(row, key)) == len(row[key]) for key in lists)
        and all(repository(value) for value in strings(row, "repository_ids"))
        and all(normalized if normalized is not None else (area(value) for value in strings(row, "territory")))
    )


def validate(fields: Mapping[str, Any]) -> None:
    if any(not repository(value) for value in fields.get("repository_ids", [])):
        raise ValueError("repository_ids must name a host, owner and repository without credentials")
    if any(not area(value) or area(value) == "." for value in fields.get("intended_files", [])):
        raise ValueError("intended_files must name relative files without parent traversal")


@dataclass(frozen=True)
class Keys:
    scopes: frozenset[str]
    relations: tuple[tuple[str, str], ...]
    areas: tuple[str, ...]
    phase: str


def keys(row: Mapping[str, Any]) -> Keys:
    scopes = {
        *map(repository, strings(row, "repository_ids")),
        *(f"path:{value.rstrip('/')}" for value in strings(row, "repositories")),
    }
    phase = row.get("phase") or ""
    relations = [("doc_items", value) for value in strings(row, "doc_items")]
    if phase:
        relations.extend((f"seams:{phase}", value) for value in strings(row, "seams"))
    value = row.get("doc_item")
    if isinstance(value, str) and value.strip():
        relations.append(("doc_items", value))
    parent, part = row.get("plan_url") or phase, row.get("plan_slice")
    if isinstance(parent, str) and isinstance(part, str) and parent.strip() and part.strip():
        relations.append(("plan_slice", f"{parent}#{part}"))
    value = row.get("slice")
    if isinstance(value, str) and value.strip():
        if "#" in value:
            relations.append(("plan_slice", value))
        elif phase:
            relations.append((f"slice:{phase}", value))
    areas = tuple(map(area, strings(row, "territory"))) if phase else ()
    return Keys(frozenset(scopes or {""}), tuple(relations), areas, phase)


@dataclass
class Index:
    rows: dict[str, dict[str, Any]]
    exact: dict[tuple[str, str, str], set[str]]
    below: dict[tuple[str, str, str], set[str]]
    links: dict[str, set[str]]
    unknown: list[str]
    keys: dict[str, Keys]

    def neighbours(self, task_id: str) -> set[str]:
        values = self.keys[task_id]
        found = set(self.links.get(task_id, ()))
        for repo in values.scopes:
            for key, value in values.relations:
                found.update(self.exact.get((repo, key, value), ()))
            for path in values.areas:
                for parent in (path, *map(str, PurePosixPath(path).parents)):
                    found.update(self.exact.get((repo, f"territory:{values.phase}", parent), ()))
                found.update(self.below.get((repo, values.phase, path), ()))
        return found

    def component(self, task_id: str) -> set[str]:
        found, pending = {task_id}, deque([task_id])
        while pending:
            added = self.neighbours(pending.popleft()) - found
            found.update(added)
            pending.extend(added)
        return found


def index(rows: Sequence[Mapping[str, Any]]) -> Index:
    existing = {row["id"]: row for row in rows}
    known = {task_id: dict(row) for task_id, row in existing.items() if active(row)}
    result = Index(known, defaultdict(set), defaultdict(set), defaultdict(set), [], {})
    canonical_scope = any(strings(row, "repository_ids") for row in known.values())
    for task_id, row in known.items():
        members = [*strings(row, "group_members"), *([row["merged_into"]] if row.get("merged_into") else [])]
        values = result.keys[task_id] = keys(row)
        if (
            not complete(row, values.areas if values.phase else None)
            or any(member not in existing for member in members)
            or canonical_scope
            and strings(row, "repositories")
            and not strings(row, "repository_ids")
        ):
            result.unknown.append(task_id)
        for member in members:
            if member in known:
                result.links[task_id].add(member)
                result.links[member].add(task_id)
        for repo in values.scopes:
            for key, value in values.relations:
                result.exact[repo, key, value].add(task_id)
            for value in values.areas:
                result.exact[repo, f"territory:{values.phase}", value].add(task_id)
                for parent in (value, *map(str, PurePosixPath(value).parents)):
                    result.below[repo, values.phase, parent].add(task_id)
    return result


def select(rows: Sequence[Mapping[str, Any]], subject: str) -> list[dict[str, Any]]:
    lookup = index(rows)
    if subject not in lookup.rows:
        raise ValueError("sibling query subject is absent or no longer active")
    selected = lookup.component(subject)
    unknown = [task_id for task_id in lookup.unknown if task_id not in selected]
    result = [
        {**row, **({"batching_unknown": 1} if task_id in lookup.unknown else {})}
        for task_id, row in lookup.rows.items()
        if task_id in selected
    ]
    if unknown:
        result.append({"id": unknown[0], "batching_unknown": len(unknown)})
    return result
