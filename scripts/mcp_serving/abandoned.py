from __future__ import annotations

import logging
import os
from pathlib import Path

from scripts import mcp_daemon

logger = logging.getLogger(__name__)


def connected(port: int) -> bool | None:
    try:
        for family in ("tcp", "tcp6"):
            rows = Path(f"/proc/self/net/{family}").read_text().splitlines()
            if not rows:
                return None
            for row in rows[1:]:
                fields = row.split()
                if len(fields) < 10:
                    return None
                if int(fields[1].rsplit(":", 1)[1], 16) == port and fields[3] not in {"0A", "06"}:
                    return True
    except (OSError, ValueError, IndexError):
        return None
    return False


class DetachedState:
    def __init__(self) -> None:
        folder = os.environ.get("AGENTIHOOKS_MCP_DETACHED_STATE")
        self.folder = Path(folder) if folder else None
        self.port = mcp_daemon.configured_port() if folder else None
        self.stateless = os.getenv("MCP_STATELESS_HTTP", "").strip().lower() not in ("0", "false", "no", "off")

    def retire(self) -> None:
        if self.folder is None or self.port is None or not self.stateless:
            return
        try:
            self.folder.stat()
        except FileNotFoundError:
            if connected(self.port) is False:
                logger.info("The detached tool server ends because its state folder is gone and no client remains")
                os._exit(0)
        except OSError:
            logger.exception("The detached tool server could not check its state folder")
