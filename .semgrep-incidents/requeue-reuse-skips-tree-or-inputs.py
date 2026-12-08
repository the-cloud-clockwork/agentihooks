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


# ruleid: requeue-reuse-skips-tree-or-inputs
def same_inputs_without_workflow_evidence(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    current_inputs = {
        key: value for key, value in current["inputs"].items() if key not in {"base", "grader", "workflow"}
    }
    earlier_inputs = {
        key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader", "workflow"}
    }
    return earlier["tree"] == current["tree"] and earlier_inputs == current_inputs and earlier["reused"] is False


# ruleid: requeue-reuse-skips-tree-or-inputs
def same_inputs_borrows_a_later_contract(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current_inputs = {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}}
    earlier_inputs = {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}}
    return (
        bool(required)
        and earlier["tree"] == current["tree"]
        and earlier_inputs == current_inputs
        and earlier["reused"] is False
    )


# ok: requeue-reuse-skips-tree-or-inputs
def same_inputs_equivalent(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current_inputs = {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}}
    earlier_inputs = {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}}
    return (
        earlier["tree"] == current["tree"]
        and required <= current_inputs.keys()
        and required <= earlier_inputs.keys()
        and earlier_inputs == current_inputs
        and earlier["reused"] is False
    )
