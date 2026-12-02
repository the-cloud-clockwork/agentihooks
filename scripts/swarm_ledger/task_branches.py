from collections.abc import Callable
from typing import Any


def repository_name(value: str) -> str:
    return value.rstrip("/").removesuffix(".git").rpartition("/")[2].lower()


def set_branch(branches: dict[str, str], repository: str, branch: str) -> dict[str, str]:
    name = repository_name(repository)
    return {
        alias: branch if repository_name(alias) == name else current
        for alias, current in branches.items()
        if branch or repository_name(alias) != name
    }


def branch_fields(row: dict[str, Any], branch: str, origin: str, repository: Callable[[], str]) -> dict[str, Any]:
    fields: dict[str, Any] = {"branch": branch, "branch_repo": origin}
    if row.get("repository_branches"):
        fields["repository_branches"] = set_branch(
            row["repository_branches"], fields["branch_repo"] or repository(), branch
        )
    return fields
