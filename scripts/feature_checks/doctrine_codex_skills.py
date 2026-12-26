"""Live check that the doctrine check of the plain Codex home finds a skill in the folder the Codex target names, played
in a new process over a user home of its own."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SKILL, LINKED = "codex-place", "notes.md"
FAULT = f"skill/{SKILL} links the missing file {LINKED}"
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import doctrine_codex_skills

sys.exit(not doctrine_codex_skills.played(Path(sys.argv[1])))
"""


def played(folder: Path) -> bool:
    """Whether the plain Codex home under ``folder``, the user home of this process, has no fault while the installer's
    skill folder holds the file its skill links, and names that file alone once it is gone."""
    from scripts.profiles import doctrine, doctrine_check
    from scripts.targets import codex_target

    home, linked = folder / ".codex", codex_target.agents_skills_home() / SKILL / LINKED
    if not linked.is_relative_to(folder):
        return False
    row = {"id": f"skill/{SKILL}", "group": f"skill/{SKILL}", "file": f"{doctrine.DIR}/skill.md", "place": "front"}
    (home / doctrine.DIR).mkdir(parents=True)
    (home / "AGENTS.md").write_text("")
    (home / row["file"]).write_text(f"Read [the notes]({LINKED}).\n")
    (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"docs": [row]}))
    linked.parent.mkdir(parents=True)
    linked.write_text("")
    found = doctrine_check.faults(home)
    linked.unlink()
    return found == [] and doctrine_check.faults(home) == [FAULT]


def read() -> bool:
    """Whether it holds in a new process that carries the rendered home of a Codex session."""
    with TemporaryDirectory() as folder:
        own = {"HOME": folder, "AGENTIHOOKS_HOME": folder, "CODEX_HOME": str(Path(folder, "rendered"))}
        done = subprocess.run(
            [sys.executable, "-c", PLAY, folder],
            cwd=ROOT,
            env={**own, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0
