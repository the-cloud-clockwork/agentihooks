"""Live check that an ordinary Claude session on the plain home holds no login slot, over a made up session and made up
logins. It reads no environment of a real process and signs nobody in."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts import master_claude_login as login
from scripts.routing import login_clock_holders as holders

ENVIRON = Path("/proc/0/environ")


def free() -> bool:
    session = SimpleNamespace(target="claude", name="", session_id="", process=SimpleNamespace(pid=0))
    original = Path.read_bytes
    raw: list[bytes | None] = [None]

    def read(path: Path) -> bytes:
        if path != ENVIRON:
            return original(path)
        if raw[0] is None:
            raise PermissionError("stand in unreadable environment")
        return raw[0]

    def seen(environ: bytes | None) -> tuple[set[int], set[int]]:
        raw[0] = environ
        observed = holders.snapshot()
        return set(observed.protected), set(observed.readers)

    with TemporaryDirectory() as folder, ExitStack() as stack:
        for context in (
            patch.object(login.hooks_config, "AGENTIHOOKS_HOME", folder),
            patch.object(login, "logins", return_value={1: "probe-one", 2: "probe-two"}),
            patch.object(login, "holders", return_value={}),
            patch.object(login, "readers", return_value={}),
            patch.object(holders.terminate_agent, "sessions", return_value=[session]),
            patch.object(holders.swarm_store, "connect", return_value=SimpleNamespace(slugs=list, redis=None)),
            patch.object(holders, "_machines", return_value={}),
            patch.object(Path, "read_bytes", read),
        ):
            stack.enter_context(context)
        return (
            seen(b"HOME=/home/probe\0") == (set(), set())
            and seen(None)[0] == {1, 2}
            and seen(b"")[0] == {1, 2}
            and all(seen(f"{name}={login.home(2)}\0".encode()) == (set(), {2}) for name in login.SELECTORS)
        )
