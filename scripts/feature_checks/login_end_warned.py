"""Live check that a stored master login near its end is warned of to the master seat, asked of the installed code over
a made up login in a folder of its own, a scheduler held in memory and a stand in inbox. It delivers nothing."""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

SLUG = "probe"
DAY_MS = 24 * 3600 * 1000


def warned() -> bool:
    """Whether an install leaves one hourly login check on the scheduler and two checks send the front door master seat
    one message on a login that ends within a day."""
    from scripts import master_claude_login as login
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.routing import login_expiry, login_schedule
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler

    host = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state(SLUG), namespace="host")
    inbox = Mock()
    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(login_expiry.store, "connect", return_value=inbox),
        patch.object(login_schedule, "Scheduler", return_value=host),
        patch.object(login_schedule.service, "ensure_running"),
    ):
        login.home(1).mkdir(parents=True)
        grant = {"refreshTokenExpiresAt": int(time.time() * 1000) + DAY_MS}
        (login.home(1) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        login_schedule.reconcile()
        login_expiry.warn_ahead([SLUG])
        login_expiry.warn_ahead([SLUG])
    crons = [(row["owner"], row["expression"]) for row in commands.entries(host, "cron")]
    seats = [sent.args[1] for sent in inbox.send.call_args_list]
    return crons == [(login_schedule.OWNER, login_schedule.CRON)] and seats == [f"master@{SLUG}"]
