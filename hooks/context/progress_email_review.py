from __future__ import annotations

import os
import re
import secrets
import shlex
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hooks.targets.capabilities import supports_arg_mutation
from scripts.swarm import progress_email
from scripts.swarm import store as swarm_store


@dataclass
class Command:
    action: str
    repo: str
    paths: dict[str, str]
    words: list[str]
    stdin: str = ""


def _words(command: str) -> tuple[list[str], str] | None:
    if any(value in command for value in ("$", "`", "\n")):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return None
    stdin = ""
    if len(words) >= 2 and words[-2] == "<":
        stdin = words[-1]
        words = words[:-2]
    if any(set(word) & set(";&|<>()") for word in words):
        return None
    return words, stdin


def parse(command: str) -> Command | None:
    parsed = _words(command)
    if parsed is None:
        return None
    words, stdin = parsed
    args = words.copy()
    if args and args[0] == "env":
        args.pop(0)
    while args and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", args[0]):
        args.pop(0)
    if len(args) < 4 or Path(args[0]).name != "agentihooks" or args[1] != "progress-email":
        return None
    action, repo = args[2:4]
    if action not in ("lock", "review-save"):
        return None
    options = args[4:]
    if len(options) % 2:
        return None
    paths = dict(zip(options[::2], options[1::2], strict=True))
    expected = {"--mail", "--report"} if action == "review-save" else set()
    if set(paths) != expected or len(options) != len(expected) * 2:
        return None
    return Command(action, repo, paths, words, stdin)


def pretool(payload: dict[str, Any]) -> dict[str, Any] | None:
    session = str(payload.get("session_id") or "")
    if payload.get("tool_name") != "Bash" or not session:
        return None
    command = parse(str(payload.get("tool_input", {}).get("command") or ""))
    if command is None:
        return None
    store = swarm_store.connect()
    values: dict[str, Any] = {}
    if command.action == "review-save":
        cwd = Path(payload.get("cwd") or Path.cwd())
        mail = str(cwd / command.paths["--mail"])
        report = str(cwd / command.paths["--report"])
        _, values = progress_email.file_values(store, command.repo, mail, report)
    reference = secrets.token_urlsafe(32) if supports_arg_mutation() else ""
    progress_email.issue_reading(
        store,
        {
            "session": session,
            "agent_id": str(payload.get("agent_id") or ""),
            "by": os.environ.get("AGENTIHOOKS_AGENT_NAME") or socket.gethostname(),
            "repo": command.repo,
            "action": command.action,
            "digest": values.get("digest", ""),
            "report_digest": values.get("report_digest", ""),
        },
        reference,
    )
    if not reference:
        return None
    rewritten = shlex.join([*command.words, "--review-proof", reference])
    if command.stdin:
        rewritten += f" < {shlex.quote(command.stdin)}"
    return {"command": rewritten}
