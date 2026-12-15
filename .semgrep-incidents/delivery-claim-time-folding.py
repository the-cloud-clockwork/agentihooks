from typing import Any


def missing_snapshot_fold() -> None:
    # ruleid: delivery-snapshot-fold-bypass
    def _apply(slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]], known: dict[str, Any]) -> Any:
        group[0]["group_members"] = members
        return []


def preserved_snapshot_fold() -> None:
    # ok: delivery-snapshot-fold-bypass
    def _apply(slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]], known: dict[str, Any]) -> Any:
        known[lead]["group_members"] = members
        for member in members:
            known[member]["merged_into"] = lead
        return []
