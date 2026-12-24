"""Subprocess entry point the fleet reinstall sweep's cron slot detaches into."""

import fcntl
import os
import sys
from pathlib import Path

from hooks.lifecycle.reinstall import NOTIFY_ENV, repo_set, run_sweep
from scripts import claude_slot_smoke


def main() -> int:
    from hooks import config
    from scripts.profiles.render import rendered_root

    config.AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
    with (config.AGENTIHOOKS_HOME / "reinstall-sweep.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        root = Path(__file__).resolve().parents[1]
        run_sweep(sys.executable, root, repo_set(root, rendered_root()), os.environ.get(NOTIFY_ENV, ""))
        claude_slot_smoke.watch(root, config.AGENTIHOOKS_HOME / "slot-smoke.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
