from typing import Any


def unguarded(plan: str) -> dict[str, Any]:
    # ruleid: enhancement-release-unguarded-scope
    return {"op": "set", "path": f"tasks/{plan}/out_of_scope", "value": True}


def guarded(target: str, expected: list[dict[str, Any]]) -> dict[str, Any]:
    # ok: enhancement-release-unguarded-scope
    return {"op": "task_enhancement", "item": f"tasks/{target}", "enhancement": "skipped", "release": expected}
