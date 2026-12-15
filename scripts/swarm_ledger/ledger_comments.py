"""What agents may write in a ledger, and how an agent's status comment is kept to one per item.

Agent text is for the operator: plain words saying what was done or why it was skipped.
`check` refuses machine noise and AI-slop markers with every reason at once.
"""

import re
from collections.abc import Collection
from itertools import groupby
from typing import Any

from scripts.swarm_ledger.op_context import OpContext

LIMITS = {"comment": 50, "chat": 100, "item": 40, "priority": 20}
OUTCOMES = ("done", "blocked")
MASTER_KINDS = ("master", "slave")
SEAT_RE = re.compile(rf"(?:{'|'.join(MASTER_KINDS)})-(?:[2-9]|[1-9]\d+)@[0-9a-f]{{6}}-\d{{4,}}")
UNADDRESSED = (
    "chat is reply only: the front door master answers an operator line by its id and never writes first; "
    'every other word goes by inbox with agentihooks msg send master@<slug> "<text>"'
)
RULES = (
    ("clock time", re.compile(r"\b\d{1,2}:[\dx]{2}(?::\d{2})?(?:\.\d+)?\s?(?:Z|UTC)?\b", re.I)),
    ("date", re.compile(r"\b\d{4}-\d{2}-\d{2}\b")),
    ("commit hash", re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")),
    ("run or job id", re.compile(r"\b\d{8,}\b")),
    (
        "file name or path",
        re.compile(
            r"\b[\w-]+\.(?:py|tsx?|jsx?|json|ya?ml|md|sh|toml|cfg|ini|html|css|txt|csv)\b"
            r"|\b[\w.-]+/[\w.-]+/"
        ),
    ),
    ("code identifier", re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b|\b[a-z]{3,}\.[a-z_]{3,}\b|\b[a-z]+[A-Z]\w*\(")),
    ("label in capitals", re.compile(r"^\s*[A-Z][A-Z ]{2,}:|\b[A-Z]{2,}(?:[ ,/]+[A-Z]{2,})+\b")),
    ("dash", re.compile(r"[—–]")),
    ("arrow", re.compile(r"→|⇒|->|=>")),
    (
        "AI phrasing",
        re.compile(
            r"\b(?:delve|seamless(?:ly)?|robust|leverag\w*|comprehensive|crucial|pivotal|utili[sz]e"
            r"|furthermore|moreover|notably|holistic|streamline\w*|facilitat\w*|underscor\w*|showcas\w*"
            r"|meticulous\w*|paramount|tapestry|game[- ]changer|cutting[- ]edge|it'?s worth noting"
            r"|it is worth noting|in summary|in conclusion|key takeaway|rest assured|let me know"
            r"|i hope this helps|great question|additionally|importantly)\b",
            re.I,
        ),
    ),
)
PUNCTUATION = (("parentheses", "(", 1), ("semicolons", ";", 1))


def web_links():
    return re.compile(r"""\bhttps?://[^\s<>"']+""", re.I)


def problems(text: str, kind: str, long: bool = False, task_ids: Collection[str] = ()) -> list[str]:
    found = []
    prose = web_links().sub(" ", text)
    hash_prose = re.sub(r"[\w-]+", lambda match: " " if match.group() in task_ids else match.group(), prose)
    for name, pattern in RULES:
        match = pattern.search(hash_prose if name in ("commit hash", "run or job id") else prose)
        if match:
            found.append(f"{name} '{match.group(0).strip()}'")
    for name, mark, most in PUNCTUATION:
        if prose.count(mark) > most:
            found.append(f"{prose.count(mark)} {name}, at most {most}")
    words = len(text.split())
    if words > LIMITS[kind] and not (kind == "chat" and long):
        found.append(f"{words} words, at most {LIMITS[kind]}")
    return found


def check(text: str, kind: str, long: bool = False, task_ids: Collection[str] = (), by: str = "") -> None:
    """Refuse text that breaks the plain words rules or the word limit of its kind; a master lane author's text
    passes unchecked."""
    if master_lane(by):
        return
    found = problems(text, kind, long, task_ids)
    if found:
        raise ValueError(
            f"{kind} refused, write plain words for the operator (what was done, or why it was "
            f"skipped): {'; '.join(found)}"
        )


def master_lane(by: str) -> bool:
    """Whether an author name is a master or slave agent's whole swarm name, such as master@a1b2c3-0001, or a numbered
    master or slave seat address, such as master-2@a1b2c3-0001."""
    from scripts.swarm.naming import NAME_RE

    found = NAME_RE.fullmatch(by)
    return (found is not None and found.group(1) in MASTER_KINDS) or SEAT_RE.fullmatch(by) is not None


def can_change(entry, by, members):
    if entry.get("by") == "operator" or entry.get("deleted") or "outcome" in entry:
        return False
    return entry.get("by") == by or members.get(by, {}).get("role") == "orchestrator"


def post_status(
    thread: list[dict[str, Any]],
    by: str,
    entry_id: str,
    text: str,
    ctx: OpContext,
    target: str,
    attachments: list[dict[str, Any]] | None = None,
) -> None:
    """An agent's comment amends its own latest one on the item, unless anyone commented after it or it is a notice."""
    live = [e for e in thread if not e.get("deleted")]
    mine = next((e for e in reversed(live) if e.get("by") == by and "to" not in e), None)
    if mine is None or mine is not live[-1] or "outcome" in mine or "notice" in mine:
        if any(e["id"] == entry_id for e in thread):
            return
        thread.append({"id": entry_id, "by": by, "at": ctx.at, "text": text})
        if attachments:
            thread[-1]["attachments"] = attachments
        ctx.record(by, "comment added", target, id=entry_id, text=text)
    elif mine["text"] != text or (attachments is not None and mine.get("attachments") != attachments):
        from ledger_core import text_diff

        ctx.record(by, "comment edited", target, id=mine["id"], diff=text_diff(mine["text"], text))
        mine.update(text=text, edited_at=ctx.at)
        if attachments is not None:
            mine["attachments"] = attachments
    seen(ctx, by)


def post_outcome(thread: list[dict[str, Any]], op: dict[str, Any], ctx: OpContext, target: str) -> None:
    if not any(e["id"] == op["id"] for e in thread):
        thread.append({"id": op["id"], "by": op["by"], "at": ctx.at, "text": op["text"], "outcome": op["outcome"]})
        ctx.record(op["by"], "comment added", target, id=op["id"], text=op["text"])
    seen(ctx, op["by"])


def post_answer(thread: list[dict[str, Any]], op: dict[str, Any], ctx: OpContext, target: str) -> None:
    """An answer to the operator or a swarm notice never amends a status comment and is never amended; an answer
    naming one of his comments keeps that comment's id so the page shows it under it."""
    if not any(e["id"] == op["id"] for e in thread):
        key = "to" if "to" in op else "notice"
        entry = {"id": op["id"], "by": op["by"], "at": ctx.at, "text": op["text"], key: op[key]}
        if addressed(thread, op):
            entry["reply_to"] = op["reply_to"]
        thread.append(entry)
        ctx.record(op["by"], "comment added", target, id=op["id"], text=op["text"])
    seen(ctx, op["by"])


def seen(ctx: OpContext, by: str) -> None:
    member = ctx.meta.get("members", {}).get(by)
    if member is not None:
        member["last_seen"] = ctx.at


def check_outcome(op):
    agent_comment = op["op"] == "add" and "by" in op and op["thread"].endswith("/comments")
    if "notice" in op and (op["notice"] is not True or not agent_comment or "outcome" in op or "to" in op):
        raise ValueError("notice rides only on an agent add to a comment thread, as true, without outcome or to")
    if "outcome" not in op:
        return
    if op["outcome"] not in OUTCOMES or not agent_comment or "attachments" in op:
        raise ValueError(
            "outcome rides only on an agent add to a comment thread, as done or blocked, without attachments"
        )


def worktree(op, carries):
    if "worktree" not in op or not carries:
        return None
    folder = op["worktree"]
    if not isinstance(folder, str) or not folder.startswith("/"):
        raise ValueError("worktree must be the writer's absolute folder path")
    return folder


def refused(text: str, kind: str, where: str, ctx: OpContext) -> bool:
    found = problems(text, kind)
    if found:
        ctx.refused.append(f"{where} refused: {'; '.join(found)}")
    return bool(found)


def addressed(thread, op):
    return any(e["id"] == op.get("reply_to") and e.get("by") == "operator" and not e.get("deleted") for e in thread)


def agent_thread_op(thread: list[dict[str, Any]], op: dict[str, Any], ctx: OpContext, target: str, noun: str) -> bool:
    by, text = op["by"], op.get("text", "")
    if op.get("attachments") and by not in ctx.meta.get("members", {}):
        return False
    if op["op"] == "add" and "outcome" in op:
        post_outcome(thread, op, ctx, target)
        return True
    if op["op"] == "add" and noun == "comment" and {"to", "notice"} & op.keys():
        post_answer(thread, op, ctx, target)
        return True
    if op["op"] == "add" and noun == "comment":
        post_status(thread, by, op["id"], text, ctx, target, op.get("attachments"))
        return True
    if op["op"] == "add":
        if noun == "message" and not addressed(thread, op):
            ctx.refused.append(f"{by} message refused: {UNADDRESSED}")
            return False
        if not any(e["id"] == op["id"] for e in thread):
            from ledger_core import new_entry

            thread.append(new_entry(op, by, ctx.at, text))
            if op.get("attachments"):
                thread[-1]["attachments"] = op["attachments"]
            ctx.record(by, f"{noun} added", target, id=op["id"], text=text)
        return True
    entry = next((e for e in thread if e["id"] == op["id"]), None)
    if entry is None or not can_change(entry, by, ctx.meta.get("members", {})):
        return False
    from ledger_core import text_diff

    if op["op"] == "edit" and text != entry["text"]:
        ctx.record(by, f"{noun} edited", target, id=entry["id"], diff=text_diff(entry["text"], text))
        entry.update(text=text, edited_at=ctx.at)
    elif op["op"] == "delete":
        ctx.record(by, f"{noun} deleted", target, id=entry["id"], text=entry["text"])
        entry.update(text="", deleted=True, edited_at=ctx.at)
    return True


def audit_item(where, item, task_ids=()):
    rows = []
    if "text" in item and problems(item["text"], "item", task_ids=task_ids):
        rows.append((where, "text", "", problems(item["text"], "item", task_ids=task_ids)))
    counts = []
    live = (entry for entry in item.get("comments", []) if not entry.get("deleted"))
    for by, entries in groupby(live, key=lambda entry: entry["by"]):
        if by == "operator":
            continue
        count = 0
        for entry in entries:
            count += "to" not in entry
            if problems(entry["text"], "comment", task_ids=task_ids):
                rows.append((where, entry["id"], by, problems(entry["text"], "comment", task_ids=task_ids)))
        counts.append((by, count))
    rows += [(where, "-", by, [f"{n} comments, keep one status"]) for by, n in counts if n > 1]
    return rows


def audit(doc):
    """Every agent-written text the filter would refuse today, as (where, entry id, author, reasons)."""
    rows = []
    task_ids = tuple(task["id"] for task in doc.get("tasks", []))
    for name in ("phases", "questions", "followups"):
        for item in doc.get(name, []):
            rows += audit_item(f"{name}/{item['id']}", item, task_ids)
    for entry in doc.get("chat", []):
        if (
            not entry.get("deleted")
            and entry.get("by") != "operator"
            and problems(entry["text"], "chat", task_ids=task_ids)
        ):
            rows.append(("chat", entry["id"], entry["by"], problems(entry["text"], "chat", task_ids=task_ids)))
    return rows
