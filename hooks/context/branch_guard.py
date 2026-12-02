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
from pathlib import Path

from hooks._redis import get_redis, redis_key
from hooks.common import log
from hooks.config import AGENTIHOOKS_HOME
from hooks.hook_manager import BlockAction

_BRANCH_SIGNAL_TYPE = "branch_create_signal"
_PR_SIGNAL_TYPE = "pr_create_signal"
_BRANCH_SIGNAL_TTL = 300
_PR_SIGNAL_TTL = 14400
_PR_SIGNAL_MAX_COUNT = 3


def _branch_signal_key(session_id: str) -> str:
    return redis_key(_BRANCH_SIGNAL_TYPE, session_id)


def _branch_signal_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.branch"


def _pr_signal_key(session_id: str) -> str:
    return redis_key(_PR_SIGNAL_TYPE, session_id)


def _pr_signal_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.pr"


def set_branch_signal(session_id: str) -> None:
    r = get_redis()
    if r:
        try:
            r.setex(_branch_signal_key(session_id), _BRANCH_SIGNAL_TTL, "1")
        except Exception as e:
            log("branch_guard.set_branch_signal redis failed", {"error": str(e)})
    try:
        f = _branch_signal_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("1")
    except Exception as e:
        log("branch_guard.set_branch_signal file failed", {"error": str(e)})


def clear_branch_signal(session_id: str) -> None:
    r = get_redis()
    if r:
        try:
            r.delete(_branch_signal_key(session_id))
        except Exception:
            pass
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
    r = get_redis()
    if r:
        try:
            return bool(r.exists(_branch_signal_key(session_id)))
        except Exception:
            pass
    return _branch_signal_flag(session_id).exists()


def set_pr_signal(session_id: str) -> None:
    """Arm the PR signal; a re-signal resets the PR counter, as the limit message promises."""
    r = get_redis()
    if r:
        try:
            r.setex(_pr_signal_key(session_id), _PR_SIGNAL_TTL, "1")
        except Exception as e:
            log("branch_guard.set_pr_signal redis failed", {"error": str(e)})
    try:
        f = _pr_signal_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("1")
    except Exception as e:
        log("branch_guard.set_pr_signal file failed", {"error": str(e)})
    clear_pr_counter(session_id)


def clear_pr_signal(session_id: str) -> None:
    r = get_redis()
    if r:
        try:
            r.delete(_pr_signal_key(session_id))
        except Exception:
            pass
    try:
        _pr_signal_flag(session_id).unlink(missing_ok=True)
    except Exception:
        pass
    clear_pr_counter(session_id)


def _pr_counter_key(session_id: str) -> str:
    return redis_key("pr_create_count", session_id)


def _pr_counter_flag(session_id: str) -> Path:
    return AGENTIHOOKS_HOME / "prod_bypass" / f"{session_id}.pr_count"


def increment_pr_counter(session_id: str) -> int:
    r = get_redis()
    if r:
        try:
            count = int(r.incr(_pr_counter_key(session_id)))
            r.expire(_pr_counter_key(session_id), _PR_SIGNAL_TTL)
            return count
        except Exception as e:
            log("branch_guard.increment_pr_counter redis failed", {"error": str(e)})
    try:
        f = _pr_counter_flag(session_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        existing = int(f.read_text().strip()) if f.exists() else 0
        count = existing + 1
        f.write_text(str(count))
        return count
    except Exception as e:
        log("branch_guard.increment_pr_counter file failed", {"error": str(e)})
    return 0


def _get_pr_counter(session_id: str) -> int:
    r = get_redis()
    if r:
        try:
            v = r.get(_pr_counter_key(session_id))
            return int(v) if v else 0
        except Exception:
            pass
    try:
        f = _pr_counter_flag(session_id)
        return int(f.read_text().strip()) if f.exists() else 0
    except Exception:
        return 0


def clear_pr_counter(session_id: str) -> None:
    r = get_redis()
    if r:
        try:
            r.delete(_pr_counter_key(session_id))
        except Exception:
            pass
    try:
        _pr_counter_flag(session_id).unlink(missing_ok=True)
    except Exception:
        pass


def _has_pr_signal(session_id: str) -> bool:
    if not session_id:
        return False
    r = get_redis()
    if r:
        try:
            return bool(r.exists(_pr_signal_key(session_id)))
        except Exception:
            pass
    return _pr_signal_flag(session_id).exists()


_PR_CREATE_PATTERN = re.compile(r"\bgh\b[^|&;\n]*?\bpr\s+create\b")

_PR_BASE_RE = re.compile(r"(?:^|\s)(?:--base[\s=]+|-B\s*)(\S+)")
PROTECTED_PR_BASES = frozenset({"main", "master", "v1"})


_BRANCH_CREATE_PATTERNS = [
    re.compile(r"\bgit\s+checkout\s+-[bB]\b"),
    re.compile(r"\bgit\s+switch\s+-[cC]\b"),
    re.compile(
        r"\bgit\s+branch\s+(?!(-[aAvVlLrRdD]|--list|--all|--verbose|--delete|--remotes|--sort|--contains|--merged|--no-merged|-m|-M|--move|--copy|-c|-C|--set-upstream-to|--unset-upstream|--edit-description|--format|--show-current))\S+"
    ),
]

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
        "Recommended approach: create a GitHub Actions workflow with workflow_dispatch\n"
        "that handles tagging, version bumping, and changelog generation automatically.\n"
        "Place it at .github/workflows/release.yml with a dispatch trigger so you can\n"
        "run it from the GitHub UI or via `gh workflow run release.yml`.\n"
        "This keeps version control centralized, auditable, and out of local machines.",
    ),
]

_COMMAND_SEPARATORS = ";&|()\n"
_INLINE_WHITESPACE = " \t\r"
_WHITESPACE = re.compile(r"\s")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
_SHELL_SCRIPT_FLAG = re.compile(r"-[A-Za-z]*c[A-Za-z]*")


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
    lines: list[str] = []
    words: list[str] = []
    arguments: list[str] = []
    script_next = False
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
                "Use --base dev for a worktree PR. CI alone opens promotion PRs."
            )
        base = bases[-1]
        if base == "dev":
            log("branch_guard: PR into dev allowed", {"session_id": session_id})
            return
        protected = base in PROTECTED_PR_BASES
        try:
            from hooks.context.controls_toggle import is_controls_disabled as _ctl_off

            _bypass_active = not protected and _ctl_off(session_id)
        except Exception:
            _bypass_active = False
        if not _bypass_active and not _has_pr_signal(session_id):
            log(
                "branch_guard: PR creation blocked (no signal)",
                {"command": command[:200], "base": base, "session_id": session_id},
            )
            if protected:
                raise BlockAction(
                    f"BLOCKED: a PR into '{base}' needs the operator's PR phrase in this session.\n"
                    "The operator includes 'open a pr', 'create a pr', 'make a pr' or 'pr please' in a message; "
                    "bypass mode does not replace it.\n"
                    f"Merging into '{base}' stays with the operator or CI."
                )
            raise BlockAction(
                f"BLOCKED: agent PR creation into '{base}' is disabled (CI Manifesto §15).\n"
                "PRs into dev need no signal; CI alone promotes into main, master and v1.\n"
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
    if not re.fullmatch(r"push\.followtags|remote\..+\.mirror", key, re.IGNORECASE):
        return False
    return not separator or bool(re.fullmatch(r"true|yes|on|[+-]?0*[1-9][0-9]*", value, re.IGNORECASE))


def _writes_tag_config(arguments: list[str]) -> bool:
    read_modes = {
        "--get",
        "--get-all",
        "--get-regexp",
        "--get-urlmatch",
        "--get-color",
        "--get-colorbool",
        "--list",
        "-l",
        "--unset",
        "--unset-all",
        "--rename-section",
        "--remove-section",
        "--edit",
        "-e",
        "get",
        "list",
        "unset",
        "rename-section",
        "remove-section",
        "edit",
    }
    tokens = iter(arguments)
    for token in tokens:
        if token in read_modes:
            return False
        if token in {"--file", "-f", "--blob", "--type", "--default", "--value"}:
            next(tokens, "")
        elif token != "set" and not token.startswith("-"):
            return _enables_tag_config(f"{token}={next(tokens, '')}")
    return False


def _git_sends_tags_via_config(arguments: list[str]) -> bool:
    tokens = iter(arguments)
    settings: list[str] = []
    for token in tokens:
        if token == "-c":
            settings.append(next(tokens, ""))
        elif token.startswith("-c"):
            settings.append(token[2:])
        elif token in {"-C", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}:
            next(tokens, "")
        elif not token.startswith("-"):
            if token == "push":
                return any(_enables_tag_config(setting) for setting in settings)
            return token == "config" and _writes_tag_config(list(tokens))
    return False


def _check_tag_config(commands: list[list[str]]) -> None:
    for words in commands:
        for index, word in enumerate(words):
            if Path(word).name == "git" and _git_sends_tags_via_config(words[index + 1 :]):
                raise BlockAction("BLOCKED: Pushing tags is blocked; release tags are issued by CI only.")


def check_branch_guard(payload: dict) -> None:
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

    from hooks.context._strip import strip_non_command_content

    commands: list[list[str]] = []
    check_text = _command_lines(strip_non_command_content(command), commands=commands)
    _check_tag_config(commands)

    try:
        from hooks.context.controls_toggle import is_controls_disabled

        _bypass_active = is_controls_disabled(payload.get("session_id", ""))
    except Exception:
        _bypass_active = False

    for pattern, message in _BLOCKED_PATTERNS:
        if pattern.search(check_text):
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
    for pattern in _BRANCH_CREATE_PATTERNS:
        if pattern.search(check_text) and not _has_branch_signal(session_id):
            log(
                "branch_guard: branch creation blocked",
                {"command": command[:200], "pattern": pattern.pattern, "session_id": session_id},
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


_COMMIT_PATTERN = re.compile(r"\bgit\s+commit\b")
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


def _current_branch(cwd: str) -> str:
    """Return the current git branch name, or empty string on failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def check_commit_on_main(payload: dict) -> None:
    """Block `git commit` when HEAD is on main/master.

    AI should always work on a feature branch. Committing on main (even
    locally) pollutes main history and encourages the wrong workflow.
    Should only be called when tool_name == 'Bash'.
    """
    tool_input = payload.get("tool_input", {})
    command = tool_input.get("command", "")
    if not command or not _COMMIT_PATTERN.search(command):
        return

    payload_cwd = payload.get("cwd") or payload.get("tool_input", {}).get("cwd") or ""
    cwd = _resolve_cwd(command, payload_cwd)
    branch = _current_branch(cwd)
    if branch in ("main", "master"):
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
