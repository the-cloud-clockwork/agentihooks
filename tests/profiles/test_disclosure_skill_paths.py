"""Every path a skill names through a home's skills folder resolves in a disclosed home, where deferred skills carry
no SKILL.md."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.swarm import troubleshooting_crew
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

ROOT = Path(__file__).resolve().parents[2]
HOME = r'(?:"\$\{CLAUDE_CONFIG_DIR:-\$HOME/\.claude\}"|\$\{CLAUDE_CONFIG_DIR:-\$HOME/\.claude\}|~/\.claude|\$HOME/\.claude)'
NAMED = re.compile(HOME + r"/skills/([A-Za-z0-9_-]+)/([A-Za-z0-9_./-]+)")
SKILL = (
    "---\nname: pkg-skill\ndescription: A package skill\n---\n\n"
    'RUN="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/scripts/run.sh\n'
    'HERE="$(dirname "$(readlink -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/SKILL.md)")"\n'
    'cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/reference/notes.md\n'
)


def named(text: str) -> set[tuple[str, str]]:
    """The skill and the file under it of every path the text names through the Claude home's skills folder."""
    return {(name, rest.rstrip(".")) for name, rest in NAMED.findall(text)}


@pytest.fixture
def homes(doctrine_world: dict[str, Path]) -> dict[str, Path]:
    from scripts.profiles import render

    package = doctrine_world["package"] / "skills" / "pkg-skill"
    _write(package / "SKILL.md", SKILL)
    _write(package / "reference" / "notes.md", "NOTES MARKER\n")
    (package / "scripts" / "run.sh").write_text("#!/usr/bin/env bash\necho RUN MARKER\n")
    (package / "scripts" / "run.sh").chmod(0o755)
    _commit(doctrine_world["bundle"], "a deferred skill that names its own files")
    disclose(doctrine_world["profiles"])
    rendered = {
        "claude": render.render_claude("engineer"),
        "codex": render.render_codex("engineer"),
        "copilot": render.render_copilot("engineer"),
    }
    assert all(rendered.values())
    return {target: home for target, home in rendered.items() if home is not None}


@pytest.mark.feature("profile-disclosure-skill-paths")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_every_path_a_deferred_skill_names_resolves_in_the_disclosed_home(homes: dict[str, Path], target: str) -> None:
    from scripts.profiles import doctrine

    home = homes[target]
    text = doctrine.read(home, "skill/pkg-skill")
    paths = named(text)
    assert paths == {("pkg-skill", "scripts/run.sh"), ("pkg-skill", "SKILL.md"), ("pkg-skill", "reference/notes.md")}
    for name, rest in sorted(paths - {("pkg-skill", "SKILL.md")}):
        assert (home / "skills" / name / rest).is_file(), f"{target}: skills/{name}/{rest}"
    assert (home / "skills" / "pkg-skill").is_dir()
    script = (
        'set -euo pipefail\nRUN="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/scripts/run.sh\n'
        'HERE="$(dirname "$(readlink -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/SKILL.md)")"\n'
        '"$RUN"\nbash "$HERE/scripts/run.sh"\ncat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/pkg-skill/reference/notes.md\n'
    )
    ran = subprocess.run(
        ["bash", "-c", script],
        env={"CLAUDE_CONFIG_DIR": str(home), "HOME": str(home.parent), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert (ran.returncode, ran.stdout) == (0, "RUN MARKER\nRUN MARKER\nNOTES MARKER\n"), ran.stderr


@pytest.mark.feature("profile-disclosure-skill-paths")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_deferred_skill_carries_no_skill_file_so_the_harness_lists_only_the_front_door(
    homes: dict[str, Path], target: str
) -> None:
    listed = sorted(path.parent.name for path in (homes[target] / "skills").glob("*/SKILL.md"))
    assert listed == ["eng-skill", "swarm-engineer"]
    assert not (homes[target] / "skills" / "pkg-skill" / "SKILL.md").exists()
    assert (homes[target] / "doctrine" / "skills" / "pkg-skill" / "SKILL.md").is_file()


@pytest.mark.feature("profile-disclosure-skill-paths")
def test_a_front_door_skill_is_a_folder_of_its_own(homes: dict[str, Path]) -> None:
    front = homes["claude"] / "skills" / "eng-skill"
    assert not front.is_symlink() and (front / "SKILL.md").is_file()
    assert not (homes["claude"] / "skills" / "pkg-skill").is_symlink()


@pytest.mark.feature("profile-disclosure-skill-paths")
def test_a_home_rendered_before_the_deferred_folders_is_rendered_again(homes: dict[str, Path]) -> None:
    from scripts.profiles import render

    assert render.render_claude("engineer") is None
    shutil.rmtree(homes["claude"] / "skills" / "pkg-skill")
    again = render.render_claude("engineer")
    assert again is not None and again != homes["claude"]
    assert (again / "skills" / "pkg-skill" / "scripts" / "run.sh").is_file()
    assert render.render_claude("engineer") is None


@pytest.mark.feature("profile-disclosure-skill-paths")
def test_every_file_a_package_skill_or_the_crew_entry_names_exists_in_its_skill_folder() -> None:
    package = ROOT / "profiles" / "package"
    sources = {path.parent.name: path.parent for path in package.glob("skills/*/SKILL.md")}
    sources |= {path.parent.name: path.parent for path in package.glob("roles/*/.claude/skills/*/SKILL.md")}
    texts = {str(folder / "SKILL.md"): (folder / "SKILL.md").read_text() for folder in sources.values()}
    texts["scripts.swarm.troubleshooting_crew.ENTRY"] = troubleshooting_crew.ENTRY
    found = {(where, name, rest) for where, text in texts.items() for name, rest in named(text)}
    assert ("scripts.swarm.troubleshooting_crew.ENTRY", "launch-troubleshooting-crew", "scripts/crew.py") in found
    assert len({name for _, name, _ in found}) >= 3
    missing = sorted(
        f"{where} names skills/{name}/{rest}"
        for where, name, rest in found
        if name not in sources or not (sources[name] / rest).exists()
    )
    assert missing == []
