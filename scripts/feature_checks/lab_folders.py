"""Reads the bucket folders a module's source names, and the live check that a folder new to the lab is named."""

import ast
import re

from scripts.ci_lab import folders, objects

STORE_MODULE = "scripts.ci_lab.objects"
SINKS = frozenset({"write_once", "upload_url"})
LITERAL = re.compile(r"lab/[a-z][a-z-]*/")
PLANT = f'from {STORE_MODULE} import ROOT\nNEW = f"{{ROOT}}planted/{{run}}.json"'


def _roots(tree: ast.Module) -> set[str]:
    """The names a module gives the root of the lab's objects."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == STORE_MODULE:
            found |= {name.asname or name.name for name in node.names if name.name == "ROOT"}
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == objects.ROOT:
            found |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    return found


def _text(node: ast.expr, roots: set[str]) -> str:
    """The text an expression builds, with <its source> for a part only a run knows."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(part, roots) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        return _text(node.value, roots)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left, roots) + _text(node.right, roots)
    source = ast.unparse(node)
    if source in {*roots, "objects.ROOT", f"{STORE_MODULE}.ROOT"}:
        return objects.ROOT
    return f"<{source.replace('/', '.')}>"


def folder(path: str) -> str:
    """The folder of a path: two levels under the lab's root, the first level elsewhere."""
    depth = 2 if path.startswith(objects.ROOT) else 1
    return "".join(f"{part}/" for part in path.split("/")[:depth])


def used(source: str) -> set[str]:
    """Every bucket folder a module names: paths built on the lab's root, literal lab paths and what it writes to."""
    tree = ast.parse(source)
    roots = _roots(tree)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr | ast.BinOp):
            text = _text(node, roots)
            if text.startswith(objects.ROOT) and text != objects.ROOT:
                found.add(folder(text))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and LITERAL.match(node.value):
            found.add(folder(node.value))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SINKS:
            text = _text(node.args[0], roots) if node.args else ""
            if "/" in text and not text.startswith("<"):
                found.add(folder(text))
    return found


def named() -> bool:
    """Whether a planted writer's folder is seen, and of two made up rules only the one for it expires no folder."""
    kept = folders.FOLDERS[0]
    rules = [{"Filter": {"Prefix": prefix}} for prefix in (kept, *used(PLANT))]
    return [names for _, names in folders.matched(rules)] == [(kept,), ()]
