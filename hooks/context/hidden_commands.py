"""Read the commands a shell line runs without showing them to the shared parser: behind eval, xargs or coverage run,
in a variable set to literal text in the same line, as literal text piped into a shell, and on continued lines."""

import re
import shlex
from contextlib import suppress
from itertools import zip_longest
from pathlib import Path

from hooks.context.shell_commands import (
    _QUOTED,
    _SHELL_FLAG,
    _SHELLS,
    _UNMASK,
    _WORD,
    _filled,
    _heredocs,
    _masked,
    _options,
    _substitutions,
    _words,
    located,
    unwrap,
)

__all__ = ["Located", "filled", "revealed", "_hidden", "_shell_text", "_written"]

Located = list[tuple[list[str], list[str]]]

_XARGS_VALUES = {
    *("-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter", "--max-args", "--max-chars"),
    *("--max-procs", "--process-slot-var"),
}
_COVERAGE = re.compile(r"coverage[\d.-]*")
_COVERAGE_MODULE = re.compile(r"--module|-[aLp]*m")
_COVERAGE_VALUES = {
    *("--concurrency", "--context", "--data-file", "--debug", "--include", "--omit", "--rcfile", "--save-signal"),
    *("--source", "--source-dirs", "--source-pkgs"),
}
_SHELL_VALUES = {"-o", "-O", "--rcfile", "--init-file"}
_HEREDOC_END = re.compile(r"<<-?\s*[\"'\\]?([\w.-]+)")
_ASSIGNMENT = (
    rf"(?<![\w$./:-])(?P<name>[A-Za-z_]\w*)=(?P<value>{_WORD.pattern})"
    r"(?P<alone>(?=\s*(?:[;&|)#\n]|$)|[ \t]+[A-Za-z_]\w*=))?"
)
_REFERENCE = r"(?P<open>\")?(?<!\\)\$(?:\{(?P<braced>[A-Za-z_]\w*)\}|(?P<bare>[A-Za-z_]\w*))"
_COMMENT = r"(?<![^\s;|&(])#[^\n'\"]*"
_VARIABLE = re.compile(rf"(?P<text>\\.|{_COMMENT}|'[^']*'|\"(?:\\.|[^\"\\])*\")|{_ASSIGNMENT}|{_REFERENCE}", re.DOTALL)
_QUOTED_SCRIPT = re.compile(r"'([^']*)'")
_PIECE = re.compile(r"'([^']*)'|\"([^\"]*)\"")
_PLAIN = re.compile(r"[\w./~:@%+=,${} \t-]*")
_ONE_WORD = re.compile(r"(?:(?!\$\()[^'`\\])*")
_REDIRECTED = re.compile(r"\d{0,10}>&\d")
_JOINTS = re.compile(r"\|\||&&|[;&()\n]")
_CONVERSION = re.compile(r"%[a-z]")


def _joined(command: str) -> str:
    """Return the command with its continued lines joined: a comment does not continue, and a line of text before a
    heredoc's delimiter keeps the delimiter on its own line."""
    ends = "|".join(map(re.escape, _HEREDOC_END.findall(command))) or "(?!)"
    pattern = rf"(\\[^\n]|{_COMMENT})|\\\n(?!\t*(?:{ends})\r?(?:\n|$))"
    return re.sub(pattern, lambda match: match[1] or "", command)


def _value(reference: re.Match[str], known: dict[str, str]) -> str:
    value = known.get(reference["braced"] or reference["bare"])
    alone_in_quotes = reference["open"] and reference.string[reference.end() : reference.end() + 1] == '"'
    if value is None or not (_ONE_WORD if alone_in_quotes else _PLAIN).fullmatch(value):
        return reference[0]
    return (reference["open"] or "") + value.replace('"', '\\"')


def _resolved(command: str) -> str:
    """Return the command with each variable it sets to literal text replaced by that text where it is read later. A
    value the command does not spell out, or one that would change the quoting around it, stays a variable. Comments
    and quoted text set no variable, and only text in double quotes reads one."""
    known: dict[str, str] = {}

    def filled(text: str) -> str:
        return re.sub(_REFERENCE, lambda reference: _value(reference, known), text)

    def step(match: re.Match[str]) -> str:
        if match["name"] is None:
            return filled(match[0]) if match[0][0] in '"$' else match[0]
        value = filled(match["value"])
        known.pop(match["name"], None)
        if match["alone"] is not None:
            known[match["name"]] = _PIECE.sub(lambda piece: piece[1] if piece[2] is None else piece[2], value)
        return f"{match['name']}={value}"

    return _VARIABLE.sub(step, command)


def filled(command: str) -> str:
    """Return the command on joined lines with the variables it sets filled in, those a quoted script sets too."""
    return _QUOTED_SCRIPT.sub(lambda script: f"'{_resolved(script[1])}'", _resolved(_joined(command)))


def _printed(words: list[str]) -> str:
    """Return the text printf writes: its format filled with its values, as often as the values last."""
    pieces, values = _CONVERSION.split(words[0]), words[1:]
    size = len(pieces) - 1
    if not size:
        return words[0]
    fills = [values[start : start + size] for start in range(0, max(len(values), 1), size)]
    return "".join(piece + value for fill in fills for piece, value in zip_longest(pieces, fill, fillvalue=""))


def _written(tokens: list[str]) -> str:
    """Return the literal text an echo or a printf writes, or an empty text for any other command."""
    name, words = Path(tokens[0]).name, _options(tokens[1:], set())
    if name not in {"echo", "printf"} or not words:
        return ""
    return (_printed(words) if name == "printf" else " ".join(words)).replace("\\n", "\n")


def _shell_text(tokens: list[str], fed: str) -> str:
    """Return the script a shell runs: the text after its -c, else the text piped into it when it names no file."""
    if Path(tokens[0]).name not in _SHELLS:
        return ""
    for index, token in enumerate(tokens[1:-1], 1):
        if _SHELL_FLAG.fullmatch(token) and "c" in token:
            return tokens[index + 1]
    return fed if "-s" in tokens or not _options(_words(tokens)[1:], _SHELL_VALUES) else ""


def _shell_scripts(command: str) -> list[str]:
    """Return the scripts a command's substitutions and shells run, the shells read pipeline by pipeline."""
    text = _heredocs(_filled(command)[0], 0, [])[0]
    masked = _REDIRECTED.sub("", _QUOTED.sub(_masked, text)).replace("|&", "|")
    scripts = _substitutions(text)
    for pipeline in _JOINTS.split(masked):
        fed = ""
        for stage in pipeline.split("|"):
            tokens = unwrap([token.translate(_UNMASK) for token in shlex.split(stage)])[0]
            if tokens:
                scripts.append(_shell_text(tokens, fed))
            if tokens != ["cat"] and tokens[:1] != ["tee"]:
                fed = _written(tokens) if tokens else ""
    return [script for script in scripts if script]


def _covered(args: list[str]) -> str:
    """Return the Python command that coverage run measures."""
    program = _options(args, _COVERAGE_VALUES)
    module = any(_COVERAGE_MODULE.fullmatch(option) for option in args[: len(args) - len(program)])
    return shlex.join(["python", *(["-m"] if module else []), *program])


def _hidden(tokens: list[str]) -> str:
    """Return the script a command runs from its own arguments, or an empty text when it runs none."""
    name, args = Path(tokens[0]).name, tokens[1:]
    if name == "eval":
        return " ".join(_options(args, set()))
    if name == "xargs":
        return shlex.join(_options(args, _XARGS_VALUES))
    module = args.index("-m") + 1 if "-m" in args else len(args)
    if name.startswith(("python", "pypy")) and args[module : module + 1] == ["coverage"]:
        name, args = "coverage", args[module + 1 :]
    return _covered(args[1:]) if _COVERAGE.fullmatch(name) and args[:1] == ["run"] else ""


def revealed(command: str, depth: int = 0, folders: list[str] | None = None) -> Located:
    """Return the commands located finds in a command and those the command hides. A command located cannot parse
    raises ValueError as it does there; a hidden reading that does not parse adds nothing."""
    found = read = result = located(command, depth, folders)
    text = _resolved(_joined(command))
    scripts: list[tuple[str, list[str]]] = []
    with suppress(ValueError):
        scripts += [(script, folders or []) for script in _shell_scripts(text)]
    if text != command:
        with suppress(ValueError):
            read = located(text, depth, folders)
            result = found + read
    scripts += [(script, here) for tokens, here in read or found if (script := _hidden(tokens))]
    for script, here in scripts:
        with suppress(ValueError):
            result = result + revealed(script, depth + 1, here)
    return result
