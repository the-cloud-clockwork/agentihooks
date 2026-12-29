"""Size guard for the sidecar of a layer: no edit leaves a digest, the instructions or their opening over its limit.

Write, Edit and Serena's replacements are judged on the file they would leave; the body of a Serena symbol edit on its
own. A text that was over its limit before may still shrink, so an oversized file stays repairable.
"""

from __future__ import annotations

import re
import subprocess
import textwrap
from collections.abc import Iterator, Mapping
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any, cast

from hooks.context import serena_binding, written
from hooks.context.doctrine_write_guard import refusal
from hooks.context.injection_budget import units
from hooks.hook_manager import BlockAction
from scripts.profiles.doctrine_check import BUDGETS
from scripts.profiles.sidecar import NAME

SERENA = serena_binding.PREFIX
REPLACE = f"{SERENA}replace_content"
REPLACE_MANY = f"{SERENA}replace_in_files"
SYMBOL_EDITS = frozenset(
    f"{SERENA}{name}" for name in ("replace_symbol_body", "insert_after_symbol", "insert_before_symbol")
)
BACKREFERENCE = re.compile(r"\$!(\d+)")
GIT_TIMEOUT_S = 10


def _parsed(text: str) -> object:
    import yaml

    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None


def _texts(value: object, name: str = "") -> Iterator[tuple[str, str, str]]:
    """Every (kind, name, text) with a limit anywhere in a parsed sidecar or a fragment of one."""
    if not isinstance(value, dict):
        return
    for key, held in cast(dict[object, object], value).items():
        if key == "digest" and isinstance(held, str):
            yield "digest", f"the digest of {name}" if name else "the digest", " ".join(held.split())
        elif key == "instructions" and isinstance(held, str):
            yield "instructions", "the instructions", held.strip()
            yield "opening", "the opening paragraph of the instructions", held.strip().split("\n\n", 1)[0]
        else:
            yield from _texts(held, name if key == "sections" else str(key))


def sizes(text: str) -> dict[tuple[str, str], int]:
    """The characters of each limited text of a sidecar, by its kind and name; nothing for text that is no YAML mapping."""
    return {(kind, name): units(held) for kind, name, held in _texts(_parsed(text))}


def _refuse(path: Path, after: Mapping[tuple[str, str], int], before: Mapping[tuple[str, str], int]) -> None:
    over = [
        (kind, name, size)
        for (kind, name), size in after.items()
        if size > BUDGETS[kind] and size > before.get((kind, name), 0)
    ]
    if over:
        lines = [
            refusal("instructions_head" if kind == "opening" else kind, size, BUDGETS[kind]) for kind, _, size in over
        ]
        texts = "; ".join(f"{name} would hold {size} characters, over {BUDGETS[kind]}" for kind, name, size in over)
        raise BlockAction(
            "\n".join(lines)
            + f"\n{path}: {texts}. A digest is told into sessions and the instructions into every one: "
            "say it shorter and leave the rest in the document the digest links to."
        )


def _replaced(text: str, needle: str, new: str, regex: bool) -> str:
    if not regex:
        return text.replace(needle, new)

    def expand(found: re.Match[str]) -> str:
        return BACKREFERENCE.sub(lambda group: found.group(int(group[1])) or "", new)

    try:
        return re.sub(needle, expand, text, flags=re.DOTALL | re.MULTILINE)
    except (re.error, IndexError):
        return text


def _sidecars(root: Path, tool_input: Mapping[str, Any]) -> list[Path]:
    """The sidecars a replacement over many files can reach."""
    named = root / str(tool_input.get("relative_path") or "")
    if named.name == NAME:
        return [named]
    pattern = PurePosixPath(str(tool_input.get("paths_include_glob") or NAME)).name
    if not fnmatch(NAME, pattern):
        return []
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "--", f"*{NAME}"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    paths = [root / line for line in listed.stdout.splitlines()]
    return [path for path in paths if path.name == NAME and path.is_relative_to(named)]


def judge(found: written.Written) -> None:
    """Raise BlockAction when a write would grow a limited text of one sidecar over its limit."""
    _refuse(found.path, sizes(found.after), sizes(found.before))


def _check_replacement(paths: list[Path], tool_input: Mapping[str, Any]) -> None:
    needle, new = str(tool_input.get("needle") or ""), str(tool_input.get("repl") or "")
    for path in paths:
        before = written.read(path)
        after = _replaced(before, needle, new, tool_input.get("mode") == "regex")
        _refuse(path, sizes(after), sizes(before))


def _check_symbol(path: Path, symbol: str, body: str) -> None:
    longest: dict[str, int] = {}
    for (kind, _), size in sizes(written.read(path)).items():
        longest[kind] = max(size, longest.get(kind, 0))
    parsed = _parsed(textwrap.dedent(body))
    value: object = {symbol.rpartition("/")[2]: parsed} if isinstance(parsed, str) else parsed
    after = {(kind, name): units(held) for kind, name, held in _texts(value)}
    _refuse(path, after, {key: longest.get(key[0], 0) for key in after})


def check(payload: Mapping[str, Any]) -> None:
    """Raise BlockAction when the tool call would grow a limited text of a sidecar over its limit."""
    tool_name = str(payload.get("tool_name") or "")
    tool_input = cast(dict[str, Any], payload.get("tool_input") or {})
    if tool_name in written.TOOLS:
        for found in written.results(payload):
            if found.path.name == NAME:
                judge(found)
        return
    if tool_name not in (REPLACE, REPLACE_MANY) and tool_name not in SYMBOL_EDITS:
        return
    session, agent = str(payload.get("session_id") or ""), str(payload.get("agent_id") or "")
    root = Path(serena_binding.activated_root(session, agent) or str(payload.get("cwd") or "."))
    path = root / str(tool_input.get("relative_path") or "")
    if tool_name == REPLACE_MANY:
        if not tool_input.get("dry_run"):
            _check_replacement(_sidecars(root, tool_input), tool_input)
    elif path.name == NAME:
        if tool_name == REPLACE:
            _check_replacement([path], tool_input)
        else:
            _check_symbol(path, str(tool_input.get("name_path") or ""), str(tool_input.get("body") or ""))
