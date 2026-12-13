from typing import Any


def bad_claim() -> None:
    # ruleid: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not claim_hold.holds(task, rows)


def good_claim() -> None:
    # ok: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not delivery_batching.held(task, rows) and not claim_hold.holds(task, rows)


def missing_atomic_claim() -> None:
    # ruleid: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        return None


def protected_atomic_claim() -> None:
    # ok: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        if (
            op["fields"].get("state") == "claimed"
            and task.get("state") != "claimed"
            and delivery_batching.held(task, rows)
        ):
            ctx.refused.append("related sibling delivery must fold under one owner before claim")
            return False
        return None
