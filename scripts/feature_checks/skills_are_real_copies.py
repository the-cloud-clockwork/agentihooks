"""Live check that an installed skill is a real copy. It plays one sync in a new process with a home of its own."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SKILL, OWNER = "probe", "claude"
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks.skills_are_real_copies import played
sys.exit(0 if played(Path(sys.argv[1])) else 1)
"""


def played(home: Path) -> bool:
    """Whether an earlier link becomes a recorded folder, a changed source refreshes it, damage is named and no link is
    left."""
    from scripts.profiles import skills_cache
    from scripts.targets._common import install_module

    install = install_module()
    layer, skills = home / "layer", install.CLAUDE_HOME / skills_cache.KIND
    if Path.home() != home or not all(path.is_relative_to(home) for path in (skills, install.STATE_JSON)):
        raise RuntimeError("the skill copy check requires a home of its own")
    source, copied = layer / SKILL, skills / SKILL
    for folder in (source, skills):
        folder.mkdir(parents=True)
    for name, target in {SKILL: source, "dropped": layer}.items():
        (skills / name).symlink_to(target)
        install._state_record_link(skills / name, target, skills_cache.KIND)
    for text in ("first", "second"):
        (source / skills_cache.SKILL_FILE).write_text(text)
        report = skills_cache.sync([SKILL], [layer], skills, OWNER)
        row = skills_cache.rows().get(copied)
        if (
            report.written != (SKILL,)
            or [path for path in skills.iterdir() if path.is_symlink() or path != copied]
            or (copied / skills_cache.SKILL_FILE).read_text() != text
            or row is None
            or row["digest"] != skills_cache.digest(source)
            or install._state_links()
            or skills_cache.verify(skills)
        ):
            return False
    (copied / skills_cache.SKILL_FILE).write_text("damaged")
    return skills_cache.verify(skills) == [copied]


def holds() -> bool:
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        own = {"HOME": str(home), "AGENTIHOOKS_HOME": str(home / "state"), "CLAUDE_CONFIG_DIR": str(home / ".claude")}
        done = subprocess.run(
            [sys.executable, "-c", PLAY, str(home)],
            cwd=ROOT,
            env={**own, "PATH": os.defpath},
            capture_output=True,
            timeout=60,
        )
    return done.returncode == 0
