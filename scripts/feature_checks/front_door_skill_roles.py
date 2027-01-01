"""Live check that a front door skill with roles is listed only in the compiled homes of those roles, played by new
processes that render made up profiles from a made up sidecar into scratch homes."""

import os
import subprocess
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
NAMED = ("master", "cicd")
OTHER = "engineer"
SCOPED, COMMON = "made-up-scoped", "made-up-common"
WORDS = "The made up words of"


def bundled(bundle: Path) -> None:
    """Write a bundle whose sidecar names one skill for the roles in NAMED and one for everybody."""
    files = {
        "doctrine.yaml": (
            f"version: 1\nfront_door:\n  skills: [{COMMON}, {{name: {SCOPED}, roles: [{', '.join(NAMED)}]}}]\n"
        )
    }
    for role in (*NAMED, OTHER):
        files[f"profiles/{role}/profile.yml"] = f"name: {role}\ndisclosure: on\n"
        files[f"profiles/{role}/CLAUDE.md"] = "A made up profile.\n"
    for skill in (SCOPED, COMMON):
        files[f".claude/skills/{skill}/SKILL.md"] = (
            f"---\nname: {skill}\ndescription: A made up skill\n---\n\n{WORDS} {skill}.\n"
        )
    for name, text in files.items():
        (bundle / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / name).write_text(text)


def rendered(place: Path) -> dict[str, Path]:
    """The Claude home of each made up profile, each rendered by a new process."""
    bundle = place / "bundle"
    bundled(bundle)

    def home(role: str) -> Path:
        out = place / role
        render = [sys.executable, "-m", "scripts.profiles.render", "render", role]
        subprocess.run(
            [*render, "--out", str(out), "--bundle", str(bundle)],
            cwd=ROOT,
            env={"HOME": str(place), "PATH": os.environ.get("PATH", os.defpath)},
            capture_output=True,
            timeout=SECONDS,
            check=True,
        )
        return next((out / "profiles" / ".homes" / role).glob("*/claude/CLAUDE.md")).parent

    roles = (*NAMED, OTHER)
    with ThreadPoolExecutor(len(roles)) as pool:
        return dict(zip(roles, pool.map(home, roles), strict=True))


def by_role(homes: Mapping[str, Path]) -> bool:
    """Whether the named roles alone list the scoped skill, every home lists the common one and the home without the
    scoped skill still reads it on request."""
    from scripts.profiles import doctrine

    def listing(skill: str) -> set[str]:
        return {role for role, home in homes.items() if (home / "skills" / skill / "SKILL.md").is_file()}

    return (
        listing(SCOPED) == set(NAMED)
        and listing(COMMON) == {*NAMED, OTHER}
        and f"{WORDS} {SCOPED}." in doctrine.read(homes[OTHER], f"skill/{SCOPED}")
    )


def listed() -> bool:
    """Whether the homes this package renders now list a front door skill by its roles."""
    with TemporaryDirectory() as folder:
        return by_role(rendered(Path(folder)))
