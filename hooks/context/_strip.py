"""Shared command stripping for guard pattern matching.

Removes non-command content (heredocs, quoted strings, echo/printf bodies,
curl data payloads, python -c strings) before applying security regex patterns.
This prevents false positives when commands contain documentation text or
message bodies that happen to match blocked patterns.
"""

import re
import shlex
from collections.abc import Iterable, Iterator
from contextlib import suppress
from pathlib import Path

import tree_sitter_bash
from tree_sitter import Language, Node, Parser, Query, QueryCursor

from hooks.context.credential_guard import BODY_SUBSTITUTION_OPEN, SCRIPT_RUNNERS, SHELLS, substitutions
from hooks.context.hidden_commands import _hidden, _shell_text, _written, filled
from hooks.context.shell_commands import unwrap

_BASH = Language(tree_sitter_bash.language())
_HEREDOCS = Query(_BASH, "(heredoc_redirect (heredoc_start) @start (heredoc_body) @body (heredoc_end) @end) @redirect")


_TEXT_RUNNERS = SCRIPT_RUNNERS | {"ssh", "tmux", "screen", "herdr", "watch", "trap"}
_QUOTED_TEXT = frozenset({"string", "raw_string", "ansi_c_string", "heredoc_body", "comment"})
_SUBSTITUTIONS = frozenset({"command_substitution", "process_substitution"})
_FEEDS = frozenset({"command", "pipeline", "redirected_statement"})
_NOT_WORDS = frozenset({"variable_assignment", "file_redirect", "herestring_redirect", "heredoc_redirect"})
_SETS = {"variable_assignment": "name", "for_statement": "variable"}
_COMMANDS = Query(_BASH, "(command) @command")
_PRINTS = Query(_BASH, "[(command) (herestring_redirect) (heredoc_body)] @prints")
_MOST_TEXTS = 100
_LOOP_WORD = re.compile(rb"\b(?:for|while|until|done|do)\b|\$\(")


def _without_heredocs(command: str) -> str:
    """Cut each terminated heredoc the bash parse finds: its opener, and its body through the terminator line.

    The rest of the delimiter line stays. An unquoted delimiter's body leaves the command substitutions bash runs in
    it, each on a line of its own with its heredocs cut the same way; the parse yields a heredoc after the ones nested
    in it, so the enclosing cut wins. An arithmetic shift never parses as a heredoc. A heredoc counts as terminated
    only when its terminator holds the delimiter word, because the parse can end an unterminated body holding an
    expansion with a terminator made of the rest of the text. A double quoted delimiter never matches its terminator,
    so the guards still read its body. A parse with an error keeps every heredoc, as prod
    lockdown keeps the whole command, because error recovery can find a terminator inside a line.
    """
    source = command.encode("utf-8", "surrogatepass")
    tree = Parser(_BASH).parse(source)
    if tree.root_node.has_error:
        return command
    pieces = [source[index : index + 1] for index in range(len(source))]
    for _, match in QueryCursor(_HEREDOCS).matches(tree.root_node):
        redirect, start, body, end = (match[name][0] for name in ("redirect", "start", "body", "end"))
        opener = source[start.start_byte : start.end_byte]
        delimiter = opener.strip(b"'")
        if delimiter and source[end.start_byte : end.end_byte] == delimiter:
            line_end = source.rfind(b"\n", 0, body.start_byte)
            for first, last in ((redirect.start_byte, start.end_byte), (line_end, end.end_byte)):
                pieces[first:last] = [b""] * (last - first)
            if opener == delimiter:
                pieces[line_end] = _substitution_lines(source[line_end : end.start_byte])
    return b"".join(pieces).decode(errors="surrogatepass")


def _substitution_lines(body: bytes) -> bytes:
    """Each command substitution bash runs in an unquoted heredoc body, on a line of its own, its heredocs cut."""
    text = body.decode(errors="surrogatepass")
    lines = (f"\n{_without_heredocs(inner)}" for inner in substitutions(text, BODY_SUBSTITUTION_OPEN))
    return "".join(lines).encode(errors="surrogatepass")


def without_unrun_loops(command: str) -> str:
    """The command with loop words and substitutions in text no shell runs marked."""
    return _without_unrun_words(command, _LOOP_WORD)


def without_unrun_waits(command: str) -> str:
    return _without_unrun_words(command, re.compile(rb"\b(sleep|while|until|gh)\b"))


def _without_unrun_words(command: str, words: re.Pattern[bytes]) -> str:
    source = command.encode("utf-8", "surrogatepass")
    root = Parser(_BASH).parse(source).root_node
    if root.has_error:
        return command
    marked = _marked(root, "\n".join(_run_text(root)), words, text=False, runs=False)
    return b"".join((source[: root.start_byte], marked, source[root.end_byte :])).decode(errors="surrogatepass")


def _marked(node: Node, run: str, words: re.Pattern[bytes], *, text: bool, runs: bool) -> bytes:
    """The source of a node, its words marked where they are text no shell runs."""
    if node.type in _SUBSTITUTIONS:
        text = False
    elif node.type in _QUOTED_TEXT:
        text = True
    runs = runs or _fed_to_shell(node) or _named_in(node, run)
    source, end = node.text or b"", 0
    pieces: list[bytes] = []
    if node.type == "heredoc_body" and not runs:
        return _words_marked(source, True, words) + _live_lines(node, words)
    for child in node.children:
        start = child.start_byte - node.start_byte
        pieces += [
            _words_marked(source[end:start], text and not runs, words),
            _marked(child, run, words, text=text, runs=runs),
        ]
        end = child.end_byte - node.start_byte
    return b"".join([*pieces, _words_marked(source[end:], text and not runs, words)])


def _words_marked(piece: bytes, unrun: bool, words: re.Pattern[bytes]) -> bytes:
    return words.sub(rb"\g<0>_", piece) if unrun else piece


def _live_lines(body: Node, words: re.Pattern[bytes]) -> bytes:
    """Each command substitution bash runs in the body of an unquoted heredoc, on a line of its own."""
    opener = next(child for child in body.parent.children if child.type == "heredoc_start") if body.parent else body
    if re.search(r"['\"\\]", _source(opener)):
        return b""
    lives = substitutions(_source(body), BODY_SUBSTITUTION_OPEN)
    return "".join(f"{_without_unrun_words(live, words)}\n" for live in lives).encode("utf-8", "surrogatepass")


def _run_text(node: Node) -> list[str]:
    """The source of each statement whose text a shell runs, and the name of every other command."""
    if _fed_to_shell(node):
        return [_source(node)]
    name = [_source(node)] if node.type == "command_name" else []
    return name + [text for child in node.named_children for text in _run_text(child)]


def _fed_to_shell(node: Node) -> bool:
    """Whether a command runs the text it is given, or a pipeline or redirected statement hands its text to one."""
    return node.type in _FEEDS and _holds_runner(node)


def _holds_runner(node: Node) -> bool:
    return _runs_text(node) if node.type == "command" else any(map(_holds_runner, _fed_parts(node)))


def _fed_parts(node: Node) -> list[Node]:
    """The parts of a node its text can flow through; a command after ``<<E &&`` reads nothing of the heredoc."""
    return [child for child in node.named_children if node.type != "heredoc_redirect" or child.type == "pipeline"]


def _runs_text(command: Node) -> bool:
    """Whether a command runs the text it is given: its program does, or it starts a shell, as docker exec can."""
    sources = [_source(child) for child in command.named_children if child.type not in _NOT_WORDS]
    words, _ = unwrap([re.sub(r"^(['\"])(.*)\1$", r"\2", source, flags=re.S) for source in sources])
    program = "".join(words[:1])
    started = any(Path(word).name in SHELLS | {"ssh"} for word in words if not re.search(r"\s", word))
    return started or program.startswith("$") or Path(program).name in _TEXT_RUNNERS or program == "."


def _named_in(node: Node, run: str) -> bool:
    """Whether the text a shell runs names the variable a node sets or a file a statement writes."""
    if node.type in _SETS:
        name = node.child_by_field_name(_SETS[node.type])
        return name is not None and re.search(rf"\$\{{?{re.escape(_source(name))}\b", run) is not None
    if node.type != "redirected_statement":
        return False
    inner = [part for child in node.named_children if child.type == "heredoc_redirect" for part in child.named_children]
    targets = [
        _source(target).strip("'\"")
        for redirect in (*node.named_children, *inner)
        if redirect.type == "file_redirect" and (target := redirect.child_by_field_name("destination"))
    ]
    files = [Path(target).name for target in targets if not target.startswith("/dev/") and not target.isdigit()]
    return any(re.search(rf"(?<![\w.-]){re.escape(file)}(?![\w.-])", run) for file in files)


def _source(node: Node) -> str:
    return (node.text or b"").decode(errors="surrogatepass")


def shell_texts(command: str) -> list[str]:
    """Each text a shell in the command line runs, piped, redirected or handed to it, and each text those run."""
    found = [command]
    for text in found:
        found += [run for run in dict.fromkeys(_texts_run_by(text)) if run and run not in found]
        if len(found) > _MOST_TEXTS:
            break
    return found[1:]


def _texts_run_by(command: str) -> Iterator[str]:
    root = Parser(_BASH).parse(filled(command).encode("utf-8", "surrogatepass")).root_node
    for node in QueryCursor(_COMMANDS).captures(root).get("command", []):
        yield from _printed(child for child in node.named_children if child.type == "command_name")
        if tokens := _tokens(node):
            yield _hidden(tokens) or _shell_text(tokens, "\n".join(_printed(_feeds(node))))


def _feeds(command: Node) -> Iterator[Node]:
    """The parts of the command line a command reads: what is redirected into it and the pipeline before it."""
    yield from (child for child in command.named_children if child.type == "herestring_redirect")
    inner, outer = command, command.parent
    while outer is not None:
        if outer.type == "pipeline":
            yield from (part for part in outer.named_children if part.end_byte <= inner.start_byte)
        elif outer.type == "heredoc_redirect" and inner.type == "pipeline":
            yield from (child for child in outer.named_children if child.type == "heredoc_body")
        elif outer.type == "redirected_statement" and inner.type != "heredoc_redirect":
            for child in outer.named_children:
                if child.type == "heredoc_redirect":
                    yield from (part for part in child.named_children if part.type == "heredoc_body")
                elif child.type.endswith("_redirect"):
                    yield child
        inner, outer = outer, outer.parent


def _printed(nodes: Iterable[Node]) -> list[str]:
    """The literal text the nodes put out: what echo and printf write, each here string and each heredoc body."""
    texts: list[str] = []
    for node in (found for part in nodes for found in QueryCursor(_PRINTS).captures(part).get("prints", [])):
        if node.type == "heredoc_body":
            texts.append(_source(node))
        elif node.type == "herestring_redirect":
            texts += map(_word, node.named_children)
        elif tokens := _tokens(node):
            texts.append(_written(tokens))
    return [text for text in texts if text]


def _tokens(command: Node) -> list[str]:
    """The words of a command from its program on, past assignments and wrappers such as sudo."""
    words = [_word(child) for child in command.named_children if child.type not in _NOT_WORDS]
    with suppress(ValueError):
        return unwrap(words)[0]
    return words


def _word(node: Node) -> str:
    """The word a shell reads from a node, its quotes taken away."""
    source = _source(node)
    with suppress(ValueError):
        return " ".join(shlex.split(source.removeprefix("$") if node.type == "ansi_c_string" else source))
    return source


def strip_non_command_content(command: str) -> str:
    """Strip all non-command content from a shell command string.

    Returns a version of the command safe for regex pattern matching — all
    data payloads, string arguments, and heredoc bodies are removed so only
    the actual command structure remains.
    """
    check = command

    check = re.sub(r"\(\((?:[^()]|\([^()]*\))*?\)\)", lambda arithmetic: arithmetic.group(0).replace("<<", "  "), check)
    check = _without_heredocs(check)

    check = re.sub(r'-m\s+"[^"]*"', "-m MSG", check)
    check = re.sub(r"-m\s+'[^']*'", "-m MSG", check)

    check = re.sub(r"\bpython[0-9.]*\s+-c\s+'[^']*'", "python -c ''", check)
    check = re.sub(r'\bpython[0-9.]*\s+-c\s+"[^"]*"', 'python -c ""', check)

    check = re.sub(r'\b(echo|printf)\s+(-[neE]+\s+)?"[^"]*"', r"\1 MSG", check)
    check = re.sub(r"\b(echo|printf)\s+(-[neE]+\s+)?'[^']*'", r"\1 MSG", check)

    check = re.sub(r"(-d|--data(?:-raw|-binary)?)\s+'[^']*'", r"\1 ''", check)
    check = re.sub(r'(-d|--data(?:-raw|-binary)?)\s+"[^"]*"', r'\1 ""', check)

    check = re.sub(r"\b(jq|awk|sed)\s+'[^']*'", r"\1 ''", check)

    return check
