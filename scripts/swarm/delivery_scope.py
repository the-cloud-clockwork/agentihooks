from collections.abc import Callable
from typing import Any, Concatenate, Protocol, TypeGuard

from scripts.swarm import naming

type Piece = str | dict[str, str]


class ScopeContext(Protocol):
    at: int
    dirty: bool
    record: Callable[Concatenate[str, str, str, ...], None]


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _listed(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _held_comments(value: object) -> bool:
    fields = {"by", "text"}
    relayed = fields | {"relayed_by", "relayed_from", "quote"}
    return _mapping(value) and all(
        _mapping(entry)
        and set(entry) in (fields, relayed)
        and all(isinstance(part, str) and part for part in entry.values())
        for entry in value.values()
    )


def _pending_release(value: object) -> bool:
    return _mapping(value) and (
        not value
        or set(value) == {"id", "address", "text"}
        and all(isinstance(part, str) and part.strip() for part in value.values())
    )


def check_pending_comments(fields: dict[str, Any]) -> None:
    if not _held_comments(fields.get("pending_comments", {})):
        raise ValueError("pending_comments must map comment ids to an object with by and text")
    if not _pending_release(fields.get("pending_release", {})):
        raise ValueError("pending_release must hold id, address and text")


def check_release_writer(by: str, fields: dict[str, Any]) -> None:
    """Refuse the release message of a task, which the swarm sends in its own name, from any other lane."""
    if "pending_release" in fields and by != "swarm" and not naming.master_lane(by):
        raise ValueError(f"{by} cannot set pending_release: only the swarm, a master or a slave writes it")


def _held_piece(value: object) -> bool:
    """Whether a held scope piece is plain text, the shape before writers were stored, or a writer with a text."""
    parts = list(value.values()) if _mapping(value) and set(value) == {"by", "text"} else [value]
    return all(isinstance(part, str) and part.strip() for part in parts)


def _held_pieces(value: object) -> bool:
    return _listed(value) and all(_held_piece(piece) for piece in value)


def check_pending_scope(fields: dict[str, Any]) -> None:
    if not _held_pieces(fields.get("pending_scope", [])):
        raise ValueError("pending_scope must list held scope pieces")


def check_pending_guards(expected: dict[str, Any]) -> None:
    if not _held_pieces(expected.get("pending_scope", [])):
        raise ValueError("if_match pending_scope must list held scope pieces")
    if not _held_comments(expected.get("pending_comments", {})):
        raise ValueError("if_match pending_comments must map comment ids to an object with by and text")
    if not _pending_release(expected.get("pending_release", {})):
        raise ValueError("if_match pending_release must hold id, address and text")


def held_scope(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    """Hold a new description of a task with an open pull request, unless the swarm settles the batch with it."""
    text = fields.get("description")
    if text is None or task.get("state") != "pr" or text == task.get("description", ""):
        return fields
    if by == "swarm" and "pending_scope" in fields:
        return fields
    pending = [*fields.get("pending_scope", task.get("pending_scope", [])), text]
    return {**fields, "description": task.get("description", ""), "pending_scope": pending}


def scope_refusal(task: dict[str, Any], fields: dict[str, Any], by: str) -> str:
    """Why a write on the scope of a task is refused: it clears the description while a pull request is open, or a
    writer other than the swarm, a master or a slave takes a held piece out."""
    text, sent = fields.get("description"), fields.get("pending_scope")
    cleared = text is not None and not text.strip() and text != task.get("description", "")
    if cleared and task.get("state") == "pr":
        return f"tasks/{task['id']}: the description cannot be cleared while its pull request is open"
    if sent is None or by == "swarm" or naming.master_lane(by):
        return ""
    left = [*sent]
    for piece in task.get("pending_scope", []):
        if piece not in left:
            return f"{by} cannot take a held piece out of pending_scope: only the swarm, a master or a slave does"
        left.remove(piece)
    return ""


def piece_text(piece: Piece) -> str:
    return piece if isinstance(piece, str) else piece["text"]


def signed_scope(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    """Sign each scope piece the write adds with its writer; every copy already held stays as it is."""
    if not fields.get("pending_scope"):
        return fields
    held = [*task.get("pending_scope", [])]
    signed: list[Piece] = []
    for piece in fields["pending_scope"]:
        if piece in held:
            held.remove(piece)
            signed.append(piece)
        else:
            signed.append({"by": by, "text": piece_text(piece)})
    return {**fields, "pending_scope": signed}


def _authorizes_scope(
    by: str, text: str, authorizes: Callable[[dict[str, str]], object], marks: dict[str, str]
) -> bool:
    return bool(authorizes({"by": by, "text": text, **marks}))


def held_comment_op(
    doc: dict[str, Any], op: dict[str, Any], ctx: ScopeContext, authorizes: Callable[[dict[str, str]], object]
) -> bool:
    if op["op"] != "add" or not op["thread"].startswith("tasks/") or not op["thread"].endswith("/comments"):
        return False
    if {"to", "notice", "outcome"} & op.keys():
        return False
    task = next((t for t in doc.get("tasks", []) if t["id"] == op["thread"].split("/")[1]), None)
    by, text = op.get("by", "operator"), op.get("text", "")
    marks = {key: op[key] for key in ("relayed_by", "relayed_from", "quote") if key in op}
    if task is None or task.get("state") != "pr" or not _authorizes_scope(by, text, authorizes, marks):
        return False
    pending = task.setdefault("pending_comments", {})
    if op["id"] not in pending:
        pending[op["id"]] = {"by": by, "text": text, **marks}
        ctx.dirty = True
    return True


def signed_comments(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    """Sign each held comment the write adds or changes with its writer; one sent back unchanged keeps its author."""
    if not fields.get("pending_comments"):
        return fields
    held = task.get("pending_comments", {})
    signed = {
        entry_id: entry if held.get(entry_id) == entry else {"by": by, "text": entry["text"]}
        for entry_id, entry in fields["pending_comments"].items()
    }
    return {**fields, "pending_comments": signed}


def flush_pending_comments(task: dict[str, Any], fields: dict[str, Any], ctx: ScopeContext) -> None:
    if fields.get("pending_comments") != {} or not task.get("pending_comments"):
        return
    target, thread = f"tasks/{task['id']}", task.setdefault("comments", [])
    for entry_id, entry in task["pending_comments"].items():
        if any(e["id"] == entry_id for e in thread):
            continue
        thread.append({"id": entry_id, **entry, "at": ctx.at})
        details = {key: value for key, value in entry.items() if key != "by"}
        ctx.record(entry["by"], "comment added", target, id=entry_id, **details, released=True)
