from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

LIMIT: ContextVar[int] = ContextVar("merge_groups", default=2)
ENTRIES = """query($url: URI!) { resource(url: $url) { ... on PullRequest {
  repository { mergeQueue(branch: "dev") { entries(first: 100) { nodes { state } } } }
} } }"""
BUILDING = ("AWAITING_CHECKS", "QUEUED")


@contextmanager
def using(limit: int) -> Generator[None, None, None]:
    token = LIMIT.set(limit)
    try:
        yield
    finally:
        LIMIT.reset(token)


def building(graph: Callable[[str, dict[str, str]], dict[str, Any]], url: str, base: str = "dev") -> int | None:
    query, variables = ENTRIES, {"url": url}
    if base != "dev":
        query = ENTRIES.replace("$url: URI!", "$url: URI!, $base: String!").replace('branch: "dev"', "branch: $base")
        variables["base"] = base
    try:
        queue = graph(query, variables)["resource"]["repository"]["mergeQueue"]
        return 0 if queue is None else sum(entry["state"] in BUILDING for entry in queue["entries"]["nodes"])
    except (RuntimeError, OSError, ValueError, KeyError, TypeError):
        return None


def held(read: Callable[[], int | None]) -> dict[str, Any]:
    limit = LIMIT.get()
    if not limit:
        return {}
    count = read()
    if count is None:
        return {"waiting": "merge queue building count is unreadable", "building": None, "limit": limit}
    if count >= limit:
        return {
            "waiting": f"merge queue builds {count} entries against the limit of {limit}",
            "building": count,
            "limit": limit,
        }
    return {}


def enqueue(
    read: Callable[[], int | None], mutate: Callable[[], dict[str, Any]], *, restoring: bool = False
) -> dict[str, Any]:
    if not restoring and (waiting := held(read)):
        return waiting
    return mutate()
