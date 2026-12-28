"""Live check that the shared tool server of the installed build reads the skill files of a profile home in pieces, leaves
installed node packages out and still notices a changed file. It is played in a new process, by the Python of the installed
agentihooks command, over a made up home."""

import hashlib
import json
import os
import subprocess
import sys
import tracemalloc
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SKILL, LARGE = "large-skill", "large.bin"
TEXT = f"---\nname: {SKILL}\ndescription: Holds a large file\n---\n\nDo it.\n"
SIZE = 8 * 2**20


def _home(root: Path) -> Path:
    """A home with one skill, which holds a large file and an installed node package. The skill's folder is returned."""
    from scripts.profiles import doctrine

    file = f"{doctrine.DIR}/docs/000.md"
    row = {"id": f"skill/{SKILL}", "group": f"skill/{SKILL}", "description": "", "place": "demand", "file": file}
    skill = root / doctrine.DIR / "skills" / SKILL
    (skill / "node_modules").mkdir(parents=True)
    (root / file).parent.mkdir()
    (root / file).write_text(TEXT)
    (root / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"docs": [row]}))
    (skill / "SKILL.md").write_text(TEXT)
    (skill / LARGE).write_bytes(bytes(SIZE))
    (skill / "node_modules" / "index.js").write_text("one")
    return skill


def _peak(root: Path) -> int:
    """The most memory a load of the home takes, once an earlier load brought in what every load needs."""
    from hooks.mcp._library import Library

    Library().home(root)
    tracemalloc.start()
    try:
        Library().home(root)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def probe(root: Path) -> bool:
    """Whether a load holds a small part of the large file, lists no node package and notices only a change of a file it
    lists."""
    from hooks.mcp._library import Library

    skill = _home(root)
    if _peak(root) > SIZE / 4:
        return False
    library = Library()
    if set(library.home(root).skills[SKILL].manifest.files) != {"SKILL.md", LARGE}:
        return False
    (skill / "node_modules" / "index.js").write_text("another")
    unmoved = not library.refresh()
    (skill / LARGE).write_bytes(b"changed")
    noticed = bool(library.refresh())
    found = library.home(root).skills[SKILL].manifest.files[LARGE]
    return unmoved and noticed and found.digest == "sha256:" + hashlib.sha256(b"changed").hexdigest()


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.mcp_skill_reading",
                str(Path(folder, "profile")),
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
