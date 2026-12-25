"""Live check that the installed hive code clones the repositories a list names, says which one it could not clone,
leaves out the one marked as gone and names a folder without a remote. It runs git on folders it makes itself, with no
network, in a process of its own, since it sets the environment git reads."""

import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
HOST = "https://example.invalid/owner/"
AUTHOR = ("-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false")


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=SECONDS)


def _served(folder: Path) -> None:
    for name in ("held", "gone"):
        source = folder / f"{name}.git"
        _git("init", "--quiet", "--initial-branch=dev", str(source))
        _git("-C", str(source), *AUTHOR, "commit", "--quiet", "--allow-empty", "--message", name)


def probe() -> bool:
    """Whether the start holds the one listed repository that can be cloned and names each of the others rightly."""
    from scripts.hive import repositories
    from scripts.instruction_register import operator_rules

    with TemporaryDirectory() as made:
        folder = Path(made)
        served, bundle, root = (folder / name for name in ("served", "bundle", "dev"))
        for path in (served, bundle, root):
            path.mkdir()
        _served(served)
        rows = [{"name": name, "url": f"{HOST}{name}.git", "branch": "dev"} for name in ("absent", "gone", "held")]
        rows = [{**row, "gone": row["name"] == "gone"} for row in rows]
        (bundle / repositories.FILE).write_text(json.dumps(rows))
        environ = {
            "HIVE_REPO_ROOT": str(root),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{served}/.insteadOf",
            "GIT_CONFIG_VALUE_0": HOST,
        }
        said = io.StringIO()
        with (
            patch.dict(os.environ, environ),
            patch.object(operator_rules, "linked_bundle", lambda: bundle),
            redirect_stderr(said),
        ):
            repositories.hold()
            cloned = sorted(path.name for path in root.iterdir())
            _git("init", "--quiet", str(root / "local"))
            unheld = repositories.without_remote([root / name for name in ("held", "local")])
    told = said.getvalue()
    named = "repository absent is not held: " in told and told.count("is not held") == 1
    return cloned == ["held"] and named and unheld == ["local"]


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_listed_repositories"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
