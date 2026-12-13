from typing import Any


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
