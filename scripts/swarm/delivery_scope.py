from collections.abc import Callable
from typing import Any, Concatenate, Protocol, TypeGuard

from scripts.swarm import delivery_batching


class ScopeContext(Protocol):
    at: int
    dirty: bool
    record: Callable[Concatenate[str, str, str, ...], None]


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _listed(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _held_comments(value: object) -> bool:
    return _mapping(value) and all(
        _mapping(entry)
        and set(entry) == {"by", "text"}
        and isinstance(entry["by"], str)
        and entry["by"]
        and isinstance(entry["text"], str)
        and entry["text"]
        for entry in value.values()
    )


def check_pending_comments(fields: dict[str, Any]) -> None:
    if not _held_comments(fields.get("pending_comments", {})):
        raise ValueError("pending_comments must map comment ids to an object with by and text")


def check_pending_guards(expected: dict[str, Any]) -> None:
    scope = expected.get("pending_scope", [])
    if not _listed(scope) or not all(isinstance(name, str) and name.strip() for name in scope):
        raise ValueError("if_match pending_scope must list held scope pieces")
    if not _held_comments(expected.get("pending_comments", {})):
        raise ValueError("if_match pending_comments must map comment ids to an object with by and text")


def held_scope(task: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    text = fields.get("description")
    if text is None or task.get("state") != "pr" or "pending_scope" in fields or text == task.get("description", ""):
        return fields
    pending = [*task.get("pending_scope", []), text]
    return {**fields, "description": task.get("description", ""), "pending_scope": pending}


def _authorizes_scope(by: str, text: str, authorizes: Callable[[dict[str, str]], object]) -> bool:
    return bool(authorizes({"by": by, "text": text}))


def held_comment_op(
    doc: dict[str, Any], op: dict[str, Any], ctx: ScopeContext, authorizes: Callable[[dict[str, str]], object]
) -> bool:
    if op["op"] != "add" or not op["thread"].startswith("tasks/") or not op["thread"].endswith("/comments"):
        return False
    if {"to", "notice", "outcome"} & op.keys():
        return False
    task = next((t for t in doc.get("tasks", []) if t["id"] == op["thread"].split("/")[1]), None)
    by, text = op.get("by", "operator"), op.get("text", "")
    if task is None or task.get("state") != "pr" or not _authorizes_scope(by, text, authorizes):
        return False
    pending = task.setdefault("pending_comments", {})
    if op["id"] not in pending:
        pending[op["id"]] = {"by": by, "text": text}
        ctx.dirty = True
    return True


def flush_pending_comments(task: dict[str, Any], fields: dict[str, Any], ctx: ScopeContext) -> None:
    if fields.get("pending_comments") != {} or not task.get("pending_comments"):
        return
    target, thread = f"tasks/{task['id']}", task.setdefault("comments", [])
    for entry_id, entry in task["pending_comments"].items():
        if any(e["id"] == entry_id for e in thread):
            continue
        thread.append({"id": entry_id, "by": entry["by"], "at": ctx.at, "text": entry["text"]})
        ctx.record(entry["by"], "comment added", target, id=entry_id, text=entry["text"])


def fold_refusal(task: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    fold = delivery_batching.fold_target(task, {t["id"]: t for t in tasks})
    if not fold:
        return ""
    other = next(t for t in tasks if t["id"] == fold)
    return delivery_batching.fold_message(f"task {task['id']}", fold, other.get("state", "open"), "a new task")
