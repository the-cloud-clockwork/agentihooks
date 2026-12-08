import hashlib
import socket
import sys
from collections.abc import Mapping
from pathlib import Path

from redis.exceptions import RedisError

from scripts import master_claude_login as login
from scripts.inbox import store


def _slot(environ: Mapping[str, str]) -> int | None:
    selected = environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or environ.get("CLAUDE_CONFIG_DIR")
    if not selected:
        return None
    target = Path(selected).resolve()
    return next((number for number in login.numbers() if login.home(number).resolve() == target), None)


def _generation(number: int) -> str:
    try:
        stamp = (login.home(number) / login.CREDENTIALS).stat()
    except FileNotFoundError:
        return "missing"
    return f"{stamp.st_dev}:{stamp.st_ino}:{stamp.st_mtime_ns}:{stamp.st_ctime_ns}:{stamp.st_size}"


def notify(environ: Mapping[str, str]) -> None:
    sender = environ.get("AGENTIHOOKS_AGENT_NAME")
    swarm = environ.get("AGENTIHOOKS_SWARM")
    if not sender or not swarm:
        return
    try:
        number = _slot(environ)
        if number is None:
            return
        host = socket.gethostname()
        identity = repr((host, swarm, number, _generation(number)))
        item = "login-expired-" + hashlib.sha256(identity.encode()).hexdigest()
        store.connect(environ).send(
            sender,
            f"master@{swarm}",
            f"Master login slot {number} on {host} reads expired. Check the login before relying on token fallback.",
            fyi=False,
            task=environ.get("AGENTIHOOKS_SWARM_TASK", ""),
            item_id=item,
        )
    except store.DuplicateItem:
        pass
    except (OSError, RedisError, store.InboxError):
        print("[agenti] master login expiry alert could not be delivered", file=sys.stderr)
