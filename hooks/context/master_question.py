"""A master never waits on a question the operator is not there to answer: when he has not typed in the master pane for
ten minutes, the question tool is denied before it opens and each question goes to his Priorities as a ledger question."""

import hashlib
import os
import re
import time
from collections.abc import Mapping
from typing import Any

from hooks.context import master_coding, operator_mode
from hooks.observability.transcript import iter_complete_records

WINDOW_SEC = 600
GATE = "question"
MOVED = (
    "The operator has not typed in this pane for ten minutes, so the question tool did not open and your questions "
    "were moved to his Priorities as ledger questions: {asked} Do not ask them again. Keep working and act on his "
    "answers when they land."
)


def _worker(payload: dict[str, Any]) -> bool:
    session = payload.get("session_id")
    return bool(
        session
        and not payload.get("agent_id")
        and operator_mode._attached(os.environ, session)
        and not master_coding.is_master(session)
        and not operator_mode.present(session)
    )


def start(payload: dict[str, Any]) -> None:
    if _worker(payload):
        from hooks.common import inject_context

        slug, _ = operator_mode._binding(os.environ, payload["session_id"])
        inject_context(
            f'{operator_mode.WORKER_ROUTE} Send questions with agentihooks msg send master@{slug} "<question>".',
            also_log=False,
            skip_compression=True,
        )


def _pane_question(text: str) -> bool:
    text = re.sub(r"```.*?(?:```|$)", "", text, flags=re.DOTALL)
    text = re.sub(r"(?m)^\s*>.*$", "", text).strip()
    last = text.rsplit("\n\n", 1)[-1]
    if re.search(
        r"(?i)^(?:(?:sent|forwarded|routed|asked)\b[^\n]*\bmaster(?:@\S+)?"
        r"|(?:question (?:for|to) |to )?master(?:@[^\s,:]+)?[:,])",
        last,
    ):
        return False
    return bool(
        re.search(r"\?[\s*_\"'”’)]*$", last)
        or re.search(
            r"(?i)\b(?:type|reply|say|enter|confirm|approve)\b[^\n]{0,160}"
            r"\b(?:yes|no|confirmation|approval|continue|proceed|pane|password)\b"
            r"|\b(?:waiting|awaiting|need|pending)\b[^\n]{0,80}\byour\b[^\n]{0,40}"
            r"\b(?:confirmation|approval|response|reply|input)\b"
            r"|\blet me know\b",
            last,
        )
    )


def stop(payload: dict[str, Any]) -> str:
    if payload.get("stop_hook_active") or not _worker(payload):
        return ""
    from hooks.context import operator_expiry
    from hooks.context.master_checkpoints import transcript_answer

    session = payload["session_id"]
    with operator_expiry.state_lock(session):
        state = operator_mode._load(session)
        if state.get("pane_question_told"):
            return ""
        text = payload.get("last_assistant_message") or transcript_answer(str(payload.get("transcript_path") or ""), 0)
        if not _pane_question(text):
            return ""
        operator_mode._save(session, {**state, "pane_question_told": True})
    slug, _ = operator_mode._binding(os.environ, session)
    return (
        "This worker pane has no operator to answer its question. Decide within your authority or send it with "
        f'agentihooks msg send master@{slug} "<question>". Continue independent work. '
        "A ledger verified relay of quoted operator words needs no repeated pane confirmation. "
        "Keep every existing protected authorization and password guard."
    )


def move(
    payload: dict[str, Any],
    ledger: Any = None,
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
    store: Any = None,
) -> str:
    """The denial naming the moved questions, or empty when the question tool may open; each decision is a gate log
    row naming the operator's last typed turn it read, and an opened prompt's questions are held for the tick. A ledger
    that takes no question gives the plain refusal."""
    from scripts.swarm.store import SwarmError

    session = payload.get("session_id")
    if payload.get("tool_name") != operator_mode.QUESTION_TOOL or not master_coding.is_master(session):
        return ""
    now = time.time() if now is None else now
    slug, name = operator_mode._binding(os.environ if environ is None else environ, session)
    typed = operator_mode._load(session).get("turn_at")
    questions = [q for q in (payload.get("tool_input") or {}).get("questions") or [] if q.get("question")]
    if _recent(typed, now):
        _record(slug, name, "count", f"opened: the operator typed {_ago(typed, now)}", now)
        _hold(slug, name, questions, store)
        return ""
    if not questions or not _deliberate(payload):
        _record(slug, name, "count", f"left to the operator presence check: typed {_ago(typed, now)}", now)
        return ""
    if ledger is None:
        from scripts.swarm.ledger_client import LedgerClient

        ledger = LedgerClient()
    try:
        for question in questions:
            text = _text(question)
            ledger.question(slug, text, name, hashlib.sha256(f"{session}:{typed}:{text}".encode()).hexdigest()[:32])
    except SwarmError as error:
        reason = f"not moved: the operator typed {_ago(typed, now)}, and the ledger took no question: {error}"
        _record(slug, name, "deny", reason, now)
        return operator_mode.MASTER_ASK_REFUSAL
    _record(slug, name, "deny", f"moved {len(questions)} questions: the operator typed {_ago(typed, now)}", now)
    return MOVED.format(asked=" ".join(q["question"] for q in questions))


def refusal(payload: dict[str, Any], now: float | None = None) -> str:
    """The refusal of a master's question tool when the operator has not typed in the pane inside the window, on the
    paths move leaves to the presence check."""
    session = payload.get("session_id")
    if payload.get("tool_name") != operator_mode.QUESTION_TOOL or not master_coding.is_master(session):
        return ""
    now = time.time() if now is None else now
    return "" if _recent(operator_mode._load(session).get("turn_at"), now) else operator_mode.MASTER_ASK_REFUSAL


def _recent(typed: float | None, now: float) -> bool:
    return typed is not None and now - typed < WINDOW_SEC


def _hold(slug: str, name: str, questions: list[dict[str, Any]], store: Any) -> None:
    from scripts.swarm import master_questions
    from scripts.swarm.store import Unreachable, connect
    from scripts.swarm.store_faults import StoreError

    if slug == "<slug>" or not questions:
        return
    try:
        master_questions.hold(store or connect(), slug, name, [_text(q) for q in questions])
    except (Unreachable, StoreError):
        _record(slug, name, "count", "opened but not held for the tick: the swarm store was unreachable", time.time())


def _ago(typed: float | None, now: float) -> str:
    if typed is None:
        return "never since his last turn ended"
    return f"at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(typed))}, {int(now - typed)} seconds ago"


def _record(slug: str, name: str, kind: str, reason: str, now: float) -> None:
    from scripts.gates import log
    from scripts.gates.base import Who

    if slug != "<slug>":
        row = log.Row.of(
            GATE, kind, Who(name=name, task="master"), operator_mode.QUESTION_TOOL, reason, int(now * 1000)
        )
        log.append(slug, row)


def _deliberate(payload: dict[str, Any]) -> bool:
    transcript = payload.get("transcript_path")
    if not transcript or not payload.get("tool_use_id"):
        return False
    try:
        for record, _ in iter_complete_records(transcript, 0):
            if (
                record is not None
                and record.get("type") == "assistant"
                and record.get("sessionId") == payload["session_id"]
                and record.get("isSidechain") is False
                and _matches_call(record.get("message") or {}, payload)
            ):
                return True
    except OSError:
        return False
    return False


def _matches_call(message: dict[str, Any], payload: dict[str, Any]) -> bool:
    if message.get("role") != "assistant":
        return False
    return any(
        block.get("type") == "tool_use"
        and block.get("id") == payload["tool_use_id"]
        and block.get("name") == payload["tool_name"]
        and block.get("input") == payload["tool_input"]
        for block in message.get("content") or []
        if isinstance(block, dict)
    )


def _text(question: dict[str, Any]) -> str:
    labels = [o["label"] for o in question.get("options") or [] if o.get("label")]
    options = f" Options: {'; '.join(labels)}." if labels else ""
    return f"{question['question']}{options}"
