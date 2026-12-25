"""Live check that release notes over the size GitHub accepts are cut to whole entries and say how many were left out,
asked of the installed notes command over a repository made up for it."""

import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci_release.sh"
GITHUB_LIMIT = 125_000
SECONDS = 30
ENTRY = f"- entry {'x' * 3_000}\n"
IDENTITY = ["-c", "user.name=check", "-c", "user.email=check@localhost"]


def _notes(count: int) -> str:
    """The notes the installed command writes for a first release of ``count`` changelog fragments of one entry."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', os.defpath)}"
    with TemporaryDirectory() as folder:
        repo, out = Path(folder, "repo"), Path(folder, "notes.md")
        fragments = repo / "changelog.d"
        fragments.mkdir(parents=True)
        for number in range(count):
            (fragments / f"{number}.md").write_text(f"### Fixed\n\n{ENTRY}")
        for command in (
            ["git", "init", "-q"],
            ["git", "add", "-A"],
            ["git", *IDENTITY, "commit", "-qm", "entries"],
            ["bash", str(SCRIPT), "notes", "HEAD", "1.0.0", str(out)],
        ):
            subprocess.run(command, cwd=repo, env=env, check=True, capture_output=True, timeout=SECONDS)
        return out.read_text()


def counted() -> bool:
    """Whether notes over the limit come out below it and account for every entry, while notes that fit stay whole."""
    notes = _notes(60)
    kept = notes.count(ENTRY)
    left = re.search(r"^(\d+) older entries were left out ", notes, re.MULTILINE)
    cut = len(notes) < GITHUB_LIMIT and kept > 0 and left is not None and kept + int(left[1]) == 60
    return cut and _notes(2) == f"## Changelog\n\n### Fixed\n\n{ENTRY * 2}\n"
