from typing import Any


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
