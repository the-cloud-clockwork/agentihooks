import argparse
import ast
import hashlib
import json
from collections import Counter
from collections.abc import Iterator, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

Entry = dict[str, Any]
LOCKED = tuple(
    "/".join(parts)
    for parts in (
        ("tests", "test_secrets.py"),
        ("tests", "context", "test_branch_guard.py"),
        ("tests", "context", "test_prod_lockdown.py"),
        ("tests", "test_kubectl_mutation_guard.py"),
        ("tests", "test_credential_guard.py"),
        ("tests", "swarm", "test_stability_snapshot.py"),
        ("tests", "chaos", "test_power_cut_gate.py"),
        ("tests", "chaos", "test_power_cut_whole.py"),
        ("tests", "chaos", "test_whole_gate.py"),
    )
)
MANIFEST = Path("tests/LOCKED_MANIFEST.json")
FIELDS = ("assertions", "calls", "cases")
TEXTS = "texts"
WITHIN = "within"
RETIRED = "retired"
RECORD = ("test", "text", "successor", "reason", "task")
DISABLING = {"skip", "skipif", "xfail", "importorskip", "exit", "_exit", "skipTest", "SkipTest"}
EXITS = {"exit", "_exit"}
EXIT_MODULES = {"os", "pytest", "sys"}
SKIPS = DISABLING - EXITS
EXITING = "exit()"
ALWAYS = SKIPS | {EXITING}
BLOCKS = ("body", "orelse", "finalbody", "handlers", "cases")
LEAVING = (ast.Return, ast.Break, ast.Continue)
CHECKING_CALLS = {"raises", "warns", "deprecated_call", "fail"}
CONFIGS = (
    "conftest.py",
    "*.toml",
    "*.ini",
    "*.cfg",
    "tests/**/conftest.py",
    "tests/**/*.toml",
    "tests/**/*.ini",
    "tests/**/*.cfg",
    ".github/**/*.yml",
    ".github/**/*.yaml",
)
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class GradeError(Exception):
    pass


def _named(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _nodes(statements: Sequence[ast.AST]) -> list[ast.AST]:
    found: list[ast.AST] = []
    for statement in statements:
        nodes = [statement]
        for node in nodes:
            for field in node._fields:
                value = getattr(node, field, None)
                if isinstance(value, ast.AST):
                    nodes.append(value)
                elif isinstance(value, list):
                    nodes.extend([item for item in value if isinstance(item, ast.AST)])
        found += nodes
    return found


def _imports(statements: list[ast.stmt]) -> list[ast.ImportFrom]:
    nodes: list[ast.AST] = list(statements)
    for node in nodes:
        for field in BLOCKS:
            nodes.extend(getattr(node, field, ()))
    return [node for node in nodes if isinstance(node, ast.ImportFrom)]


def _exits(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in EXITS
    if isinstance(node, ast.Attribute):
        return node.attr in EXITS and isinstance(node.value, ast.Name) and node.value.id in EXIT_MODULES
    if not isinstance(node, ast.Call):
        return False
    name = _named(node.func)
    return name in EXITS or (
        name == "getattr" and any(isinstance(arg, ast.Constant) and arg.value in EXITS for arg in node.args[1:2])
    )


def _mentions(nodes: list[ast.AST]) -> set[str]:
    mentions: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Constant):
            if node.value in SKIPS:
                mentions.add(str(node.value))
        elif isinstance(node, (ast.Name, ast.Attribute, ast.Call)):
            if name := _named(node):
                mentions.add(name)
            if _exits(node):
                mentions.add(EXITING)
    return mentions


def _disables(mentions: set[str], skippers: set[str]) -> bool:
    return not mentions.isdisjoint(ALWAYS | skippers)


def _checks(nodes: list[ast.AST], helpers: frozenset[str]) -> list[ast.AST]:
    return [
        node
        for node in nodes
        if isinstance(node, ast.Assert)
        or (
            isinstance(node, ast.Call)
            and (
                _named(node.func) in CHECKING_CALLS | helpers
                or (isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"))
            )
        )
    ]


def _assertions(nodes: list[ast.AST], helpers: frozenset[str]) -> int:
    return len(_checks(nodes, helpers))


def _text(node: ast.AST) -> str:
    return hashlib.sha256(ast.dump(node).encode()).hexdigest()[:16]


def _calls(nodes: list[ast.AST]) -> int:
    return sum(isinstance(node, ast.Call) for node in nodes)


def _own_calls(check: ast.AST, checks: list[ast.AST]) -> int:
    nodes = [check]
    for node in nodes:
        nodes.extend(child for child in ast.iter_child_nodes(node) if child not in checks)
    return _calls(nodes)


def _loop_checks(statements: list[ast.stmt], helpers: frozenset[str]) -> list[ast.AST]:
    nodes: list[ast.AST] = list(statements)
    for node in nodes:
        if not isinstance(node, (*DEFINITIONS, ast.Lambda)):
            nodes.extend(ast.iter_child_nodes(node))
    return _checks(nodes, helpers)


def _returns_early(
    statements: list[ast.stmt],
    before: tuple[int, int] | None = None,
    helpers: frozenset[str] = frozenset(),
) -> bool:
    pending = [(node, ()) for node in statements]
    while pending:
        node, loops = pending.pop()
        if isinstance(node, ast.Return) and (
            before is None or (node.end_lineno, node.end_col_offset) < before or any(any(loop) for loop in loops)
        ):
            return True
        if loops and (
            (isinstance(node, ast.Break) and any(loops[-1]))
            or (
                isinstance(node, ast.Continue)
                and loops[-1][0]
                and (node.end_lineno, node.end_col_offset) < loops[-1][0]
            )
        ):
            return True
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            last = max(
                ((check.lineno, check.col_offset) for check in _loop_checks(node.body, helpers)),
                default=None,
            )
            context = (last, bool(_loop_checks(node.orelse, helpers)))
            pending.extend((child, (*loops, context)) for child in node.body)
            pending.extend((child, loops) for child in node.orelse)
        elif not isinstance(node, (*DEFINITIONS, ast.Lambda)):
            pending.extend((child, loops) for child in ast.iter_child_nodes(node))
    return False


def _length(node: ast.AST | None, constants: dict[str, ast.AST], seen: frozenset[str] = frozenset()) -> int | None:
    if isinstance(node, ast.Name):
        if node.id in seen:
            return None
        seen, node = seen | {node.id}, constants.get(node.id)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return len(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _length(node.left, constants, seen), _length(node.right, constants, seen)
        return None if left is None or right is None else left + right
    return None


def _cases(context: list[ast.AST], constants: dict[str, ast.AST]) -> int:
    cases = 1
    for node in context:
        if isinstance(node, ast.Call) and _named(node.func) == "parametrize":
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            values = node.args[1] if len(node.args) > 1 else keywords.get("argvalues")
            length = _length(values, constants)
            cases *= 1 if length is None else length
    return cases


def _functions(
    body: list[ast.stmt], prefix: str, inherited: list[ast.AST]
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.AST]]]:
    # Module and class statements carry pytestmark and stored marks, so they disable every test below them.
    context: list[ast.AST] = [*inherited, *(node for node in body if not isinstance(node, DEFINITIONS))]
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield f"{prefix}{node.name}", node, [*context, *node.decorator_list]
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node.body, f"{prefix}{node.name}::", [*context, *node.decorator_list])


def measure(tree: Path, modules: tuple[str, ...] = LOCKED, wanted: frozenset[str] | None = None) -> dict[str, Entry]:
    measured: dict[str, Entry] = {}
    for name in modules:
        path = tree / name
        if not path.resolve().is_relative_to(tree.resolve()):
            raise GradeError(f"{name} is outside the checkout")
        if not path.is_file():
            continue
        try:
            module = ast.parse(path.read_text(), filename=name)
        except SyntaxError as exc:
            raise GradeError(f"{name} does not parse: {exc}") from exc
        constants = {
            target.id: statement.value
            for statement in module.body
            if isinstance(statement, ast.Assign)
            for target in statement.targets
            if isinstance(target, ast.Name)
        }
        functions = list(_functions(module.body, f"{name}::", []))
        bodies = {key: _nodes(function.body) for key, function, _ in functions}
        helpers = frozenset(function.name for key, function, _ in functions if _assertions(bodies[key], frozenset()))
        mentions = {key: _mentions(nodes) for key, nodes in bodies.items()}
        shared = {node for _, _, context in functions for node in context}
        outside = {node: _mentions(_nodes([node])) for node in shared}
        skippers = {
            alias.asname or alias.name
            for node in _imports(module.body)
            for alias in node.names
            if alias.name in DISABLING
        }
        while grown := {
            function.name
            for key, function, _ in functions
            if function.name not in skippers and _disables(mentions[key], skippers)
        }:
            skippers |= grown
        for key, function, context in functions:
            if wanted is not None and key not in wanted:
                continue
            test = function.name.startswith("test")
            checks = _checks(bodies[key], helpers)
            if not (test or checks):
                continue
            cases = _cases(context, constants)
            leaves = any(isinstance(node, LEAVING) for node in bodies[key])
            texts = [_text(node) for node in checks]
            measured[key] = {
                "assertions": len(checks),
                "calls": _calls(bodies[key]),
                "cases": cases,
                TEXTS: sorted(texts),
                WITHIN: {text: _own_calls(node, checks) for text, node in zip(texts, checks)},
                "disabled": (
                    not cases
                    or _disables(mentions[key].union(*(outside[node] for node in context)), skippers)
                    or (leaves and _returns_early(function.body, helpers=helpers))
                )
                if test
                else leaves
                and _returns_early(function.body, max((node.lineno, node.col_offset) for node in checks), helpers),
            }
    return measured


def named(*manifests: dict[str, Entry]) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*LOCKED, *(key.split("::")[0] for manifest in manifests for key in manifest)]))


def load(tree: Path) -> dict[str, Entry] | None:
    path = tree / MANIFEST
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise GradeError(f"{MANIFEST} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not all(
        isinstance(entry, dict)
        and all(isinstance(entry.get(field), int) for field in FIELDS)
        and isinstance(entry.get(TEXTS, []), list)
        and all(isinstance(text, str) for text in entry.get(TEXTS, []))
        for entry in data.values()
    ):
        raise GradeError(f"{MANIFEST} must map each locked test to its assertions, calls and cases")
    manifest = cast(dict[str, Entry], data)
    for key, entry in manifest.items():
        if not _recorded(entry.get(RETIRED, [])):
            raise GradeError(f"{MANIFEST} retires an assertion under {key} without naming each of {', '.join(RECORD)}.")
    return manifest


def _complete(record: object) -> bool:
    fields = cast(dict[object, object], record) if isinstance(record, dict) else {}
    return set(fields) == set(RECORD) and all(isinstance(value, str) and value.strip() for value in fields.values())


def _recorded(records: object) -> bool:
    return isinstance(records, list) and all(_complete(record) for record in cast(list[object], records))


def write(tree: Path) -> None:
    known = load(tree) or {}
    entries = {
        key: {field: entry[field] for field in (*FIELDS, TEXTS)}
        | {RETIRED: records for records in [known.get(key, {}).get(RETIRED)] if records}
        for key, entry in sorted(measure(tree, named(known)).items())
        if not entry["disabled"]
    }
    (tree / MANIFEST).write_text(json.dumps(entries, indent=1) + "\n")


def unlocking_configs(tree: Path, modules: tuple[str, ...] = LOCKED) -> list[str]:
    paths = sorted({path for pattern in CONFIGS for path in tree.glob(pattern) if path.is_file()})
    return [
        f"{path.relative_to(tree)} names the locked module {stem}; a locked test cannot be ignored or deselected."
        for path in paths
        for stem in (Path(name).stem for name in modules)
        if stem in path.read_text()
    ]


def _lift(floor: Entry, text: str, by: int, within: dict[str, int]) -> None:
    kept = Counter(floor.get(TEXTS))
    kept[text] += by
    floor[TEXTS] = sorted(kept.elements())
    floor["assertions"] += by
    floor["calls"] += by * within[text]


def retire(
    base: dict[str, Entry], recorded: dict[str, Entry], head: dict[str, Entry], origin: dict[str, Entry]
) -> tuple[dict[str, Entry], list[str]]:
    floors, errors = deepcopy(base), []
    promoted = [record for floor in base.values() for record in floor.get(RETIRED, [])]
    for key, entry in sorted(recorded.items()):
        new = Counter(head.get(key, {}).get(TEXTS)) - Counter(base.get(key, {}).get(TEXTS))
        for record in entry.get(RETIRED, []):
            test, text, successor = record["test"], record["text"], record["successor"]
            if record in promoted or text not in base.get(test, {}).get(TEXTS, []):
                continue
            floor = floors.get(test, {TEXTS: []})
            if floor[TEXTS].count(text) <= head.get(test, {TEXTS: []})[TEXTS].count(text):
                errors.append(
                    f"The entry that retires {text} of {test} covers no changed assertion:"
                    " it still stands or another entry covers it."
                )
            elif not new[successor]:
                errors.append(
                    f"The entry that retires {text} of {test} names {successor},"
                    f" which is no new assertion of {key} left to take its place."
                )
            else:
                new[successor] -= 1
                heir = floors.setdefault(key, {"assertions": 0, "calls": 0, "cases": 1, TEXTS: []})
                _lift(floor, text, -1, origin[test][WITHIN])
                _lift(heir, successor, 1, head[key][WITHIN])
                if not floor[TEXTS] and test not in head:
                    heir["calls"] += floor["calls"]
                    heir["cases"] = max(heir["cases"], floor["cases"])
                    del floors[test]
    return floors, errors


def grade(base: dict[str, Entry], recorded: dict[str, Entry], head: dict[str, Entry]) -> list[str]:
    errors = [
        f"The locked test {key} is skipped, xfailed or returns early."
        for key, found in sorted(head.items())
        if found["disabled"]
    ]
    for key, floor in sorted(base.items()):
        found = head.get(key)
        if found is None:
            errors.append(f"The locked test {key} is deleted or renamed.")
        for field in FIELDS:
            if found is not None and found[field] < floor[field]:
                errors.append(f"The locked test {key} has {found[field]} {field}, the base locks {floor[field]}.")
            if key not in recorded or recorded[key][field] < floor[field]:
                errors.append(f"The head {MANIFEST} drops or lowers the locked {field} of {key}.")
        # A base manifest written before texts were pinned grades by counts only.
        if TEXTS in floor:
            if found is not None and Counter(floor[TEXTS]) - Counter(found[TEXTS]):
                errors.append(f"The locked test {key} changes or drops an assertion the base locks.")
            if key not in recorded or Counter(floor[TEXTS]) - Counter(recorded[key].get(TEXTS)):
                errors.append(f"The head {MANIFEST} drops or changes the locked assertion texts of {key}.")
    for key, entry in sorted(recorded.items()):
        found = head.get(key)
        if (
            found is None
            or any(entry[field] > found[field] for field in FIELDS)
            or Counter(entry.get(TEXTS)) - Counter(found[TEXTS])
        ):
            errors.append(
                f"The head {MANIFEST} records more than {key} measures; run python -m scripts.locked_tests --write."
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    parser.add_argument("--head", type=Path, default=Path.cwd())
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    if not (args.write or args.base):
        parser.error("grading needs --base")
    try:
        if args.write:
            write(args.head)
            return 0
        recorded = load(args.head)
        if recorded is None:
            raise GradeError(f"the head has no {MANIFEST}")
        base = load(Path(args.base))
        if base is None:
            # Only the pull request that introduces the manifest meets a base without one.
            print(f"::notice::The base has no {MANIFEST}; the head manifest locks itself.")
            base = recorded
        modules = named(base, recorded)
        head = measure(args.head, modules)
        configs = unlocking_configs(args.head, modules)
        floors, refused = retire(base, recorded, head, measure(Path(args.base), modules))
    except (GradeError, ValueError, OSError) as exc:
        print(f"::error::{exc}")
        return 1
    errors = grade(floors, recorded, head) + refused + configs
    print(f"{len(base)} locked tests on the base, {len(head)} measured on the head, {len(errors)} errors")
    for error in errors:
        print(f"::error::{error}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
