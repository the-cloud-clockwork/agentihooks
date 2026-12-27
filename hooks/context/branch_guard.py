"""Branch Guard — blocks destructive git operations on main/master.

Prevents pushes, merges, rebases, branch deletions targeting main/master,
force pushes, git tagging, and commits while HEAD is on main/master.
Read-only operations (pull, diff, log, status) are allowed.

Public API:
    check_branch_guard(payload)      — called from on_pre_tool_use for Bash
    check_commit_on_main(payload)    — called from on_pre_tool_use for Bash
"""

import os
import re
import shlex
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import suppress
from itertools import takewhile
from pathlib import Path
from typing import Any

from hooks import state_file
from hooks.common import log
from hooks.config import AGENTIHOOKS_HOME
from hooks.context.git_folders import (
    after_cds,
    git_call,
    is_cut,
    located_readings,
    option_values,
    place,
    readings,
)
from hooks.context.hidden_commands import filled
from hooks.context.shell_commands import _SHELLS
from hooks.hook_manager import BlockAction

_BRANCH_SIGNAL_TTL = 300
_PR_SIGNAL_TTL = 14400
_PR_SIGNAL_MAX_COUNT = 3


def _branch_signal_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.branch"


def _pr_signal_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.pr"


def set_branch_signal(session_id: str) -> None:
    try:
        f = _branch_signal_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("1")
    except Exception as e:
        log("branch_guard.set_branch_signal file failed", {"error": str(e)})


def clear_branch_signal(session_id: str) -> None:
    try:
        _branch_signal_flag(session_id).unlink(missing_ok=True)
    except Exception:
        pass


def _has_branch_signal(session_id: str) -> bool:
    try:
        from hooks.context.controls_toggle import is_controls_disabled

        if is_controls_disabled(session_id):
            return True
    except Exception:
        pass
    if not session_id:
        return False
    return state_file.live(_branch_signal_flag(session_id), _BRANCH_SIGNAL_TTL)


def set_pr_signal(session_id: str) -> None:
    """Arm the PR signal; a re-signal resets the PR counter, as the limit message promises."""
    try:
        f = _pr_signal_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("1")
    except Exception as e:
        log("branch_guard.set_pr_signal file failed", {"error": str(e)})
    clear_pr_counter(session_id)


def clear_pr_signal(session_id: str) -> None:
    try:
        _pr_signal_flag(session_id).unlink(missing_ok=True)
    except Exception:
        pass
    clear_pr_counter(session_id)


def _pr_counter_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.pr_count"


def increment_pr_counter(session_id: str) -> int:
    try:
        f = _pr_counter_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        count = _get_pr_counter(session_id) + 1
        f.write_text(str(count))
        return count
    except Exception as e:
        log("branch_guard.increment_pr_counter file failed", {"error": str(e)})
    return 0


def _get_pr_counter(session_id: str) -> int:
    try:
        f = _pr_counter_flag(session_id)
        return int(f.read_text().strip()) if state_file.live(f, _PR_SIGNAL_TTL) else 0
    except Exception:
        return 0


def clear_pr_counter(session_id: str) -> None:
    try:
        _pr_counter_flag(session_id).unlink(missing_ok=True)
    except Exception:
        pass


def _has_pr_signal(session_id: str) -> bool:
    if not session_id:
        return False
    return state_file.live(_pr_signal_flag(session_id), _PR_SIGNAL_TTL)


_PR_CREATE_PATTERN = re.compile(r"\bgh\b[^|&;\n]*?\bpr\s+create\b")

_PR_BASE_RE = re.compile(r"(?:^|\s)(?:--base[\s=]+|-B\s*)(\S+)")
PROTECTED_PR_BASES = frozenset({"main", "master", "v1"})


_BRANCH_PATTERN = re.compile(
    r"\bgit\s+branch\s+(?!(-[aAvVlLrRdD]|--list|--all|--verbose|--delete|--remotes|--sort|--contains|--merged|--no-merged|-m|-M|--move|--copy|-c|-C|--set-upstream-to|--unset-upstream|--edit-description|--format|--show-current))\S+"
)
_SWITCH_PATTERN = re.compile(r"\bgit\s+(switch|checkout)(?=\s)([^|&;\n]*)")
_LONG_CREATE_FLAG = r"--(?:cr|force-|or)[a-z-]*(?:=.*)?"
_CREATE_FLAGS = {
    "switch": re.compile(rf"-\w*[cC].*|{_LONG_CREATE_FLAG}"),
    "checkout": re.compile(rf"-\w*[bB].*|{_LONG_CREATE_FLAG}"),
}


def _creates_branch(check_text: str) -> bool:
    if _BRANCH_PATTERN.search(check_text):
        return True
    return any(
        _CREATE_FLAGS[subcommand].fullmatch(word)
        for subcommand, arguments in _SWITCH_PATTERN.findall(check_text)
        for word in takewhile(lambda word: word != "--", arguments.split())
    )


_BLOCKED_PATTERNS = [
    (
        re.compile(r"git\s+push\s+\S*\s+(origin\s+)?(HEAD:)?(?<![\w-])(main|master)(?![/\w-])"),
        "Pushing directly to main/master is blocked. Reach main through a PR: gh pr create --base main.",
    ),
    (
        re.compile(r"git\s+merge\s+[^|&;\n]*(?<![\w/-])(main|master)(?![/\w-])"),
        "Direct merge of bare main/master is blocked. Use a PR, or `git merge origin/main` to pull main into dev.",
    ),
    (
        re.compile(r"git\s+rebase\s+[^|&;\n]*(?<![\w/-])(main|master)(?![/\w-])"),
        "Rebasing onto bare main/master is blocked. Use origin/main as the upstream if pulling main into dev.",
    ),
    (
        re.compile(r"git\s+branch\s+(-[dD]|--delete)\b.*(?<![\w-])(main|master)(?![/\w-])"),
        "Deleting main/master is blocked.",
    ),
    (
        re.compile(r"git\s+reset\s+[^|&;\n]*(?<![\w-])(main|master)(?![/\w-])"),
        "Resetting main/master is blocked — this rewrites history.",
    ),
    (
        re.compile(r"git\s+push\s+--force(?!-with-lease)"),
        "Force push is blocked — this can destroy remote history.",
    ),
    (
        re.compile(r"git\s+push\s+-f\b"),
        "Force push is blocked — this can destroy remote history.",
    ),
    (
        re.compile(r"git\s+push\s+.*--force-with-lease"),
        "Force push (with lease) is blocked — this can destroy remote history.",
    ),
    (
        re.compile(
            r"git\s+push\b[^|&;\n]*"
            r"(?:(?<![\w-])--(?:ta(?:gs?)?|fol(?:l(?:o(?:w(?:-(?:t(?:a(?:gs?)?)?)?)?)?)?)?"
            r"|m(?:i(?:r(?:r(?:o(?:r)?)?)?)?)?)(?![\w-])"
            r"|(?<![\w/.-])refs/tags/|(?<![\w/.-])tag[ \t]+[^-\s])"
        ),
        "Pushing tags is blocked — release tags are issued by CI only, through the promotion workflow.",
    ),
    (
        re.compile(
            r"git\s+tag\b"
            r"(?!(?=[^\n]*[ \t](?:-l|--list|--contains|--points-at|--merged|--no-merged)(?:[ \t=\n]|$))"
            r"(?:[ \t]+(?:(?:-l|--list|--contains|--points-at|--merged|--no-merged)(?:=[^\s]+)?"
            r"|--(?:sort|exclude)(?:=[^\s]+|[ \t]+-?[^-\s]\S*)|[^-\s]\S*))+[ \t]*(?:\n|$))"
        ),
        "Git tagging is blocked — tags and releases should not be created locally.\n\n"
        "In agentihooks, CI tags and versions the release when it promotes dev to main.",
    ),
]

_COMMAND_SEPARATORS = ";&|()\n"
_INLINE_WHITESPACE = " \t\r"
_WHITESPACE = re.compile(r"\s")
_SHELL_SCRIPT_FLAG = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
_SEARCHES = frozenset({"grep", "rg"})
_PRINTERS = frozenset({"echo", "printf"})
_OUTPUT_USED = re.compile(r"(?<!\|)\|(?!\|)|>|[$<]\(|`|\bprintf\s+-v")
_REDEFINITION = re.compile(r"\(\s*\)|\b(?:alias|function)\b")
_GIT_PRINTS = frozenset({"-h", "--help", "-v", "--version", "--exec-path", "--html-path", "--man-path", "--info-path"})


def _command_lines(command: str, *, commands: list[list[str]] | None = None) -> str:
    """One line per simple command, shell -c scripts included; a quoted string with spaces is dropped."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_COMMAND_SEPARATORS)
    lexer.whitespace = _INLINE_WHITESPACE
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return command
    lines, words, script_next = [], [], False
    arguments: list[str] = []
    for token in tokens:
        if token and not token.strip(_COMMAND_SEPARATORS):
            lines.append(" ".join(words))
            words = []
            if commands is not None:
                commands.append(arguments)
            arguments = []
        elif script_next:
            lines.append(_command_lines(token, commands=commands))
        else:
            arguments.append(token)
            if not _WHITESPACE.search(token):
                words.append(token)
        script_next = _SHELL_SCRIPT_FLAG.fullmatch(token) and any(Path(word).name in _SHELLS for word in words)
    lines.append(" ".join(words))
    if commands is not None:
        commands.append(arguments)
    return "\n".join(lines)


def _check_pr_creation(check_text: str, command: str, session_id: str) -> None:
    if create := _PR_CREATE_PATTERN.search(check_text):
        bases = _PR_BASE_RE.findall(check_text[create.end() :])
        if not bases:
            log(
                "branch_guard: PR creation blocked (no explicit base — defaults to main)",
                {"command": command[:200], "session_id": session_id},
            )
            raise BlockAction(
                "BLOCKED: gh pr create needs an explicit --base.\n"
                "A bare `gh pr create` targets the default branch implicitly.\n"
                "In agentihooks and agentihooks-bundle work into dev needs no PR: rebase and push HEAD:dev. Any other "
                "repository keeps its own way in: --base dev for a PR into its dev. Use --base main for a PR into "
                "main; merging into main stays with CI."
            )
        base = bases[-1]
        if base == "dev" or base in PROTECTED_PR_BASES:
            log(f"branch_guard: PR into {base} allowed", {"session_id": session_id})
            return
        try:
            from hooks.context.controls_toggle import is_controls_disabled as _ctl_off

            _bypass_active = _ctl_off(session_id)
        except Exception:
            _bypass_active = False
        if not _bypass_active and not _has_pr_signal(session_id):
            log(
                "branch_guard: PR creation blocked (no signal)",
                {"command": command[:200], "base": base, "session_id": session_id},
            )
            raise BlockAction(
                f"BLOCKED: agent PR creation into '{base}' is disabled (CI Manifesto §15).\n"
                "PRs into dev, main, master and v1 need no signal; merging into main, master and v1 stays with CI.\n"
                "To unlock for this session, the operator includes a PR phrase in a message\n"
                "(e.g. 'open a PR', 'create a PR', 'make a PR', 'pr please')."
            )
        count = _get_pr_counter(session_id)
        if not _bypass_active and count >= _PR_SIGNAL_MAX_COUNT:
            log(
                "branch_guard: PR creation blocked (counter limit)",
                {"count": count, "session_id": session_id},
            )
            raise BlockAction(
                f"BLOCKED: PR creation limit reached ({_PR_SIGNAL_MAX_COUNT} PRs this session).\n"
                "Include a PR phrase in your next message to re-authorize and reset the counter."
            )
        new_count = increment_pr_counter(session_id)
        log("branch_guard: PR creation allowed", {"count": new_count, "base": base, "session_id": session_id})


def _enables_tag_config(setting: str) -> bool:
    key, separator, value = setting.partition("=")
    if not re.fullmatch(r"push\.followtags|remote\..+\.mirror", key.lower()):
        return False
    number = r"\s*[+-]?(?:0x0*[1-9a-f][0-9a-f]*|0*[1-9][0-9]*)[kmg]?"
    return not separator or bool(re.fullmatch(rf"true|yes|on|{number}", value.lower()))


def _writes_tag_config(arguments: list[str]) -> bool:
    index = 0
    for _ in arguments:
        if index >= len(arguments):
            return False
        token = arguments[index]
        if re.fullmatch(r"--(?:get(?:-[a-z]+)?|list|unset(?:-all)?|rename-section|remove-section|edit)|-[le]", token):
            return False
        if re.fullmatch(r"-f|--(?:file|blob|type|default|value)", token):
            index += 2
        elif token == "set" or token.startswith("-"):
            index += 1
        else:
            return index + 1 < len(arguments) and _enables_tag_config(f"{token}={arguments[index + 1]}")
    return False


def _git_sends_tags_via_config(arguments: list[str]) -> bool:
    options, call = git_call(arguments)
    if call[:1] != ["push"]:
        return call[:1] == ["config"] and _writes_tag_config(call[1:])
    settings = [value for name, value in option_values(options) if name == "-c"]
    settings += [word[2:] for word in options if word.startswith("-c") and word != "-c"]
    return any(map(_enables_tag_config, settings))


def _prints_words(words: list[str], text: str) -> bool:
    folder, _, name = "".join(words[:1]).rpartition("/")
    if folder not in {"", "/bin", "/usr/bin"} or _REDEFINITION.search(text):
        return False
    return name in _SEARCHES or (name in _PRINTERS and not _OUTPUT_USED.search(text))


def _git_calls(text: str, commands: list[list[str]]) -> Iterator[tuple[list[str], list[str]]]:
    for words in commands or [part.split() for part in re.split(r"[;&|()\n]", text)]:
        if _prints_words(words, text) or Path("".join(words[:1])).name == "agentihooks":
            continue
        for index, word in enumerate(words, 1):
            if Path(word).name != "git":
                continue
            options, call = git_call(words[index:])
            if options and not _GIT_PRINTS.intersection(options):
                yield options, call


def _read_calls(text: str) -> Iterator[tuple[list[str], list[str]]]:
    for depth, reading in enumerate(readings(text)):
        commands: list[list[str]] = []
        _command_lines(reading, commands=commands)
        yield from (found for found in _git_calls(reading, commands) if not depth or is_cut(found[0]))


def _without_git_options(text: str) -> list[str]:
    calls = (call for _, call in _read_calls(text))
    return [" ".join(["git", *(word for word in call if not _WHITESPACE.search(word))]) for call in calls]


def _check_tag_config(text: str, commands: list[list[str]]) -> None:
    for words in commands:
        if _prints_words(words, text):
            continue
        for index, word in enumerate(words):
            if Path(word).name == "git" and _git_sends_tags_via_config(words[index + 1 :]):
                raise BlockAction("BLOCKED: Pushing tags is blocked; release tags are issued by CI only.")


def _checked_lines(text: str) -> Iterator[str]:
    """The command lines of a text as written and with the variables it sets filled in, unless nobody can read it."""
    for reading in dict.fromkeys((text, filled(text))):
        commands: list[list[str]] = []
        lines = _command_lines(reading, commands=commands)
        _check_tag_config(reading, commands)
        yield lines
        if not commands:
            return


def _judged(command: str) -> list[str]:
    """Return the texts the refusals read of one command, once its tag settings passed."""
    from hooks.context._strip import strip_non_command_content

    text = strip_non_command_content(command)
    return [*_checked_lines(text), *_without_git_options(text)]


def check_branch_guard(payload: dict[str, Any]) -> None:
    """Raise BlockAction if the Bash command targets main/master, or creates a
    branch without an active branch-creation signal (§14).

    Should only be called when tool_name == 'Bash'.
    Only checks the actual command portion — strips heredoc bodies and
    quoted commit messages to avoid false positives on message content.
    Force push and rebase onto main are bypass-eligible; a direct push to main is still
    caught by the main/master push pattern.
    """
    tool_input = payload.get("tool_input", {})
    command = tool_input.get("command", "")

    if not command:
        return

    from hooks.context._strip import shell_texts

    check_texts = [line for text in (command, *shell_texts(command)) for line in _judged(text)]

    try:
        from hooks.context.controls_toggle import is_controls_disabled

        _bypass_active = is_controls_disabled(payload.get("session_id", ""))
    except Exception:
        _bypass_active = False

    for pattern, message in _BLOCKED_PATTERNS:
        if any(map(pattern.search, check_texts)):
            if _bypass_active and ("Force push" in message or "Rebasing onto" in message or "Direct merge" in message):
                continue
            log(
                "branch_guard: blocked",
                {
                    "command": command[:200],
                    "pattern": pattern.pattern,
                    "session_id": payload.get("session_id", ""),
                },
            )
            raise BlockAction(f"BLOCKED: {message}")

    from hooks.context.prepush_guard import check_prepush

    check_prepush(payload)

    session_id = payload.get("session_id", "")
    if any(map(_creates_branch, check_texts)) and not _has_branch_signal(session_id):
        log(
            "branch_guard: branch creation blocked",
            {"command": command[:200], "session_id": session_id},
        )
        raise BlockAction(
            "BLOCKED: agent branch creation is disabled (CI Manifesto §14).\n"
            "Work on 'dev' (default) or an operator-assigned branch/worktree.\n"
            "To unlock for this turn, operator must include a branch signal "
            "(e.g. 'new branch', 'create branch', 'branch allowed')."
        )

    from hooks.context.prod_lockdown import _strip_safe_content

    for line in _strip_safe_content(command).splitlines():
        _check_pr_creation(line, command, session_id)


_COMMIT_PATTERN = re.compile(r"(?<!\.)\bgit\s+commit\b")
_CD_PREFIX_PATTERN = re.compile(r"^\s*cd\s+(\S+)\s*(?:&&|;)")


def _resolve_cwd(command: str, payload_cwd: str) -> str:
    """Return the effective cwd — honors `cd <path> && ...` prefix in command."""
    m = _CD_PREFIX_PATTERN.match(command)
    if m:
        path = os.path.expanduser(os.path.expandvars(m.group(1).strip('"').strip("'")))
        if os.path.isdir(path):
            return path
    if payload_cwd and os.path.isdir(payload_cwd):
        return payload_cwd
    return os.getcwd()


def _commit_options(command: str) -> list[list[str]]:
    from hooks.context._strip import strip_non_command_content

    return [options for options, call in _read_calls(strip_non_command_content(command)) if call[:1] == ["commit"]]


def _located_commits(command: str, cwd: Path) -> list[tuple[str, list[str]]]:
    """The folder and git's own options of each commit, every cd before it followed; none when nobody can read it."""
    with suppress(ValueError):
        return [
            (str(after_cds(cwd, folders)), git_call(tokens[1:])[0])
            for tokens, folders in located_readings(command)
            if Path(tokens[0]).name == "git" and git_call(tokens[1:])[1][:1] == ["commit"]
        ]
    return []


def _commits(command: str, cwd: str) -> Iterator[tuple[str, list[str]]]:
    """Yield the folder and git's own options of each commit in the command and in the texts its shells run."""
    from hooks.context._strip import shell_texts, strip_non_command_content

    folder = _resolve_cwd(command, cwd)
    if _COMMIT_PATTERN.search(command):
        yield folder, []
    yield from ((folder, options) for options in _commit_options(command))
    yield from _located_commits(command, Path(_resolve_cwd("", cwd)))
    for text in shell_texts(command):
        entered = _resolve_cwd(text, folder)
        if _COMMIT_PATTERN.search(_command_lines(strip_non_command_content(text))):
            yield entered, []
        yield from ((entered, options) for options in _commit_options(text))
        yield from _located_commits(text, Path(folder))


def _selected(cwd: str, options: Sequence[str]) -> list[str]:
    folder, git_dir = place(Path(cwd), options, "commit")
    return ["-C", str(folder), *(["--git-dir", str(git_dir)] if git_dir else [])]


def _current_branch(cwd: str, options: Sequence[str] = ()) -> str:
    """Return the current branch of the repository git's own options select, or empty string on failure."""
    try:
        result = subprocess.run(
            ["git", *options, "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def check_commit_on_main(payload: dict[str, Any]) -> None:
    """Block `git commit` when HEAD is on main/master.

    AI should always work on a feature branch. Committing on main (even
    locally) pollutes main history and encourages the wrong workflow.
    Should only be called when tool_name == 'Bash'.
    """
    tool_input = payload.get("tool_input", {})
    command = tool_input.get("command", "")
    if not command:
        return
    payload_cwd = payload.get("cwd") or payload.get("tool_input", {}).get("cwd") or ""
    for cwd, options in _commits(command, payload_cwd):
        branch = _current_branch(cwd, _selected(cwd, options))
        if branch not in ("main", "master"):
            continue
        log(
            "branch_guard: commit on main blocked",
            {
                "branch": branch,
                "command": command[:200],
                "cwd": cwd,
                "session_id": payload.get("session_id", ""),
            },
        )
        raise BlockAction(
            f"BLOCKED: git commit on '{branch}' branch is not allowed.\n"
            f"Create a feature branch first:\n"
            f"  git checkout -b feat/<short-description>\n"
            f"Then commit and open a PR to main when ready."
        )
