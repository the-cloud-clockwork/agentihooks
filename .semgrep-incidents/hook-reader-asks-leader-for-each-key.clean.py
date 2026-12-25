from collections.abc import Callable
from typing import Any

from scripts.inbox.record_store import Answering


def reader(bus: Any, bucket: str, run: Callable[[Any], Any]) -> Answering:
    # ok: hook-reader-asks-leader-for-each-key
    return Answering(bus, bucket, run=run, believed_s=2.0)
