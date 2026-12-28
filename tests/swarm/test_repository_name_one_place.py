"""The repository's name comes from its one lookup: no module in scripts falls back from it to the checkout folder.

GIT_FOLDERS holds the one function that keeps the folder for git to read in: the hub's continuation of a swarm that
stores no origin, where the folder becomes no name.
"""

import ast
from collections.abc import Collection, Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LOOKUPS = {"repository", "named_repository", "_github_repo", "origin", "origin_key", "repo_origin"}
FOLDERS = {"folder", "checkout", "repo_dir", "repo_root"}
PARTS = {"name", "stem", "parts"}
WRAPPERS = {"str", "Path", "PurePath", "basename", "fspath", "cast"}
GIT_FOLDERS = {"scripts/hub/admission.py::_continuation"}
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _names(node: ast.AST) -> set[str]:
    """Every name and attribute the expression reads."""
    return {
        found.attr if isinstance(found, ast.Attribute) else found.id
        for found in ast.walk(node)
        if isinstance(found, ast.Attribute | ast.Name)
    }


def _looked_up(node: ast.AST, kept: Collection[str] = ()) -> bool:
    """Whether the expression calls a lookup, reads the stored origin or reads a name kept from one."""
    return any(
        (isinstance(found, ast.Call) and ast.unparse(found.func).rpartition(".")[2] in LOOKUPS)
        or (isinstance(found, ast.Attribute) and found.attr == "repo_origin")
        or (isinstance(found, ast.Name) and found.id in kept)
        for found in ast.walk(node)
    )


def _folder(node: ast.AST) -> bool:
    """Whether the expression is a checkout folder or its name, whatever call, index or text it is wrapped in."""
    if isinstance(node, ast.Call):
        called = node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
        if called in WRAPPERS:
            return bool(node.args) and _folder(node.args[-1])
        return isinstance(node.func, ast.Attribute) and _folder(node.func.value)
    if isinstance(node, ast.Attribute):
        return node.attr == "repo" or (node.attr in PARTS and _folder(node.value))
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.FormattedValue) and _folder(part.value) for part in node.values)
    if isinstance(node, ast.Subscript):
        return _folder(node.value)
    return isinstance(node, ast.Name) and node.id in FOLDERS


def _assigned(function: Function) -> Iterator[tuple[str, ast.expr]]:
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            yield from ((ast.unparse(target), node.value) for target in node.targets)


def _choices(function: Function) -> Iterator[list[ast.expr]]:
    """The expressions that can each become one value of the function: the sides of an or, of a conditional that does
    not ask whether the folder is a path, of every assignment to one name, and of its returns."""
    kept: dict[str, list[ast.expr]] = {}
    for target, value in _assigned(function):
        kept.setdefault(target, []).append(value)
    for node in ast.walk(function):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            yield node.values
        elif isinstance(node, ast.IfExp) and "is_absolute" not in _names(node.test):
            yield [node.body, node.orelse]
        elif isinstance(node, ast.Return) and node.value is not None:
            kept.setdefault("return", []).append(node.value)
    yield from kept.values()


def _falls_back(function: Function) -> bool:
    """Whether one value of the function is a looked up name on one path and the checkout folder on another."""
    kept = {target for target, value in _assigned(function) if _looked_up(value)}
    return any(
        any(_looked_up(side, kept) for side in sides) and any(map(_folder, sides)) for sides in _choices(function)
    )


def copies(root: Path) -> list[str]:
    """Each function under root/scripts that takes the checkout folder where the repository's name is not found."""
    found: set[str] = set()
    for path in sorted((root / "scripts").rglob("*.py")):
        source = path.read_text()
        if not any(name in source for name in LOOKUPS):
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, Function) and _falls_back(node):
                found.add(f"{path.relative_to(root).as_posix()}::{node.name}")
    return sorted(found - GIT_FOLDERS)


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
        "return release_wait.repository(config) or config.repo.split('/')[-1]",
        "return release_wait.repository(config) or f'{Path(config.repo).stem}'",
        "return origin(folder) or folder",
        "return origin(folder) or folder.name",
        "return config.repo_origin if config.repo_origin else str(config.repo)",
        "name = release_wait.repository(config)\n    return name or config.repo",
        "name = release_wait.repository(config)\n    if not name:\n        name = config.repo\n    return name",
        "try:\n        return release_wait.named_repository(config)\n    except ValueError:\n        return config.repo",
    ],
    ids=[
        "or",
        "cast",
        "folder-name",
        "split-path",
        "text",
        "bare-folder",
        "path-name",
        "conditional",
        "kept-then-or",
        "assigned-later",
        "caught",
    ],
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
