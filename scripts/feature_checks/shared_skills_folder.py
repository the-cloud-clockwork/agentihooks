"""Live check that both readers of a profile home, the doctrine check and the shared tool server, find a skill where the
installer keeps those of the plain Codex home and of a Copilot home. It is played in a new process, by the Python of the
installed agentihooks command, over a user home of its own."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PERSONAS = (".codex/AGENTS.md", ".copilot/copilot-instructions.md")
SKILL, LINKED = "shared-place", "notes.md"
TEXT = f"---\nname: {SKILL}\ndescription: Kept in the shared folder\n---\n\nRead [the notes]({LINKED}).\n"
FAULT = f"skill/{SKILL} links the missing file {LINKED}"


def _home(persona: Path) -> Path:
    """An installed home that names the skill and does not hold it."""
    from scripts.profiles import doctrine

    home, file = persona.parent, f"{doctrine.DIR}/docs/000.md"
    row = {"id": f"skill/{SKILL}", "group": f"skill/{SKILL}", "description": "", "place": "front", "file": file}
    (home / file).parent.mkdir(parents=True)
    (home / file).write_text(TEXT)
    persona.write_text("")
    (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"docs": [row]}))
    return home


def _read(home: Path) -> tuple[list[str], bool]:
    from hooks.mcp._library import Library
    from scripts.profiles import doctrine_check

    return doctrine_check.faults(home), SKILL in Library().home(home).skills


def played(folder: Path) -> bool:
    """Whether each home under ``folder``, the user home of this process, has no fault and is served its skill while the
    installer's folder holds it, and has that one fault and is served nothing once it is gone."""
    from scripts.targets import codex_target

    kept = codex_target.agents_skills_home() / SKILL
    if not kept.is_relative_to(folder):
        return False
    homes = [_home(folder / persona) for persona in PERSONAS]
    kept.mkdir(parents=True)
    (kept / "SKILL.md").write_text(TEXT)
    (kept / LINKED).write_text("")
    found = [_read(home) for home in homes]
    shutil.rmtree(kept)
    gone = [_read(home) for home in homes]
    return found == [([], True)] * len(homes) and gone == [([FAULT], False)] * len(homes)


def read() -> bool:
    """Whether it holds in a new process that carries the rendered home of a Codex session."""
    with TemporaryDirectory() as folder:
        own = {"HOME": folder, "AGENTIHOOKS_HOME": folder, "CODEX_HOME": str(Path(folder, "rendered"))}
        python = str(tool_deps.command_python() or sys.executable)
        done = subprocess.run(
            [python, "-m", "scripts.feature_checks.shared_skills_folder", folder],
            cwd=ROOT,
            env={**own, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if played(Path(sys.argv[1])) else 1)
