"""Live check that the doctrine check of a home the installer wrote reads what the linked profile of its chain defines,
played in a new process over its own state and home."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
LINKED = "installed-chain-linked"
REMINDER = "installed-chain-reminder"
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import doctrine_installed_chain

sys.exit(not doctrine_installed_chain.played(Path(sys.argv[1])))
"""


def played(folder: Path) -> bool:
    """Whether the home under ``folder``, the state folder of this process, has no fault while its linked profile
    defines the reminder its doctrine names, and one fault once nobody does."""
    from scripts.profiles import doctrine, doctrine_check

    home, linked = folder / "home", folder / LINKED
    (home / doctrine.DIR).mkdir(parents=True)
    linked.mkdir()
    section: dict[str, object] = {"digest": "", "triggers": [], "enforcements": [REMINDER], "assets": {}}
    record: dict[str, object] = {"docs": [], "sidecar": {"sections": {"rule/linked": section}}}
    (home / "CLAUDE.md").write_text("")
    (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps(record))
    state = {
        "linked_profiles": [{"name": LINKED, "path": str(linked)}],
        "targets": {"global": {"claude": {"path": str(home), "profile": LINKED}}},
    }
    (folder / "state.json").write_text(json.dumps(state))

    def faults(*names: str) -> int:
        (linked / "enforcements.json").write_text(json.dumps({"enforcements": [{"id": name} for name in names]}))
        return len(doctrine_check.faults(home))

    return faults(REMINDER) == 0 and faults() == 1


def read() -> bool:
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
