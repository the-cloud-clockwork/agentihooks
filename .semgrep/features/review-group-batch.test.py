from typing import Any

from scripts.review import record


def review_pass(store: Any, slug: str, heads: list[str]) -> Any:
    def group_of(head: str) -> Any:
        # ruleid: feature-review-group-batch
        return record.group_of(store, slug, head)

    return [group_of(head) for head in heads]


def review_pass(store: Any, slug: str, heads: list[str]) -> Any:
    # ok: feature-review-group-batch
    return record.groups_of(store, slug, heads)
