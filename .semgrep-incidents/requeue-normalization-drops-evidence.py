from typing import Any


# ok: requeue-normalization-drops-evidence
def same_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ruleid: requeue-normalization-drops-evidence
def same_inputs_drops_workflow(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader", "workflow"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader", "workflow"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ruleid: requeue-normalization-drops-evidence
def same_inputs_drops_dependency(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader", "day"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader", "day"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ruleid: requeue-normalization-drops-evidence
def same_inputs_overwrites_tree(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "tree": earlier["tree"],
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ruleid: requeue-normalization-drops-evidence
def same_inputs_mutates_original(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current["inputs"].pop("base")
    current["inputs"].pop("grader")
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ruleid: requeue-normalization-drops-evidence
def same_inputs_borrows_later_contract(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = set()
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


# ok: requeue-normalization-drops-evidence
def same_inputs_later_valid(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )

