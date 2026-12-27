"""Live check that the installed mutation statistics collect again, after a file was added to a folder, only the test
file that was seen to list the folder, played over a made up repository."""

import subprocess
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

FOLDER = "scripts/checks/"
RAN = ("scripts/register.py", f"{FOLDER}one.py")
READS = {"tests/test_asks.py": list[str](), "tests/test_lists.py": [FOLDER]}
FILES = {
    f"{FOLDER}__init__.py": "",
    f"{FOLDER}one.py": "value = 1\n",
    "scripts/register.py": "from pkgutil import iter_modules\n\nfrom scripts import checks\n\n\n"
    "def names():\n    return list(iter_modules(checks.__path__))\n",
    **dict.fromkeys(READS, "from scripts import register\n"),
}


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    subprocess.run(["git", "-C", str(root), "add", "--", *files], check=True, timeout=60)


def holds() -> bool:
    """Whether an added file collects the lister alone again and a changed file every test file that ran it."""
    cache: Any = import_module("scripts.ci_mutation.stats_cache")
    collected: list[str] = []

    def collect(chosen: list[str]) -> list[dict[str, Any]]:
        collected.extend(chosen)
        nodes = {f"{path}::test_it": path for path in chosen}
        return [
            {
                "status": 0,
                "tests": {"scripts.checks.one.x_value": list(nodes)},
                "durations": dict.fromkeys(nodes, 1),
                "cpu": 1,
                "dependencies": {node: [path, *RAN] for node, path in nodes.items()},
                "reads": {node: READS[path] for node, path in nodes.items()},
            }
        ]

    with TemporaryDirectory() as name:
        root = Path(name) / "tree"
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
        again: list[list[str]] = []
        for files in (FILES, {f"{FOLDER}two.py": "value = 2\n"}, {f"{FOLDER}one.py": "value = 3\n"}):
            _write(root, files)
            collected.clear()
            cache.collect_cached_stats(root, Path(name) / "cache", {}, list(READS), [], collect)
            again.append(list(collected))
    return again == [list(READS), ["tests/test_lists.py"], list(READS)]
