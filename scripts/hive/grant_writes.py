"""Hive member grant writes: every Redis ACL replacement leaves one secret free record on the log and a bounded stream."""

import json
import logging
import os
from collections.abc import Callable, Mapping
from typing import Any

from scripts.hive import redis_acl
from scripts.swarm.keyspace import ROOT

EVENT = "hive-grant-replaced"
STREAM = f"{ROOT}-hive:grant-writes"
LIMIT = 512
REVISION = "AGENTIHOOKS_REVISION"
UNKNOWN = "unknown"
LOG = logging.getLogger(__name__)


def _member(client: Any, user: str, write: Callable[[], object]) -> dict[str, Any]:
    before = redis_acl.rules(client, user)
    write()
    return {"user": user, "before": before, "after": redis_acl.rules(client, user)}


def replaced(client: Any, writer: str, writes: Mapping[str, Callable[[], object]]) -> dict[str, Any]:
    """Run each member's grant write, then log and stream the rules it replaced and return that record."""
    record: dict[str, Any] = {
        "event": EVENT,
        "writer": writer,
        "revision": os.environ.get(REVISION) or UNKNOWN,
        "member_count": len(writes),
        "members": [_member(client, user, write) for user, write in writes.items()],
    }
    line = json.dumps(record, sort_keys=True)
    LOG.info(line)
    client.xadd(STREAM, {"record": line}, maxlen=LIMIT, approximate=False)
    return record
