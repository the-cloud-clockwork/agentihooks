"""Live check that a compiled home of a profile without a package role stays inside the start limit and lists a skill
outside its front door by name only, played by a new process that renders a made up profile into a scratch home."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import compiled_home

FRONT = "planted-front"
OTHER = "planted-other"
DOOR = f"version: 1\nskills:\n  front_door: [{FRONT}]\n"


def planted() -> dict[str, str]:
    """The bundle files of a plain profile with one skill at its front door and one outside it."""
    skills = {
        f".claude/skills/{name}/SKILL.md": f"---\nname: {name}\ndescription: Made up words of {name}.\n---\n\nBody.\n"
        for name in (FRONT, OTHER)
    }
    return {f"profiles/{compiled_home.PROFILE}/doctrine.yaml": DOOR, **skills}


def holds(home: Path) -> bool:
    """Whether the Claude home starts inside the limit and keeps both skills, only the other one by name only."""
    start = (home / "CLAUDE.md").read_text()
    named = json.loads((home / "settings.json").read_text()).get("skillOverrides", {})
    return (
        0 < len(start) <= compiled_home.START_LIMIT
        and all((home / "skills" / name / "SKILL.md").is_file() for name in (FRONT, OTHER))
        and named.get(OTHER) == "name-only"
        and FRONT not in named
    )


def small_and_named() -> bool:
    with TemporaryDirectory() as folder:
        return holds(compiled_home.rendered(Path(folder), on=True, more=planted()) / "claude")
