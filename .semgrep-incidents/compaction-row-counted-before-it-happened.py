from collections.abc import Mapping
from typing import Any

Rows = list[dict[str, Any]]


def happened(row: Mapping[str, Any]) -> bool:
    return bool(row.get("confirmed_at"))


def every_row_counted(doc: dict[str, Any]) -> dict[str, Any]:
    compactions: Rows = doc.get("compactions", [])
    # ruleid: compaction-row-counted-before-it-happened
    return {"context_tokens": 1, "compactions": len(compactions)}


def the_list_counted_where_it_lies(doc: dict[str, Any]) -> int:
    # ruleid: compaction-row-counted-before-it-happened
    return len(doc.get("compactions", []))


def the_key_counted(doc: dict[str, Any]) -> int:
    # ruleid: compaction-row-counted-before-it-happened
    return len(doc["compactions"])


def only_confirmed_rows_counted(doc: dict[str, Any]) -> dict[str, Any]:
    compactions: Rows = doc.get("compactions", [])
    # ok: compaction-row-counted-before-it-happened
    return {"context_tokens": 1, "compactions": sum(map(happened, compactions))}


def another_list_counted(doc: dict[str, Any]) -> int:
    # ok: compaction-row-counted-before-it-happened
    return len(doc.get("orders", []))
