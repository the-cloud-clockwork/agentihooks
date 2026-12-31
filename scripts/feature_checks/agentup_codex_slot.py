"""Live check that ``agentup`` of the managed shell block starts Claude or Codex on the slot asked for, over an older
function of the same name, and that a Codex slot starts on its own saved login without the key that renews it."""

import base64
import json
import os
import subprocess
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import codex_login, codex_slots, install
from scripts.codex_router import RoutingError

STARTS = {
    "agentup -r": "claude --route claude-ai --slot 1 -r",
    "agentup --slot 3": "claude --route claude-ai --slot 3",
    "agentup --codex": "codex --slot 1",
    "agentup --codex --slot 2 -r": "codex --slot 2 resume",
}
RENEWAL = "check-renewal-key"


def _started(home: Path) -> dict[str, str]:
    """What each typed line hands to a stand in for agentihooks, in a shell that reads the installed block."""
    rc = home / "shellrc"
    rc.write_text("agentup() { echo older; }\n")
    stub = home / "agentihooks"
    stub.write_text('#!/usr/bin/env bash\necho "$*"\n')
    stub.chmod(0o755)
    with (
        patch.object(install, "_BASHRC", rc),
        patch.object(install, "_ENV_FILE_DST", home / "state" / ".env"),
        redirect_stdout(StringIO()),
    ):
        install._update_bashrc_block()  # pyright: ignore[reportPrivateUsage]
    env = {"HOME": str(home), "PATH": f"{home}:{os.environ['PATH']}"}
    found: dict[str, str] = {}
    for typed in STARTS:
        script = f'. "{rc}" 2>/dev/null; {typed}'
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script], env=env, capture_output=True, text=True, timeout=20
        )
        found[typed] = done.stdout.strip()
    return found


def _access(name: str) -> str:
    claims = json.dumps({"exp": int(time.time()) + 30 * 24 * 3600, "name": name}).encode()
    return f"check.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.check"


def _slots_hold_logins() -> bool:
    """Whether slot 2 starts on the login of its folder, and an empty slot on none."""
    for name in ("one", "two"):
        home = codex_login.homes() / name
        home.mkdir(parents=True)
        tokens = {"access_token": _access(name), "refresh_token": RENEWAL}
        (home / codex_login.AUTH).write_text(json.dumps({"tokens": tokens}))
    with codex_slots.editing() as slots:
        slots.update({1: "one", 2: "two"})
    route, args, environ = codex_slots.routed(["--slot", "2", "resume"], "", {})
    try:
        codex_slots.start("3", {})
    except RoutingError:
        values = list(environ.values())
        return route.endswith("two") and args == ["resume"] and values == [_access("two")]
    return False


def started() -> bool:
    with TemporaryDirectory() as folder:
        home = Path(folder)
        with (
            patch.dict(os.environ, {"HOME": folder, "AGENTIHOOKS_HOME": str(home / ".agentihooks")}),
            patch.object(codex_slots, "_admit"),
        ):
            return _slots_hold_logins() and _started(home) == STARTS
