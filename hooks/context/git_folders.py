"""Read git's own options, those before its subcommand, and the folder they name, for the commit guard and the check
before a push."""

import os
import re
from collections.abc import Sequence
from pathlib import Path

from hooks.context.hidden_commands import _joined, _resolved
from hooks.context.shell_commands import _GLOBAL_VALUES, _SUBSTITUTIONS, _options
from hooks.hook_manager import BlockAction

_CUT = "$?"
_PWD = re.compile(r"\$(?:PWD\b|\{PWD\})")
_QUOTED_SCRIPT = re.compile(r"'([^']*)'")
_UNREAD = re.compile(r"[$`*?]|\{\}")
_FOLDERS = frozenset({"-C", "--git-dir"})


def git_call(words: list[str]) -> tuple[list[str], list[str]]:
    """Return git's own options and the call after them, from the words that follow git."""
    call = _options(words, set(_GLOBAL_VALUES["git"]))
    return words[: len(words) - len(call)], call


def option_values(options: Sequence[str]) -> list[tuple[str, str]]:
    """Return each of git's own options with its value, joined to it or in the next word."""
    pairs: list[tuple[str, str]] = []
    rest = iter(options)
    for word in rest:
        name, _, value = word.partition("=")
        pairs.append((name, next(rest, "") if word in _GLOBAL_VALUES["git"] else value))
    return pairs


def readings(command: str) -> list[str]:
    """Return the command with the variables it sets filled in, those of a quoted script too, then once for each depth
    of command substitution with those cut to one word, so the words after an unquoted one stay in its command."""
    filled = _resolved(_joined(command))
    found = [_QUOTED_SCRIPT.sub(lambda script: f"'{_resolved(script[1])}'", filled)]
    while (cut := _SUBSTITUTIONS.sub(_CUT, found[-1])) != found[-1]:
        found.append(cut)
    return found


def is_cut(options: Sequence[str]) -> bool:
    return any(_CUT in option for option in options)


def names_folder(options: Sequence[str]) -> bool:
    return any(name in _FOLDERS for name, _ in option_values(options))


def place(cwd: Path, options: Sequence[str], verb: str) -> tuple[Path, Path | None]:
    """Return the folder and the git directory git's own options select from cwd; refuse one only the shell knows."""
    folder, git_dir = cwd, ""
    for name, value in option_values(options):
        if name not in _FOLDERS:
            continue
        path = os.path.expanduser(os.path.expandvars(_PWD.sub(lambda _: str(cwd), value)))
        if _UNREAD.search(path):
            raise BlockAction(
                f"BLOCKED: only the shell knows the folder of this git {verb} ({name} {value}), so it counts as one on "
                f"a protected branch.\nWrite the folder out: git -C /absolute/path/to/worktree {verb}"
            )
        folder, git_dir = (folder / path, git_dir) if name == "-C" else (folder, path)
    return folder, folder / git_dir if git_dir else None
