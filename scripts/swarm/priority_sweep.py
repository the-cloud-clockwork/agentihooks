"""Priorities that clear themselves on the tick, so the operator never clears the list by hand.

The sweep clears an agent's priority whose item is done, out of scope, merged or gone. Then each new comment, answer or
chat line on an item that carries a priority asks the classifier whether that write resolves what the priority
asks. A yes clears it, then notes the reason on the item, closes a follow-up and records an operator comment on a
question as its answer; a clear the ledger refuses does none of these and is sent again on the next pass. A no or a
silent classifier leaves it. A priority that waits on an operator decision, a question,
a merge approval or a follow-up flagged for him, and one a master or dispatcher seat handed to him by raising it under
its own name, counts only the operator's writes, a verified master relay among them; an agent's write on it is never
judged.
"""

import json
import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from typing import Any

from hooks.classifier import ClassifierError, code_rules, decide, runner
from scripts.swarm import ledger_events, naming
from scripts.swarm.ledger_client import LedgerRefused

PURPOSE = "priority-resolve"
DISPATCHER = "dispatcher"
CURSOR = "priority-cursor"
REFUSED = "priority-refused"
JUDGED = "comments, answers and chat lines that might resolve a priority"
PATH = re.compile(r"([a-z]+)/([^/]+)")
CLEARED = "Priority cleared by the swarm: {reason}."
OPERATOR = "operator"
SELF = ("swarm", "ledger")
WRITES = {
    "comment added": "comment",
    "comment edited": "comment",
    "answer added": "answer",
    "answer edited": "answer",
    "message added": "chat line",
}


@dataclass(frozen=True)
class Write:
    by: str
    kind: str
    target: str
    text: str
    at: int = 0

    @property
    def who(self):
        return "the operator" if self.by == OPERATOR else "an agent"


def priority_pass(
    store: Any,
    slug: str,
    doc: dict[str, Any],
    ledger: Any,
    judge: Callable[..., Any] | None = None,
    github: Callable[[str], Any] | None = None,
) -> list[str]:
    """Clear the stale priorities of ``doc`` and those an earlier pass was refused in one batched write, then those a
    new write resolves; return what it did, without the clears the ledger refused."""
    judge, github = judge or decide, github or ledger_events.view
    rows, key = doc.get("priorities", []), store.key(slug, REFUSED)
    stale = list(sweep(doc, rows, github))
    gone = {row["id"] for row, _ in stale}
    kept: dict[str, dict[str, Any]] = json.loads(store.redis.get(key) or "{}")
    again = [found for found in _refused(doc, rows, kept) if found[0]["id"] not in gone]
    clears = [*stale, *((row, reason) for row, _, reason in again)]
    refused: set[str] = set()
    if clears:
        refused = ledger.clear_priorities(slug, [(row["id"], reason) for row, reason in clears])
    actions = [_cleared(row, reason) for row, reason in clears if row["id"] not in refused]
    left = {row["id"]: kept[row["id"]] for row, _, _ in again if row["id"] in refused}
    if left != kept:
        store.redis.set(key, json.dumps(left))
    for row, write, reason in again:
        if row["id"] not in left:
            gone.add(row["id"])
            _settle(slug, doc, ledger, row, write, reason)
    judged = set()
    for row, write in _writes(doc, rows, ledger_events.new_events(store, slug, doc, CURSOR, JUDGED)):
        if row["id"] in gone or (row["id"], write.text) in judged:
            continue
        judged.add((row["id"], write.text))
        yes = _judge(doc, row, write, judge)
        if yes is not None:
            reason = (
                f"the classifier judged that the {write.kind} from {write.who} resolves it, at probability {yes:.2f}"
            )
            if _resolve(slug, doc, ledger, row, write, reason):
                actions.append(_cleared(row, reason))
                changed = left.pop(row["id"], None)
            else:
                changed = left[row["id"]] = {"write": asdict(write), "reason": reason}
            if changed:
                store.redis.set(key, json.dumps(left))
            gone.add(row["id"])
    return actions


def sweep(
    doc: dict[str, Any], rows: list[dict[str, Any]], github: Callable[[str], Any]
) -> Iterator[tuple[dict[str, Any], str]]:
    """Yield each row of ``rows`` the ledger did not derive whose item is gone, out of scope, done or merged, with why."""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        if not row.get("derived"):
            name, item_id = _split(row["item"])
            if name not in found:
                found[name] = {item["id"]: item for item in reversed(doc.get(name, []))}
            reason = _stale(found[name].get(item_id), github)
            if reason:
                yield row, reason


def _stale(item, github):
    if not item:
        return "its item is gone"
    if item.get("out_of_scope"):
        return "its item is out of scope"
    if item.get("done") or item.get("state") == "done":
        return "its item is done"
    if item.get("state") == "pr" and item.get("pr_url"):
        found = github(item["pr_url"])
        if found is not None and found.state == "MERGED":
            return "its pull request merged"
    return None


def _item(doc, path):
    name, item_id = _split(path)
    return next((i for i in doc.get(name, []) if i["id"] == item_id), {})


def _split(path):
    return PATH.fullmatch(path).groups()


def _writes(
    doc: dict[str, Any], rows: list[dict[str, Any]], events: list[dict[str, Any]]
) -> Iterator[tuple[dict[str, Any], Write]]:
    for event in events:
        kind = WRITES.get(event["kind"])
        if kind is None or event["by"] in SELF:
            continue
        write = Write(event["by"], kind, event["target"], _text(doc, event), event["at"])
        if not write.text.strip():
            continue
        for row in rows:
            if row["at"] <= event["at"] and _about(row, write) and _counts(doc, row, write):
                yield row, write


def _counts(doc, row, write):
    found = naming.parse(row.get("by"))
    master = found is not None and found.kind == "master"
    return write.by == OPERATOR or not (master or operator_only(doc, row))


def operator_only(doc, row):
    return handed(row) or _operator_decides(row["item"], _item(doc, row["item"]))


def handed(row):
    found = naming.parse(row.get("by"))
    return found is not None and found.kind == DISPATCHER


def _operator_decides(path: str, item: dict[str, Any]) -> bool:
    name = _split(path)[0]
    if name == "questions":
        return True
    if name == "tasks":
        return item.get("awaiting") == "approval"
    return name == "followups" and bool(item.get("needs_operator"))


def _text(doc, event):
    if "text" in event:
        return event["text"]
    item = _item(doc, event["target"])
    entries = item.get("comments", []) + item.get("answers", [])
    return next((e["text"] for e in entries if e["id"] == event["id"]), "")


def _about(row, write):
    if write.target != "chat":
        return write.target == row["item"]
    item_id = _split(row["item"])[1]
    return re.search(rf"(?<![\w-]){re.escape(item_id)}(?![\w-])", write.text) is not None


def _subject(doc, path):
    item = _item(doc, path)
    return item.get("title") or item.get("text") or path


def _judge(doc, row, write, judge):
    subject = _subject(doc, row["item"])
    state = {
        "item": subject,
        "priority": row["text"],
        "write": {"by": write.who, "kind": write.kind, "text": write.text},
    }
    params = {"kind": write.kind, "subject": subject, "priority": row["text"]}
    try:
        output = runner.run(PURPOSE, state, params, decider=judge)
    except ClassifierError:
        return None
    return _probable(output.raw.answers, output.thresholds["probability"])


def _probable(answers, threshold) -> float | None:
    yes = answers["resolves"].noul
    return yes if yes is not None and yes >= threshold else None


def _verdicts(definition, state, params, answers):
    return {"resolves": _probable(answers, definition.thresholds["probability"]) is not None}


RULE = code_rules.CodeRule(code_rules.asked, _verdicts, {"resolves": (True, False)}, {"resolves": False})


def _resolve(slug: str, doc: dict[str, Any], ledger: Any, row: dict[str, Any], write: Write, reason: str) -> bool:
    """Clear ``row`` and settle its item, or name it in the log and return False when the ledger refuses the clear."""
    try:
        ledger.clear_priority(slug, row["id"], reason)
    except LedgerRefused as exc:
        print(f"priority {row['id']} not cleared, the ledger refused it: {exc}", file=sys.stderr)
        return False
    _settle(slug, doc, ledger, row, write, reason)
    return True


def _refused(
    doc: dict[str, Any], rows: list[dict[str, Any]], kept: dict[str, dict[str, Any]]
) -> Iterator[tuple[dict[str, Any], Write, str]]:
    """Yield each clear of ``kept`` as its row, write and reason, without one whose priority is gone, was raised again
    after the write or no longer counts it."""
    for row in rows:
        if found := kept.get(row["id"]):
            write = Write(**found["write"])
            if row["at"] <= write.at and _counts(doc, row, write):
                yield row, write, found["reason"]


def _settle(slug: str, doc: dict[str, Any], ledger: Any, row: dict[str, Any], write: Write, reason: str) -> None:
    """Comment that ``row`` was cleared, close its follow-up and record an operator comment as its question's answer."""
    text = CLEARED.format(reason=reason)
    if _item(doc, row["item"]).get("state") == "blocked":
        ledger.comment_cleared(slug, row["item"], text, reason)
    else:
        ledger.comment_item(slug, row["item"], text)
    name = _split(row["item"])[0]
    if name == "followups":
        ledger.mark_done(slug, row["item"])
    if name == "questions" and write.by == OPERATOR and write.kind == "comment":
        ledger.answer_as_operator(slug, row["item"], write.text)


def _cleared(row, reason):
    return f"cleared the priority on {row['item']}: {reason}"
