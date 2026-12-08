from typing import Any


class TreeOnly:
    # ruleid: requeue-reuse-skips-tree-or-inputs
    def same_inputs(self, current: dict[str, Any], earlier: dict[str, Any]) -> bool:
        return earlier["tree"] == current["tree"] and earlier["reused"] is False


class InputsOnly:
    # ruleid: requeue-reuse-skips-tree-or-inputs
    def same_inputs(self, current: dict[str, Any], earlier: dict[str, Any]) -> bool:
        return earlier["inputs"] == current["inputs"] and earlier["reused"] is False


class Both:
    # ok: requeue-reuse-skips-tree-or-inputs
    def same_inputs(self, current: dict[str, Any], earlier: dict[str, Any]) -> bool:
        return (
            earlier["tree"] == current["tree"]
            and earlier["inputs"] == current["inputs"]
            and earlier["reused"] is False
        )
