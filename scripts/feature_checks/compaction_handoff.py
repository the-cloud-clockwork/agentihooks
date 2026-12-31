import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = Path(__file__).resolve().parents[2]
BASE = SOURCE / "profiles/_base"
PROBE = "import sys; from scripts.feature_checks import compaction_handoff as feature; sys.exit(not feature.{}())"


def held() -> bool:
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


def gate_held() -> bool:
    from hooks.context import compaction_gate

    session, push = "c0ffee00-0000-4000-8000-00000000c0de", {"command": "git push origin HEAD"}
    compaction_gate.arm(session)
    closed = compaction_gate.check("Bash", push, session)
    reads = compaction_gate.check("Read", {}, session) is None
    piped = compaction_gate.check("Bash", {"command": "agentihooks compaction brief | head"}, session)
    opened = compaction_gate.check("Bash", {"command": "agentihooks compaction brief"}, session) is None
    return bool(closed and piped) and reads and opened and compaction_gate.check("Bash", push, session) is None


def check() -> bool:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    with TemporaryDirectory() as home:
        environ = {**kept, "AGENTIHOOKS_HOME": home, "HOME": home, "PYTHONPATH": str(SOURCE)}
        return all(
            subprocess.run(
                [sys.executable, "-c", PROBE.format(part.__name__)], cwd=SOURCE, env=environ, timeout=60
            ).returncode
            == 0
            for part in (held, gate_held)
        )


if __name__ == "__main__":
    raise SystemExit(not check())
