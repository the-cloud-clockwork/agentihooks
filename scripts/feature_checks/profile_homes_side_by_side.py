"""Live check that two renders of one profile at the same moment both end well, played by two new processes over a made
up profile in a scratch home."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PROFILE = "pair"
OLD = 40
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import profile_homes_side_by_side

profile_homes_side_by_side.rendered(Path(sys.argv[1]))
"""


def rendered(meeting: Path) -> None:
    """Render the profile and look at its old homes only once the other render has listed them too."""
    from scripts.profiles import homes, render

    live = homes.live_homes

    def together() -> list[Path]:
        (meeting / str(os.getpid())).touch()
        end = time.monotonic() + SECONDS / 2
        while len(list(meeting.iterdir())) < 2:
            if time.monotonic() > end:
                raise TimeoutError("the other render never listed the old homes")
            time.sleep(0.01)
        return live()

    with patch.object(homes, "live_homes", together):
        render.render_claude(PROFILE, force=True)


def _aged(profiles: Path) -> list[Path]:
    from scripts.profiles import homes

    old = [homes.fresh(profiles, PROFILE, {"old": number}) for number in range(OLD)]
    for home in old:
        (home / "claude").mkdir()
        for name in "abcde":
            (home / "claude" / name).touch()
        os.utime(home, (1, 1))
    return old


def both_end_well() -> bool:
    """Whether both renders succeed, every unused old home is gone and the one a process runs on stays."""
    with TemporaryDirectory() as folder:
        place, state, meeting = Path(folder), Path(folder) / ".agentihooks", Path(folder) / "meeting"
        shipped = place / "bundle" / "profiles" / PROFILE
        for made in (state, meeting, shipped):
            made.mkdir(parents=True)
        (shipped / "profile.yml").write_text(f"name: {PROFILE}\n")
        (shipped / "CLAUDE.md").write_text("A made up profile.\n")
        (state / "state.json").write_text(json.dumps({"bundle": {"path": str(place / "bundle")}}))
        used, *unused = _aged(state / "profiles")
        env = {"HOME": folder, "AGENTIHOOKS_HOME": str(state), "PATH": os.environ.get("PATH", os.defpath)}
        play = [sys.executable, "-c", PLAY, str(meeting)]
        session = subprocess.Popen(
            [sys.executable, "-c", "input()"],
            env={**env, "CLAUDE_CONFIG_DIR": str(used / "claude")},
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        renders = [
            subprocess.Popen(play, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(2)
        ]
        try:
            ended = [process.wait(SECONDS) for process in renders]
        finally:
            for process in (*renders, session):
                process.kill()
                process.communicate()
        return ended == [0, 0] and used.is_dir() and not any(home.exists() for home in unused)
