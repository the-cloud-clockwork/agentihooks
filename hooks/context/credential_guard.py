#!/usr/bin/env python3
"""Credential-read guard — blocks a read whose OUTPUT would be a secret value.

Runs on every target. Reading IS the exposure: a value that reaches the transcript is
published and has to be rotated, so the guard blocks the read rather than redacting the
output. It covers what ``permissions.deny`` provably cannot: shell sourcing, environment
dumps, interpreter reads, container/remote reads, value-rendering platform commands, and
emitting a secret-named variable.

Decisions are operand-aware: a sensitive path blocks only when a reader consumes it — as a
positional operand, a ``<`` redirect target, an option value, a ``git`` revision path, or
inside an interpreter one-liner. Naming the file (``find -name .env``) is not a read.
A recursive search over a tree holding a credential file gets exclusions injected under
``allow_rewrite``; otherwise the guard blocks. The exclusions name the shell rc files too:
Claude Code 2.1.355 and 2.1.358 open no prompt for them, not even beside a deny rule on one.

``evaluate(payload, ...)`` returns a ``Verdict``; ``decide(payload)`` is the block-only view
used by the standalone launcher. The module has no intra-package imports so it also runs by
file path as the bundle's second, independent PreToolUse process.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from glob import glob as matching_paths
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from tree_sitter import Node

SAFE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".tpl")

SHELL_RC = {
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".profile",
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".bash_history",
    ".zsh_history",
}

CREDENTIAL_FILES = {".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", "launch-grant"}

KIND_DOTENV = "dotenv"
KIND_SHELLRC = "shellrc"
KIND_CREDENTIAL = "credential"
KIND_ENVIRONMENT = "environment"
KIND_RECURSIVE = "recursive"
KIND_REMOTE = "remote"


def sensitive_kind(token):
    """Classify a path-ish token, or return None when it is not sensitive."""
    if not token:
        return None
    token = token.strip().strip("'\"")
    base = token.rstrip("/").split("/")[-1]
    if not base or base.endswith(SAFE_SUFFIXES):
        return None
    if base == ".env" or base.startswith(".env.") or (base.endswith(".env") and len(base) > 4):
        return KIND_DOTENV
    if base in SHELL_RC:
        return KIND_SHELLRC
    if base in CREDENTIAL_FILES:
        return KIND_CREDENTIAL
    if base == "credentials" and ".aws" in token:
        return KIND_CREDENTIAL
    if base == "environ" and token.startswith("/") and PROC_DIR.match("/" + token.lstrip("/")):
        return KIND_ENVIRONMENT
    return None


SENSITIVE_EXEMPLARS = (".env", ".env.local", "stack.env", "credentials") + tuple(SHELL_RC) + tuple(CREDENTIAL_FILES)

GLOB_CHARS = re.compile(r"[*?\[]")


def glob_could_match_sensitive(pattern):
    pattern = pattern.strip().strip("'\"")
    if not GLOB_CHARS.search(pattern):
        return False
    base = pattern.rstrip("/").split("/")[-1]
    return any(fnmatch.fnmatchcase(ex, base) for ex in SENSITIVE_EXEMPLARS)


SECRETISH_NAME = re.compile(
    r"(?i)(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|APIKEY|CREDENTIAL"
    r"|PRIVATE_?KEY|ACCESS_?KEY|SESSION_?KEY|AUTH)"
)
SET_TEST = re.compile(
    r"\s*(?:test|\[\[?)\s+-[nz]\s+"
    r"\"\$(?:\{[A-Za-z_][A-Za-z0-9_]*(?::?-)?\}|[A-Za-z_][A-Za-z0-9_]*)\"(?:\s+\]\]?)?\s*"
)
XTRACE = re.compile(r"\s-[A-Za-z]*x|\bxtrace\b")

QUOTING = re.compile(r"[\"'\\]")
PROC_DIR = re.compile(r"/proc\b")
SHELL_WORD_BREAK = re.compile(r"[\s;|&()<>]+")
CD_OPERAND = re.compile(r"\b(?:cd|pushd)(?:\s+-\S*)*\s+(\S+)")
BARE_ENVIRON = re.compile(r"(?<![\w.])environ\b")
PID_NAMES = frozenset({"self", "thread-self"})
DEPTH_SHIFTING_SEGMENTS = frozenset({".", "..", "**"})
LINK_SEGMENTS = ("cwd", "root", "fd")
EXPANDING_SEGMENT = re.compile(r"[$`{]")


READER_VERBS = {
    "cat",
    "head",
    "tail",
    "sed",
    "less",
    "more",
    "bat",
    "strings",
    "xxd",
    "od",
    "nl",
    "tac",
    "awk",
    "grep",
    "egrep",
    "fgrep",
    "rg",
    "ack",
    "jq",
    "yq",
    "cp",
    "tar",
    "dd",
    "base64",
    "gpg",
    "openssl",
    "vi",
    "vim",
    "nano",
    "view",
    "git",
    "dotenv",
    "scp",
    "rsync",
    "sftp",
    "diff",
    "cmp",
}

SOURCERS = {"source", "."}
INTERPRETERS = {"python", "python2", "python3", "node", "ruby", "perl", "php", "sh", "bash", "zsh", "dash"}
SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
AWKS = frozenset({"awk", "gawk", "mawk", "nawk"})
ENVIRON_VALUE = re.compile(r"\bENVIRON\s*\[")
GREP_FAMILY = {"grep", "egrep", "fgrep", "rg", "ack"}
PAGERS = {"cat", "head", "tail", "less", "more", "bat", "tac", "nl"}
WRAPPERS = {"docker", "podman", "nerdctl", "kubectl", "ssh"}
ENV_DUMP_VERBS = frozenset({"env", "printenv", "export", "declare", "set", "compgen"})
WRAPPER_EXEC_SUBCOMMAND = {"kubectl": "exec", "docker": "exec", "podman": "exec", "nerdctl": "exec"}
COMPGEN_DUMP_FLAGS = frozenset({"-v", "-e"})
PYTHON_VERBS = frozenset({"python", "python2", "python3"})
PY_ENVIRON = re.compile(r"\bos\.environ\b")
PY_ENVIRON_LEN_SAFE = re.compile(r"\blen\(\s*os\.environ\s*\)")
RUBY_ENV = re.compile(r"\bENV\b")
PERL_ENV = re.compile(r"%ENV\b")
INDIRECT_DEREF = re.compile(r"\$\{!\s*[A-Za-z_][A-Za-z0-9_]*\s*\}")
AWK_RAW_ENVIRON_LOOP = re.compile(r"for\s*\(\s*(\w+)\s+in\s+ENVIRON\s*\)\s*print\s+\1\b")
GH_TOKEN_SUBCOMMANDS = {"status", "token"}
GIT_READ_SUBCOMMANDS = {"diff", "show", "grep", "log", "blame", "cat-file", "difftool"}
PATTERN_FLAGS = {"-e", "--regexp"}
FIND_NAME_FLAGS = {
    "-name",
    "-iname",
    "-path",
    "-ipath",
    "-wholename",
    "-iwholename",
    "-regex",
    "-iregex",
    "-lname",
    "-ilname",
}
FIND_EXEC_FLAGS = {"-exec", "-execdir", "-ok", "-okdir"}
EXCLUSION_OPTS = re.compile(r"^--?(?:exclude|exclude-dir|exclude-from|glob|iglob|ignore|ignore-file|g)$")
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
ACCESS_ENV = r"(?:(?:agentihooks\s+access|-m\s+scripts\.access_env)\s+env\b|access_env\.(?:main|values)\s*\()"

NON_CONTENT_GREP = re.compile(r"(?:^|\s)-[A-Za-z]*[clLq]")

SENSITIVE_FRAGMENT = re.compile(
    r"[\w./~-]*(?:"
    r"\.env(?:\.[\w-]+)*"
    r"|[\w-]+\.env"
    r"|\.bashrc|\.bash_profile|\.bash_login|\.profile"
    r"|\.zshrc|\.zprofile|\.zshenv|\.bash_history|\.zsh_history"
    r"|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.pgpass|launch-grant"
    r"|\.aws/credentials"
    r")(?![\w-])"
)

GREP_VERBS = ("grep", "egrep", "fgrep")
GREP_ARG_FLAGS = set("efABCmdD")
NAME_STAGE = (
    re.compile(r"^\s*cut\s+.*-f\s*1(\s|$)"),
    re.compile(r"^\s*sed\s+.*s/=\.\*//"),
    re.compile(r"^\s*awk\s+.*-F.*print\s+\$1"),
)
NEUTRAL_STAGE = re.compile(r"^\s*(sort|uniq|column|tr)\b")


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n(.*?)^\s*\2\s*$", re.S | re.M)
HEREDOC_TOKEN = re.compile(r"<<AHHEREDOC(\d+)([^\n]*)")
SCRIPT_RUNNERS = SHELLS | SOURCERS | {"eval", "su", "ksh", "mksh", "ash", "fish", "csh", "tcsh"}
WRAPPER_VALUE_FLAGS: dict[str, set[str]] = {
    "sudo": {
        "-u",
        "--user",
        "-g",
        "--group",
        "-h",
        "--host",
        "-p",
        "--prompt",
        "-C",
        "--close-from",
        "-D",
        "--chdir",
        "-R",
        "--chroot",
        "-T",
        "--command-timeout",
        "-r",
        "--role",
        "-t",
        "--type",
        "-U",
        "--other-user",
    },
    "env": {"-u", "--unset", "-C", "--chdir"},
    "doas": {"-u", "-C"},
    "command": set(),
    "exec": {"-a"},
    "time": {"-f", "--format", "-o", "--output"},
    "nohup": set(),
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    "timeout": {"-k", "--kill-after", "-s", "--signal"},
    "stdbuf": {"-i", "--input", "-o", "--output", "-e", "--error"},
    "setsid": set(),
    "busybox": set(),
    "xargs": set("-a -d -E -I -L -n -P -s".split())
    | set("--arg-file --delimiter --max-args --max-procs --max-chars --process-slot-var".split()),
}
LAUNCHERS = frozenset(WRAPPER_VALUE_FLAGS)
SEGMENT_DELIM = re.compile(r"&&|\|\||;|\n")
STAGE_DELIM = re.compile(r"(?<!\|)\|(?!\|)")
SUBSTITUTION_OPEN = re.compile(r"\$\(|<\(|`")
BODY_SUBSTITUTION_OPEN = re.compile(r"\\.|\$\(|`", re.S)
BACKTICK = re.compile("`")
BACKTICK_ESCAPE = re.compile(r"\\([`$\\])")
FIRST_CLOSE = re.compile(r"[^()]*\)")
PAREN_OPENERS = ("$(", "<(")
NESTED_OPENS = ("(", "'", '"', "`")
CLOSERS = {"(": ")", "'": "'", '"': '"', "`": "`"}
MAX_SUBSTITUTION_DEPTH = 8
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

GREP_STYLE = frozenset({"grep", "egrep", "fgrep", "rgrep", "ugrep", "ug"})
GLOB_BLIND = frozenset({"rg", "ag", "ack"})
SEARCH_VERBS = GREP_STYLE | GLOB_BLIND
ALWAYS_RECURSIVE = GLOB_BLIND | {"rgrep", "ugrep", "ug", "git"}
SEARCH_KEYWORDS = frozenset({"if", "then", "else", "elif", "while", "until", "do", "!", "{"})
SEARCH_LAUNCHERS = frozenset(LAUNCHERS) - {"busybox"}
SHELL_LEAD = re.compile(
    r"(?:\s*(?:\(|time(?=\s*\()|(?:" + "|".join(re.escape(word) for word in sorted(SEARCH_KEYWORDS)) + r")(?=[\s(])))+"
)
DURATION = re.compile(r"[\d.]+[smhd]?")
SEARCH_VALUE_FLAGS = {"rg": "efABCmdgtTMjEr", "ag": "ABCGmpW", "ack": "ABCm", "git": "efABCmO"}
LONG_VALUE_OPTIONS = frozenset(
    "--after-context --before-context --context --directories --exclude --exclude-dir --exclude-from --file --glob "
    "--iglob --include --max-count --max-depth --regexp --replace --type --type-not".split()
)
NAMES_ONLY_FLAGS = {"rg": "clq"}
NAMES_ONLY_OPTIONS = frozenset(
    "--count --count-matches --files --files-with-matches --files-without-match --name-only --quiet --silent "
    "--type-list".split()
)
PATTERN_OPTIONS = frozenset({"-e", "--regexp", "-f", "--file"})
GREP_FILTERS = frozenset({"--include", "--exclude"})
RG_FILTERS = frozenset({"-g", "--glob", "--iglob"})
PATHSPEC_MAGIC = re.compile(r":(?:/?[!^]|\(([^)]*)\))")
STARTUP_FILE_TYPES = frozenset({"sh", "zsh", "all"})
EXPANDED_OPERAND = re.compile(r"[*?\[$`]")
EXCLUDED_NOTE = "credential files excluded from recursive search"
BRACES = re.compile(r"\{([^{}]*)\}")
REDIRECT_WORD = re.compile(r"(?:\d+|&)?(?:>>|>\||>&|<<<|<<|<&|<>|[<>])")
SHELL_WORD = re.compile(REDIRECT_WORD.pattern + r"|(?:[^\s'\"\\<>&]|\\.|'[^']*'|\"(?:\\.|[^\"\\])*\")+|['\"&]", re.S)
COMMAND_PART = re.compile(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|\s+\d*[<>&]|\s+#|.", re.S)
COMMAND_STOP = re.compile(r"\s+(?:\d*[<>&]|#)|[<>&]")


def split_outside_quotes(delim, text):
    """Like ``re.split`` with a capturing group, but a delimiter inside quotes is data."""
    parts, start, i, quote = [], 0, 0, None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 1
        else:
            m = delim.match(text, i)
            if m:
                parts.extend((text[start:i], m.group(0)))
                start = i = m.end()
                continue
        i += 1
    parts.append(text[start:])
    return parts


def shell_redirect_text(node: Node) -> str:
    text = node.text or b""
    if node.type != "heredoc_redirect":
        return text.decode()
    opener = next((child for child in node.named_children if child.type == "heredoc_start"), None)
    line_end = text.find(b"\n")
    if opener is None or line_end < 0:
        return text.decode()
    redirects = b" ".join(child.text or b"" for child in node.named_children if child.type == "file_redirect")
    return (text[: opener.end_byte - node.start_byte] + b" " + redirects + text[line_end:]).decode()


def shell_nodes(
    node: Node,
    ctx: Context,
    downstream: tuple[str, ...] = (),
    redirects: tuple[str, ...] = (),
) -> Iterator[tuple[Node, Context, tuple[str, ...], tuple[str, ...]]]:
    if node.type in {"function_definition", "subshell", "pipeline"}:
        ctx = Context(ctx.cwd, ctx.recursive, ctx.allow_rewrite)
    if node.type == "redirected_statement":
        body = node.child_by_field_name("body")
        if body:
            attached = tuple(shell_redirect_text(child) for child in node.named_children if child != body)
            yield from shell_nodes(body, ctx, downstream, redirects + attached)
            for child in node.named_children:
                if child.type == "heredoc_redirect":
                    yield from shell_nodes(child, ctx, downstream, redirects)
            return
    if node.type == "pipeline":
        stages = node.named_children
        for i, stage in enumerate(stages):
            following = tuple((child.text or b"").decode() for child in stages[i + 1 :])
            yield from shell_nodes(stage, ctx, following + downstream, redirects)
    elif node.type in {
        "command",
        "declaration_command",
        "unset_command",
        "test_command",
        "variable_assignment",
        "redirected_statement",
    }:
        yield node, ctx, downstream, redirects
    elif node.type != "heredoc_body":
        for child in node.named_children:
            if node.type == "heredoc_redirect" and child.start_byte >= node.start_byte + (node.text or b"").find(b"\n"):
                continue
            inner = (
                Context(ctx.cwd, ctx.recursive, ctx.allow_rewrite)
                if node.type.endswith("_statement") and node.type != "compound_statement"
                else ctx
            )
            inner.find_filters = None
            inner.find_roots = []
            yield from shell_nodes(child, inner, downstream, redirects)


def shell_command_verdict(text: str, ctx: Context, downstream: tuple[str, ...]) -> Verdict:
    masked, heredocs = mask_heredocs(text)
    reason = env_dump_verdict(" | ".join((masked, *downstream)))
    if reason:
        return Verdict(block=reason)
    v = heredoc_verdict(masked, heredocs, ctx)
    if v.block:
        return v
    toks = tokens_of(bare_stage(masked))
    redirect_end = past_redirects(toks, 0)
    normalized = shlex.join([*toks[redirect_end:], *toks[:redirect_end]]) if redirect_end else masked
    v = script_verdict(normalized, ctx)
    if v.block:
        return v
    v = search_verdict(masked, ctx)
    if v.rewrite:
        return Verdict(rewrite=unmask_heredocs(str(v.rewrite), heredocs))
    return v


def shell_verdict(command: str, ctx: Context) -> Verdict | None:
    try:
        import tree_sitter_bash
        from tree_sitter import Language, Parser
    except ImportError:
        return Verdict(block="BLOCKED: credential guard Bash parser unavailable; repair the runtime dependencies.")
    source = command.encode()
    root = Parser(Language(tree_sitter_bash.language())).parse(source).root_node
    if root.has_error:
        pending = [root]
        while pending:
            node = pending.pop()
            if node.type == "heredoc_body":
                continue
            if node.is_missing and first_sensitive(SENSITIVE_FRAGMENT.findall(command))[1]:
                return Verdict(block="BLOCKED: incomplete shell syntax near a credential path.")
            pending.extend(node.children)
        return None
    edits: list[tuple[int, int, str]] = []
    for node, inner, downstream, redirects in shell_nodes(root, ctx):
        text = (node.text or b"").decode()
        suffix = " " + " ".join(redirects) if redirects else ""
        v = shell_command_verdict(text + suffix, inner, downstream)
        if v.block:
            return v
        if v.rewrite:
            rewritten = str(v.rewrite)
            edits.append((node.start_byte, node.end_byte, rewritten[: -len(suffix)] if suffix else rewritten))
        inner.track_cd(text)
    for start, end, rewritten in reversed(edits):
        source = source[:start] + rewritten.encode() + source[end:]
    return Verdict(rewrite=source.decode()) if edits else ALLOW


def scan_step(stack: list[str], text: str, i: int) -> int:
    """Apply text[i] to the stack of open parentheses and quotes; the number of characters it consumes."""
    ch, top = text[i], stack[-1]
    if ch == "\\" and top != "'":
        return 2
    if ch == CLOSERS[top]:
        stack.pop()
    elif top == "(" and ch in NESTED_OPENS:
        stack.append(ch)
    elif top == '"' and text.startswith("$(", i):
        stack.append("(")
        return 2
    return 1


def paren_close(text: str, start: int) -> int | None:
    """Index of the parenthesis balancing the one opened just before start, quoted and escaped text skipped, or None."""
    stack = ["("]
    positions = iter(range(start, len(text)))
    for i in positions:
        for _ in range(scan_step(stack, text, i) - 1):
            next(positions, None)
        if not stack:
            return i
    return None


def is_escaped(text: str, index: int) -> bool:
    """Whether an odd run of backslashes stands right before the character at index."""
    start = index
    while start and text[start - 1] == "\\":
        start -= 1
    return (index - start) % 2 == 1


def backtick_close(text: str, start: int) -> int | None:
    """Index of the unescaped backtick closing the one at start; an escaped one pairs only with an escaped next one."""
    literal = is_escaped(text, start)
    for tick in BACKTICK.finditer(text, start + 1):
        if is_escaped(text, tick.start()) == literal:
            return tick.start()
        if literal:
            return None
    return None


def substitution_close(text: str, opened: re.Match[str]) -> int | None:
    """Index closing the substitution an opener starts: its balanced parenthesis, else its first one, or its backtick."""
    if opened.group() == "`":
        return backtick_close(text, opened.start())
    if opened.group() not in PAREN_OPENERS:
        return None
    balanced = paren_close(text, opened.end())
    if balanced is not None:
        return balanced
    first = FIRST_CLOSE.match(text, opened.end())
    return first.end() - 1 if first else None


def substitutions(text: str, opener: re.Pattern[str] = SUBSTITUTION_OPEN) -> list[str]:
    """The body of each outermost command or process substitution in the text, read to its close as bash reads it."""
    bodies: list[str] = []
    end = 0
    for opened in opener.finditer(text):
        if opened.start() < end:
            continue
        close = substitution_close(text, opened)
        if close is not None:
            body = text[opened.end() : close]
            unescape = opened.group() == "`" and not is_escaped(text, opened.start())
            bodies.append(BACKTICK_ESCAPE.sub(r"\1", body) if unescape else body)
            end = close + 1
    return bodies


def strip_heredocs(cmd: str) -> str:
    """Drop heredoc bodies — they are data fed to a command, not commands; the delimiter line stays."""
    return HEREDOC.sub(lambda m: "<<HEREDOC" + m.group(3), cmd)


def mask_heredocs(cmd: str) -> tuple[str, list[re.Match[str]]]:
    """``strip_heredocs`` that can be undone: (masked command, original heredocs)."""
    kept: list[re.Match[str]] = []

    def _keep(match: re.Match[str]) -> str:
        kept.append(match)
        return f"<<AHHEREDOC{len(kept) - 1}{match.group(3)}"

    return HEREDOC.sub(_keep, cmd), kept


def unmask_heredocs(cmd: str, kept: list[re.Match[str]]) -> str:
    """The masked command with each heredoc's opener and body put back around its delimiter line."""

    def _restore(token: re.Match[str]) -> str:
        heredoc = kept[int(token.group(1))]
        line_start, line_end = heredoc.span(3)
        return heredoc.string[heredoc.start() : line_start] + token.group(2) + heredoc.string[line_end : heredoc.end()]

    return HEREDOC_TOKEN.sub(_restore, cmd)


def split_commands(cmd):
    return [c for c in re.split(r"&&|\|\||;|\n", cmd) if c.strip()]


def split_stages(command):
    return [s for s in re.split(r"(?<!\|)\|(?!\|)", command) if s.strip()]


def tokens_of(text):
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def wrapper_option_takes_value(wrapper: str, option: str) -> bool:
    flags = WRAPPER_VALUE_FLAGS[wrapper]
    if option.startswith("--"):
        return option in flags
    for i, char in enumerate(option[1:], 1):
        if f"-{char}" in flags:
            return i == len(option) - 1
    return False


def verb_index(tokens: list[str]) -> int:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("sudo", "command", "env") and i + 1 < len(tokens):
            i += 1
            if tok != "command":
                while i < len(tokens) and tokens[i].startswith("-"):
                    option = tokens[i]
                    i += 1
                    if option == "--":
                        break
                    i += int(wrapper_option_takes_value(tok, option) and i < len(tokens))
            continue
        if ASSIGNMENT.match(tok) and i + 1 < len(tokens):
            i += 1
            continue
        return i
    return len(tokens)


def verb_of(tokens):
    i = verb_index(tokens)
    return tokens[i].split("/")[-1] if i < len(tokens) else ""


def bare_stage(stage_text: str) -> str:
    """The stage without the shell keywords and subshell brackets around its command; every other bracket stays."""
    stage_text = stage_text.replace("\\\n", " ")
    lead = SHELL_LEAD.match(stage_text)
    parts: list[str] = []
    depth = 0
    for m in COMMAND_PART.finditer(stage_text, lead.end() if lead else 0):
        part = m.group()
        depth += (part == "(") - (part == ")")
        parts.append(" " if depth < 0 else part)
        depth = max(depth, 0)
    return "".join(parts)


def past_launcher(toks: list[str]) -> list[str]:
    """The command a launcher starts: the tokens behind its options, their values and the duration timeout takes."""
    name = toks[0].split("/")[-1]
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        option = toks[i]
        if name == "command" and set(option) & {"v", "V"}:
            break
        i += 1
        if option == "--":
            break
        i += int(wrapper_option_takes_value(name, option))
    return toks[i + int(name == "timeout") :]


def launched(toks: list[str]) -> list[str]:
    """The command a stage really starts, behind its assignments and every launcher but xargs."""
    while len(toks) > 1:
        name = toks[0].split("/")[-1]
        if ASSIGNMENT.match(toks[0]):
            toks = toks[1:]
        elif name in WRAPPER_VALUE_FLAGS and name != "xargs":
            toks = past_launcher(toks)
        else:
            break
    return toks


PREAMBLE = (
    "A value read here enters the transcript, which is indexed and permanent — "
    "an exposed credential has to be rotated, not deleted."
)

EXCLUDE_BASENAMES = [".env", ".env.*", "*.env"] + sorted(CREDENTIAL_FILES) + sorted(SHELL_RC)
GREP_EXCLUDES = " ".join("--exclude=" + shlex.quote(b) for b in EXCLUDE_BASENAMES)
RG_EXCLUDES = " ".join("-g " + shlex.quote("!" + b) for b in EXCLUDE_BASENAMES)
GIT_EXCLUDES = " ".join(shlex.quote(":(top,exclude,glob)**/" + b) for b in EXCLUDE_BASENAMES)
GREP_TOOL_EXCLUDES = "!{" + ",".join(EXCLUDE_BASENAMES) + "} !**/.aws/credentials"

ENV_NAMES_SAFE = (
    "awk 'BEGIN{for(k in ENVIRON) if(k ~ /^[A-Za-z_][A-Za-z0-9_]*$/) print k; else n++; "
    'print "malformed names: " n+0}\''
)

ALTERNATIVE = {
    KIND_DOTENV: (
        "To learn what a project configures, read its .env.example / .env.sample.\n"
        'To test whether one variable is set:  test -n "${VAR:-}" && echo set || echo unset'
    ),
    KIND_SHELLRC: (
        "Shell rc files carry the operator's exported credentials. Ask the operator what "
        "is configured, or check size only:  wc -l ~/.bashrc"
    ),
    KIND_CREDENTIAL: (
        "This file exists to hold credentials. Reference the value through its environment "
        "variable or its secret store; never open the file."
    ),
    KIND_ENVIRONMENT: (
        "A variable name that is not a valid identifier can hold a secret, and a value that "
        "spans several lines prints its later lines as if they were names, even through an "
        "identifier filter. Only two listings pass. Valid names and only a count of malformed "
        "ones:\n  " + ENV_NAMES_SAFE + "\n"
        "A count (wc, or grep -c):  env | wc -l\n"
        'To test one variable:  test -n "${VAR:-}" && echo set || echo unset\n'
        'To use a value, reference the variable ("$VAR") so the shell expands it at '
        "execution instead of printing it.\n"
        "For ordinary file reads, spell out a literal path, for example: head -c 1 /srv/project/output.log"
    ),
    KIND_RECURSIVE: (
        "Exclude credential files from the search, after its own filters:\n  grep " + GREP_EXCLUDES + " …\n"
        "  rg " + RG_EXCLUDES + " …\n  git grep … " + GIT_EXCLUDES + "\n  Grep tool, glob: " + GREP_TOOL_EXCLUDES + "\n"
        "Leave out any other file named above by its name. Give rg a folder, and a list of files to grep."
    ),
    KIND_REMOTE: (
        "Name the kind of file to search. This form also runs with the small grep of a container:\n"
        "  find <folder> -type f -name '*.py' -exec grep -n <pattern> {} +\n"
        "Several kinds:  find <folder> -type f \\( -name '*.py' -o -name '*.yml' \\) -exec grep -n <pattern> {} +\n"
        "A full grep takes --include='*.py', or every one of these excludes:\n"
        "  grep -rn " + GREP_EXCLUDES + " --exclude=credentials <pattern> <folder>\n"
        "To search files you name, leave out the recursive flag. To list the files that match, use grep -rl."
    ),
}

MAX_KEYS = 200
MAX_BYTES = 64 * 1024
KEY_STATEMENT = re.compile(
    r"^[^\S\n]*(?:export[^\S\n]+)?([A-Za-z_][A-Za-z0-9_]*)[^\S\n]*=[^\S\n]*"
    r"""(?:(?:'(?:\\'|[^'])*'|"(?:\\.|[^"\\])*")(?=[^\S\n]*(?:#[^\n]*)?$)|[^\n]*)""",
    re.MULTILINE | re.DOTALL,
)


def dotenv_keys(path: str | os.PathLike[str]) -> list[str]:
    """Key names only. Values never leave this process."""
    try:
        with open(os.path.expanduser(path), "r", encoding="utf-8", errors="replace") as fh:
            blob = fh.read(MAX_BYTES)
    except OSError:
        return []
    names: list[str] = []
    for m in KEY_STATEMENT.finditer(blob):
        if m.group(1) not in names:
            names.append(m.group(1))
            if len(names) >= MAX_KEYS:
                break
    return names


def block(what, kind, path=None):
    lines = ["BLOCKED: {}.".format(what), PREAMBLE, ""]
    if kind == KIND_DOTENV and path:
        keys = dotenv_keys(path)
        if keys:
            lines.append("Keys defined (names only): " + ", ".join(keys))
    lines.append(ALTERNATIVE.get(kind, ALTERNATIVE[KIND_CREDENTIAL]))
    return "\n".join(lines)


class Verdict(NamedTuple):
    block: "str | None" = None
    rewrite: "dict | None" = None
    note: "str | None" = None


ALLOW = Verdict()


def read_block(target, kind):
    return Verdict(block=block("reading {} via shell".format(target), kind, target if kind == KIND_DOTENV else None))


def decide_read(tool_input, ctx=None):
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    kind = sensitive_kind(path)
    if kind:
        return Verdict(block=block("reading {}".format(path), kind, path))
    return ALLOW


def grep_tool_globs(glob: str) -> list[str]:
    """The globs of a Grep tool call: split at spaces, and at commas outside a part with braces."""
    return [
        part for word in glob.split() for part in ([word] if "{" in word and "}" in word else word.split(",")) if part
    ]


def decide_grep(tool_input: Mapping[str, object], ctx: "Context | None" = None) -> Verdict:
    ctx = ctx or Context()
    path, glob, pattern = (str(tool_input.get(field) or "") for field in ("path", "glob", "pattern"))
    filters = glob_filters(grep_tool_globs(glob))
    for value in (path, pattern, *(part for wanted, part in filters.parts if wanted)):
        kind = sensitive_kind(value)
        if kind:
            return Verdict(
                block=block("searching the contents of {}".format(value), kind, value if value == path else None)
            )
    if tool_input.get("output_mode") != "content" or os.path.isfile(ctx.resolve(path or ".")):
        return ALLOW
    if ctx.allow_rewrite:
        return Verdict(rewrite={"glob": f"{glob} {GREP_TOOL_EXCLUDES}".strip()}, note=EXCLUDED_NOTE)
    if tool_input.get("type") and tool_input["type"] not in STARTUP_FILE_TYPES:
        return ALLOW
    return recursive_verdict([path or "."], ctx, filters)


def counts_only(stage):
    toks = tokens_of(stage)
    verb = verb_of(toks)
    if verb == "wc":
        return not any(t.startswith("--files0-from") for t in toks)
    if verb not in GREP_VERBS:
        return False
    skip = False
    for tok in toks[verb_index(toks) + 1 :]:
        if skip:
            skip = False
            continue
        if tok == "--":
            return False
        if tok.startswith("--"):
            skip = "=" not in tok
            continue
        if not tok.startswith("-"):
            continue
        for i, ch in enumerate(tok[1:]):
            if ch == "c":
                return True
            if ch in GREP_ARG_FLAGS:
                skip = i == len(tok) - 2
                break
    return False


def pipeline_dump_verdict(stages: list[str], what: str) -> str | None:
    """None once a later stage reduces the pipeline to a pure count; else the dump's block reason."""
    for stage in stages[1:]:
        if counts_only(stage):
            return None
        if not any(p.search(stage) for p in NAME_STAGE) and not NEUTRAL_STAGE.search(stage):
            break
    return block(what, KIND_ENVIRONMENT)


def env_dump_verdict(command: str) -> str | None:
    stages = split_stages(command)
    if not stages:
        return None
    toks = launched(unwrapped(launched([word.text for word in shell_words(bare_stage(stages[0]))])))
    if not toks:
        return None
    verb = verb_of(toks)
    args = [t for t in toks[1:] if not t.startswith("-")]
    flags = [t for t in toks[1:] if t.startswith("-")]

    if verb == "printenv" and args:
        for name in args:
            if SECRETISH_NAME.search(name):
                return block("printing the value of {}".format(name), KIND_ENVIRONMENT)
        return None

    if verb == "compgen":
        if len(stages) == 1 or not any(f in COMPGEN_DUMP_FLAGS for f in flags):
            return None
        return pipeline_dump_verdict(stages, "dumping the whole environment (compgen)")

    dump = (
        (verb == "env" and not args and not any(f.startswith("--") for f in flags))
        or (verb == "printenv" and not args)
        or (verb == "export" and (not toks[1:] or toks[1:] == ["-p"]))
        or (verb == "declare" and "-x" in flags and not args)
        or (verb == "set" and not toks[1:])
    )
    if not dump:
        return None

    return pipeline_dump_verdict(stages, "dumping the whole environment ({})".format(verb))


def proc_environ_verdict(command, cwd):
    flat = QUOTING.sub("", command)
    entered = [op.lstrip("/").split("/")[0] for op in CD_OPERAND.findall(flat)]
    in_proc = bool(PROC_DIR.match(cwd)) or any(fnmatch.fnmatchcase("proc", top) for top in entered)
    words = SHELL_WORD_BREAK.split(flat)
    named = any(path_reads_environ(w) for w in words) or (in_proc and any(leaf_names_environ(w) for w in words))
    if named or ((in_proc or PROC_DIR.search(flat)) and BARE_ENVIRON.search(flat)):
        return block("reading a process environment file under /proc", KIND_ENVIRONMENT)
    return None


def path_reads_environ(word: str) -> bool:
    segments = word.split("/")
    *dirs, leaf = segments
    if any("$" in d for d in dirs) and fnmatch.fnmatchcase("environ", leaf):
        return True
    parts = [p for p in segments if p]
    return any(fnmatch.fnmatchcase("proc", p) and proc_tail_reads_environ(parts[i + 1 :]) for i, p in enumerate(parts))


def proc_tail_reads_environ(tail: list[str]) -> bool:
    if not tail or not leaf_names_environ(tail[-1]):
        return False
    middle = tail[:-1]
    if middle and any(s in DEPTH_SHIFTING_SEGMENTS or EXPANDING_SEGMENT.search(s) for s in tail):
        return True
    if middle and names_pid(middle[0]) and any(names_link(s) for s in middle[1:]):
        return True
    if len(middle) == 3:
        return names_pid(middle[0]) and fnmatch.fnmatchcase("task", middle[1]) and names_pid(middle[2])
    return len(middle) == 1 and names_pid(middle[0])


def names_link(segment: str) -> bool:
    return any(fnmatch.fnmatchcase(link, segment) for link in LINK_SEGMENTS)


def names_pid(segment: str) -> bool:
    return segment.isdigit() or segment in PID_NAMES or bool(GLOB_CHARS.search(segment))


def leaf_names_environ(leaf: str) -> bool:
    return "$" in leaf or "`" in leaf or "}" in leaf or fnmatch.fnmatchcase("environ", leaf)


def echo_secret_verdict(command: str) -> str | None:
    if not re.search(r"\b(echo|printf)\b", command):
        return None
    for piece in [command] if XTRACE.search(command) else untested_pieces(command):
        for name in re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", piece):
            if SECRETISH_NAME.search(name):
                return block(f"printing ${name} to stdout", KIND_ENVIRONMENT)
    return None


def untested_pieces(command: str) -> list[str]:
    """The command's text with every part of a single quoted -c script that is only a set test left out."""
    pieces: list[str] = []
    rest = command
    for stage in split_outside_quotes(STAGE_DELIM, command)[::2]:
        for script in shell_scripts(tokens_of(stage)):
            head, quoted, tail = rest.partition(f"'{script}'")
            if quoted:
                parts = split_outside_quotes(SEGMENT_DELIM, script)
                pieces += [head, *(part for part in parts if not SET_TEST.fullmatch(part))]
                rest = tail
    return [*pieces, rest]


def awk_shell_value_assignment(toks: list[str]) -> bool:
    """True when a ``-v`` flag of an awk invocation assigns a shell-expanded value."""
    rest = toks[verb_index(toks) + 1 :]
    for i, tok in enumerate(rest):
        if tok == "-v" and i + 1 < len(rest):
            if "$" in rest[i + 1]:
                return True
        elif tok.startswith("-v") and len(tok) > 2 and "$" in tok[2:]:
            return True
    return False


def awk_environ_verdict(command: str) -> str | None:
    """Block reason when an awk stage of the command reads, loops raw over, or shell-feeds an ENVIRON value."""
    for stage in split_outside_quotes(STAGE_DELIM, command)[::2]:
        toks = unwrapped(tokens_of(stage))
        if verb_of(toks) not in AWKS:
            continue
        if ENVIRON_VALUE.search(stage):
            return block("printing environment values (awk ENVIRON[...])", KIND_ENVIRONMENT)
        if AWK_RAW_ENVIRON_LOOP.search(stage):
            return block("listing environment names without the identifier filter (awk ENVIRON)", KIND_ENVIRONMENT)
        if awk_shell_value_assignment(toks):
            return block("assigning a shell-expanded value to an awk variable (-v)", KIND_ENVIRONMENT)
    return None


KUBECTL_DESCRIBE = re.compile(r"\bkubectl\b[^|]*?(?<!\S)describe(?!\S)([^|<>]*)")
DESCRIBE_VALUE_FLAGS = frozenset(
    "-f -k -l -n -s -v --chunk-size --filename --kustomize --selector --as --as-group --as-uid --as-user-extra "
    "--cache-dir --certificate-authority --client-certificate --client-key --cluster --context --kubeconfig --kuberc "
    "--log-backtrace-at --log-dir --log-file --log-file-max-size --log-flush-frequency --namespace --profile "
    "--profile-output --request-timeout --server --stderrthreshold --tls-server-name --user --username --v --vmodule "
    "--password --token".split()
)
DESCRIBE_BOOLEAN_SHORTHANDS = "ar"
UNSHOWN_TYPE = re.compile(r"[$`{}*?\[]")
SECRET_RESOURCES = {"secret", "secrets"}
SECRET_KEY_LISTING = (
    "\nkubectl get secret <name> --template='{{range $k,$v:=.data}}{{$k}} {{end}}' "
    "lists the key names without the values."
)


def describe_words(rest: str) -> list[str]:
    """Words of a kubectl describe argument list as the shell passes them, quotes, escapes and parentheses removed."""
    return re.sub(r"[\"'\\()]", "", rest).split()


def describe_operands(words: list[str]) -> list[str]:
    """Positional words of a kubectl describe; only a value flag written without = consumes the next word."""
    taken = {
        index + 1
        for index, word in enumerate(words)
        if word.startswith("-") and "-" + word[1:].lstrip(DESCRIBE_BOOLEAN_SHORTHANDS) in DESCRIBE_VALUE_FLAGS
    }
    return [word for index, word in enumerate(words) if index not in taken and not word.startswith("-")]


def hidden_type(operands: list[str]) -> bool:
    """True when a describe names no resource type, or leaves one for the shell to expand."""
    if not operands:
        return True
    typed = operands if any("/" in word for word in operands) else operands[:1]
    return any(UNSHOWN_TYPE.search(word.split("/")[0]) for word in typed)


def names_secret(word: str) -> bool:
    """True when a describe word names the Secret type: plain, plural, group qualified, in a list or as TYPE/NAME."""
    return any(part.split("/")[0].split(".")[0] in SECRET_RESOURCES for part in word.split(","))


def describe_may_show_secret(words: list[str]) -> bool:
    """True when a describe names Secrets or no literal resource type, as with a file flag or a shell expansion."""
    return any(names_secret(word) for word in words) or hidden_type(describe_operands(words))


def joined_continuations(low: str) -> str:
    """The lowercased segment with each backslash newline removed, as the shell joins a continued line."""
    return low.replace("\\\n", "")


def describes_secrets(low: str) -> bool:
    """True when any kubectl describe in the lowercased segment, line continuations joined, may print a Secret."""
    return any(
        describe_may_show_secret(describe_words(found.group(1)))
        for found in KUBECTL_DESCRIBE.finditer(joined_continuations(low))
    )


DOCKER_VALUE_OPTIONS = frozenset(
    {"-c", "--context", "-h", "--host", "-l", "--log-level", "--config", "--tlscacert", "--tlscert", "--tlskey"}
)
FILTER_OPTIONS = frozenset({"-f", "--filter"})
STAGE_BREAKS = frozenset({"|", "||", "&&", ";", "&"})
REDIRECT_ALONE = re.compile(r"\d*(?:<<?|>>?|&>>?)")
REDIRECT_OPERATOR = re.compile(r"\d*(?:<|>|&>)")
COMMAND_BREAK = re.compile(r"(\|\|?|&&|;|(?<![<>&])&(?![<>&]))")
EXPANDED = re.compile(r"[$`]")
EVENTS_NESTING = 4


def docker_name(token: str) -> bool:
    """True when the word may run the docker client: its file name, with or without a path, an .exe suffix or the
    close of a substitution, or a name the shell expands."""
    name = token.rstrip(")\"'`").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    return name == "docker" or bool(EXPANDED.search(token))


def events_arguments(words: list[str]) -> list[str] | None:
    """The arguments after events when the words run docker events or docker system events, else None."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i].lower() in DOCKER_VALUE_OPTIONS else 1
    if i < len(words) and words[i].lower() == "system":
        i += 1
    if i < len(words) and words[i].lower() == "events":
        return words[i + 1 :]
    return None


def filter_values(arguments: list[str]) -> list[str]:
    """Every filter value of an events argument list, in all its spellings, up to the end of its command; redirects
    and their targets are skipped, a filter's value slot included, since the shell still passes the words after them
    to docker."""
    values: list[str] = []
    i = past_redirects(arguments, 0)
    while i < len(arguments) and arguments[i] not in STAGE_BREAKS:
        word = arguments[i]
        if word in FILTER_OPTIONS:
            i = past_redirects(arguments, i + 1)
            values.append(arguments[i] if i < len(arguments) else "")
        elif word.startswith("--filter="):
            values.append(word.removeprefix("--filter="))
        elif word.startswith("-f") and not word.startswith("--"):
            values.append(word[2:].removeprefix("="))
        i = past_redirects(arguments, i + 1)
    return values


def past_redirects(arguments: list[str], i: int) -> int:
    """The index of the first word at or after i that is not a redirect or a redirect's target."""
    while i < len(arguments):
        if REDIRECT_ALONE.fullmatch(arguments[i]):
            i += 2
        elif REDIRECT_OPERATOR.match(arguments[i]):
            i += 1
        else:
            return i
    return i


def events_stream_leaks(arguments: list[str]) -> bool:
    """True unless the stream carries a literal event filter and no exec event filter, every filter value literal."""
    values = [value.lower() for value in filter_values(arguments)]
    if any(re.search(r"[$`]", value) for value in values):
        return True
    events = [value.partition("=")[2] for value in values if value.partition("=")[0].strip() == "event"]
    return not events or any(event.strip().startswith("exec") for event in events)


def events_may_print_exec(low: str, depth: int = 0) -> bool:
    """True when a docker events stream anywhere in the segment, a quoted remote command included, may print exec or
    healthcheck command lines."""
    words = tokens_of(COMMAND_BREAK.sub(r" \1 ", joined_continuations(low)))
    for i, word in enumerate(words):
        arguments = events_arguments(words[i:]) if docker_name(word) else None
        if arguments is not None and events_stream_leaks(arguments):
            return True
        if depth < EVENTS_NESTING and re.search(r"\s", word) and events_may_print_exec(word, depth + 1):
            return True
    return False


def renderer_verdict(command: str) -> str | None:
    low = command.lower()
    if re.search(r"\bdocker[- ]compose\b.*\bconfig\b", low) and "--no-interpolate" not in low:
        return (
            block(
                "rendering the compose file with interpolated values (docker compose config)",
                KIND_ENVIRONMENT,
            )
            + "\nUse --no-interpolate to see the file without resolved secrets."
        )
    if re.search(r"\bdocker\s+inspect\b", low) and not re.search(r"(--format|\s-f\s)", low):
        return (
            block(
                "dumping container config including its Env array (docker inspect)",
                KIND_ENVIRONMENT,
            )
            + "\nSelect fields instead:  docker inspect --format '{{.State.Status}}' <container>"
        )
    if events_may_print_exec(low):
        return (
            block(
                "streaming container events, whose exec and healthcheck entries print full command lines "
                "with their arguments (docker events)",
                KIND_ENVIRONMENT,
            )
            + "\nFilter to lifecycle events instead:  docker events --filter event=start --filter event=die "
            "--filter event=health_status"
        )
    if gets_secret_values(low):
        return (
            block(
                "printing Secret data (kubectl get secret -o yaml/json)",
                KIND_ENVIRONMENT,
            )
            + SECRET_KEY_LISTING
        )
    if describes_secrets(low):
        return (
            block(
                "describing a Secret or a resource the command does not name "
                "(kubectl describe prints the token of a service account token Secret)",
                KIND_ENVIRONMENT,
            )
            + SECRET_KEY_LISTING
        )
    if len(re.findall(ACCESS_ENV, low)) > len(re.findall(rf'\beval\s+"\$\([^()]*{ACCESS_ENV}\s*\)"', low)):
        return (
            block("printing the Cloudflare Access service token (agentihooks access env)", KIND_ENVIRONMENT)
            + '\nEvaluate it instead:  eval "$(agentihooks access env)", then test each variable by name.'
        )
    return None


KUBECTL_WORDS = re.compile(r"\bkubectl\b")
KUBECTL_END = re.compile(r"[|<>;&]")
SHELL_GROUPING = re.compile(r"[()`]")
VALUE_FLAGS = {"--output": "output", "--template": "template", "--raw": "raw"}
SHORT_OUTPUT = re.compile(r"-[arwh]*o=?(.*)")
RAW_SECRET = re.compile(r"/secrets(?:[/?]|$)|\$")
GET_VALUE_FLAGS = {
    "-n",
    "--namespace",
    "-l",
    "--selector",
    "-f",
    "--filename",
    "-k",
    "--kustomize",
    "-o",
    "--output",
    "--template",
    "--raw",
    "--sort-by",
    "--field-selector",
    "--label-columns",
    "--chunk-size",
    "--subresource",
    "--context",
    "--cluster",
    "--user",
    "--kubeconfig",
    "-s",
    "--server",
    "--token",
    "--as",
    "--as-group",
    "--request-timeout",
    "-v",
    "--cache-dir",
    "--client-key",
    "--client-certificate",
    "--certificate-authority",
    "--tls-server-name",
    "--username",
    "--password",
    "--as-uid",
}
VALUELESS_OUTPUTS = {"", "name", "wide"}
GO_TEMPLATE_OUTPUTS = {"go-template", "template"}
KEY_LISTING = re.compile(
    r"\{\{-?\s*range\s+\$(?P<key>\w+)\s*,\s*\$(?P<value>\w+)\s*:=\s*\.data\s*-?\}\}"
    r"(?:[^{}]|\{\{-?\s*(?:\$(?P=key)|\"(?:[^\"\\{}$]|\\.)*\")\s*-?\}\})*"
    r"\{\{-?\s*end\s*-?\}\}"
)


def flag_values(words: list[str]) -> dict[str, list[str]]:
    """Every output, template and raw flag value of kubectl words: a separate word, after = or attached to -o."""
    values: dict[str, list[str]] = {"output": [], "template": [], "raw": []}
    for word, following in zip(words, [*words[1:], ""]):
        flag, equals, attached = word.partition("=")
        short = SHORT_OUTPUT.fullmatch(word)
        if flag in VALUE_FLAGS:
            values[VALUE_FLAGS[flag]].append(attached if equals else following)
        elif short:
            values["output"].append(short.group(1) or following)
    return values


def lists_keys_only(template: str) -> bool:
    """True when a go template ranges over .data with a key and a value variable and prints only the key."""
    found = KEY_LISTING.fullmatch(template)
    return found is not None and found["key"] != found["value"]


def prints_field_values(outputs: list[str], templates: list[str]) -> bool:
    """True when an output or template value can print a field: all but table, name, wide and the key listing."""
    if not outputs and any(templates):
        outputs = ["go-template"]
    shown = [output.partition("=") for output in outputs if output not in VALUELESS_OUTPUTS]
    bodies = [inline for _, _, inline in shown if inline] + templates
    return bool(shown) and (
        any(name not in GO_TEMPLATE_OUTPUTS for name, _, _ in shown)
        or not bodies
        or not all(lists_keys_only(body) for body in bodies)
    )


def get_operands(words: list[str]) -> list[tuple[str, bool]]:
    """Positional words of a kubectl get, each with whether an unlisted flag right before it may take it as a value."""
    operands: list[tuple[str, bool]] = []
    claimable = False
    remaining = iter(words)
    for word in remaining:
        if not word.startswith("-"):
            operands.append((word, claimable))
        elif word in GET_VALUE_FLAGS:
            next(remaining, None)
        claimable = word.startswith("-") and word not in GET_VALUE_FLAGS and "=" not in word
    return operands


def type_operands(operands: list[tuple[str, bool]]) -> list[str]:
    """Operands that may hold the resource type: all in TYPE/NAME form, else each up to the first no flag can take."""
    words = [word for word, _ in operands]
    claimed = [claimable for _, claimable in operands]
    if any("/" in word for word in words) or False not in claimed:
        return words
    return words[: claimed.index(False) + 1]


def types_secret(rest: list[str]) -> bool:
    """True when the words after a kubectl get name no operand, or the Secret type or a shell filled type in one."""
    types = type_operands(get_operands(rest))
    return not types or any(names_secret(word) or UNSHOWN_TYPE.search(word.split("/")[0]) for word in types)


def get_verb(words: list[str]) -> int | None:
    """Index of the first get word that no listed value flag right before it takes as its value."""
    taken = {index + 1 for index, word in enumerate(words) if word in GET_VALUE_FLAGS}
    return next((index for index, word in enumerate(words) if word == "get" and index not in taken), None)


def prints_secret_values(words: list[str]) -> bool:
    """True when kubectl words get a Secret, or a type left to the shell, with an output that can print a data value."""
    verb = get_verb(words)
    if verb is None:
        return False
    values = flag_values(words)
    if any(RAW_SECRET.search(raw) for raw in values["raw"]):
        return True
    return types_secret(words[verb + 1 :]) and prints_field_values(values["output"], values["template"])


def gets_secret_values(low: str) -> bool:
    """True when any kubectl get in the lowercased segment, continued lines joined, may print a Secret value."""
    joined = joined_continuations(low)
    return any(
        prints_secret_values(
            tokens_of(SHELL_GROUPING.sub(" ", split_outside_quotes(KUBECTL_END, joined[found.end() :])[0]))
        )
        for found in KUBECTL_WORDS.finditer(joined)
    )


def prints_gh_token(toks):
    wrapped = verb_of(toks) in WRAPPERS
    for i, tok in enumerate(toks):
        nested = " " in tok and (wrapped or toks[i - 1 : i] == ["-c"])
        if nested and prints_gh_token(tokens_of(tok)):
            return True
        if tok.split("/")[-1] == "gh":
            rest = toks[i + 1 :]
            args = [t for t in rest if not t.startswith("-")]
            leading = 2 if rest and rest[0].startswith("-") else 1
            if any(a == "auth" and b in GH_TOKEN_SUBCOMMANDS for a, b in zip(args[:leading], args[1:])):
                return True
    return False


def gh_token_verdict(command: str) -> str | None:
    inner = substitutions(command)
    if any(prints_gh_token(tokens_of(text)) for text in split_stages(command) + inner):
        return (
            block("printing the GitHub token (gh auth status or gh auth token)", KIND_ENVIRONMENT)
            + '\nTo test whether the token is set:  test -n "${GH_TOKEN:-}" && echo set || echo unset'
            + "\nTo test whether it works:  gh api rate_limit --jq .rate.remaining"
        )
    return None


def python_environ_dump(stage: str) -> bool:
    """True when the stage reads ``os.environ`` anywhere other than inside ``len(os.environ)``."""
    occurrences = list(PY_ENVIRON.finditer(stage))
    if not occurrences:
        return False
    safe_spans = [m.span() for m in PY_ENVIRON_LEN_SAFE.finditer(stage)]
    return any(not any(start <= m.start() and m.end() <= end for start, end in safe_spans) for m in occurrences)


def interpreter_environ_verdict(command: str) -> str | None:
    """Block reason when an interpreter one-liner dumps the whole environment through its language's ENV object."""
    stages = split_stages(command)
    if not stages:
        return None
    verb = verb_of(tokens_of(stages[0]))
    if verb in PYTHON_VERBS and python_environ_dump(stages[0]):
        return block("dumping the environment (python os.environ)", KIND_ENVIRONMENT)
    if verb == "ruby" and RUBY_ENV.search(stages[0]):
        return block("dumping the environment (ruby ENV)", KIND_ENVIRONMENT)
    if verb == "perl" and PERL_ENV.search(stages[0]):
        return block("dumping the environment (perl %ENV)", KIND_ENVIRONMENT)
    return None


def indirect_expansion_verdict(command: str) -> str | None:
    """Block reason when the command dereferences a variable whose name is itself held in another variable."""
    if INDIRECT_DEREF.search(command):
        return block("dereferencing a variable name held in another variable (indirect expansion)", KIND_ENVIRONMENT)
    return None


SEGMENT_CHECKS: tuple[Callable[[str], "str | None"], ...] = (
    awk_environ_verdict,
    env_dump_verdict,
    echo_secret_verdict,
    renderer_verdict,
    gh_token_verdict,
    interpreter_environ_verdict,
    indirect_expansion_verdict,
)


def _substitution_checks() -> tuple[Callable[[str], "str | None"], ...]:
    """Every segment check but renderer_verdict: its access-env sub-check counts an eval wrapper
    against the raw command text, and a substitution body is read in isolation, without it."""
    return tuple(check for check in SEGMENT_CHECKS if check is not renderer_verdict)


SUBSTITUTION_CHECKS: tuple[Callable[[str], "str | None"], ...] = _substitution_checks()


def checks_verdict(segment: str, checks: tuple[Callable[[str], "str | None"], ...] = SEGMENT_CHECKS) -> str | None:
    """The first block reason among ``checks`` for the segment, or None."""
    for check in checks:
        reason = check(segment)
        if reason:
            return reason
    return None


class Context:
    def __init__(self, cwd: str = "", recursive: bool = False, allow_rewrite: bool = False) -> None:
        self.cwd = cwd
        self.recursive = recursive
        self.allow_rewrite = allow_rewrite
        self.find_filters: list[str] | None = None
        self.find_roots: list[str] = []

    def resolve(self, path: str) -> str:
        path = os.path.expanduser(path.strip().strip("'\""))
        if os.path.isabs(path):
            return path
        return os.path.join(self.cwd, path) if self.cwd else ""

    def track_cd(self, segment):
        toks = tokens_of(segment)
        if toks and verb_of(toks) == "cd":
            args = [t for t in toks[verb_index(toks) + 1 :] if not t.startswith("-")]
            self.cwd = self.resolve(args[0]) if args else os.path.expanduser("~")


def first_sensitive(candidates):
    for tok in candidates:
        kind = sensitive_kind(tok)
        if kind:
            return tok, kind
    return None, None


def redirect_targets(toks):
    out = []
    for i, tok in enumerate(toks):
        if tok in ("<", "0<") and i + 1 < len(toks):
            out.append(toks[i + 1])
        elif re.match(r"^0?<(?![<(])", tok) and len(tok) > 1:
            out.append(tok.lstrip("0<"))
    return out


def operands_of(toks, verb, pattern_first=False):
    """Tokens a reader consumes: positionals, option values, ``-fVALUE``, ``@file``."""
    start = verb_index(toks) + 1
    body = toks[start:]
    if verb == "git":
        body = git_operand_tokens(body)
        if body is None:
            return []
    out = []
    pattern_seen = not pattern_first or any(t in PATTERN_FLAGS for t in body)
    skip_next = False
    for i, tok in enumerate(body):
        if skip_next:
            skip_next = False
            continue
        if tok == "--":
            continue
        if tok in ("<", "0<", ">", ">>", "2>", "2>>", "&>"):
            skip_next = True
            continue
        if tok in PATTERN_FLAGS:
            skip_next = True
            continue
        if EXCLUSION_OPTS.match(tok):
            skip_next = True
            continue
        if tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if eq and not EXCLUSION_OPTS.match(name):
                out.append(value)
            continue
        if tok.startswith("-") and len(tok) > 1:
            if len(tok) > 2 and not tok.startswith("-g") and sensitive_kind(tok[2:]):
                out.append(tok[2:])
            continue
        if tok.startswith("@") and len(tok) > 1:
            out.append(tok[1:])
            continue
        if tok.startswith("!") or re.match(r"^\d*[<>]", tok):
            continue
        if not pattern_seen:
            pattern_seen = True
            continue
        out.append(tok.split(":", 1)[1] if verb == "git" and ":" in tok and not tok.startswith("/") else tok)
    return out


def excluded_pathspec(word: str) -> str | None:
    """The pattern of a git pathspec that keeps files out, or None for any other word."""
    m = PATHSPEC_MAGIC.match(word)
    if not m or (m.group(1) is not None and "exclude" not in m.group(1).split(",")):
        return None
    return word[m.end() :]


def git_operand_tokens(body: list[str]) -> list[str] | None:
    i = 0
    while i < len(body):
        tok = body[i]
        if tok in GIT_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok not in GIT_READ_SUBCOMMANDS:
            return None
        rest = body[i + 1 :]
        if tok == "grep":
            rest = ["-e"] + rest if not any(t in PATTERN_FLAGS for t in rest) else rest
        return [t for t in rest if excluded_pathspec(t) is None]
    return None


def is_inner_verb(tok: str) -> bool:
    base = tok.split("/")[-1]
    return base in READER_VERBS or base in SOURCERS or base in INTERPRETERS or base in ENV_DUMP_VERBS


def inner_command(toks: list[str]) -> list[str] | None:
    """For container/remote wrappers, the tokens from the first reader-ish verb on.

    A ``--`` marks everything after it as the exec'd command, so only its very next token is
    checked there — a later one is an argument the command received, not a verb it names.
    """
    required = WRAPPER_EXEC_SUBCOMMAND.get(verb_of(toks))
    if required and required not in toks:
        return None
    if "--" in toks:
        start = toks.index("--") + 1
        return toks[start:] if start < len(toks) and is_inner_verb(toks[start]) else None
    for i, tok in enumerate(toks[1:], 1):
        if is_inner_verb(tok):
            return toks[i:]
    return None


def unwrapped(toks: list[str]) -> list[str]:
    """The tokens of the command a container or remote wrapper runs, or the tokens themselves."""
    if verb_of(toks) in WRAPPERS:
        return inner_command(toks) or []
    return toks


def shell_scripts(toks: list[str]) -> list[str]:
    """The scripts a shell stage runs with -c, directly or as a wrapper's command; empty for any other stage."""
    toks = launched(unwrapped(launched(toks)))
    if verb_of(toks) == "xargs":
        return shell_scripts(past_launcher(toks))
    if verb_of(toks) not in SHELLS:
        return []
    return dash_c_scripts(toks)


def find_filters(toks):
    filters = []
    for i, tok in enumerate(toks):
        if tok in FIND_NAME_FLAGS and i + 1 < len(toks):
            filters.append(toks[i + 1])
    return filters


def find_roots(toks):
    roots = []
    for tok in toks[verb_index(toks) + 1 :]:
        if tok.startswith("-") or tok in ("(", "!", "\\(", "\\)", ")"):
            break
        roots.append(tok)
    return roots or ["."]


def filters_verdict(filters):
    """None = a filter names or could match a credential file; True = safe; False = no filter."""
    if not filters:
        return False
    tok, kind = first_sensitive(filters)
    if kind or any(glob_could_match_sensitive(f) for f in filters):
        return None
    return True


def opened_paths(roots: list[str], ctx: Context) -> list[str]:
    paths: list[str] = []
    for root in roots:
        resolved = ctx.resolve(root)
        paths.extend(matching_paths(resolved) if GLOB_CHARS.search(root) else [resolved] if resolved else [])
    return paths


def recursive_verdict(roots: list[str], ctx: Context, filters: "Filters | None" = None, deep: bool = True) -> Verdict:
    """Walk *roots* for credential files the caller's own filters let in; block when one is present."""
    if not ctx.recursive:
        return ALLOW
    filters = filters or NO_FILTERS
    for path in opened_paths(roots, ctx):
        if os.path.isfile(path):
            found, capped = path if sensitive_kind(path) and filters.lets_in(path) else None, False
        else:
            found, capped = tree_has_sensitive(path, filters, deep)
        if found:
            return Verdict(block=block("searching a tree that holds {}".format(found), KIND_RECURSIVE))
        if capped and filters.lets_in_credentials():
            return Verdict(block=block("searching a tree too large to verify", KIND_RECURSIVE))
    return ALLOW


SCAN_PRUNE = {".git", ".hg", "node_modules", ".venv", "venv", "__pycache__"}
SCAN_MAX_ENTRIES = 200_000
GIT_LIST_SECONDS = 5
CAPPED_PROBES = (".env", ".env.local", "stack.env", *sorted(CREDENTIAL_FILES))
HOME_ROOTS = re.compile(r"^(/|/home|/home/[^/]+|/root)/?$")


def tree_has_sensitive(root: str, filters: "Filters", deep: bool = True) -> tuple[str | None, bool]:
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if deep and d not in SCAN_PRUNE]
        for name in filenames:
            seen += 1
            path = os.path.join(dirpath, name)
            if sensitive_kind(path) and filters.lets_in(path):
                return path, False
            if seen >= SCAN_MAX_ENTRIES:
                return None, True
    return None, False


def is_home_root(path):
    expanded = os.path.expanduser(path.strip().strip("'\""))
    return path.strip("'\"") in ("~", "$HOME", "${HOME}") or bool(HOME_ROOTS.match(expanded))


def stage_substitutions_verdict(stage_text: str, ctx: Context) -> Verdict:
    """The verdict on each command or process substitution of a stage, checked as a command in its own right."""
    for body in substitutions(stage_text):
        inner = body.strip()
        if inner.startswith("<"):
            tok, kind = first_sensitive([inner[1:].strip()])
            if kind:
                return read_block(tok, kind)
            continue
        reason = checks_verdict(inner, SUBSTITUTION_CHECKS)
        if reason:
            return Verdict(block=reason)
        v = segment_verdict(inner, Context(ctx.cwd, ctx.recursive, False))
        if v.block:
            return v
    return ALLOW


def xargs_verdict(toks: list[str], ctx: Context) -> Verdict:
    """The verdict on the command xargs starts: on the files a find before it names, then on its own operands."""
    toks = launched(past_launcher(toks))
    if ctx.find_filters is not None and verb_of(toks) in READER_VERBS - SEARCH_VERBS:
        v = find_fed_verdict(ctx)
        if v.block:
            return v
    return stage_verdict(shlex.join(toks), ctx)


def stage_verdict(stage_text: str, ctx: Context) -> Verdict:
    v = stage_substitutions_verdict(stage_text, ctx)
    if v.block:
        return v

    toks = launched(tokens_of(bare_stage(stage_text)))
    if not toks:
        return ALLOW
    verb = verb_of(toks)

    if verb in WRAPPERS:
        inner = inner_command(toks)
        if inner is None:
            return ALLOW
        toks, verb = inner, inner[0].split("/")[-1]

    tok, kind = first_sensitive(redirect_targets(toks))
    if kind and verb != "wc":
        return read_block(tok, kind)

    if verb in SOURCERS:
        tok, kind = first_sensitive(t for t in toks[verb_index(toks) + 1 :] if not t.startswith("-"))
        return read_block(tok, kind) if kind else ALLOW

    if verb == "find":
        ctx.find_filters = find_filters(toks)
        ctx.find_roots = find_roots(toks)
        for i, t in enumerate(toks[:-1]):
            if t in FIND_EXEC_FLAGS and toks[i + 1].split("/")[-1] in READER_VERBS - SEARCH_VERBS:
                return find_fed_verdict(ctx)
        return ALLOW

    if verb == "xargs":
        return xargs_verdict(toks, ctx)

    if verb in INTERPRETERS:
        tok, kind = first_sensitive(operands_of(toks, verb))
        if not kind:
            tok, kind = first_sensitive(SENSITIVE_FRAGMENT.findall(" ".join(toks[verb_index(toks) :])))
        return read_block(tok, kind) if kind else ALLOW

    if verb not in READER_VERBS:
        return ALLOW
    if verb in GREP_FAMILY and NON_CONTENT_GREP.search(stage_text):
        return ALLOW

    operands = operands_of(toks, verb, pattern_first=verb in GREP_FAMILY)
    tok, kind = first_sensitive(operands)
    if kind:
        return read_block(tok, kind)

    if verb in PAGERS:
        for op in operands:
            if glob_could_match_sensitive(op):
                return read_block(op, KIND_DOTENV)

    return ALLOW


class Filters(NamedTuple):
    """The caller's own file filters in order, each wanted or not, and whether a file none of them names stays out."""

    parts: tuple[tuple[bool, str], ...] = ()
    narrowed: bool = False

    def lets_in(self, path: str) -> bool:
        for wanted, pattern in reversed(self.parts):
            if pattern_names(pattern, path, wanted):
                return wanted
        return not self.narrowed

    def lets_in_credentials(self) -> bool:
        return any(self.lets_in(name) for name in CAPPED_PROBES)


NO_FILTERS = Filters()


def expand_braces(pattern: str) -> list[str]:
    m = BRACES.search(pattern)
    if not m:
        return [pattern]
    return [
        whole
        for part in m.group(1).split(",")
        for whole in expand_braces(pattern[: m.start()] + part + pattern[m.end() :])
    ]


def pattern_names(pattern: str, path: str, wanted: bool) -> bool:
    """Whether a filter names the file; one that keeps files out counts only when it does so in every folder."""
    name = os.path.basename(path)
    for option in expand_braces(pattern):
        if wanted or "/" not in option:
            if fnmatch.fnmatchcase(name, option.rpartition("/")[2] or "*"):
                return True
        elif option.startswith("**/") and fnmatch.fnmatchcase("/" + path, "*/" + option[3:]):
            return True
    return False


def glob_filters(globs: list[str]) -> Filters:
    parts = tuple((not glob.startswith("!"), glob.removeprefix("!")) for glob in globs)
    return Filters(parts, any(wanted for wanted, _ in parts))


class ShellWord(NamedTuple):
    text: str
    end: int


def shell_words(stage_text: str) -> list[ShellWord]:
    """The words of a stage's command and where each ends, without redirects, a comment or a subshell's last bracket."""
    words: list[ShellWord] = []
    target_next = False
    for m in SHELL_WORD.finditer(stage_text):
        raw = m.group()
        if raw == "&" or raw.startswith("#"):
            break
        redirect = bool(REDIRECT_WORD.fullmatch(raw))
        if target_next or redirect:
            target_next = redirect
            continue
        extra = 0 if set(raw) & set("'\"\\") else max(raw.count(")") - raw.count("("), 0)
        raw = raw[: len(raw) - extra] if raw.endswith(")" * extra) else raw
        words.append(ShellWord(" ".join(tokens_of(raw)), m.start() + len(raw)))
    return words


def command_end(text: str, start: int) -> int:
    """Where the command holding *start* ends: before a redirect, a comment, an ampersand or its subshell's bracket."""
    depth = 0
    for m in COMMAND_PART.finditer(text, start):
        part = m.group()
        if part == "(":
            depth += 1
        elif part == ")":
            if not depth:
                return m.start()
            depth -= 1
        elif not depth and COMMAND_STOP.fullmatch(part):
            return m.start()
    return len(text)


class Search(NamedTuple):
    """A content search in a stage: its verb, the verb's place among the words and the arguments after it."""

    verb: str
    at: int
    args: tuple[str, ...]
    fed: bool = False
    remote: bool = False
    folder: str = ""


def command_name(word: str) -> str:
    return word.lstrip("(").split("/")[-1]


def leads_command(words: list[str], i: int) -> bool:
    """Whether the word stands before the command it starts: a shell keyword, a launcher or a launcher's option."""
    word, name = words[i], command_name(words[i])
    if name == "command":
        return words[i + 1 : i + 2] not in (["-v"], ["-V"])
    if not name or name in SEARCH_KEYWORDS or name in SEARCH_LAUNCHERS or ASSIGNMENT.match(word):
        return True
    return i > 0 and (word.startswith("-") or words[i - 1].startswith("-") or bool(DURATION.fullmatch(word)))


def find_search(words: list[str]) -> Search | None:
    for i, word in enumerate(words):
        name = command_name(word)
        fed = any(command_name(before) == "xargs" for before in words[:i])
        if name in SEARCH_VERBS:
            return Search(name, i, tuple(words[i + 1 :]), fed)
        if name == "git":
            return git_search(words, i, fed)
        if name == "find":
            return exec_search(words, i)
        if name in WRAPPERS:
            return remote_search(words[i:], i)
        if not leads_command(words, i):
            return None
    return None


def git_search(words: list[str], git: int, fed: bool) -> Search | None:
    folder = ""
    i = git + 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            folder = os.path.join(folder, words[i + 1])
        i += 2 if words[i] in GIT_VALUE_FLAGS else 1
    if words[i : i + 1] != ["grep"]:
        return None
    return Search("git", i, tuple(words[i + 1 :]), fed, folder=folder)


def exec_search(words: list[str], find: int) -> Search | None:
    for i in range(find + 2, len(words)):
        if words[i - 1] in FIND_EXEC_FLAGS and command_name(words[i]) in SEARCH_VERBS:
            args = words[i + 1 :]
            ends = [args.index(end) for end in (";", "+") if end in args]
            return Search(command_name(words[i]), i, tuple(args[: min(ends, default=len(args))]), fed=True)
    return None


def remote_search(words: list[str], wrapper: int) -> Search | None:
    inner = inner_command(words)
    if not inner or command_name(inner[0]) not in SEARCH_VERBS:
        return None
    at = wrapper + len(words) - len(inner)
    return Search(command_name(inner[0]), at, tuple(inner[1:]), remote=True)


class Option(NamedTuple):
    name: str
    value: str
    last: int


def short_options(args: tuple[str, ...], i: int, takes_value: str) -> list[Option]:
    """The options of one short cluster; the first that takes a value ends it, with the rest or the next word."""
    found: list[Option] = []
    for k, flag in enumerate(args[i][1:], 2):
        if flag not in takes_value:
            found.append(Option("-" + flag, "", i))
            continue
        attached = args[i][k:]
        if attached or i + 1 >= len(args):
            return [*found, Option("-" + flag, attached, i)]
        return [*found, Option("-" + flag, args[i + 1], i + 1)]
    return found


def search_arguments(search: Search) -> tuple[list[Option], list[str]]:
    """The options and the other words of a search, each option with its value and the place of its last word."""
    takes_value = SEARCH_VALUE_FLAGS.get(search.verb, "efABCmdD")
    options: list[Option] = []
    others: list[str] = []
    i = 0
    while i < len(search.args):
        word = search.args[i]
        if word == "--":
            others.extend(search.args[i + 1 :])
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if not eq and name in LONG_VALUE_OPTIONS and i + 1 < len(search.args):
                i, value = i + 1, search.args[i + 1]
            options.append(Option(name, value, i))
        elif word.startswith("-") and len(word) > 1:
            options.extend(short_options(search.args, i, takes_value))
            i = options[-1].last
        else:
            others.append(word)
        i += 1
    return options, others


def prints_names_only(search: Search, options: list[Option]) -> bool:
    flags = {"-" + flag for flag in NAMES_ONLY_FLAGS.get(search.verb, "clLq")}
    return any(option.name in flags or option.name in NAMES_ONLY_OPTIONS for option in options)


def is_recursive(search: Search, options: list[Option]) -> bool:
    return search.verb in ALWAYS_RECURSIVE or any(
        option.name in ("-r", "-R")
        or option.name.startswith(("--rec", "--deref"))
        or (option.name in ("-d", "--directories") and option.value.startswith("rec"))
        for option in options
    )


def caller_filters(search: Search, options: list[Option], operands: list[str]) -> Filters:
    if search.verb == "git":
        paths = [(True, op) for op in operands if GLOB_CHARS.search(op)]
        kept_out = [(False, spec) for word in search.args if (spec := excluded_pathspec(word)) is not None]
        wanted = paths if len(paths) == len(operands) else []
        return Filters((*wanted, *kept_out), bool(wanted))
    if search.verb in GREP_STYLE:
        parts = [(o.name == "--include", o.value) for o in options if o.name in ("--include", "--exclude")]
        return Filters(tuple(parts), bool(parts) and parts[0][0])
    if search.verb != "rg" or search.fed:
        return NO_FILTERS
    globs = sorted((o for o in options if o.name in RG_FILTERS), key=lambda option: option.name == "--iglob")
    return glob_filters([option.value for option in globs])


def search_roots(search: Search, options: list[Option], operands: list[str], ctx: Context) -> list[str]:
    """The operands that may open files the command does not name; empty when the search reads only named files."""
    if search.fed:
        return ctx.find_roots or ["."]
    paths = [os.path.join(search.folder, op) for op in operands]
    if search.verb == "git":
        folders = [path for path in paths if os.path.isdir(ctx.resolve(path))]
        only_files = bool(paths) and all(os.path.isfile(ctx.resolve(path)) for path in paths)
        return [] if only_files else folders or [search.folder or "."]
    if not paths:
        return ["."] if is_recursive(search, options) else []
    if is_recursive(search, options):
        return [path for path in paths if not os.path.isfile(ctx.resolve(path))]
    return [path for path in paths if EXPANDED_OPERAND.search(path) or os.path.isdir(ctx.resolve(path))]


def with_excludes(stage_text: str, words: list[ShellWord], search: Search, options: list[Option]) -> str:
    """The stage with the credential files excluded after the caller's own filters, so no later filter wins."""
    if search.verb == "git":
        end, excludes = command_end(stage_text, words[search.at].end), GIT_EXCLUDES
    else:
        names = RG_FILTERS if search.verb == "rg" else GREP_FILTERS
        last = max((option.last for option in options if option.name in names), default=-1)
        end = words[search.at + 1 + last].end
        excludes = RG_EXCLUDES if search.verb == "rg" else GREP_EXCLUDES
        if any(option.name == "--iglob" for option in options):
            excludes = excludes.replace("-g ", "--iglob ")
    return f"{stage_text[:end]} {excludes}{stage_text[end:]}"


def search_verdict(stage_text: str, ctx: Context) -> Verdict:
    """The verdict on a content search in the stage: rewritten or refused when it may open a credential file."""
    words = shell_words(stage_text)
    search = find_search([word.text for word in words])
    if search is None:
        return ALLOW
    options, others = search_arguments(search)
    if prints_names_only(search, options):
        return ALLOW
    others = [word for word in others if search.verb != "git" or excluded_pathspec(word) is None]
    operands = others if any(option.name in PATTERN_OPTIONS for option in options) else others[1:]
    tok, kind = first_sensitive([*operands, *(o.value for o in options if o.name in ("-f", "--file"))])
    if kind:
        return read_block(tok, kind)
    if search.fed and ctx.find_filters and filters_verdict(ctx.find_filters) is not False:
        return find_fed_verdict(ctx)
    roots = search_roots(search, options, operands, ctx)
    v = search_roots_verdict(search, roots, ctx)
    if v.block or search.remote or not roots:
        return v
    if ctx.allow_rewrite and (search.verb not in GLOB_BLIND or (search.verb == "rg" and not search.fed)):
        return Verdict(rewrite=with_excludes(stage_text, words, search, options))
    return scanned_verdict(search, options, operands, roots, ctx)


def tracked_paths(roots: list[str], ctx: Context) -> list[str] | None:
    """The files git tracks under the folders, the only ones a plain git grep reads; None when git can not say."""
    paths: list[str] = []
    for root in roots:
        folder = ctx.resolve(root)
        try:
            listed = subprocess.run(
                ["git", "-C", folder, "ls-files", "-z"], capture_output=True, text=True, timeout=GIT_LIST_SECONDS
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            return None
        if listed.returncode:
            return None
        paths.extend(os.path.join(folder, name) for name in listed.stdout.split("\0") if name)
    return paths


def scanned_verdict(
    search: Search, options: list[Option], operands: list[str], roots: list[str], ctx: Context
) -> Verdict:
    """The verdict of a folder scan; a git search of a commit or the index reads files no scan sees."""
    stored = [
        op
        for op in operands
        if search.verb == "git"
        and not GLOB_CHARS.search(op)
        and not os.path.exists(ctx.resolve(os.path.join(search.folder, op)))
    ]
    filters = caller_filters(search, options, [op for op in operands if op not in stored])
    indexed = any(option.name == "--cached" for option in options)
    if ctx.recursive and (stored or indexed) and filters.lets_in_credentials():
        return Verdict(block=block("searching files stored in git that no scan can verify", KIND_RECURSIVE))
    if ctx.recursive and search.verb == "git" and not any(o.name in ("--untracked", "--no-index") for o in options):
        tracked = tracked_paths(roots, ctx)
        if tracked is not None:
            roots = [path for path in tracked if sensitive_kind(path)]
    return recursive_verdict(roots, ctx, filters, search.fed or is_recursive(search, options))


def search_roots_verdict(search: Search, roots: list[str], ctx: Context) -> Verdict:
    """Refuse a home directory, and a credential file a shell glob hands to a tool whose own globs skip named files."""
    for root in roots:
        if is_home_root(root):
            return Verdict(block=block(f"searching the whole home directory ({root})", KIND_RECURSIVE))
    if search.verb not in GLOB_BLIND or search.remote or not ctx.recursive:
        return ALLOW
    for path in opened_paths(roots, ctx):
        if sensitive_kind(path) and os.path.isfile(path):
            return Verdict(block=block(f"searching files that include {path}", KIND_RECURSIVE))
    return ALLOW


def find_fed_verdict(ctx: Context) -> Verdict:
    filters = ctx.find_filters or []
    safe = filters_verdict(filters)
    if safe is None:
        tok, kind = first_sensitive(filters)
        return read_block(tok or filters[0], kind or KIND_DOTENV)
    if safe:
        return ALLOW
    return recursive_verdict(ctx.find_roots or ["."], ctx)


CONTAINER_RUNNERS = frozenset({"docker", "podman", "nerdctl", "docker-compose", "podman-compose"})
CLUSTER_RUNNERS = frozenset({"kubectl", "oc"})
REMOTE_RUNNERS = CONTAINER_RUNNERS | CLUSTER_RUNNERS | {"ssh"}
REMOTE_SUBCOMMANDS = frozenset({"exec", "run"})
REMOTE_SHELLS = SHELLS | {"ash", "su"}
CONTAINER_SWITCHES = "diqtPT"
SSH_SWITCHES = "46AaCfGgKkMNnqsTtVvXxYy"
LONG_SWITCHES = frozenset(
    "--build --detach --init --interactive --no-deps --no-healthcheck --no-tty --no-TTY --oom-kill-disable "
    "--privileged --publish-all --quiet --quiet-pull --read-only --remove-orphans --rm --service-ports --stdin --tty "
    "--use-aliases".split()
)
FED_READERS = (READER_VERBS | SEARCH_VERBS) - {"git", "cp", "tar", "scp", "rsync", "sftp"}
FIND_FILE_FLAGS = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename"})
FIND_NEGATIONS = frozenset({"!", "-not"})
FIND_ALTERNATIVES = frozenset({"-o", "-or", ","})
REMOTE_PROBES = (*CAPPED_PROBES, ".aws/credentials")
REMOTE_DELIM = re.compile(r"&&|\|\||;|\n|(?<![<>])&(?!>)")
QUOTE_OR_SUBSTITUTION = re.compile(r"\\.|['\"`]|\$\(|<\(", re.S)
LIFTED = "substituted"


class Started(NamedTuple):
    """The command a stage starts behind its keywords and launchers, and whether xargs feeds it file names."""

    words: tuple[str, ...]
    fed: bool

    @property
    def name(self) -> str:
        return command_name(self.words[0])


def lifted_substitutions(text: str) -> tuple[str, list[str]]:
    """The text with each substitution its own shell runs replaced by a word, and their bodies; single quotes hold none."""
    kept: list[str] = []
    bodies: list[str] = []
    start = i = 0
    quoted = False
    while found := QUOTE_OR_SUBSTITUTION.search(text, i):
        part, i = found.group(), found.end()
        if part == '"':
            quoted = not quoted
        elif part == "'" and not quoted:
            i = text.find("'", i) + 1 or len(text)
        elif part in ("`", *PAREN_OPENERS):
            close = substitution_close(text, found)
            if close is not None:
                body = text[found.end() : close]
                bodies.append(BACKTICK_ESCAPE.sub(r"\1", body) if part == "`" else body)
                kept += [text[start : found.start()], LIFTED]
                start = i = close + 1
    return "".join([*kept, text[start:]]), bodies


def started_command(stage_text: str) -> Started | None:
    """The search, find, shell or remote runner a stage starts, or None for any other command."""
    words = [word.text for word in shell_words(stage_text)]
    fed = False
    for i, word in enumerate(words):
        name = command_name(word)
        if name in SEARCH_VERBS | REMOTE_SHELLS | REMOTE_RUNNERS | {"find", "git"} or (fed and name in FED_READERS):
            return Started(tuple(words[i:]), fed)
        fed = fed or name == "xargs"
        if name != "busybox" and not leads_command(words, i):
            return None
    return None


def takes_next_word(option: str, switches: str) -> bool:
    """Whether the word after an option is its value, given the letters that take none."""
    if option.startswith("--"):
        return "=" not in option and option not in LONG_SWITCHES
    return option.startswith("-") and len(option[1:].lstrip(switches)) == 1


def past_options(words: tuple[str, ...], i: int, switches: str) -> int:
    """The index of the first word at or after i that is no option, no value of one and no closing double dash."""
    while i < len(words) and words[i].startswith("-") and words[i] != "--":
        i += 2 if takes_next_word(words[i], switches) else 1
    return i + (words[i : i + 1] == ("--",))


def subcommand_index(words: tuple[str, ...]) -> int | None:
    """Where a runner's exec or run stands; one right behind an option that takes a value counts only when alone."""
    found = [i for i, word in enumerate(words) if word in REMOTE_SUBCOMMANDS]
    plain = [i for i in found if not takes_next_word(words[i - 1], CONTAINER_SWITCHES)]
    return next(iter(plain or found), None)


def remote_command(words: tuple[str, ...]) -> str | None:
    """The shell text a container, cluster or ssh runner starts on the other machine; empty when it names no command."""
    name = command_name(words[0])
    if name == "ssh":
        host = past_options(words, 1, SSH_SWITCHES)
        return " ".join(words[past_options(words, host + 1, SSH_SWITCHES) :])
    at = subcommand_index(words)
    if name not in REMOTE_RUNNERS or at is None:
        return None
    target = past_options(words, at + 1, CONTAINER_SWITCHES)
    if name in CLUSTER_RUNNERS:
        return shlex.join(words[past_options(words, target + 1, CONTAINER_SWITCHES) :])
    options = [part for word in words[at:target] for part in word.split("=", 1)]
    entry = [value for flag, value in zip(options, options[1:]) if flag == "--entrypoint"]
    return shlex.join([*entry, *words[target + 1 :]])


def dash_c_scripts(words: tuple[str, ...] | list[str]) -> list[str]:
    """The scripts a shell's words give it with -c."""
    return [
        word
        for flag, word in zip(words[1:], words[2:])
        if flag.startswith("-") and not flag.startswith("--") and "c" in flag
    ]


def find_lets_in(words: tuple[str, ...]) -> bool:
    """Whether an alternative of a find expression can hand a credential file to the command it feeds."""
    end = next((i for i, word in enumerate(words) if word in FIND_EXEC_FLAGS), len(words))
    alternatives: list[list[str]] = [[]]
    for word, following in zip(words[:end], [*words[1:end], ""]):
        if word in FIND_NEGATIONS and following == "(":
            return True
        if word in FIND_ALTERNATIVES:
            alternatives.append([])
        else:
            alternatives[-1].append(word)
    return any(not find_keeps_out(tests, path) for tests in alternatives for path in REMOTE_PROBES)


def find_keeps_out(tests: list[str], path: str) -> bool:
    """Whether a name test among those a file must all pass rejects the path."""
    for before, flag, value in zip(["", *tests], tests, tests[1:]):
        if flag in FIND_FILE_FLAGS:
            wanted = before not in FIND_NEGATIONS
            pattern = value.lower() if flag.startswith("-i") else value
            if pattern_names(pattern, path, wanted) != wanted:
                return True
    return False


def search_lets_in(search: Search) -> bool:
    """Whether a search prints lines and its own filters let a credential file in."""
    options, others = search_arguments(search)
    patterned = any(option.name in PATTERN_OPTIONS for option in options)
    if prints_names_only(search, options) or not (others or patterned):
        return False
    others = [word for word in others if search.verb != "git" or excluded_pathspec(word) is None]
    filters = caller_filters(search, options, others if patterned else others[1:])
    return any(filters.lets_in(path) for path in REMOTE_PROBES)


def fed_command_prints(words: tuple[str, ...], listing: tuple[str, ...] | None) -> bool:
    """Whether a command that find or xargs hands file names prints lines of a credential file among them."""
    parts = tokens_of(" ".join(words))
    at = next((i for i, part in enumerate(parts) if command_name(part) in FED_READERS), None)
    if at is None:
        return False
    name = command_name(parts[at])
    if name in SEARCH_VERBS:
        if not search_lets_in(Search(name, at, tuple(parts[at + 1 :]), fed=True)):
            return False
    elif listing is None:
        return False
    return listing is None or find_lets_in(listing)


def opens_credentials(run: Started, listing: tuple[str, ...] | None) -> bool:
    """Whether a command on another machine is a recursive search its own filters do not keep off credential files."""
    if run.name == "find":
        starts = [i + 1 for i, word in enumerate(run.words) if word in FIND_EXEC_FLAGS]
        ends = [next((i for i in range(at, len(run.words)) if run.words[i] in (";", "+")), None) for at in starts]
        return any(fed_command_prints(run.words[at:end], run.words) for at, end in zip(starts, ends))
    if run.fed:
        return fed_command_prints(run.words, listing)
    search = Search(run.name, 0, run.words[1:])
    if run.name == "git":
        search = git_search(list(run.words), 0, False)
    if search is None or search.verb not in SEARCH_VERBS | {"git"}:
        return False
    return is_recursive(search, search_arguments(search)[0]) and search_lets_in(search)


def nested_scripts(run: Started, remote: bool) -> tuple[list[tuple[str, bool]], bool]:
    """The scripts a command runs, each with whether another machine runs it, and whether it reads one from its input
    there."""
    if run.name in REMOTE_SHELLS:
        return [(script, remote) for script in dash_c_scripts(run.words)], remote
    text = remote_command(run.words)
    if text is None:
        return [], False
    return [(text, True)], not text or runs_input_script(text)


def remote_read_verdict(stage: str, ctx: Context) -> Verdict:
    """The verdict on a stage another machine runs: that of the command itself, then that of its bare form over ssh."""
    v = stage_verdict(stage, ctx)
    return v if v.block else stage_verdict(f"ssh host {stage}", ctx)


def remote_search_verdict(command: str, remote: bool = False) -> Verdict:
    """Refuse a read of a credential file another machine runs, and a recursive search there, whose files no scan here
    sees, unless the command itself keeps credential files out."""
    masked, heredocs = mask_heredocs(command.replace("\\\n", " "))
    plain, bodies = lifted_substitutions(masked)
    scripts = [(body, remote) for body in bodies]
    for segment in split_outside_quotes(REMOTE_DELIM, plain)[::2]:
        listing: tuple[str, ...] | None = None
        fed_script = False
        ctx = Context()
        for stage in split_outside_quotes(STAGE_DELIM, segment)[::2]:
            run = started_command(stage)
            if remote and run and opens_credentials(run, listing):
                return Verdict(block=block("searching files on another machine that no scan here can see", KIND_REMOTE))
            read = remote_read_verdict(stage, ctx) if remote else ALLOW
            if read.block:
                return read
            if run is None:
                continue
            if run.name == "find":
                listing = run.words
            found, reads_input = nested_scripts(run, remote)
            scripts += found
            fed_script = fed_script or reads_input
        if fed_script:
            indexes = [int(token.group(1)) for token in HEREDOC_TOKEN.finditer(segment)]
            scripts += [(heredocs[index].group(4), True) for index in indexes if index < len(heredocs)]
    for script, there in scripts:
        v = remote_search_verdict(script, there)
        if v.block:
            return v
    return ALLOW


def script_verdict(stage_text: str, ctx: Context) -> Verdict:
    """The stage's verdict once each -c script a shell in it runs is checked as a command first."""
    for script in shell_scripts(tokens_of(bare_stage(stage_text))):
        v = decide_bash({"command": script}, Context(ctx.cwd, ctx.recursive))
        if v.block:
            return v
    v = stage_verdict(stage_text, ctx)
    return v if v.block else search_verdict(stage_text, ctx)


def runs_input_script(stage_text: str) -> bool:
    """Whether the stage, its wrapped or launched command or a substitution in it runs a shell, source or eval."""
    for inner in substitutions(stage_text):
        if runs_input_script(inner):
            return True
    toks = tokens_of(bare_stage(stage_text))
    if verb_of(toks) in WRAPPERS:
        toks = inner_command([word for tok in toks for word in tok.split()]) or []
    words = [tok.split("/")[-1] for tok in toks if not ASSIGNMENT.match(tok)]
    if words and words[0] in LAUNCHERS:
        return any(word in SCRIPT_RUNNERS for word in words)
    return verb_of(toks) in SCRIPT_RUNNERS


def heredoc_verdict(segment: str, heredocs: list[re.Match[str]], ctx: Context) -> Verdict:
    """The verdict on each heredoc body of the segment, checked as a command once a stage of it runs a shell."""
    runs_script = any(runs_input_script(stage) for stage in split_outside_quotes(STAGE_DELIM, segment)[::2])
    for token in HEREDOC_TOKEN.finditer(segment):
        index = int(token.group(1))
        if index >= len(heredocs):
            continue
        v = heredoc_body_verdict(heredocs[index], runs_script, ctx)
        if v.block:
            return v
    return ALLOW


def heredoc_body_verdict(heredoc: re.Match[str], runs_script: bool, ctx: Context) -> Verdict:
    """A body a shell runs is judged as a command; an unquoted body's command substitutions are judged as stages."""
    if runs_script:
        return decide_bash({"command": heredoc.group(4)}, Context(ctx.cwd, ctx.recursive))
    if heredoc.group(1):
        return ALLOW
    return substitutions_verdict(heredoc.group(4), ctx, BODY_SUBSTITUTION_OPEN)


def segment_verdict(segment: str, ctx: Context) -> Verdict:
    ctx.find_filters = None
    ctx.find_roots = []
    parts = split_outside_quotes(STAGE_DELIM, segment)
    changed = False
    for i in range(0, len(parts), 2):
        if not parts[i].strip():
            continue
        v = script_verdict(parts[i], ctx)
        if v.block:
            return v
        if v.rewrite:
            parts[i] = v.rewrite
            changed = True
    return Verdict(rewrite="".join(parts)) if changed else ALLOW


def substitutions_verdict(
    text: str, ctx: Context, opener: re.Pattern[str] = SUBSTITUTION_OPEN, depth: int = 0
) -> Verdict:
    """The first refusal among the substitution bodies in the text, each judged as a command; too deep a nest is refused."""
    bodies = substitutions(text, opener)
    if bodies and depth >= MAX_SUBSTITUTION_DEPTH:
        return Verdict(block=block(f"command substitutions nested over {MAX_SUBSTITUTION_DEPTH} deep", KIND_DOTENV))
    for body in bodies:
        v = body_verdict(body, ctx, depth + 1)
        if v.block:
            return v
    return ALLOW


def body_verdict(body: str, ctx: Context, depth: int) -> Verdict:
    inner = Context(ctx.cwd, ctx.recursive)
    v = substitutions_verdict(body, inner, depth=depth)
    if v.block:
        return v
    for segment in split_outside_quotes(SEGMENT_DELIM, body)[::2]:
        reason = checks_verdict(segment, tuple(check for check in SUBSTITUTION_CHECKS if check is not env_dump_verdict))
        if reason:
            return Verdict(block=reason)
        v = segment_verdict(segment, inner)
        if v.block:
            return v
    if body.strip().startswith("<"):
        tok, kind = first_sensitive([body.strip()[1:].strip()])
        if kind:
            return read_block(tok, kind)
    structured = shell_verdict(body, Context(ctx.cwd, ctx.recursive))
    if structured is not None:
        return structured
    reason = next(
        (reason for segment in split_outside_quotes(SEGMENT_DELIM, body)[::2] if (reason := env_dump_verdict(segment))),
        None,
    )
    return Verdict(block=reason) if reason else ALLOW


def unparsed_shell_verdict(command: str, heredocs: list[re.Match[str]], ctx: Context) -> Verdict:
    parts = split_outside_quotes(SEGMENT_DELIM, command)
    changed = False
    for i in range(0, len(parts), 2):
        seg = parts[i]
        if not seg.strip():
            continue
        reason = env_dump_verdict(seg)
        if reason:
            return Verdict(block=reason)
        v = segment_verdict(seg, ctx)
        if v.block:
            return v
        if v.rewrite:
            parts[i] = v.rewrite
            changed = True
        ctx.track_cd(seg)
    if changed:
        return Verdict(rewrite={"command": unmask_heredocs("".join(parts), heredocs)}, note=EXCLUDED_NOTE)
    return ALLOW


def decide_bash(tool_input: Mapping[str, object], ctx: Context | None = None) -> Verdict:
    original = str(tool_input.get("command") or "")
    if not original:
        return ALLOW
    ctx = ctx or Context()
    reason = proc_environ_verdict(original, ctx.cwd)
    if reason:
        return Verdict(block=reason)
    command, heredocs = mask_heredocs(original)
    v = substitutions_verdict(command, ctx)
    if not v.block:
        v = remote_search_verdict(original)
    if v.block:
        return v
    for seg in split_outside_quotes(SEGMENT_DELIM, command)[::2]:
        reason = checks_verdict(seg, tuple(check for check in SEGMENT_CHECKS if check is not env_dump_verdict))
        if reason:
            return Verdict(block=reason)
        v = heredoc_verdict(seg, heredocs, ctx)
        if v.block:
            return v
    structured = shell_verdict(original, ctx)
    if structured is None:
        return unparsed_shell_verdict(command, heredocs, ctx)
    return Verdict(rewrite={"command": structured.rewrite}, note=EXCLUDED_NOTE) if structured.rewrite else structured


DISPATCH = {
    "Read": decide_read,
    "NotebookRead": decide_read,
    "Grep": decide_grep,
    "Bash": decide_bash,
}


def evaluate(payload: Mapping[str, object], *, recursive: bool = True, allow_rewrite: bool = False) -> Verdict:
    handler = DISPATCH.get(payload.get("tool_name"))
    if handler is None:
        return ALLOW
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return ALLOW
    ctx = Context(cwd=str(payload.get("cwd") or ""), recursive=recursive, allow_rewrite=allow_rewrite)
    return handler(tool_input, ctx)


def decide(payload):
    """Block reason or None. Explicit reads only — no tree walk, no rewrite."""
    return evaluate(payload, recursive=False).block


def near_credential(tool_input):
    return bool(SENSITIVE_FRAGMENT.search(json.dumps(tool_input, default=str)))


def enabled():
    return os.environ.get("CREDENTIAL_GUARD_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}


def main(argv: list[str] | None = None) -> int:
    """Run the guard on a stdin payload; an internal error allows the call unless a credential path is in play."""
    if not enabled():
        return 0
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
        reason = decide(payload)
    except Exception as exc:  # NOSONAR
        if SENSITIVE_FRAGMENT.search(raw):
            print(
                "BLOCKED: credential guard internal error near a credential path — refusing ({}).".format(exc),
                file=sys.stderr,
            )
            return 2
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
