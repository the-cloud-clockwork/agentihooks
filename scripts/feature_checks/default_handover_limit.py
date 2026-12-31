"""Live check that a new session with no setting of its own is asked to hand over at 500 thousand tokens and stopped at
550. It reads the installed build in a process that has no agentihooks variable and an empty home."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = Path(__file__).resolve().parents[2]
PROBE = "import sys; from scripts.feature_checks import default_handover_limit as limit; sys.exit(not limit.held())"
WORK = ("Bash", {"command": "git commit -m x"})


def held() -> bool:
    """Whether the build of this process asks at 500 and stops at 550, shows 500 for a new swarm and keeps a set one."""
    from hooks.context import context_recycle, context_usage
    from scripts.swarm import naming, status
    from scripts.swarm.store import SwarmConfig

    session = "default-handover-limit"
    environ = {"AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "a1b2c3", 1), "AGENTIHOOKS_SWARM": "probe"}

    def at(thousands: int) -> tuple[bool, bool]:
        window = {"context_window_size": 1_000_000, "used_percentage": thousands / 10}
        context_usage.record_context_usage(session, window)
        asked = context_recycle.directive(session, environ) is not None
        return asked, context_recycle.gate(*WORK, session, environ) is not None

    steps = [at(thousands) for thousands in (499, 500, 549, 550)]
    shown = [status.compact_limit(SwarmConfig("probe", "/repo", 1, 1, compact_limit=limit)) for limit in (0, 300)]
    return steps == [(False, False), (True, False), (False, False), (True, True)] and shown == [500, 300]


def check() -> bool:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    with TemporaryDirectory() as home:
        environ = {**kept, "AGENTIHOOKS_HOME": home, "PYTHONPATH": str(SOURCE)}
        return subprocess.run([sys.executable, "-c", PROBE], cwd=SOURCE, env=environ, timeout=60).returncode == 0


if __name__ == "__main__":
    raise SystemExit(not check())
