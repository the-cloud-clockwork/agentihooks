"""Live check that a resume order stores its own answer although one renewal of its running marker met a store error, and
that the marker is renewed again after it, asked of the installed hive code over a stand in store."""

import json
import threading
from contextlib import redirect_stderr
from io import StringIO
from typing import Any
from unittest.mock import MagicMock, patch

HIVE, WAIT_S = "probe-hive", 10.0


def outlives() -> bool:
    """Whether the answer stored is the one of the command, after a failed renewal and a good one."""
    from scripts.hive import orders
    from scripts.storage.errors import StoreGone

    renewed, errors, answers = threading.Event(), [StoreGone(HIVE)], list[dict[str, Any]]()

    def expire(key: str, _seconds: int) -> None:
        if key.endswith(":running"):
            if errors:
                raise errors.pop()
            renewed.set()

    def keep(_key: str, _field: str, value: str) -> None:
        answers.append(json.loads(value))

    def work(_order: orders.CommandOrder) -> orders.Ack:
        renewed.wait(WAIT_S)
        return orders.Ack(orders.DONE, {"host_id": HIVE})

    redis = MagicMock(expire=expire, hsetnx=keep)
    with (
        patch.object(orders, "RESUME_RENEW_SECONDS", 0.01),
        patch.object(orders.Consumer, "command", side_effect=work),
        redirect_stderr(StringIO()),
    ):
        try:
            orders.Consumer(redis, HIVE, MagicMock()).run_resume(orders.CommandOrder("probe", "resume"))
        except StoreGone:
            return False
    return renewed.is_set() and [found["status"] for found in answers] == [orders.DONE]
