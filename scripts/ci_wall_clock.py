import argparse
import ast
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
CLOCKS = {"time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns"}
PROCESSOR_CLOCKS = {"process_time", "process_time_ns"}
KNOWN_PROCESSOR_BOUNDS = {
    ("tests/gates/test_first_read_long_lines.py", "test_a_long_line_of_spaces_is_refused_as_a_profile_check_at_once"),
    (
        "tests/gates/test_first_read_long_lines.py",
        "test_a_long_program_of_spaces_is_no_sole_call_and_is_judged_at_once",
    ),
    ("tests/ci_metrics/test_landed.py", "test_a_long_name_without_a_mail_sign_is_read_quickly"),
    ("tests/test_docs_sanity.py", "test_a_long_word_without_a_secret_word_or_an_address_is_read_at_once"),
    ("tests/swarm_ledger/test_focus_release_cost.py", "test_large_ledger_clears_one_named_locked_focus_within_budget"),
}
BOUNDS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef
ModuleIndex = tuple[list[ast.ImportFrom], dict[str, FunctionNode], dict[str, str], dict[str, FunctionNode]]
ModuleCache = dict[Path, tuple[list[ast.ImportFrom], dict[str, FunctionNode], dict[str, str]]]


def qualified(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{qualified(node.value)}.{node.attr}"
    return ""


def statements(node: ast.AST) -> Iterator[ast.AST]:
    pending = [*ast.iter_child_nodes(node)][::-1]
    while pending:
        child = pending.pop()
        if not isinstance(child, (*FUNCTIONS, ast.ClassDef)):
            yield child
            pending.extend([*ast.iter_child_nodes(child)][::-1])


def aliases_for(tree: ast.Module, nodes: list[ast.AST]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            aliases.update((name.asname or name.name, name.name) for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            aliases.update((name.asname or name.name, f"{node.module}.{name.name}") for name in node.names)
    for node in tree.body:
        if isinstance(node, ast.Assign) and (value := qualified(node.value)):
            aliases.update((target.id, value) for target in node.targets if isinstance(target, ast.Name))
    return aliases


def bindings_for(function: ast.AST) -> dict[str, list[ast.expr]]:
    bindings: dict[str, list[ast.expr]] = {}
    for node in ast.walk(function):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and node.value is not None:
                    bindings.setdefault(target.id, []).append(node.value)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for index, item in enumerate(target.elts):
                        if isinstance(item, ast.Name):
                            bindings.setdefault(item.id, []).append(
                                ast.Subscript(value=cast("ast.expr", node.value), slice=ast.Constant(index))
                            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
            and node.args
        ):
            bindings.setdefault(qualified(node.func.value), []).append(node.args[0])
        if isinstance(node, ast.comprehension):
            for target in ast.walk(node.target):
                if isinstance(target, ast.Name):
                    bindings.setdefault(target.id, []).append(node.iter)
    return bindings


def combined(values: Iterable[int]) -> int:
    result = 0
    for value in values:
        result |= value
    return result


def clock_value(name: str) -> int:
    if any(name.endswith(f"time.{clock}") for clock in CLOCKS):
        return 1
    if any(name.endswith(f"time.{clock}") for clock in PROCESSOR_CLOCKS):
        return 4
    return 0


def arithmetic(node: ast.BinOp, left: int, right: int) -> int:
    result = left | right
    if isinstance(node.op, ast.Sub):
        if left & 3 == right & 3 == 1:
            result = (result & ~1) | 2
        if left & 12 == right & 12 == 4:
            result = (result & ~4) | 8
    if isinstance(node.op, ast.Div) and left & 12 and right & 12:
        result &= ~12
    return result


def numeric(node: ast.AST) -> int:
    return 16 if isinstance(node, ast.Constant) and type(node.value) in (int, float) else 0


def fixed_processor(values: list[int]) -> bool:
    return any(value & 12 for value in values) and any(value & 16 and not value & 12 for value in values)


class Timing:
    def __init__(
        self,
        functions: dict[str, FunctionNode],
        helpers: dict[str, tuple[FunctionNode, dict[str, str]]],
        aliases: dict[str, str],
    ) -> None:
        self.functions = dict(functions)
        self.functions.update((name, node) for name, (node, _) in helpers.items())
        self.aliases = aliases
        self.helper_aliases: dict[ast.AST, dict[str, str]] = {node: aliases for node, aliases in helpers.values()}
        self.bindings: dict[ast.AST, dict[str, list[ast.expr]]] = {}

    def bindings_for(self, function: ast.AST) -> dict[str, list[ast.expr]]:
        if function not in self.bindings:
            bindings = bindings_for(function)
            contexts = [
                call.args[1]
                for call in ast.walk(function)
                if isinstance(call, ast.Call) and qualified(call.func).endswith("run_graph") and len(call.args) > 1
            ]
            for call in ast.walk(function):
                if isinstance(call, ast.Call) and (helper := self.functions.get(qualified(call.func))):
                    arguments = dict(zip((arg.arg for arg in helper.args.args), call.args))
                    arguments.update((keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg)
                    for name, argument in arguments.items():
                        for value in bindings_for(helper).get(name, []):
                            if qualified(value).endswith(".deadline.remaining") and contexts:
                                bindings.setdefault(qualified(argument), []).extend(
                                    ast.Attribute(value=ast.Attribute(value=ctx, attr="deadline"), attr="remaining")
                                    for ctx in contexts
                                )
                            else:
                                bindings.setdefault(qualified(argument), []).append(value)
            self.bindings[function] = bindings
        return self.bindings[function]

    def arguments(
        self, call: ast.Call, helper: FunctionNode, caller: ast.AST, seen: frozenset[tuple[Any, ...]]
    ) -> frozenset[tuple[Any, ...]]:
        positional = [*helper.args.posonlyargs, *helper.args.args]
        arguments = {parameter.arg: value for parameter, value in zip(positional, call.args)}
        arguments.update((keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg)
        return frozenset((helper, name, self.value(value, caller, seen)) for name, value in arguments.items())

    def uses_pool(self, function: ast.AST) -> bool:
        aliases = self.helper_aliases.get(function, self.aliases)
        for node in ast.walk(function):
            if isinstance(node, ast.Call):
                first, _, rest = qualified(node.func).partition(".")
                name = aliases.get(first, first) + (f".{rest}" if rest else "")
                if name.endswith("pool.running"):
                    return True
        return False

    def context_clock(
        self, node: ast.AST, function: ast.AST, seen: frozenset[ast.AST] = frozenset()
    ) -> ast.expr | None:
        if node in seen:
            return None
        seen = seen | {node}
        if isinstance(node, ast.Name):
            values = self.bindings_for(function).get(node.id, [])
            clocks = [self.context_clock(value, function, seen) for value in values]
            first = clocks[0] if clocks else None
            return (
                first
                if first is not None
                and all(clock is not None and ast.dump(clock) == ast.dump(first) for clock in clocks)
                else None
            )
        if isinstance(node, ast.Call):
            name = qualified(node.func)
            if name.endswith("Context"):
                deadline = next((kw.value for kw in node.keywords if kw.arg == "deadline"), None)
                if deadline is None and len(node.args) > 1:
                    deadline = node.args[1]
                return self.context_clock(deadline, function, seen) if deadline is not None else None
            if name.endswith(("Deadline", "Deadline.after")):
                clock = next((kw.value for kw in node.keywords if kw.arg == "clock"), None)
                return node.args[1] if clock is None and name.endswith("Deadline") and len(node.args) > 1 else clock
        return None

    def injected(self, context: ast.AST, function: ast.AST) -> bool:
        clock = self.context_clock(context, function)
        if (
            clock is None
            or self.value(clock, function) & 15
            or self.value(ast.Call(func=clock, args=[], keywords=[]), function) & 15
        ):
            return False
        return not self.uses_pool(function) or any(
            ast.dump(node.value) == ast.dump(clock)
            for node in ast.walk(function)
            if isinstance(node, ast.Assign)
            and any(qualified(target).endswith(".critical.clock") for target in node.targets)
        )

    def value(self, node: ast.AST, function: ast.AST, seen: frozenset[tuple[Any, ...]] = frozenset()) -> int:
        key = (node, function)
        if key in seen:
            return 0
        seen = seen | {key}
        if isinstance(node, ast.Name):
            arguments = [
                item[2]
                for item in seen
                if len(item) == 3 and item[0] is function and item[1] == node.id and isinstance(item[2], int)
            ]
            if arguments:
                return combined(arguments)
            return combined(self.value(value, function, seen) for value in self.bindings_for(function).get(node.id, []))
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and qualified(node).endswith(".deadline.remaining")
        ):
            return 0 if self.injected(node.value.value, function) else 2
        if isinstance(node, ast.BinOp):
            return arithmetic(node, self.value(node.left, function, seen), self.value(node.right, function, seen))
        if isinstance(node, ast.Call):
            name = qualified(node.func)
            first, _, rest = name.partition(".")
            aliases = self.helper_aliases.get(function, self.aliases)
            name = aliases.get(first, first) + (f".{rest}" if rest else "")
            if measured := clock_value(name):
                return measured
            if qualified(node.func) in self.bindings_for(function):
                binding = (function, qualified(node.func), "call")
                if binding in seen:
                    return 0
                seen = seen | {binding}
                return combined(
                    self.value(ast.Call(func=value, args=[], keywords=[]), function, seen)
                    for value in self.bindings_for(function)[qualified(node.func)]
                    if not isinstance(value, ast.Call)
                )
            helper = self.functions.get(qualified(node.func))
            if helper is not None:
                seen = seen | self.arguments(node, helper, function, seen)
                return combined(
                    self.value(cast("ast.AST", item.value), helper, seen)
                    for item in statements(helper)
                    if isinstance(item, ast.Return)
                )
            return combined(self.value(arg, function, seen) for arg in node.args)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            return self.indexed(node.value, node.slice.value, function, seen)
        return numeric(node) | combined(self.value(child, function, seen) for child in ast.iter_child_nodes(node))

    def indexed(self, node: ast.AST, index: object, function: ast.AST, seen: frozenset[tuple[Any, ...]]) -> int:
        key = (node, function, index)
        if key in seen:
            return 0
        seen = seen | {key}
        if isinstance(node, ast.Name):
            return combined(
                self.indexed(value, index, function, seen) for value in self.bindings_for(function).get(node.id, [])
            )
        if isinstance(node, ast.Call) and (helper := self.functions.get(qualified(node.func))):
            seen = seen | self.arguments(node, helper, function, seen)
            return combined(
                self.indexed(cast("ast.AST", item.value), index, helper, seen)
                for item in statements(helper)
                if isinstance(item, ast.Return)
            )
        if (
            isinstance(node, (ast.Tuple, ast.List))
            and isinstance(index, int)
            and -len(node.elts) <= index < len(node.elts)
        ):
            return self.value(node.elts[index], function, seen)
        return self.value(node, function, seen)

    def comparisons(self, node: ast.AST, function: ast.AST) -> Iterator[list[int]]:
        if isinstance(node, ast.Call) and qualified(node.func).rsplit(".", 1)[-1] in {
            "assertLess",
            "assertLessEqual",
            "assertGreater",
            "assertGreaterEqual",
        }:
            yield [self.value(arg, function) for arg in node.args]
        if isinstance(node, ast.Assert):
            for compare in ast.walk(node.test):
                if isinstance(compare, ast.Compare) and any(isinstance(op, BOUNDS) for op in compare.ops):
                    values = [self.value(value, function) for value in [compare.left, *compare.comparators]]
                    yield from (values[index : index + 2] for index in range(len(values) - 1))

    def bounds(self, function: ast.AST) -> list[tuple[int, bool]]:
        result: list[tuple[int, bool]] = []
        for node in statements(function):
            if not isinstance(node, (ast.Assert, ast.Call)):
                continue
            groups = list(self.comparisons(node, function))
            if any(value & 2 for group in groups for value in group):
                result.append((node.lineno, False))
            if any(fixed_processor(group[:2] if isinstance(node, ast.Call) else group) for group in groups):
                result.append((node.lineno, True))
        return result


def marked(nodes: Iterable[ast.AST]) -> bool:
    return any(
        qualified(node.func if isinstance(node, ast.Call) else node).endswith("mark.wall_clock") for node in nodes
    )


def indexed(tree: ast.Module) -> ModuleIndex:
    nodes = list(ast.walk(tree))
    imports = [node for node in nodes if isinstance(node, ast.ImportFrom) and str(node.module).startswith("tests.")]
    functions = {item.name: item for item in tree.body if isinstance(item, FUNCTIONS)}
    every = {node.name: node for node in nodes if isinstance(node, FUNCTIONS)}
    return imports, functions, aliases_for(tree, nodes), every


def helper_module(
    path: Path, modules: ModuleCache
) -> tuple[list[ast.ImportFrom], dict[str, FunctionNode], dict[str, str]]:
    if path not in modules:
        modules[path] = indexed(ast.parse(path.read_text(), filename=str(path)))[:3]
    return modules[path]


def imported_helpers(
    imports: list[ast.ImportFrom], root: Path, modules: ModuleCache, seen: frozenset[Path] = frozenset()
) -> dict[str, tuple[FunctionNode, dict[str, str]]]:
    helpers: dict[str, tuple[FunctionNode, dict[str, str]]] = {}
    for node in imports:
        path = root / (cast("str", node.module).replace(".", "/") + ".py")
        if path in seen or not path.is_file():
            continue
        nested, functions, aliases = helper_module(path, modules)
        helpers.update(imported_helpers(nested, root, modules, seen | {path}))
        helpers.update(
            (name.asname or name.name, (functions[name.name], aliases)) for name in node.names if name.name in functions
        )
    return helpers


def discover(tree: ast.Module, root: Path, modules: ModuleCache) -> list[tuple[str, int, bool, bool]]:
    imports, _, aliases, every = indexed(tree)
    timing = Timing(every, imported_helpers(imports, root, modules), aliases)

    def walk(
        scope: ast.Module | ast.ClassDef | FunctionNode, prefix: str = "", inherited: bool = False
    ) -> Iterator[tuple[str, int, bool, bool]]:
        assignments = [node for node in scope.body if isinstance(node, ast.Assign)]
        inherited = inherited or marked(
            [
                item
                for node in assignments
                if any(qualified(target) == "pytestmark" for target in node.targets)
                for item in ast.walk(node.value)
            ]
        )
        for node in scope.body:
            if isinstance(node, ast.ClassDef):
                yield from walk(node, f"{prefix}{node.name}.", inherited or marked(node.decorator_list))
            elif isinstance(node, FUNCTIONS) and node.name.startswith("test_"):
                for line, processor in timing.bounds(node):
                    yield f"{prefix}{node.name}", line, inherited or marked(node.decorator_list), processor

    return list(walk(tree))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--files", nargs="+")
    args = parser.parse_args(argv)
    named = cast("list[str] | None", args.files)
    files = [args.root / name for name in named] if named else sorted((args.root / "tests").rglob("*.py"))
    problems, count, modules = cast("list[str]", []), 0, cast("ModuleCache", {})
    if not files:
        problems.append("No Python test files found")
    for path in files:
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeError) as error:
            problems.append(f"{path.relative_to(args.root)}: cannot parse: {error}")
            continue
        for name, line, has_marker, processor in discover(tree, args.root, modules):
            count += 1
            relative = path.relative_to(args.root).as_posix()
            if processor:
                if (relative, name) not in KNOWN_PROCESSOR_BOUNDS:
                    problems.append(
                        f"{relative}:{line}: {name} asserts fixed processor time; measure growth between two sizes instead"
                    )
            elif not has_marker:
                problems.append(f"{relative}:{line}: {name} requires pytest.mark.wall_clock")
    print(f"Wall clock markers: {len(files)} files, {count} elapsed bounds, {len(problems)} problems")
    for problem in problems:
        print(f"::error::{problem}")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
