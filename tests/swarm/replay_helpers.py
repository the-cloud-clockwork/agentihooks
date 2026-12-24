"""Give the base tree the test helpers a head tick scenario loads and the base lacks, with the modules those load."""

import ast
import re
import shutil
import sys
from pathlib import Path

SCENARIOS = "tests/swarm/tick_scenarios"
MODULE = re.compile(r"tests(\.\w+)+")


def loaded(head: Path, source: Path) -> set[Path]:
    """Test files of the head that one file loads by an import or names in a string, as import_module takes it."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    files: set[Path] = set()
    for name in names:
        if MODULE.fullmatch(name):
            path = Path(*name.split("."))
            files.update((path.with_suffix(".py"), path.parent.with_suffix(".py")))
            files.update(parent / "__init__.py" for parent in (path, *path.parents[:-2]))
    return {path for path in files if (head / path).is_file()}


def bring(head: Path, base: Path) -> list[Path]:
    """Copy every helper the base lacks; a module such a helper loads replaces the copy the base holds."""
    scenarios = sorted((head / SCENARIOS).rglob("*.py"))
    waiting = [path for source in scenarios for path in loaded(head, source) if not (base / path).exists()]
    brought: set[Path] = set()
    while waiting:
        path = waiting.pop()
        if path in brought:
            continue
        brought.add(path)
        (base / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(head / path, base / path)
        waiting.extend(loaded(head, head / path))
    return sorted(brought)


if __name__ == "__main__":
    for helper in bring(Path(sys.argv[1]), Path(sys.argv[2])):
        print(f"The base replays with the head's {helper}")
