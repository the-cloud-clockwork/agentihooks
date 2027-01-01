import tempfile
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

SESSION, NAME, NAMED = "probe-session-id", "probe-name", "probe-named-id"
AWAY = "away"


def _proc(root: Path) -> Path:
    (root / "loadavg").write_text("0.1 0.1 0.1 1/100 1\n")
    (root / "meminfo").write_text("MemTotal: 9000 kB\nMemAvailable: 8000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
    for pid, environ in ((11, b"HOME=/h\0"), (12, b"AGENTIHOOKS_AGENT_NAME=probe-agent\0")):
        (root / str(pid)).mkdir()
        (root / str(pid) / "environ").write_bytes(environ)
    return root


def answered() -> bool:
    """Whether a hive accepts the id and the name of another machine's session without an agent name, as that machine
    publishes them, and refuses an unknown and an empty address."""
    from hooks.context import broadcast
    from scripts.hive import headroom, hive_state, pod_identity, scope
    from scripts.inbox import addresses
    from scripts.inbox.store import Gone, InboxStore, now_ms
    from scripts.swarm import fresh_proof

    redis = cast(Any, fresh_proof).memory_client()
    rows = {SESSION: {"pid": 11, "name": NAME, "cwd": "/private"}, NAMED: {"pid": 12, "name": ""}}

    def accepted(address: str) -> bool:
        try:
            addresses.check_address(InboxStore(redis, world="here"), "probe", address)
        except Gone:
            return False
        return True

    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(headroom.TABLE, "read", return_value={"claude": {11: "", 12: ""}, "codex": {}}),
        patch.object(headroom.account_sessions, "handed_off_pids", return_value=set()),
        patch.object(pod_identity, "name", return_value=""),
        patch.object(broadcast, "get_active_sessions", return_value=rows),
        patch.object(addresses, "get_active_sessions", return_value={}),
        patch.object(scope, "member", return_value="here"),
        patch.object(hive_state, "index", return_value=[AWAY]),
    ):
        headroom.publish(redis, AWAY, now_ms(), _proc(Path(folder)))
        reading = headroom.read(redis, AWAY, now_ms()) or {}
        return (
            reading.get("addresses") == [NAME, SESSION]
            and accepted(SESSION)
            and accepted(NAME)
            and not accepted("probe-unknown")
            and not accepted("")
        )
