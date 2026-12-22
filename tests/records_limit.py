"""The time limit of the tests on NATS records, where every write waits for the runner's drive."""

from functools import cache
from pathlib import Path

RECORDS_LIMIT_S = 180


@cache
def on_records(path: Path) -> bool:
    return path.name.endswith(("_nats.py", "on_records.py")) and "inbox.record" in path.read_text()
