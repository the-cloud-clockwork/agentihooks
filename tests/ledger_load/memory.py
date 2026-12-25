import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.ledger_load import gate

MEMORY = "/dev/shm"


def main() -> int:
    stop, run, store = gate.stop_server, gate.run, gate.store

    def measured_stop(process):
        if process.poll() is None:
            status = Path(f"/proc/{process.pid}/status").read_text().splitlines()
            peak = next(int(line.split()[1]) for line in status if line.startswith("VmHWM:"))
            space = shutil.disk_usage(MEMORY)
            print(
                json.dumps({"server_peak_rss_kib": peak, "memory_used_bytes": space.used, "memory_bytes": space.total}),
                flush=True,
            )
        return stop(process)

    def copied_store(folder: Path, doc: dict[str, Any]) -> str:
        with tempfile.TemporaryDirectory(prefix="ledger-store-") as directory:
            token = store(Path(directory), doc)
            with (
                closing(sqlite3.connect(Path(directory) / gate.DATABASE)) as built,
                closing(sqlite3.connect(folder / gate.DATABASE)) as copy,
            ):
                built.backup(copy)
        return token

    def memory_run(folder: Path) -> tuple[list[str], float | None]:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=MEMORY, prefix="ledger-load-") as directory:
            scratch = Path(directory)
            try:
                with patch.object(gate, "store", copied_store):
                    return run(scratch)
            finally:
                for log in scratch.glob("*.log"):
                    shutil.copyfile(log, folder / log.name)

    gate.stop_server = measured_stop
    gate.run = memory_run
    return gate.main()


if __name__ == "__main__":
    raise SystemExit(main())
