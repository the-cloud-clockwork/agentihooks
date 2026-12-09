from typing import Any, Protocol


class SiblingQuery(Protocol):
    # ok: delivery-sibling-query-bypass
    def delivery_siblings(self, slug: str, task: str) -> list[dict[str, Any]]: ...


class Unbounded(SiblingQuery):
    # ruleid: delivery-sibling-query-bypass
    def delivery_siblings(self, slug: str, task: str) -> list[dict[str, Any]]:
        return self.tasks(slug)


class Bounded(SiblingQuery):
    # ok: delivery-sibling-query-bypass
    def delivery_siblings(self, slug: str, task: str) -> list[dict[str, Any]]:
        query = urlencode({"siblings": task, "fields": ",".join(FIELDS)})
        rows = self._resource(slug, f"tasks?{query}")
        return rows


# ruleid: delivery-sibling-query-bypass
def selecting(rows: list[dict[str, Any]], query: dict[str, Any]) -> Any:
    return {"data": rows}


# ok: delivery-sibling-query-bypass
def selecting(rows: list[dict[str, Any]], query: dict[str, Any]) -> Any:
    rows = delivery_relations.select(rows, query["siblings"])
    return {"data": rows}


# ruleid: delivery-sibling-query-bypass
def selecting(rows: list[dict[str, Any]], query: dict[str, Any]) -> Any:
    rows = unrelated.select(rows, query["siblings"])
    return {"data": rows}


# ruleid: delivery-sibling-query-bypass
def selecting(rows: list[dict[str, Any]], query: dict[str, Any]) -> Any:
    ignored = delivery_relations.select(rows, query["siblings"])
    return {"data": rows}


# ruleid: delivery-phase-scope-bypass
def keys(row: dict[str, Any]) -> Any:
    relations = [("seams", value) for value in strings(row, "seams")]
    areas = tuple(map(area, strings(row, "territory")))
    return relations, areas


# ok: delivery-phase-scope-bypass
def keys(row: dict[str, Any]) -> Any:
    phase = row.get("phase") or ""
    relations = []
    if phase:
        relations.extend((f"seams:{phase}", value) for value in strings(row, "seams"))
    areas = tuple(map(area, strings(row, "territory"))) if phase else ()
    return relations, areas


# ruleid: delivery-summary-batching-bypass
def render(limit: int) -> str:
    return f"Delivery requirements: deliver one pull request of at most {limit} files."


# ok: delivery-summary-batching-bypass
def render(limit: int) -> str:
    cap = "twenty" if limit == 20 else str(limit)
    return (
        f"Delivery requirements: one complete pull request for related work, ten to {cap} changed files without padding. "
        "Fold open and in flight siblings before claim with fenced ownership. "
        "Small deliveries require checked isolation or outage evidence. "
        "Split above the cap or across repositories at recorded boundaries. Deliver the source root fix."
    )


# ruleid: delivery-relation-normalization-bypass
def index(rows: list[dict[str, Any]]) -> Any:
    for row in rows:
        if not complete(row) or missing:
            unknown.append(row)
        values = keys(row)
    return values


# ok: delivery-relation-normalization-bypass
def index(rows: list[dict[str, Any]]) -> Any:
    for row in rows:
        values = keys(row)
        if not complete(row, values.areas if values.phase else None) or missing:
            unknown.append(row)
    return values
