"""List the production CI helpers kept under tests.

Each is a tests module that a workflow, action or CI script runs with python -m.
"""

import re
import sys
from pathlib import Path

RUN = re.compile(r"\bpython[\d.]*[\"']?(?:\s+-[A-Za-z]+)*\s+-m\s+(tests(?:\.\w+)+)")
RUNNERS = {".yml", ".yaml", ".sh"}


def helper_file(root: Path, module: str) -> str | None:
    relative = Path(*module.split("."))
    for candidate in (relative.with_suffix(".py"), relative / "__main__.py"):
        if (root / candidate).is_file():
            return candidate.as_posix()
    return None


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return name.startswith("test_") or name == "conftest.py"


def helpers(root: Path) -> list[str]:
    folder = root / ".github"
    runners = (
        [path for path in folder.rglob("*") if path.suffix in RUNNERS and path.is_file()] if folder.is_dir() else []
    )
    modules = {module for runner in runners for module in RUN.findall(runner.read_text(errors="replace"))}
    found = {helper_file(root, module) for module in modules}
    return sorted(path for path in found if path and not is_test_file(path))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path.cwd()
    for path in helpers(root):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
