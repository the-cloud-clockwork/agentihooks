from __future__ import annotations

import argparse
import ast
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "hooks/mcp",
    "hooks/memory/server.py",
    "hooks/serena_router",
    "scripts/inbox/channel.py",
    "scripts/lifecycle/artifact_move.py",
)
PRIVATE = frozenset(
    {"_tool_manager", "_mcp_server", "_lowlevel_server", "_local_provider", "_resource_manager", "_prompt_manager"}
)
READERS = re.compile(r"(?:list_|read_).*|.*_(?:list|show|status|lookup|read)")
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _assignments(tree: ast.AST) -> dict[str, ast.expr]:
    values = dict[str, ast.expr]()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            values.update({target.id: node.value for target in node.targets if isinstance(target, ast.Name)})
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            values[node.target.id] = node.value
    return values


def _resolve(node: ast.expr, values: dict[str, ast.expr]) -> ast.expr:
    seen = set[str]()
    while isinstance(node, ast.Name) and node.id in values and node.id not in seen:
        seen.add(node.id)
        node = values[node.id]
    return node


def _keywords(call: ast.Call) -> dict[str, ast.expr]:
    return {item.arg: item.value for item in call.keywords if item.arg is not None}


def _tool_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "tool"


def _decorated(function: Function) -> Iterator[tuple[Function, dict[str, ast.expr]]]:
    for decorator in function.decorator_list:
        if isinstance(decorator, ast.Call) and _tool_call(decorator):
            yield function, _keywords(decorator)
        elif isinstance(decorator, ast.Attribute) and decorator.attr == "tool":
            yield function, {}


def _registered(tree: ast.AST) -> Iterator[tuple[Function, dict[str, ast.expr]]]:
    functions = {
        node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    values = _assignments(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from _decorated(node)
        elif isinstance(node, ast.Call):
            registration = node if _tool_call(node) else node.func
            if isinstance(registration, ast.Call) and _tool_call(registration):
                for argument in node.args:
                    if isinstance(argument, ast.Name) and argument.id in functions:
                        yield functions[argument.id], _keywords(registration)
    table = values.get("TOOLS")
    if isinstance(table, (ast.Tuple, ast.List, ast.Set)):
        for item in table.elts:
            if isinstance(item, ast.Name) and item.id in functions:
                yield functions[item.id], _table_options(tree, item, values)


def _table_calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for loop in ast.walk(tree):
        if not isinstance(loop, ast.For) or not isinstance(loop.target, ast.Name):
            continue
        if not isinstance(loop.iter, ast.Name) or loop.iter.id != "TOOLS":
            continue
        for node in ast.walk(loop):
            if not isinstance(node, ast.Call):
                continue
            registration = node if _tool_call(node) else node.func
            if isinstance(registration, ast.Call):
                for argument in node.args:
                    resolved = _resolve(argument, _assignments(loop))
                    if isinstance(resolved, ast.IfExp):
                        resolved = resolved.orelse
                    if isinstance(resolved, ast.Name) and resolved.id == loop.target.id:
                        yield loop.target.id, registration


def _reads_item(reads: ast.expr | None, variable: str, item: ast.Name, values: dict[str, ast.expr]) -> bool:
    if isinstance(reads, ast.Constant):
        return reads.value is True
    if not isinstance(reads, ast.Compare) or len(reads.ops) != 1 or not isinstance(reads.ops[0], ast.In):
        return False
    if not isinstance(reads.left, ast.Name) or reads.left.id != variable:
        return False
    choices = _resolve(reads.comparators[0], values)
    if isinstance(choices, ast.Call) and isinstance(choices.func, ast.Name) and choices.func.id in {"set", "frozenset"}:
        choices = choices.args[0] if choices.args else ast.Tuple(elts=[])
    return isinstance(choices, (ast.Tuple, ast.List, ast.Set)) and any(
        isinstance(choice, ast.Name) and choice.id == item.id for choice in choices.elts
    )


def _table_options(tree: ast.AST, item: ast.Name, values: dict[str, ast.expr]) -> dict[str, ast.expr]:
    for variable, call in _table_calls(tree):
        options = _keywords(call)
        if isinstance(call.func, ast.Name) and call.func.id == "tool":
            if _reads_item(options.get("reads"), variable, item, values):
                return {"annotations": ast.Dict(keys=[ast.Constant("readOnlyHint")], values=[ast.Constant(True)])}
        elif _tool_call(call):
            annotation = _resolve(options["annotations"], values) if "annotations" in options else None
            if isinstance(annotation, ast.Call):
                fields = _keywords(annotation)
                mark = fields.get("readOnlyHint", fields.get("read_only_hint"))
                if _reads_item(mark, variable, item, values):
                    return {"annotations": ast.Dict(keys=[ast.Constant("readOnlyHint")], values=[ast.Constant(True)])}
            if _read_only(options, values):
                return options
    return {}


def _read_only(options: dict[str, ast.expr], values: dict[str, ast.expr]) -> bool:
    hint = options.get("annotations")
    if hint is None:
        return False
    hint = _resolve(hint, values)
    if isinstance(hint, ast.Call):
        fields = _keywords(hint)
        mark = fields.get("readOnlyHint", fields.get("read_only_hint"))
        return isinstance(mark, ast.Constant) and mark.value is True
    if isinstance(hint, ast.Dict):
        return any(
            isinstance(key, ast.Constant)
            and key.value == "readOnlyHint"
            and isinstance(value, ast.Constant)
            and value.value is True
            for key, value in zip(hint.keys, hint.values, strict=True)
        )
    return False


def _tool_faults(function: Function, options: dict[str, ast.expr], values: dict[str, ast.expr]) -> Iterator[str]:
    if not isinstance(function, ast.AsyncFunctionDef):
        yield f"{function.name} must be async def"
    description = options.get("description")
    text = description.value if isinstance(description, ast.Constant) and isinstance(description.value, str) else None
    paragraphs = [(text or "").split("\n\n", 1)[0], (ast.get_docstring(function) or "").split("\n\n", 1)[0]]
    if any(len(paragraph) > 1024 for paragraph in paragraphs):
        yield f"{function.name} docstring first paragraph exceeds 1024 characters"
    named = options.get("name")
    name = named.value if isinstance(named, ast.Constant) and isinstance(named.value, str) else function.name
    if READERS.fullmatch(name) and not _read_only(options, values):
        yield f"{name} requires readOnlyHint=True"


def _source_rules(tree: ast.AST) -> Iterator[str]:
    constructors = {"FastMCP"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "fastmcp":
            constructors.update(alias.asname or alias.name for alias in node.names if alias.name == "FastMCP")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in PRIVATE:
            yield f"private attribute {node.attr}"
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("mcp.server.fastmcp"):
            yield "imports mcp.server.fastmcp"
        if isinstance(node, ast.Import) and any(alias.name.startswith("mcp.server.fastmcp") for alias in node.names):
            yield "imports mcp.server.fastmcp"
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name in constructors:
                options = _keywords(node)
                for key, expected in (("on_duplicate", "error"), ("mask_error_details", True)):
                    value = options.get(key)
                    if (
                        not isinstance(value, ast.Constant)
                        or type(value.value) is not type(expected)
                        or value.value != expected
                    ):
                        yield f"FastMCP requires {key}={expected!r}"


def source_faults(name: str, text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        return [f"{name}:{error.lineno}: invalid Python: {error.msg}"]
    found = list(_source_rules(tree))
    values = _assignments(tree)
    for function, options in _registered(tree):
        found.extend(_tool_faults(function, options, values))
    return [f"{name}: {fault}" for fault in dict.fromkeys(found)]


def instruction_faults(name: str, text: str) -> list[str]:
    found = list[str]()
    if len(text) > 2000:
        found.append(f"{name}: instructions exceed 2000 characters")
    opening = text.split("\n\n", 1)[0].rstrip()
    if len(opening) > 512 or not opening.endswith((".", "!", "?")):
        found.append(f"{name}: opening must end at a sentence boundary within 512 characters")
    return found


def faults(root: Path) -> list[str]:
    found = list[str]()
    targets = [root / source for source in SOURCES]
    service_root = root.is_dir() and not any(target.exists() for target in targets)
    if service_root:
        targets = [root]
    for target in targets:
        paths = [target] if target.is_file() else sorted(target.rglob("*.py"))
        for path in paths:
            if service_root and any(part in {"tests", "image_tests"} for part in path.relative_to(root).parts[:-1]):
                continue
            found.extend(source_faults(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")))
        folder = target if target.is_dir() else target.parent
        for path in sorted(folder.rglob("_instructions.md")) if folder.is_dir() else []:
            if service_root and any(part in {"tests", "image_tests"} for part in path.relative_to(root).parts[:-1]):
                continue
            found.extend(instruction_faults(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")))
    sidecar = root / "profiles/package/doctrine.yaml"
    if sidecar.is_file():
        import yaml

        instructions = yaml.safe_load(sidecar.read_text(encoding="utf-8")).get("instructions", "")
        found.extend(instruction_faults("package doctrine instructions", instructions))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    found = faults(args.root)
    for fault in found:
        print(fault)
    print(f"FastMCP AST lint: {len(found)} findings")
    return int(bool(found))


if __name__ == "__main__":
    raise SystemExit(main())
