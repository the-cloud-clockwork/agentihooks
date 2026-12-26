"""Relay: the master posts a decision the operator gave it in its own pane, as the operator's entry.

A question takes it as an answer, any other item as a comment, and the notes list as a new note.
Only the ledger's orchestrator may relay, and only words the hooks recorded from the operator in a master
or planner session of its swarm, at any time;
the entry carries those words, of any length and in any wording.
"""

import re
from collections.abc import Callable
from typing import Any

from scripts.swarm_ledger import ledger_tasks, ports
from scripts.swarm_ledger.op_context import OpContext

ITEM_RE = re.compile(r"^((phases|questions|followups|tasks|notes)/[^/]+|notes)$")
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
OPS = ("relay",)
RELAYED_FROM = "master pane"
MARKS = ("relayed_by", "relayed_from", "quote")
MAX_TEXT = 20000


def check(op):
    by = op.get("by")
    if not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator":
        raise ValueError("relay needs by, the relaying agent's name")
    if not ITEM_RE.match(str(op.get("item"))):
        raise ValueError("relay needs item <list>/<id>")
    text = op.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError(f"relay needs text up to {MAX_TEXT} characters")
    if not isinstance(op.get("quote"), str) or not op["quote"].strip():
        raise ValueError("relay needs quote, the operator's words")


def refuse_marks(op: dict[str, Any]) -> None:
    """Refuse a thread op its writer sent with the marks of a relay, which only a verified relay stores."""
    if not op.keys().isdisjoint(MARKS):
        raise ValueError(f"only a relay carries {', '.join(MARKS)}")


def watched_masters(by: str) -> list[str]:
    from scripts.doctor.priming import TEMPLATE
    from scripts.storage.errors import StoreError

    operator_words = ports.hooks().operator_words
    RedisStore, SwarmError = ports.swarm().store.RedisStore, ports.swarm().store.SwarmError

    redis = ports.swarm().store.shared_client()
    if redis is None:
        return []
    store = RedisStore(redis)
    try:
        slug = store.names.slug_of(by)
        watched = store.peer(slug)
        if not watched or store.config(slug).template != TEMPLATE:
            return []
        code = store.names.code_of(watched)
    except (StoreError, SwarmError):
        return []
    return operator_words.recorded(f"master@{code}-*") if code else []


def speakers(by):
    """Every address of the relaying agent, then every master and planner of its swarm with recorded words."""
    operator_words = ports.hooks().operator_words
    addresses, parse = ports.swarm().naming.addresses, ports.swarm().naming.parse

    names = addresses(by)
    codes = sorted({agent.code for agent in map(parse, names) if agent})
    crew = [n for code in codes for kind in ("master", "planner") for n in operator_words.recorded(f"{kind}@{code}-*")]
    return list(dict.fromkeys([*names, *crew, *watched_masters(by)]))


def _first(read: Callable[..., str], by: str, quote: str, within: float | None, now: float | None = None) -> str:
    """What the reader finds for the quote with the first speaker of the relaying agent's swarm who has it."""
    return next((words for name in speakers(by) if (words := read(name, quote, now=now, within=within))), "")


def verified(by: str, quote: str, within: float | None = None) -> str:
    """The quoted span, as the operator typed it, of recorded words from any master or planner of the relaying agent's swarm."""
    if len(quote.split()) < 3:
        return ""
    typed = _first(ports.hooks().operator_words.matching, by, quote, within)
    found = re.search(r"\s+".join(map(re.escape, quote.split())), typed, re.IGNORECASE)
    return found.group(0) if found else ""


def recorded(by: str, quote: str, within: float | None = None, now: float | None = None) -> str:
    """The whole recorded message, pasted blocks included, in which the operator typed the quote, from any master or
    planner of the relaying agent's swarm."""
    return _first(ports.hooks().operator_words.message, by, quote, within, now)


def relayed(op, meta) -> str:
    """The operator's words an op quotes, when its author is the ledger's orchestrator and the hooks recorded them."""
    master = meta["members"].get(op["by"], {}).get("role") == "orchestrator"
    return verified(op["by"], op["quote"]) if master else ""


def orchestrator(op: dict[str, Any], ctx: OpContext, what: str) -> bool:
    """Whether the op's author is the ledger's orchestrator, with the refusal recorded on ctx when it is not."""
    if ctx.meta["members"].get(op["by"], {}).get("role") == "orchestrator":
        return True
    ctx.refused.append(f"{what} on {op['item']} refused: {op['by']} is not an orchestrator of this ledger")
    return False


def orchestrator_words(op: dict[str, Any], ctx: OpContext, what: str = "relay") -> str:
    """The verified quoted span of an orchestrator's op, or empty with the refusal recorded on ctx."""
    if not orchestrator(op, ctx, what):
        return ""
    words = verified(op["by"], op["quote"])
    if not words:
        ctx.refused.append(
            f"{what} on {op['item']} refused: the server could not verify at least three quoted operator words "
            "in its recorded prompts or answers"
        )
    return words


def marks_of(op: dict[str, Any], proof: dict[str, str]) -> dict[str, str]:
    """The marks an entry relayed for the operator carries, in the order they are stored: who relayed it, from where,
    then the proof it rests on, his quoted words or the entry he wrote."""
    return {"relayed_by": op["by"], "relayed_from": RELAYED_FROM, **proof}


def add_note(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    """A new operator note carrying the orchestrator's relayed text and the operator's verified words."""
    if any(n["id"] == op["id"] for n in doc["notes"]):
        return True
    words = orchestrator_words(op, ctx)
    if not words:
        return False
    marks = marks_of(op, {"quote": words})
    text = op["text"].strip()
    doc["notes"].append({"id": op["id"], "by": "operator", "at": ctx.at, "text": text, "comments": [], **marks})
    ctx.record("operator", "note added", "", id=op["id"], text=text, **marks)
    ctx.stamp("notes", "operator")
    return True


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    if op["item"] == "notes":
        return add_note(doc, op, ctx)
    name, item_id = op["item"].split("/")
    item = next((i for i in doc[name] if i["id"] == item_id), None)
    if item is None:
        ctx.refused.append(f"relay on {op['item']} refused: the entry does not exist")
        return False
    thread = "answers" if name == "questions" else "comments"
    if any(e["id"] == op["id"] for e in item[thread]):
        return True
    words = orchestrator_words(op, ctx)
    if not words:
        return False
    marks = marks_of(op, {"quote": words})
    text = op["text"].strip()
    held = {"op": "add", "thread": f"{op['item']}/{thread}", "id": op["id"], "text": text, **marks}
    if ledger_tasks.held_comment_op(doc, held, ctx):
        return True
    item[thread].append({"id": op["id"], "by": "operator", "at": ctx.at, "text": text, **marks})
    noun = "answer" if thread == "answers" else "comment"
    ctx.record("operator", f"{noun} added", op["item"], id=op["id"], text=text, **marks)
    ctx.stamp(f"{op['item']}/{thread}", "operator")
    return True
