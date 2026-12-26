"""The hourly check of the stored master logins as an agentihooks scheduler cron, one per computer."""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from scripts.routing import login_clock, login_expiry
from scripts.scheduler import service
from scripts.scheduler.core import Scheduler
from scripts.swarm import store

if TYPE_CHECKING:
    from scripts.events.bus import StateStore

OWNER = "agentihooks master login check"
CRON = f"{login_clock.MINUTE} * * * *"
LIVE = ("ready", "active", "pending")
LOCK_WAIT_S = 30
TIMEOUT_S = 300
ROOT = Path(__file__).resolve().parents[2]


def reconcile() -> str:
    """Put the login check on this computer's scheduler in place of the one an earlier install left."""
    from scripts.events import state
    from scripts.scheduler.lease import Busy, held

    try:
        scheduler = Scheduler()
        with held(scheduler.state, scheduler.name("login-check-lock"), LOCK_WAIT_S):
            older = [entry for entry in scheduler.owned(OWNER) if entry.state in LIVE]
            cron = scheduler.cron(owner=OWNER, payload="master login check", expression=CRON)
            cron.timeout.connect(fire)  # pyright: ignore[reportUnknownMemberType]
            cron.start()
            for entry in older:
                entry.cancel()
    except (*state.unavailable(), Busy) as exc:
        return f"[--] Master login check not scheduled: {type(exc).__name__}: {exc}"
    service.ensure_running(store.child_environ())
    return f"[OK] Master login check scheduled hourly on the agentihooks scheduler ({CRON})"


def fire(event: dict[str, object], delivery_id: str, state: "StateStore") -> None:
    """Run the check in its own process, so a silent store never holds the scheduler's pass."""
    from scripts.scheduler.slots import first_delivery

    if not first_delivery(state, OWNER, delivery_id):
        return
    limit = ["timeout", str(TIMEOUT_S)] if shutil.which("timeout") else []
    directory = service.runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "login-check.log").open("ab") as log:
        subprocess.Popen(
            [*limit, sys.executable, "-m", "scripts.routing.login_schedule"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def running() -> list[str]:
    """The swarms that are no proof swarm and have not ended."""
    from scripts.swarm.naming import PROOF_RE
    from scripts.swarm.seat_crons import ENDED

    swarms = store.connect()  # pyright: ignore[reportUnknownMemberType]
    known: list[str] = swarms.slugs()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return [slug for slug in known if not PROOF_RE.fullmatch(slug) and swarms.config(slug).state not in ENDED]


def main() -> int:
    login_expiry.warn_ahead(running())
    login_clock.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
