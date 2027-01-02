"""The operator's typed keep going: it lifts a master session's context limit until that session is compacted once or he
types an order to hand off.

Only his own words in the master pane count, the last phrase of a message wins, and the state is one file per session.
"""

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from hooks import common
from hooks.context import context_usage, master_coding
from hooks.targets import current_target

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
NAMED = re.compile(
    r"(?<!\bturn on )(?<!\bswitch on )(?<!\bput on )(?<!\bactivate )(?<!\benable )\b(?:the|a|an|your|my)\s+$",
    re.IGNORECASE,
)
THIS = re.compile(r"\b(?:this|that|if|whether)\s+$", re.IGNORECASE)
SPOKEN_OF = re.compile(
    r"[ \t]+(?:is|was|isn['’]?t|wasn['’]?t|thing|feature|window|mode|words?|phrase|works|ends|closes)\b", re.IGNORECASE
)
ASKED_ABOUT = re.compile(
    r"^\s*(?:(?:so|and|but|or|ok|okay|hey|well)\s+)*(?:(?:what|when|why|where|how(?:\s+long)?)\s+)?"
    r"(?:is|was|does|did|has)\s+(?:still\s+)?$"
    r"|\b(?:what|tell\s+me|know|ask(?:ed|ing)?|question)\s+about\s+$",
    re.IGNORECASE,
)
STATED = re.compile(
    r"[ \t]+(?:is|was)\s+(?:still\s+)?(?:on|off|open|active|reset\w*|ended|closed|lifted|gone)\b", re.IGNORECASE
)
MINE = re.compile(r"\b(?:is|was)\s+me\s+$", re.IGNORECASE)
STATE_ASKED = re.compile(r"[ \t]+(?:still\s+)?(?:reset\w*|ended|closed|lifted|active|gone)\b[^.;!\n]*\?", re.IGNORECASE)
ASKED = re.compile(
    r"\b(?:did|do|does|should|shall)\s+(?:i|you|u|we|they|he|she)\s+(?:still\s+|just\s+)?$", re.IGNORECASE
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
    "Keep going: the operator lifted the context limit for this session and its sub agents and took back a handoff "
    "that still waits, so you stay the master with no command to run, whatever state your seat still reads. No handoff is prepared or asked for its context until this session is compacted once, or until he types continue with handoff, do the "
    "handoff now, handoff on or handoff now. Confirm it to him in one line and keep working."
)
BOUNDARY = "compact_boundary"


def _path(session_id: str, state: str = "on") -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "keep_going" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + f".{state}")


def held(session_id: str | None) -> bool:
    """Whether the operator lifted the context limit of this session; a state that cannot be read leaves it on."""
    try:
        return bool(session_id) and _path(session_id).is_file()
    except OSError:
        return False


def compacted(payload: dict[str, Any]) -> None:
    """Note that a compaction ended under this session id while its window is open. A sub agent's compaction arrives
    with the same id and transcript as its master's, so whose it was is read later, in closed()."""
    session_id = payload.get("session_id")
    if payload.get("source") != "compact" or payload.get("agent_id") or not session_id or not held(session_id):
        return
    transcript = Path(str(payload.get("transcript_path") or "")) if current_target() == "claude" else Path()
    if transcript.name and transcript.stem != session_id:
        return
    try:
        if not _path(session_id, "compacted").exists():
            offset = transcript.stat().st_size if transcript.is_file() else 0
            note = {"transcript": str(transcript) if transcript.is_file() else "", "offset": offset}
            _path(session_id, "compacted").write_text(json.dumps(note))
    except OSError as e:
        common.log("keep going compaction note failed", {"error": str(e)})  # pyright: ignore[reportUnknownMemberType]


def _own_boundary(transcript: Path, offset: int) -> bool:
    """Whether the master's own conversation was compacted after the offset of its transcript."""
    with transcript.open("rb") as source:
        source.seek(offset)
        for line in source:
            if BOUNDARY.encode() not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError as e:
                common.log("keep going transcript line unreadable", {"error": str(e)})  # pyright: ignore[reportUnknownMemberType]
                continue
            if entry.get("subtype") == BOUNDARY and not entry.get("isSidechain") and not entry.get("agentId"):
                return True
    return False


def closed(session_id: str) -> bool:
    """Close the window at the master's first step after its own compaction, and say whether it closed just now."""
    try:
        if not session_id or not _path(session_id, "compacted").is_file():
            return False
    except OSError:
        return False
    try:
        note = json.loads(_path(session_id, "compacted").read_text())
        own = not note["transcript"] or _own_boundary(Path(note["transcript"]), note["offset"])
    except (OSError, ValueError, LookupError):
        own = True
    _path(session_id, "compacted").unlink(missing_ok=True)
    if own:
        _close(session_id)
        context_usage.forget(session_id)
    return own


def grace_note(payload: dict[str, Any]) -> None:
    """Note, on every session start raised by a real compaction, the transcript offset needed to later tell the
    master's own compaction from a sub agent's: unlike ``compacted``, kept whether or not a keep going window is
    open, because a held handoff asked for the context limit can wait on neither."""
    session_id = payload.get("session_id")
    if payload.get("source") != "compact" or payload.get("agent_id") or not session_id:
        return
    transcript = Path(str(payload.get("transcript_path") or "")) if current_target() == "claude" else Path()
    if transcript.name and transcript.stem != session_id:
        return
    try:
        if not _path(session_id, "grace").exists():
            offset = transcript.stat().st_size if transcript.is_file() else 0
            note = {"transcript": str(transcript) if transcript.is_file() else "", "offset": offset}
            _path(session_id, "grace").parent.mkdir(parents=True, exist_ok=True)
            _path(session_id, "grace").write_text(json.dumps(note))
    except OSError as e:
        common.log("keep going grace note failed", {"error": str(e)})  # pyright: ignore[reportUnknownMemberType]


def grace_closed(session_id: str) -> bool:
    """Whether the master's own session, not a sub agent's sharing its id, was really compacted since its last
    grace note; a compaction the harness only prepared and never confirmed leaves no note to find. Consumed once."""
    try:
        if not session_id or not _path(session_id, "grace").is_file():
            return False
    except OSError:
        return False
    try:
        note = json.loads(_path(session_id, "grace").read_text())
        own = not note["transcript"] or _own_boundary(Path(note["transcript"]), note["offset"])
    except (OSError, ValueError, LookupError):
        own = True
    _path(session_id, "grace").unlink(missing_ok=True)
    return own


def _close(session_id: str) -> None:
    from hooks.context.context_recycle import forget_told

    for state in ("on", "compacted"):
        _path(session_id, state).unlink(missing_ok=True)
    forget_told(session_id)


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


def _spoken_of(clause: str, text: str, end: int) -> bool:
    """Whether keep going is what the clause asks or tells about, with the words before it and after ``end``."""
    return bool(
        ASKED_ABOUT.search(clause)
        or STATED.match(text, end)
        or (THIS.search(clause) and SPOKEN_OF.match(text, end))
        or (MINE.search(clause) and STATE_ASKED.match(text, end))
    )


def _ordered(text: str, found: re.Match[str]) -> bool:
    """Whether the phrase is an order: not a mention or a question, not said for later, not another agent's handoff, not denied."""
    before, after = text[: found.start()], text[found.end() :].lstrip(",.!?")
    if before and after and before[-1] in QUOTES and after[0] in QUOTES:
        return False
    sentence = SENTENCE.split(before)[-1]
    clause = CLAUSE.split(sentence)[-1]
    if (OTHERS_HANDOFF if found.re is HANDOFF else NAMED).search(clause) or ASKED.search(clause):
        return False
    if found.re is KEEP and _spoken_of(clause, text, found.end()):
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


def _keep_word(session_id: str, folder: str, word: str) -> None:
    """Keep the word where the hold of this master is read: the swarm's store and the quick swarm's seat folder."""
    from scripts.quick import grace
    from scripts.swarm import typed_time

    slug, name = master_coding.bound(session_id)
    if slug and name and master_coding.is_master(session_id):
        typed_time.keep_word(slug, name, (time.time_ns() // 1_000_000, word))
    if folder:
        grace.keep_word(Path(folder), word)


def _handoff_ordered(session_id: str, folder: str) -> str:
    from hooks.context.context_recycle import ordered, ordered_quick
    from hooks.context.master_checkpoints import slug_for

    if master_coding.is_master(session_id):
        return ordered(slug_for(session_id))
    return ordered_quick(Path(folder))


def notice(payload: dict[str, Any], typed: bool) -> str:
    """Record the order of a prompt typed in a master pane, of a ledger or of a quick swarm, and return what the
    master is told about it."""
    from hooks.context.master_checkpoints import quick_folder

    session_id, prompt = payload.get("session_id"), str(payload.get("prompt") or "")
    if not (session_id and typed) or payload.get("agent_id"):
        return ""
    said, folder = order(prompt), quick_folder(prompt)
    if not said or not (folder or master_coding.is_master(session_id)):
        return ""
    _keep_word(session_id, folder, said)
    if said == "keep":
        _path(session_id).parent.mkdir(parents=True, exist_ok=True)
        _path(session_id).touch()
        _path(session_id, "compacted").unlink(missing_ok=True)
    else:
        _close(session_id)
    return OPEN_NOTICE if said == "keep" else _handoff_ordered(session_id, folder)


def tell(payload: dict[str, Any], typed: bool) -> None:
    """Show a master what its typed order did; a failure is logged and never ends the prompt hook."""
    if sys.platform == "win32":
        return
    try:
        from hooks.context.context_recycle import limit_back

        session_id = "" if payload.get("agent_id") else str(payload.get("session_id") or "")
        ended = closed(session_id)
        text = notice(payload, typed) or (limit_back(session_id) if ended else "")
        if text:
            common.inject_context(text, also_log=False, skip_compression=True, kind="alert")
    except (OSError, RuntimeError, ValueError, LookupError, ImportError) as e:
        common.log("keep going failed", {"error": str(e)})  # pyright: ignore[reportUnknownMemberType]
