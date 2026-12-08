from typing import Any


# ruleid: requeue-reuse-skips-tree-or-inputs
def same_inputs_by_tree(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    return earlier["tree"] == current["tree"] and earlier["reused"] is False


# ruleid: requeue-reuse-skips-tree-or-inputs
def same_inputs_by_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    return earlier["inputs"] == current["inputs"] and earlier["reused"] is False


# ok: requeue-reuse-skips-tree-or-inputs
def same_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    return earlier["tree"] == current["tree"] and earlier["inputs"] == current["inputs"] and earlier["reused"] is False
