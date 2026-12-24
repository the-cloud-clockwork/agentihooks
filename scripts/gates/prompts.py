"""The prompt guard: an agent's rm that a harness would stop for a yes or no is refused first, with the safe form.

Claude Code asks before an rm or rmdir whose target it cannot read ahead of time, or that reaches a system, home or
workspace directory, in every permission mode, bypass included. It asks the same for a shell -c script that runs a
command named by a variable or command output, which it reads as an rm it cannot check, and for a forced removal of
a variable that only stands in a quoted string or a heredoc body, because it reads the whole command text. Codex runs
swarm agents with approval_policy never and asks for nothing, so these classes are the whole set. Nobody answers such
a question on an agent's screen, so the guard judges every session, with a swarm or without one.
"""

import posixpath
import re
from collections.abc import Iterator, Mapping
from itertools import dropwhile
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.gates.base import Call, Decision, Who
from scripts.gates.identity import program_index, simple_commands

REMOVERS = frozenset({"rm", "rmdir"})
DIRECTORY_CHANGERS = frozenset({"cd", "pushd", "popd"})
SHELLS = frozenset({"sh", "bash", "zsh"})
INLINE_FLAG = re.compile(r"-(?=[A-Za-z]*c)[A-Za-z]+")
OPTION_VALUE = re.compile(r"[-+](?=[A-Za-z]*[oO])[A-Za-z]+|--rcfile|--init-file")
KEYWORDS = frozenset({"!", "{", "}", "if", "then", "elif", "else", "do", "while", "until"})
GLOB = re.compile(r"[*?[]")
RUNTIME_VALUE = re.compile(r"[$`]|^~[^/]")
REDIRECT = re.compile(r"^\d*[<>]")
REDIRECT_OPERATOR = re.compile(r"^\d*[<>]+$")
SUBSTITUTION = re.compile(r"\$\(|`[^`]*`")
SUBSTITUTION_CAP = 64
QUOTED = re.compile(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", re.DOTALL)
SEGMENT_END = re.compile(r"[\n;&|]")
FORCED_REMOVAL = re.compile(r"(?<![\w.-])rm(?:\s+-\S+)*?\s+(?:-[A-Za-z]*[rRf][A-Za-z]*|--recursive|--force)(?=\s)")
RUNTIME_MARK = re.compile(r"[$`]")


def refusal(why: str) -> str:
    return (
        f"The harness stops this rm for a yes or no that nobody answers: {why}. Remove a scratch folder "
        "with agentihooks scratch rm <dir>; otherwise name each file or directory by its absolute path, with no glob, "
        "variable or command output, and no cd before it."
    )


def script_refusal(program: str) -> str:
    return (
        "The harness stops this shell -c script for a yes or no that nobody answers: it runs the command "
        f"'{program}', a variable or command output the harness reads as an rm it cannot check. Name each program in "
        "the script literally, or run the commands without a shell -c wrapper."
    )


def text_refusal(found: str) -> str:
    return (
        "The harness reads the whole command text and stops for a yes or no that nobody answers: a quoted string or "
        f"heredoc in it holds the removal '{found}', forced or recursive on a variable or command output. Keep that "
        "text in a file and pass the file, or describe the command in words."
    )


def quoted_texts(command: str) -> Iterator[str]:
    """Each heredoc body and quoted string of a command: text the shell does not run here and the harness still reads."""
    from hooks.context.credential_guard import HEREDOC, strip_heredocs

    for heredoc in HEREDOC.finditer(command):
        yield heredoc.group(4)
    for quoted in QUOTED.finditer(strip_heredocs(command)):
        yield quoted.group(1) or quoted.group(2) or ""


def text_removal(command: str) -> str:
    """The first forced or recursive rm of a runtime value that stands in quoted text, or an empty string."""
    for text in quoted_texts(command):
        for segment in SEGMENT_END.split(text):
            found = FORCED_REMOVAL.search(segment)
            if found and RUNTIME_MARK.search(segment, found.end()):
                return segment.strip()
    return ""


def inline_scripts(text):
    for words in simple_commands(text):
        index = program_index(words)
        if index is None or PurePosixPath(words[index]).name not in SHELLS:
            continue
        rest = iter([*words[index + 1 :], ""])
        for word in rest:
            if INLINE_FLAG.fullmatch(word):
                if OPTION_VALUE.fullmatch(word):
                    next(rest)
                yield next(rest)
                break
            if not word.startswith(("-", "+")):
                break
            if OPTION_VALUE.fullmatch(word):
                next(rest)


def variable_programs(script):
    for words in simple_commands(script):
        rest = list(dropwhile(KEYWORDS.__contains__, words))
        index = program_index(rest)
        if index is not None and rest[index].startswith(("$", "`")):
            yield rest[index]


def removals(text: str) -> Iterator[tuple[list[str], bool]]:
    """Each rm or rmdir's arguments, and whether a cd came before it in the same command."""
    moved = False
    for command in simple_commands(text):
        words = list(dropwhile(KEYWORDS.__contains__, command))
        index = program_index(words)
        if index is None:
            continue
        name = PurePosixPath(words[index]).name
        if name in REMOVERS:
            yield words[index + 1 :], moved
        moved = moved or name in DIRECTORY_CHANGERS


def targets(args):
    found, words, options = [], iter(args), True
    for word in words:
        if REDIRECT_OPERATOR.match(word):
            next(words, None)
        elif REDIRECT.match(word) or (options and word.startswith("-")):
            options = options and word != "--"
        else:
            found.append(word)
    return found


class PromptGuard:
    name = "prompts"
    default_mode = "enforce"

    def __init__(self, home=None):
        self.home = str(Path.home()) if home is None else home

    def matches(self, call):
        return call.tool == "Bash" and any(mark in call.command for mark in ("rm", "$", "`"))

    def decide(self, call: Call, who: Who, state: object) -> Decision:
        from hooks.context.credential_guard import strip_heredocs

        text = strip_heredocs(call.command)
        found = list(removals(text))
        if found and (count := len(SUBSTITUTION.findall(text))) > SUBSTITUTION_CAP:
            return Decision.deny(refusal(f"the command holds {count} command substitutions, too many to read"))
        for args, moved in found:
            for target in targets(args):
                if why := self.hazard(target, call.cwd, moved):
                    return Decision.deny(refusal(why))
        if program := next((name for script in inline_scripts(text) for name in variable_programs(script)), None):
            return Decision.deny(script_refusal(program))
        if quoted := text_removal(call.command):
            return Decision.deny(text_refusal(quoted))
        return Decision()

    def hazard(self, target, cwd, moved):
        if RUNTIME_VALUE.search(target):
            return f"the target '{target}' is a variable or command output known only when it runs"
        if GLOB.search(target):
            return f"the target '{target}' is a glob"
        if moved and not target.startswith(("/", "~")):
            return f"the relative target '{target}' runs after a cd that can fail and leave the shell elsewhere"
        if self.protected(target, cwd):
            return (
                f"the target '{target}' is a protected directory: the filesystem root, a top level directory, the "
                "home directory, or the working directory or one of its parents"
            )
        return ""

    def protected(self, target, cwd):
        if set(target) == {"\\"}:
            return True
        path = self.home + target[1:] if target.startswith("~") else target
        if not path.startswith("/"):
            if not cwd:
                return all(part in ("", ".", "..") for part in path.split("/"))
            path = posixpath.join(cwd, path)
        resolved = PurePosixPath(posixpath.normpath(path))
        workspace = PurePosixPath(posixpath.normpath(cwd)) if cwd else None
        return (
            len(resolved.parts) <= 2
            or resolved == PurePosixPath(self.home)
            or (workspace is not None and (resolved == workspace or resolved in workspace.parents))
        )


def screen_refusal(payload: Mapping[str, Any]) -> str:
    """The guard's refusal of a tool call, judged inside the hook process so it reaches a session that loads no shim
    and a command no shim matches; an empty string when the call may run."""
    from contextlib import redirect_stderr
    from io import StringIO

    from scripts.gates import entry

    said = StringIO()
    with redirect_stderr(said):
        code = entry.evaluate(PromptGuard(), Call.from_payload(dict(payload)))
    return said.getvalue().strip() if code == 2 else ""
