import logging
import os
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import orjson

from hooks.context import master_coding
from hooks.secrets import scan


def slug_for(session: str) -> str:
    pinned = master_coding.seat(session)
    if pinned:
        return str(pinned["slug"])
    if master_coding.is_master(session):
        return os.environ.get("AGENTIHOOKS_SWARM", "")
    return ""


def prompt(payload: Mapping[str, Any], typed: bool) -> None:
    session = payload.get("session_id")
    if not session:
        return
    slug = slug_for(session)
    if not slug:
        return
    from scripts.swarm import checkpoints

    with checkpoints.locked(slug, session):
        turn = checkpoints.pending(slug, session)
        if turn is not None and turn.transcript and not typed:
            return
        checkpoints.forget(slug, session)
        words = payload.get("prompt")
        if typed and words and not scan(words, mode="strict"):
            checkpoints.begin(slug, session, words, payload.get("transcript_path") or "")
        if turn is not None and turn.transcript:
            answer = transcript_answer(turn.transcript, turn.offset)
            if answer and not scan(answer, mode="strict"):
                checkpoints.add_answer(slug, turn.record, answer)


def quick_folder(words: str) -> str:
    """The folder of the quick swarm this session is the master of; empty for any other session, and for the opening
    prompt of a successor, which holds a handoff, may start with the profile check and is not the operator's."""
    from scripts.profiles import binding
    from scripts.quick import layout, member, paths

    folder = member.master_folder(os.environ)
    if not folder or words.strip().startswith(binding.PROMPT):
        return ""
    opening = paths.read_text(paths.opening(Path(folder), layout.MASTER)).strip()
    return "" if words.strip() == opening else folder


def limits(payload: Mapping[str, Any], typed: bool) -> str:
    """What a master, of a ledger or of a quick swarm, reads of the operator's time limits when he types: a limit
    caught in this message, then every open one with how late it is; empty for any other session or prompt."""
    session = payload.get("session_id")
    words = payload.get("prompt") or ""
    slug = (slug_for(session) or quick_folder(words)) if session and typed else ""
    if not slug:
        return ""
    from scripts.swarm import limits as kept

    now = datetime.now().astimezone()
    caught = None if scan(words, mode="strict") else kept.catch(slug, words, now)
    return kept.told(slug, caught, now)


def final_text(entry: dict[str, Any]) -> str | None:
    kind = entry.get("type")
    if kind == "assistant.message":
        return entry.get("data", {}).get("content")
    message = entry.get("message", {}) if kind == "assistant" else entry.get("payload", {})
    if kind == "event_msg" and message.get("type") == "task_complete":
        return message.get("last_agent_message")
    if kind != "assistant" and not (kind == "response_item" and message.get("role") == "assistant"):
        return None
    if message.get("phase", message.get("channel")) in {"commentary", "analysis"}:
        return None
    blocks = message.get("content", [])
    return "\n".join(block["text"] for block in blocks if block.get("type") in {"text", "output_text"})


def transcript_answer(path: str, offset: int) -> str:
    answer = ""
    source = Path(path)
    if not source.is_file():
        return answer
    with source.open("rb") as stream:
        stream.seek(offset)
        for line in stream:
            try:
                text = final_text(orjson.loads(line))
            except (orjson.JSONDecodeError, AttributeError, KeyError, TypeError):
                logging.getLogger(__name__).warning("checkpoint transcript malformed record")
                continue
            if text:
                answer = text
    return answer


def stop(payload: Mapping[str, Any]) -> None:
    session = payload.get("session_id")
    if not session:
        return
    slug = slug_for(session)
    if not slug:
        return
    from scripts.swarm import checkpoints

    with checkpoints.locked(slug, session):
        turn = checkpoints.pending(slug, session)
        if turn is None:
            return
        answer = payload.get("last_assistant_message")
        if not answer:
            answer = transcript_answer(turn.transcript, turn.offset) if turn.transcript else ""
        if scan(answer, mode="strict"):
            checkpoints.keep(slug, session, replace(turn, transcript=""))
        else:
            checkpoints.finish(slug, session, answer)
