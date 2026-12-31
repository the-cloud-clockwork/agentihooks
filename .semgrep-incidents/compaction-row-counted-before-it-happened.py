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


def the_last_row_taken_unseen(doc: dict[str, Any]) -> dict[str, Any]:
    rows: Rows = doc.get("compactions") or []
    # ruleid: compaction-row-counted-before-it-happened
    return rows[-1] if rows else {}


def the_rows_counted_under_another_name(doc: dict[str, Any]) -> int:
    rows = doc["compactions"]
    # ruleid: compaction-row-counted-before-it-happened
    return len(rows)


def the_gate_writes_on_the_last_row(doc: dict[str, Any]) -> None:
    rows: Rows = doc.get("compactions", [])
    # ruleid: compaction-row-counted-before-it-happened
    rows[-1].update(refused=1)


def the_last_row_that_happened(doc: dict[str, Any]) -> dict[str, Any]:
    rows: Rows = doc.get("compactions") or []
    made = [row for row in rows if happened(row)]
    # ok: compaction-row-counted-before-it-happened
    return made[-1] if made else {}
