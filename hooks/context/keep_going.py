"""The operator's typed keep going: it lifts a master session's context limit until he types an order to hand off.

Only his own words in the master pane count, the last phrase of a message wins, and the state is one file per session.
"""

import re
import sys
from pathlib import Path
from typing import Any

from hooks import common
from hooks.context import master_coding

HAND = r"(?:hand[\s-]?(?:off|of|over)|handoof|hanoff|hanov)"
END = r"(?=\s*(?:$|[.,;:!)'\"\n]|(?:and|then|please|again|now|immediately|right|but|so|because)\b))"
KEEP = re.compile(r"\bke+p\s+(?:on\s+)?(?:go|push)(?:ing|in|ign|ng)(?![\w-])", re.IGNORECASE)
HANDOFF = re.compile(
    rf"\b(?:continue\s+(?:with\s+)?(?:(?:the|your)\s+)?{HAND}{END}"
    rf"|do\s+(?:(?:the|your|a)\s+)?{HAND}\s+(?:right\s+)?now\b(?!\s+(?:for|to|of)\b)"
    rf"|{HAND}\s+(?:(?:right\s+)?now|on){END})",
    re.IGNORECASE,
)
DELIVERY = r"<(teammate-message|agent-message|cross-session-message|task-notification|channel|system-reminder)\b"
DELIVERED = re.compile(r"\s*" + DELIVERY)
OTHERS_WORDS = (
    re.compile(r"<pasted_content( [^>]*)>.*?(?:</pasted_content\1>|\Z)", re.DOTALL),
    re.compile(DELIVERY + r".*?(?:</\1>|\Z)", re.DOTALL),
    re.compile(r"```.*?(?:```|\Z)", re.DOTALL),
    re.compile(r"^[ \t]*>.*$", re.MULTILINE),
)
QUOTES = "'\"`‘’“”"
SENTENCE = re.compile(r"[.;!?\n]")
CLAUSE = re.compile(r"[,:]")
REPORTED = re.compile(
    r"\b(?:until|till|unless|if|when|whenever|once)\s+(?:i|we)\s+(?:say|type|tell|write|order|give|ask)\b",
    re.IGNORECASE,
)
OTHERS_HANDOFF = re.compile(
    r"\b(?:(?:tell|ask|remind|want|need)\s+(?!you(?:rself)?\b)\S.*\s+to"
    r"|(?!(?:you|u|we|i)\b)[\w@-]+\s+(?:should|must|can|will|could|has\s+to|needs\s+to))\s*$",
    re.IGNORECASE,
)
NAMED = re.compile(r"\b(?:the|a|an|your|my)\s+$", re.IGNORECASE)
REQUEST = re.compile(r"\b(?:can|could|will|would)\s+(?:you|u|we)\s+(?:please\s+|just\s+)?$", re.IGNORECASE)
ASKED_BACK = re.compile(r"\b(?:why\s+(?:did|do|does|are|is|would)|did\s+(?:you|it|they|we))\b", re.IGNORECASE)
QUESTION = re.compile(
    r"\b(?:what|why|how|who|where|which|when|is|are|was|were|did|does|should|shall|do\s+(?:i|we|you|they))\b",
    re.IGNORECASE,
)
NEGATION = re.compile(
    r"\w+n['’]t|(?:do|does|did|should|must|can|could|would|will)nt|cant|wont|donot|not|cannot|never|without|nor",
    re.IGNORECASE,
)
NO_BEFORE = ("need", "more", "longer", "reason", "hand")
TURNS = re.compile(
    r"stop|hand\w*|hanoff|hanov|quit|pause|wait|worry|give|keep|done|finished|ready|yet|enough|over|problem|sure|care"
    r"|but|and|so|just|instead",
    re.IGNORECASE,
)
REACH = 5
OPEN_NOTICE = (
    "Keep going: the operator lifted the context limit for this session and its sub agents. No handoff is prepared or "
    "asked for its context until he types continue with handoff, do the handoff now, handoff on or handoff now. "
    "Confirm it to him in one line and keep working."
)


def _path(session_id: str) -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "keep_going" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".on")


def held(session_id: str | None) -> bool:
    """Whether the operator lifted the context limit of this session; a state that cannot be read leaves it on."""
    try:
        return bool(session_id) and _path(session_id).is_file()
    except OSError:
        return False


def _denied(clause: str, phrase: str) -> bool:
    """Whether a negation within reach before the phrase governs it, with no word between them that turns the order."""
    words = clause.split()[-REACH:]
    following = phrase.lower()
    for word in reversed(words):
        if NEGATION.fullmatch(word) or (word.lower() == "no" and following.startswith(NO_BEFORE)):
            return True
        if TURNS.fullmatch(word):
            return False
        following = word.lower()
    return False


def _asked(clause: str, rest: str) -> bool:
    """Whether the phrase sits inside a question about it; can you keep going is a request, not a question."""
    if REQUEST.search(clause):
        return False
    ending = SENTENCE.search(rest)
    return bool(ASKED_BACK.search(clause) or (ending and ending.group() == "?" and QUESTION.search(clause)))


def _ordered(text: str, found: re.Match[str]) -> bool:
    """Whether the phrase is an order: not a mention or a question, not said for later, not another agent's handoff, not denied."""
    before, after = text[: found.start()], text[found.end() :].lstrip(",.!?")
    if before and after and before[-1] in QUOTES and after[0] in QUOTES:
        return False
    sentence = SENTENCE.split(before)[-1]
    clause = CLAUSE.split(sentence)[-1]
    if (OTHERS_HANDOFF if found.re is HANDOFF else NAMED).search(clause) or _asked(clause, text[found.end() :]):
        return False
    return not REPORTED.search(sentence) and not _denied(clause, found.group())


def order(prompt: str) -> str:
    """The last order of the operator's message about the context limit: keep, handoff or nothing."""
    if DELIVERED.match(prompt):
        return ""
    text = prompt
    for others in OTHERS_WORDS:
        text = others.sub("\n", text)
    found = [
        (phrase, word) for word, pattern in (("keep", KEEP), ("handoff", HANDOFF)) for phrase in pattern.finditer(text)
    ]
    latest = sorted(found, key=lambda one: one[0].start(), reverse=True)
    return next((word for phrase, word in latest if _ordered(text, phrase)), "")


def notice(payload: dict[str, Any], typed: bool) -> str:
    """Record the order of a prompt typed in a master pane and return what the master is told about it."""
    session_id = payload.get("session_id")
    if not (session_id and typed) or payload.get("agent_id") or not master_coding.is_master(session_id):
        return ""
    said = order(str(payload.get("prompt") or ""))
    if said == "keep":
        _path(session_id).parent.mkdir(parents=True, exist_ok=True)
        _path(session_id).touch()
        return OPEN_NOTICE
    if said == "handoff":
        from hooks.context.context_recycle import ordered
        from hooks.context.master_checkpoints import slug_for

        _path(session_id).unlink(missing_ok=True)
        return ordered(slug_for(session_id))
    return ""


def tell(payload: dict[str, Any], typed: bool) -> None:
    """Show a master what its typed order did; a failure is logged and never ends the prompt hook."""
    if sys.platform == "win32":
        return
    try:
        text = notice(payload, typed)
        if text:
            common.inject_context(text, also_log=False, skip_compression=True, kind="alert")
    except (OSError, RuntimeError, ValueError, LookupError, ImportError) as e:
        common.log("keep going failed", {"error": str(e)})  # pyright: ignore[reportUnknownMemberType]
