"""The messages a static gate's own source can print, and whether the text a planted fault expects is one of them."""

import ast
import re
from collections.abc import Iterable, Sequence
from itertools import pairwise
from pathlib import Path

from scripts.ci_lab.static_gates import StaticGate

__all__ = ["Message", "messages", "printed", "spoken"]

Message = tuple[str, ...]
HEREDOC = re.compile(r"<<'PY'\n(.*?)\nPY$", re.DOTALL | re.MULTILINE)
SCRIPT = re.compile(r"(?<![\w./-])\w[\w/-]*\.py\b")
RULES = re.compile(r"(?<![\w/])\.semgrep[\w./-]*")
RULE_ID = re.compile(r"^\s*- id: (\S+)$", re.MULTILINE)
WORD = re.compile(r"\w{2}")


def spoken(source: str) -> list[Message]:
    """Return each string of a Python source as its literal parts, split where an f string holds a value, and the name
    of each test, which pytest and a traceback print; docstrings are left out."""
    tree = ast.parse(source)
    silent = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    silent |= {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    found: list[Message] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            found.append((node.name,))
        elif isinstance(node, ast.JoinedStr):
            text = "".join(str(part.value) if isinstance(part, ast.Constant) else "\0" for part in node.values)
            found.append(tuple(text.split("\0")))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in silent:
            found.append((node.value,))
    return found


def _scripts(root: Path, gate: StaticGate) -> list[Path]:
    """The Python files a gate's step runs and the modules of scripts each of them imports."""
    named = {f"{module.replace('.', '/')}.py" for module in gate.modules} | set(SCRIPT.findall(gate.run))
    direct = [path for name in sorted(named) if (path := root / name).is_file()]
    imported: set[str] = set()
    for node in (node for path in direct for node in ast.walk(ast.parse(path.read_text()))):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.partition(".")[0] == "scripts":
            imported |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    found = [root / f"{module.replace('.', '/')}.py" for module in sorted(imported)]
    return direct + [path for path in found if path.is_file()]


def _rules(root: Path, gate: StaticGate) -> list[Message]:
    """The ids of the Semgrep rules in the files and folders a gate's step names."""
    found: list[Message] = []
    for name in RULES.findall("\n".join([gate.run, *(value for _, value in gate.env)])):
        path = root / name
        files = sorted(path.rglob("*.yml")) if path.is_dir() else [path]
        for file in filter(Path.is_file, files):
            found.extend((rule,) for rule in RULE_ID.findall(file.read_text()))
    return found


def messages(root: Path, gate: StaticGate) -> list[Message]:
    """Return every message of the scripts, inline Python and Semgrep rules a gate's step runs in the tree at root."""
    sources = [path.read_text() for path in _scripts(root, gate)] + HEREDOC.findall(gate.run)
    return [message for source in sources for message in spoken(source)] + _rules(root, gate)


def printed(text: str, found: Iterable[Message], planted: str) -> bool:
    """Whether a message holds the text, a value inside it filled from the planted source or from another message."""
    held = list(found)
    known = "\n".join([planted, *(part for message in held for part in message)])
    return any(_holds(text, message, known) for message in held)


def _holds(text: str, message: Sequence[str], known: str) -> bool:
    """Whether the literal parts of one message hold the text, whole or around one known value and at least a word."""
    if any(text in part for part in message):
        return True
    for left, right in pairwise(message):
        for start in (at for at in range(len(text)) if left.endswith(text[:at])):
            for end in range(start + 1, len(text) + 1):
                literal = text[:start] + text[end:]
                if right.startswith(text[end:]) and WORD.search(literal) and text[start:end] in known:
                    return True
    return False
