"""Read git's own trace of the calls a test made, and name what keeps them from being followed."""

import json
import os
from collections import Counter
from collections.abc import Iterable
from typing import Any

SERVED = ("git-upload-pack ", "git-receive-pack ")


def within(path: str, roots: tuple[str, ...]) -> bool:
    return os.path.join(path, "").startswith(roots)


def foreign(event: dict[str, Any]) -> str:
    """The kind of a program git starts that writes no trace of its own, such as a hook, or an empty text."""
    program = event["argv"][0]
    if program == "git" or event.get("use_shell") and program.startswith(SERVED):
        return ""
    return str(event.get("hook_name") or event.get("child_class") or "child")


def untraced(calls: list[tuple[str, ...]], lines: Iterable[str], roots: tuple[str, ...]) -> str:
    """What keeps these git calls from being followed whole, or an empty text: a call without a trace, one that opened
    or named the repository, a program other than git that one started, or one that never ended."""
    begun: Counter[tuple[str, ...]] = Counter()
    open_calls: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
            kind, call, words = event["event"], event["sid"], event.get("argv", ())
            if kind == "def_repo" and within(event["worktree"], roots):
                return "git:repository"
            if any(root.rstrip(os.sep) in word for root in roots for word in words):
                return "git:repository"
            if kind == "child_start" and (cause := foreign(event)):
                return f"git:{cause}"
        except (IndexError, KeyError, TypeError, ValueError):
            return "git:trace"
        if kind == "start":
            open_calls.add(call)
            if "/" not in call:
                begun[os.path.basename(words[0]), *words[1:]] += 1
        elif kind == "exit":
            open_calls.discard(call)
    if Counter(calls) - begun:
        return "git"
    return "git:unended" if open_calls else ""
