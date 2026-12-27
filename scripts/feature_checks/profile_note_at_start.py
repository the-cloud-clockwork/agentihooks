"""Live check that a session is told of a refresh of its profile only when the text changed since its start, played in a
new process over its own state and homes."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PROFILE = "engineer"
SESSION = "profile-note-at-start"
REFRESHES = (("second", "one"), ("third", "two"), ("fourth", "two"), ("fifth", "one"))
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import profile_note_at_start

sys.exit(not profile_note_at_start.played(Path(sys.argv[1])))
"""


def _rendered(folder: Path, name: str, text: str) -> Path:
    from hooks.context.doctrine_triggers import INDEX
    from scripts.profiles import homes

    home = folder / homes.HOMES / PROFILE / name / "claude"
    (home / INDEX.parent / "docs").mkdir(parents=True)
    (home / INDEX).write_text("{}")
    (home / "CLAUDE.md").write_text(text)
    homes.promote(folder, PROFILE, home.parent)
    return home


def played(folder: Path) -> bool:
    """Whether a session that starts on the text one hears nothing while it stays, and once of each change of it, the
    one back to its first text too."""
    from hooks.context import broadcast, rules_refresh

    told: list[str] = []
    heard: list[int] = []
    with (
        patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(_rendered(folder, "first", "one"))}),
        patch.object(rules_refresh, "inject_context", told.append),
    ):
        broadcast.register_session(SESSION, os.getpid(), str(folder), "")
        rules_refresh.started({"session_id": SESSION, "source": "startup"})
        for name, text in REFRESHES:
            _rendered(folder, name, text)
            rules_refresh.write_refresh_marker(PROFILE, "", home=PROFILE)  # pyright: ignore[reportUnknownMemberType]
            rules_refresh.maybe_inject(SESSION)
            heard.append(len(told))
    return heard == [0, 1, 1, 2]


def holds() -> bool:
    """Whether it holds in a new process that knows only an empty state folder."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [sys.executable, "-c", PLAY, folder],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0
