"""Live check that a new session with no setting of its own compacts at 600 thousand tokens in Claude Code and in Codex
and never while idle. It reads the installed build in a process that has no agentihooks variable and an empty home."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = Path(__file__).resolve().parents[2]
BASE = SOURCE / "profiles/_base"
PROBE = "import sys; from scripts.feature_checks import compaction_handoff as feature; sys.exit(not feature.held())"


def held() -> bool:
    """Whether the build of this process writes the 600 thousand limit for both harnesses and holds idle compaction
    off."""
    from scripts import compaction_limit

    claude = compaction_limit.apply(json.loads((BASE / "settings.base.json").read_text()), "claude")
    codex = compaction_limit.apply(tomllib.loads((BASE / "config.base.toml").read_text()), "codex")
    return (
        claude["autoCompactWindow"] == 633_000
        and claude["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "633000"
        and claude["env"]["DISABLE_AUTO_COMPACT"] == "0"
        and claude["idleCompaction"] is False
        and codex["model_auto_compact_token_limit"] == 600_000
    )


def check() -> bool:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    with TemporaryDirectory() as home:
        environ = {**kept, "AGENTIHOOKS_HOME": home, "PYTHONPATH": str(SOURCE)}
        return subprocess.run([sys.executable, "-c", PROBE], cwd=SOURCE, env=environ, timeout=60).returncode == 0


if __name__ == "__main__":
    raise SystemExit(not check())
