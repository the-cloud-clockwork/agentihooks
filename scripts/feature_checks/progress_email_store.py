"""Live check that the loaded email skill and the installed progress email command share one record between two
computers, played over a made up record and two throwaway homes."""

import json
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

REPO, ADDRESS = "probe", "probe@example.invalid"


def _command(argv: list[str], *, input: str | None = None, **_: Any) -> subprocess.CompletedProcess[str]:
    from scripts.swarm import progress_email

    if argv[2] == "sent":
        now = time.time()
        author = progress_email.os.environ.get("AGENTIHOOKS_AGENT_NAME") or progress_email.socket.gethostname()

        def reviewed(record: progress_email.Record) -> tuple[int, str]:
            progress_email.review_save(
                record,
                {
                    "digest": "probe",
                    "author": author,
                    "reviewer": f"{author}:reader",
                    "verdict": "ok",
                    "facts": [{"fact": "isolated report", "verdict": "right", "looked_at": "probe fixture"}],
                    "doc_at": now,
                    "left_at": now,
                },
                now,
            )
            record["history"]["pending"] = {**json.loads(input or "{}"), "digest": "probe", "review": record["review"]}
            return 0, "saved"

        progress_email.change(progress_email.swarm_store.connect(), argv[3], Path.home(), reviewed)
        input = json.dumps({**json.loads(input or "{}"), "digest": "probe"})

    def clock(_store: Any) -> float:
        return time.time()

    shown = StringIO()
    with (
        redirect_stdout(shown),
        patch.object(sys, "stdin", StringIO(input or "")),
        patch.object(progress_email, "server_now", clock),
    ):
        code = progress_email.main(argv[2:])
    return subprocess.CompletedProcess(argv, code, shown.getvalue(), "")


def shared() -> bool:
    """Whether a computer without the old email folder gives the due answer and the late alarm of the one that holds it,
    only the sender that took the send lock renews it, and a recorded send ends the due time on both, the address
    unshown."""
    from scripts.events.bus import StateEntry
    from scripts.seat_brief import sources
    from scripts.swarm import fresh_checks, progress_email, seat_crons

    collect = cast(Any, fresh_checks)._progress_email_collect()
    if collect is None:
        return False
    skill = collect._state
    kept: dict[str, StateEntry] = {}
    now = datetime.now(UTC)

    def write(key: str, value: bytes, revision: int = 0) -> int:
        kept[key] = StateEntry(key, value, revision + 1)
        return revision + 1

    def due() -> str:
        return _command(["agentihooks", "progress-email", "due", REPO]).stdout.strip()

    def overdue(home: Path) -> bool:
        return seat_crons.missed_check(progress_email.read(Mock(), REPO, home), now.timestamp()) is not None

    states, homes = Mock(get=kept.get, create=write, update=write), Mock()
    with (
        TemporaryDirectory() as root,
        patch.dict(os.environ),
        patch.object(Path, "home", homes),
        patch.object(progress_email, "AtomicStateStore", Mock(return_value=states)),
        patch.object(progress_email.swarm_store, "connect", Mock()),
        patch.object(sources, "swarm_seat", Mock(return_value=None)),
        patch.object(skill, "subprocess", Mock(run=_command)),
    ):

        def at(computer: str) -> Path:
            home = Path(root, computer)
            home.mkdir(exist_ok=True)
            homes.return_value = home
            os.environ["AGENTIHOOKS_AGENT_NAME"] = computer
            return home

        try:
            folder = at("one") / progress_email.FOLDER / REPO
            folder.mkdir(parents=True)
            settings = {"enabled": True, "cadence_hours": 4, "recipient": ADDRESS}
            (folder / "state.json").write_text(json.dumps(settings))
            (folder / "history.json").write_text(json.dumps({"last_sent": (now - timedelta(hours=6)).isoformat()}))
            taken = (due(), skill.acquire_lock(REPO)) == ("yes", True)
            other = at("two")
            same = (due(), overdue(other)) == ("yes", True)
            refused = (skill.acquire_lock(REPO), skill.renew_lock(REPO)) == (False, False)
            at("one")
            renewed = skill.renew_lock(REPO)
            skill.record_sent(REPO, 1, ["a1"])
            ended = (due(), at("two") and due(), overdue(other)) == ("no", "no", False)
            hidden = ADDRESS not in _command(["agentihooks", "progress-email", "read", REPO]).stdout
        except SystemExit:
            return False
    return taken and same and refused and renewed and ended and hidden
