"""The repository's name comes from its one lookup: no module in scripts falls back from it to the checkout folder.

PATHS holds the one function that hands git a folder to read in, not a name.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LOOKUPS = {"repository", "named_repository", "origin", "origin_key", "repo_origin"}
WRAPPERS = {"str", "Path", "PurePath", "basename", "fspath", "cast"}
PATHS = {"scripts/hub/admission.py::_continuation"}
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _names(node: ast.AST) -> set[str]:
    """Every name and attribute the expression reads."""
    return {
        found.attr if isinstance(found, ast.Attribute) else found.id
        for found in ast.walk(node)
        if isinstance(found, ast.Attribute | ast.Name)
    }


def _looked_up(node: ast.AST) -> bool:
    return bool(_names(node) & LOOKUPS)


def _folder(node: ast.AST) -> bool:
    """Whether the expression is a checkout folder or its name, whatever call or method it is wrapped in."""
    if isinstance(node, ast.Call):
        called = node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
        if called in WRAPPERS:
            return bool(node.args) and _folder(node.args[-1])
        return isinstance(node.func, ast.Attribute) and _folder(node.func.value)
    if isinstance(node, ast.Attribute):
        return node.attr == "repo" or node.attr == "name" and (isinstance(node.value, ast.Name) or _folder(node.value))
    return False


def _choices(function: Function) -> Iterator[list[ast.expr]]:
    """The expressions that can each become one value of the function: the sides of an or, of a conditional that does
    not ask whether the folder is a path, of every assignment to one name, and of its returns."""
    kept: dict[str, list[ast.expr]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            yield node.values
        elif isinstance(node, ast.IfExp) and "is_absolute" not in _names(node.test):
            yield [node.body, node.orelse]
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                kept.setdefault(ast.unparse(target), []).append(node.value)
        elif isinstance(node, ast.Return) and node.value is not None:
            kept.setdefault("return", []).append(node.value)
    yield from kept.values()


def copies(root: Path) -> list[str]:
    """Each function under root/scripts that takes the checkout folder where the repository's name is not found."""
    found: set[str] = set()
    for path in sorted((root / "scripts").rglob("*.py")):
        source = path.read_text()
        if not any(name in source for name in LOOKUPS):
            continue
        for function in ast.walk(ast.parse(source)):
            if isinstance(function, Function) and any(
                any(map(_looked_up, sides)) and any(map(_folder, sides)) for sides in _choices(function)
            ):
                found.add(f"{path.relative_to(root).as_posix()}::{function.name}")
    return sorted(found - PATHS)


@pytest.mark.feature("repository-name-one-place")
def test_no_module_falls_back_from_the_repository_name_to_the_checkout_folder() -> None:
    assert copies(REPO) == []


@pytest.mark.feature("repository-name-one-place")
@pytest.mark.parametrize(
    "body",
    [
        "return release_wait.repository(config) or config.repo",
        "return cast(Any, release_wait).repository(config) or config.repo",
        "return release_wait.repository(config) or Path(config.repo).name",
        "return origin(folder) or folder.name",
        "return config.repo_origin if config.repo_origin else str(config.repo)",
        "name = release_wait.repository(config)\n    if not name:\n        name = config.repo\n    return name",
        "try:\n        return release_wait.named_repository(config)\n    except ValueError:\n        return config.repo",
    ],
    ids=["or", "cast", "folder-name", "path-name", "conditional", "assigned-later", "caught"],
)
def test_a_planted_copy_is_named(tmp_path: Path, body: str) -> None:
    planted = tmp_path / "scripts" / "swarm" / "planted.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(f"def where(config, folder):\n    {body}\n")
    assert copies(tmp_path) == ["scripts/swarm/planted.py::where"]


@pytest.mark.feature("repository-name-one-place")
@pytest.mark.parametrize(
    "body",
    [
        "return release_wait.named_repository(config)",
        "return config.repo_origin or origin(Path(config.repo))",
        "return origin(Path(config.repo)) if Path(config.repo).is_absolute() else config.repo",
        "return Path(config.repo).name",
    ],
    ids=["the-helper", "a-lookup-of-the-folder", "a-name-that-is-no-path", "a-folder-label"],
)
def test_a_lookup_or_a_folder_label_alone_is_no_copy(tmp_path: Path, body: str) -> None:
    kept = tmp_path / "scripts" / "kept.py"
    kept.parent.mkdir()
    kept.write_text(f"def where(config):\n    {body}\n")
    assert copies(tmp_path) == []
