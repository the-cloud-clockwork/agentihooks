"""Live check that the helper of a hive starts its herdr server as the leader of a session of its own, the only kind
herdr calls detached, and ends it when it stops, asked of the installed helper with a stand in server process."""

import os
from unittest.mock import patch

SERVER = ("sleep", "60")


def holds() -> bool:
    """Whether the started server leads its own session and is gone once the helper closed."""
    from scripts.swarm_v2.herdr import hive_session

    runtime = hive_session.Runtime("probe", {})
    with (
        patch.object(runtime, "_status", return_value={}),
        patch.object(hive_session.owned_exec, "command", return_value=(SERVER, {"PATH": os.defpath})),
    ):
        runtime.ensure()
    server = runtime.server
    if server is None:
        return False
    try:
        leads = os.getsid(server.pid) == server.pid
        runtime.close()
        return leads and server.returncode is not None
    finally:
        if server.returncode is None:
            server.kill()
            server.wait()
