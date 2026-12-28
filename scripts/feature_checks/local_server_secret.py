"""Live check that a server of the installed build keeps to the sessions of its home: a second server on a free port,
started with a secret, refuses a caller that sends none or another one and answers the caller that sends it."""

import http.client
import os
import uuid
from unittest.mock import patch

from scripts import local_secret, mcp_daemon
from scripts.feature_checks.server_reload import HOST, SECONDS, serving


def _status(port: int, sent: dict[str, str]) -> int:
    server = http.client.HTTPConnection(HOST, port, timeout=SECONDS)
    try:
        server.request("GET", mcp_daemon.STATE_PATH, headers=sent)
        return server.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        server.close()


def asked() -> bool:
    ours, other = uuid.uuid4().hex, uuid.uuid4().hex
    callers: list[dict[str, str]] = [{}, {local_secret.HEADER: other}, {local_secret.HEADER: ours}]
    with patch.dict(os.environ, {local_secret.VARIABLE: ours}), serving() as env:
        return env is not None and [_status(int(env["MCP_PORT"]), sent) for sent in callers] == [403, 403, 200]
