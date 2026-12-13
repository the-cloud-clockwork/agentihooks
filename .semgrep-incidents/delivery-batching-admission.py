from typing import Any


def bad_claim() -> None:
    # ruleid: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not claim_hold.holds(task, rows)


def good_claim() -> None:
    # ok: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not delivery_batching.held(task, rows) and not claim_hold.holds(task, rows)


def bad_transfer() -> None:
    # ruleid: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def good_transfer() -> None:
    # ok: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        if reason := _fence_error(group, op) or _transfer_error(group, op, known) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_transfer() -> None:
    # ruleid: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        if reason := _fence_error(group, op) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_atomic_claim() -> None:
    # ruleid: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        return None


def protected_atomic_claim() -> None:
    # ok: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        if op["fields"].get("state") == "claimed" and task.get("state") != "claimed" and delivery_batching.held(task, rows):
            ctx.refused.append("related sibling delivery must fold under one owner before claim")
            return False
        return None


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
