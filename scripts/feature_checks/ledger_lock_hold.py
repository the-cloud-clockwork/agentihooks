import io
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 30
SLUG = "probe"


class Backend:
    def __init__(self) -> None:
        self.released = False

    def get_backend_pid(self) -> int:
        return 42

    def get_transaction_status(self) -> int:
        from scripts.swarm_ledger.repository import postgres

        return postgres.errors().extensions.TRANSACTION_STATUS_IDLE

    def cursor(self) -> "Backend":
        return self

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> None:
        pass

    def commit(self) -> None:
        self.released = True

    def rollback(self) -> None:
        self.released = True


class Output(io.StringIO):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.early = False

    def write(self, text: str) -> int:
        self.early |= not self.backend.released
        return super().write(text)


def probe() -> bool:
    from scripts.swarm_ledger import lock_timing, storage
    from scripts.swarm_ledger.repository import postgres

    raw = Backend()

    class Connection(postgres.Connection):
        def __init__(self) -> None:
            self.raw = raw
            self.export = None
            self._after_commit = []

    connection = Connection()
    output = Output(raw)
    handler = logging.StreamHandler(output)
    logger = logging.getLogger(lock_timing.__name__)
    stamps = [
        lock_timing.Stamp(0, 0, 0, "2000-01-01T00:00:00+00:00"),
        lock_timing.Stamp(2, 0.5, 0.2, "2000-01-01T00:00:02+00:00"),
    ]
    token = lock_timing.CURRENT.set(None)
    try:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.sqlite3"
            writer = cast(Any, storage.build(path))
            writer.create(
                SLUG,
                {"title": "Proof", "phases": [{"id": "p1", "title": "Proof", "tasks": []}], "chat": []},
                size="swarm",
            )
            logger.addHandler(handler)
            with (
                patch.object(lock_timing, "sample", side_effect=stamps),
                patch.multiple(logger, disabled=False, level=logging.WARNING, propagate=False),
            ):
                connection.lock_ledger(SLUG)
                _, rejected = writer.apply_ops(
                    SLUG, ops=[{"op": "add", "id": "proof", "thread": "chat", "text": "Proof"}]
                )
                connection.commit()
            stored = cast(Any, storage.build(path)).get_document(SLUG)
    finally:
        logger.removeHandler(handler)
        handler.close()
        lock_timing.CURRENT.reset(token)
    lines = output.getvalue().splitlines()
    if len(lines) != 1 or output.early or rejected or not stored["chat"]:
        return False
    record = json.loads(lines[0].removeprefix("ledger-lock "))
    return (
        raw.released
        and record.get("operation") == "apply_ops"
        and record.get("wall_ms") == 2000
        and record.get("ledger") == SLUG
        and record.get("outcome") == "commit"
    )


def holds() -> bool:
    with TemporaryDirectory() as folder:
        env = {
            name: value for name, value in os.environ.items() if not name.startswith(("AGENTIHOOKS_LEDGER_", "LEDGER_"))
        }
        env |= {
            "HOME": folder,
            "AGENTIHOOKS_HOME": folder,
            "XDG_CONFIG_HOME": folder,
            "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config/gh")),
        }
        try:
            child = subprocess.run(
                [sys.executable, "-m", "scripts.feature_checks.ledger_lock_hold"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                timeout=SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
