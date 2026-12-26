import argparse
import ast
import json
import subprocess
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib import import_module
from itertools import combinations
from pathlib import Path
from re import RegexFlag
from typing import Any

SLOW = "sonar-slow-pattern"
EMPTY = "sonar-repeat-matches-nothing"
BLOCKING = "sonar-blocking-file-call-in-async"
TEXTS = {
    SLOW: (
        "Sonar refuses this slow pattern (S5852): on a long text that does not match it reads the same characters again "
        "from every start or every split. Give neighbouring repeats no common character, bound the repeat, or keep a "
        "match from starting inside a run with a negative lookbehind and a possessive repeat."
    ),
    EMPTY: "Sonar refuses a repeated or optional part that can match nothing (S5842). Drop it or let it take a character.",
    BLOCKING: (
        "Sonar refuses a file opened with a blocking call in an async function (S7493). Open it off the loop: "
        "await asyncio.to_thread(tempfile.TemporaryFile)."
    ),
}
BLOCKING_CALLS = frozenset(
    {
        "bz2.open",
        "codecs.open",
        "gzip.open",
        "lzma.open",
        "open",
        "os.fdopen",
        "os.open",
        "os.popen",
        "pathlib.Path.open",
        "tempfile.NamedTemporaryFile",
        "tempfile.SpooledTemporaryFile",
        "tempfile.TemporaryFile",
    }
)
FULL = frozenset({"fullmatch"})
PARTIAL = frozenset({"findall", "search", "split", "sub", "subn"})
FLAG_POSITION = {
    "compile": 1,
    "findall": 2,
    "finditer": 2,
    "fullmatch": 2,
    "match": 2,
    "search": 2,
    "split": 3,
    "sub": 4,
    "subn": 4,
}
MAX_LENGTH = 1000
MAX_REPEATS = 10
SAMPLES = (*map(chr, range(128)), "\x85", "\xa0", "\u00e9", "\u0663", "\u2028", "\u4e2d")
UNGRADED = ("tests/",)

_parser: Any = import_module("re._parser")
_compiler: Any = import_module("re._compiler")
_ops: Any = import_module("re._constants")


@dataclass(eq=False)
class State:
    """A place in a pattern. ``kind`` is step, char, look, edge, last or end; only a char state reads a character."""

    kind: str = "step"
    chars: frozenset[str] = frozenset()
    after: list["State"] = field(default_factory=list["State"])


@dataclass(eq=False)
class Part(State):
    inner: list["Part"] = field(default_factory=list["Part"])
    body: State = field(default_factory=State)
    rest: State = field(default_factory=State)
    choice: bool = False
    repeat: bool = False
    optional: bool = False
    endless: bool = False
    possessive: bool = False


class Pattern:
    def __init__(self, text: str, flags: int, full: bool, partial: bool) -> None:
        parsed = _parser.parse(text, flags)
        self._state = parsed.state
        self._full = full
        self._partial = partial
        self._end = State("end")
        self._seen: list[Part] = []
        self._parts: list[Part] = []
        self.empty = False
        self.slow = False
        self._start = self._build(parsed, self._end, self._parts)
        self._read(self._parts)

    def _build(self, nodes: Any, goal: State, parts: list[Part]) -> State:
        found: list[list[Part]] = []
        for node in reversed(list(nodes)):
            found.append([])
            goal = self._one(node, goal, found[-1])
        parts.extend(part for group in reversed(found) for part in group)
        return goal

    def _one(self, node: Any, goal: State, parts: list[Part]) -> State:
        kind, value = node
        if kind in (_ops.LITERAL, _ops.NOT_LITERAL, _ops.ANY, _ops.IN):
            compiled = _compiler.compile(_parser.SubPattern(self._state, [node]), self._state.flags)
            return State("char", frozenset(filter(compiled.fullmatch, SAMPLES)), [goal])
        if kind is _ops.SUBPATTERN:
            return self._build(value[3], goal, parts)
        if kind in (_ops.MAX_REPEAT, _ops.MIN_REPEAT, _ops.POSSESSIVE_REPEAT):
            return self._repeat(value, goal, parts, kind is _ops.POSSESSIVE_REPEAT)
        if kind in (_ops.BRANCH, _ops.GROUPREF_EXISTS):
            choice = Part(choice=True)
            choice.after = [
                self._build(option or [], goal, choice.inner) for option in value[1 if len(value) == 2 else slice(1, 3)]
            ]
            parts.append(choice)
            return choice
        if kind is _ops.ATOMIC_GROUP:
            atomic = Part()
            atomic.after = [self._build(value, goal, atomic.inner)]
            parts.append(atomic)
            return atomic
        if kind is _ops.GROUPREF:
            return State("char", after=[goal])
        if kind is _ops.AT:
            return State("last" if value in (_ops.AT_END, _ops.AT_END_STRING) else "edge", after=[goal])
        return State("edge" if kind is _ops.ASSERT_NOT else "look", after=[goal])

    def _repeat(self, value: Any, goal: State, parts: list[Part], possessive: bool) -> State:
        low, high, inside = value
        repeat = Part(repeat=True, optional=low == 0, endless=high is _ops.MAXREPEAT, possessive=possessive, rest=goal)
        back = State()
        repeat.body = self._build(inside, back, repeat.inner)
        back.after = [repeat, goal] if repeat.endless else [goal]
        repeat.after = [repeat.body, goal] if repeat.optional else [repeat.body]
        self.empty |= _reaches(repeat.body, back)
        parts.append(repeat)
        return repeat

    def _read(self, parts: list[Part]) -> None:
        for part in parts:
            if not part.repeat:
                self._read(part.inner)
            elif self._can_fail(part.rest):
                if part.endless and not part.possessive:
                    self._read_loop(part.inner, part.rest)
                else:
                    self._read(part.inner)
                if part.endless and self._can_fail(part):
                    self._compare(part)

    def _read_loop(self, parts: list[Part], end: State) -> None:
        for part in parts:
            if part.possessive or not (part.repeat or part.choice):
                continue
            ways = part.after if part.choice else [part.body, part.rest]
            self.slow |= any(_meet((one, end), (other, end)) for one, other in combinations(ways, 2))
            self._read_loop(part.inner, end)

    def _compare(self, part: Part) -> None:
        last = (part.body, part.rest)
        for earlier in self._seen:
            first, between = (earlier.body, earlier.rest), (earlier.rest, part)
            joined = _reaches(*between) or (_meet(first, between) and _meet(between, last))
            self.slow |= joined and _meet(first, last)
        self.slow |= self._partial and _reaches(self._start, part)
        if not part.possessive:
            self._seen = [*self._seen, part][-MAX_REPEATS:]

    def _can_fail(self, start: State) -> bool:
        seen: set[tuple[State, bool]] = set()
        left = [(start, not self._full)]
        while left:
            state, accepted = left.pop()
            if (state, accepted) in seen or state.kind == "char":
                continue
            seen.add((state, accepted))
            if state.kind == "end" and accepted:
                return False
            if isinstance(state, Part) and state.optional and state.endless and len(state.body.chars) == len(SAMPLES):
                return False
            left.extend((after, accepted and state.kind != "last") for after in state.after)
        return True


def _reaches(start: State, goal: State) -> bool:
    seen: set[State] = set()
    left = [start]
    while left:
        state = left.pop()
        if state is goal:
            return True
        if state not in seen and state.kind in ("step", "look"):
            seen.add(state)
            left.extend(state.after)
    return False


def _meet(one: tuple[State, State], other: tuple[State, State]) -> bool:
    seen: set[tuple[State, State, bool]] = set()
    left = [(one[0], other[0], False)]
    while left:
        here = left.pop()
        if here in seen:
            continue
        seen.add(here)
        first, second, read = here
        ended = first is one[1], second is other[1]
        if all(ended):
            if read:
                return True
        elif not ended[0] and first.kind != "char":
            left.extend((after, second, read) for after in first.after)
        elif not ended[1] and second.kind != "char":
            left.extend((first, after, read) for after in second.after)
        elif not any(ended) and first.chars & second.chars:
            left.extend((after, beside, True) for after in first.after for beside in second.after)
    return False


def _flags(node: ast.expr | None) -> int:
    if isinstance(node, ast.BinOp):
        return _flags(node.left) | _flags(node.right)
    return RegexFlag.__members__.get(node.attr, RegexFlag(0)) if isinstance(node, ast.Attribute) else 0


def _regex_call(node: ast.AST) -> tuple[ast.Call, str] | None:
    if isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute):
        owner, name = node.func.value, node.func.attr
        if isinstance(owner, ast.Name) and owner.id == "re" and name in FLAG_POSITION:
            return node, name
    return None


def _imported(tree: ast.Module) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update({alias.asname: alias.name for alias in node.names if alias.asname})
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
    return names


def _called(node: ast.expr, imported: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return imported.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return f"{_called(node.value, imported)}.{node.attr}"
    return _called(node.func, imported) if isinstance(node, ast.Call) else ""


def _blocking(node: ast.AST, in_async: bool, imported: dict[str, str]) -> Iterator[ast.Call]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        in_async = isinstance(node, ast.AsyncFunctionDef)
    if in_async and isinstance(node, ast.Call) and _called(node.func, imported) in BLOCKING_CALLS:
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _blocking(child, in_async, imported)


def findings(source: str) -> Iterator[tuple[int, str, str]]:
    tree = ast.parse(source)
    lines = source.splitlines()
    for call in _blocking(tree, False, _imported(tree)):
        if "NOSONAR" not in lines[call.lineno - 1]:
            yield call.lineno, BLOCKING, ast.unparse(call)
    yield from _patterns(tree, lines)


def _patterns(tree: ast.Module, lines: list[str]) -> Iterator[tuple[int, str, str]]:
    values: dict[str, list[ast.expr]] = {}
    names: dict[ast.AST, str] = {}
    used: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Name):
                values.setdefault(target.id, []).append(node.value)
                names.update(dict.fromkeys(ast.walk(node.value), target.id))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            used.setdefault(node.value.id, set()).add(node.attr)
    for call, name in filter(None, map(_regex_call, ast.walk(tree))):
        pattern = call.args[0]
        if isinstance(pattern, ast.Name) and len(values.get(pattern.id, [])) == 1:
            pattern = values[pattern.id][0]
        if not isinstance(pattern, ast.Constant) or not isinstance(pattern.value, str):
            continue
        if len(pattern.value) > MAX_LENGTH or "NOSONAR" in lines[pattern.lineno - 1]:
            continue
        ways = used.get(names.get(call, ""), set()) if name == "compile" else {name}
        given = next((word.value for word in call.keywords if word.arg == "flags"), None)
        flags = _flags(given or next(iter(call.args[FLAG_POSITION[name] :]), None))
        try:
            read = Pattern(pattern.value, flags, bool(ways & FULL), bool(ways & PARTIAL))
        except _ops.error:
            continue
        for rule, refused in ((SLOW, read.slow), (EMPTY, read.empty)):
            if refused:
                yield pattern.lineno, rule, pattern.value


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(tree), *args], check=True, capture_output=True, text=True).stdout


def _read(path: Path) -> list[tuple[int, str, str]]:
    try:
        return list(findings(path.read_text()))
    except (FileNotFoundError, SyntaxError):
        return []


def new_findings(base: Path, head: Path) -> Iterator[dict[str, str | int]]:
    revision = _git(base, "rev-parse", "HEAD").strip()
    changed = _git(head, "diff", "--name-only", "--no-renames", "--diff-filter=d", "-z", revision, "--", "*.py")
    for path in filter(None, changed.split("\0")):
        if path.startswith(UNGRADED):
            continue
        held = Counter((rule, text) for _, rule, text in _read(base / path))
        for line, rule, text in _read(head / path):
            if held[rule, text]:
                held[rule, text] -= 1
            else:
                yield {"path": path, "line": line, "rule": rule, "text": TEXTS[rule]}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    args = parser.parse_args(argv)
    for finding in new_findings(args.base, args.head):
        print(json.dumps(finding))


if __name__ == "__main__":
    main()
