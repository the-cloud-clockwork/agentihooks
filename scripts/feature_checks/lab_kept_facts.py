"""Live check that the CI lab's walk over every module never uses the kept facts of a file for another text or another
package, and parses no unchanged file again, asked of the installed walk over a made up tree."""

import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

CHANGED = "scripts/use.py"
TEXT = "from scripts import two\n"
FILES = {
    CHANGED: "from scripts import one\n",
    "scripts/one.py": "value = 1\n",
    "scripts/two.py": "value = 2\n",
    **{f"scripts/{side}/use.py": "from . import near\n" for side in ("left", "right")},
    **{f"scripts/{side}/near.py": f"value = '{side}'\n" for side in ("left", "right")},
    "scripts/listed.py": "import os\n\nNAMES = os.listdir('lacking')\n",
    "scripts/scanned.py": "import os\n\nNAMES = list(os.scandir('absent'))\n",
}


def _walk(root: Path, folder: Path | None) -> dict[str, tuple[str, set[str], set[str]]]:
    """Walk every module and return the hash of each file, the files it reaches and those its scans find, with the facts
    kept in folder."""
    from scripts.ci_lab.module_walk import KeptInputs

    modules = {path.removesuffix(".py").replace("/", "."): path for path in FILES}
    inputs = KeptInputs(root, modules, {path: {path} for path in FILES}, {}, folder=folder)
    closure = inputs.every_module()
    return {path: (*inputs.records[False][path][:2], inputs.discovered[path]) for path in closure}


def changed_file_read_again() -> bool:
    """Whether a walk after one file changed parses that file alone, matches two scans that find the same files once and
    finds what a walk that keeps nothing finds."""
    from scripts.ci_mutation import stats_cache

    parsed: list[str] = []
    parse = stats_cache.parsed_source

    def noted(text: str, package: tuple[str, ...]) -> tuple[list[ast.AST], set[str]]:
        """Parse a file and note its text."""
        parsed.append(text)
        return parse(text, package)

    with (
        TemporaryDirectory() as name,
        patch.object(stats_cache, "parsed_source", noted),
        patch.object(stats_cache, "matched", wraps=stats_cache.matched) as matched,
    ):
        root, folder = Path(name) / "tree", Path(name) / "cache"
        folder.mkdir()
        for path, text in FILES.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        first = _walk(root, folder) == _walk(root, None)
        (root / CHANGED).write_text(TEXT)
        parsed.clear()
        matched.reset_mock()
        second = _walk(root, folder)
        again, matches = list(parsed), matched.call_count
        return first and again == [TEXT] and matches == 1 and second == _walk(root, None)
