"""Texts an agent types into a pane of this machine, which the session there receives as prompts nobody typed.

A text is kept before the command that sends it runs, because the receiving prompt hook can run before that command
ends. It is left out once in each session, in the pane it was sent to, so the same words typed there later are the
operator's.
"""

import os
import re
import time
from itertools import takewhile
from pathlib import Path
from typing import Any

from hooks import state_file

KIND, MACHINE = "pane-texts", "machine"
KEEP_S = 600.0
KEPT = 50
LEAST_KNOWN = 8
SENDS = (("agent", "prompt"), ("pane", "run"), ("pane", "send-text"))
UNKNOWN = "\0"
_PANE = re.compile(r"\w+:p\w+")
_PASTE = re.compile(r"</?pasted_content\b[^>]*>")
_REDIRECT = re.compile(r"\d*[<>]|&")
_ASSIGNED = re.compile(r"""(?:^|[\s;&|(])(\w+)=(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|([^\s;&|"']+))""", re.S)
_EXPANSION = re.compile(r"\$\{?(\w+)\}?|\$\{[^}]*\}|\$\([^)]*\)|`[^`]*`")


def _bare(text: object) -> str:
    """The text without white space and paste tags, which the terminal and the harness change on the way."""
    return "".join(_PASTE.sub("", str(text or "")).split())


def _known(text: str, command: str) -> str:
    """The text with the values the command assigns filled in and every other expansion marked as unknown."""
    values = {
        name: re.sub(r'\\(["$`\\])', r"\1", double) or single or plain
        for name, double, single, plain in _ASSIGNED.findall(command)
    }
    return _EXPANSION.sub(UNKNOWN, _EXPANSION.sub(lambda found: values.get(found[1] or "", UNKNOWN), text))


def _sent(command: str) -> list[tuple[str, str]]:
    """The pane and the text of each send the command runs."""
    from hooks.context.shell_commands import commands

    found: list[tuple[str, str]] = []
    for tokens in commands(command):
        at = next((i for i in range(1, len(tokens) - 3) if tuple(tokens[i : i + 2]) in SENDS), 0)
        if at and Path(tokens[0]).name == "herdr":
            pane, *words = tokens[at + 2 :]
            typed_line = " ".join(takewhile(lambda word: not _REDIRECT.match(word), words))
            found.append((pane, typed_line if tokens[at + 1] == "run" else words[0]))
    return found


def remember(payload: dict[str, Any]) -> None:
    """Keep each text the shell command of this tool call sends into a pane."""
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "")
    if "herdr" in command:
        for pane, text in _sent(command):
            keep(_known(pane, command), _known(text, command))


def keep(pane: str, text: str) -> None:
    """Keep one text sent to a pane. One of which too little is known could match the operator's words: it is not kept."""
    kept = _bare(text)
    if not kept or (UNKNOWN in kept and len(kept.replace(UNKNOWN, "")) < LEAST_KNOWN):
        return
    entry: dict[str, Any] = {"text": kept, "pane": pane if _PANE.fullmatch(pane) else "", "at": time.time(), "read": []}

    def add(state: dict[str, Any]) -> None:
        state["sent"] = [*_live(state), entry][-KEPT:]

    state_file.update(KIND, MACHINE, KEEP_S, add)


def _live(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in state.get("sent", []) if time.time() - entry["at"] < KEEP_S]


def _same(text: str, prompt: str) -> bool:
    """Whether the prompt is the text, whatever stands where a part of it is unknown."""
    first, *rest = text.split(UNKNOWN)
    if not rest:
        return prompt == text
    if not prompt.startswith(first):
        return False
    at = len(first)
    for part in rest[:-1]:
        found = prompt.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return prompt.endswith(rest[-1]) and len(prompt) - len(rest[-1]) >= at


def _match(state: dict[str, Any], session_id: str, prompt: object) -> dict[str, Any] | None:
    text, own = _bare(prompt), os.environ.get("HERDR_PANE_ID", "")
    if not (session_id and text):
        return None
    for entry in _live(state):
        here = not (own and entry["pane"]) or own == entry["pane"]
        if here and session_id not in entry["read"] and _same(entry["text"], text):
            return entry
    return None


def typed(session_id: str, prompt: object) -> bool:
    """Whether an agent typed this prompt into the pane of this session, which has not received it yet."""
    return _match(state_file.read(KIND, MACHINE, KEEP_S), session_id, prompt) is not None


def spend(session_id: str, prompt: object) -> bool:
    """Count the text as received in this session, so the same words are the operator's from now on; False for none."""
    spent: list[str] = []

    def mark(state: dict[str, Any]) -> None:
        entry = _match(state, session_id, prompt)
        if entry is not None:
            entry["read"].append(session_id)
            spent.append(session_id)

    if typed(session_id, prompt):
        state_file.update(KIND, MACHINE, KEEP_S, mark)
    return bool(spent)
