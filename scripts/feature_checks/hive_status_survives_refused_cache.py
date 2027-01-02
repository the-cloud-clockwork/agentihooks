from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.hive_close_answers import Login
from scripts.storage.errors import NotPermitted
from scripts.swarm import github_reads, ledger_events
from scripts.swarm.store import PREFIX


class Cache(Login):
    def mget(self, keys: list[str]) -> list[str | None]:
        return [self.get(key) for key in keys]


def _read(kind: str) -> bool:
    cache = Cache()
    url, tree = "https://github.com/o/r/pull/1", "probe-tree"
    merged = kind == "merged-pull-view"
    key = f"{PREFIX}:{kind}:{url if merged else tree}"
    if cache.may_write(key):
        return False
    commit = {
        "committedDate": "2026-10-08T21:00:00Z",
        "file": None if merged else {"object": {"id": tree}},
        "checkSuites": {"nodes": [], "pageInfo": {}},
        "statusCheckRollup": None,
    }
    raw = {
        "state": "MERGED" if merged else "OPEN",
        "mergedAt": "2026-10-21T10:00:00Z" if merged else None,
        "headRefOid": "probe-head",
        "mergeQueueEntry": None,
        "commits": {"nodes": [{"commit": commit}]},
    }
    queries: list[str] = []

    def graph(document: str, variables: dict[str, str], *, deadline: Any) -> dict[str, Any]:
        queries.append(document)
        data = {"nodes": [{"id": tree, "entries": []}]} if "nodes(ids:" in document else {"p0": raw}
        return {"data": data}

    source: Any = SimpleNamespace(graph=graph)
    with patch.object(github_reads, "snapshot", side_effect=lambda endpoint, now, fetch, ttl: fetch()):
        first = ledger_events.views([url], source, cache)[url]
        second = ledger_events.views([url], source, cache)[url]
    return (
        first is not None
        and first == second
        and first.state == raw["state"]
        and first.head == "probe-head"
        and len(queries) == (2 if merged else 4)
        and not cache.rows
    )


def holds() -> bool:
    try:
        if not all(_read(kind) for kind in ("merged-pull-view", "workflow-gate-files")):
            return False
    except NotPermitted:
        return False
    try:
        Cache().set(f"{PREFIX}:probe:config", "{}")
    except NotPermitted:
        return True
    return False
