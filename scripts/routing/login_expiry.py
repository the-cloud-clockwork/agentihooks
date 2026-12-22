import fcntl
import hashlib
import json
import os
import socket
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from redis.exceptions import RedisError

from hooks import config as hooks_config
from scripts import master_claude_login as login
from scripts.inbox import store

WARN_MS = 3 * 24 * 3600 * 1000
WARNING = "expiry-warning.json"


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


def _record(path: Path, key: str) -> dict[str, object]:
    try:
        found: dict[str, object] = json.loads(path.read_text())
    except (OSError, ValueError):
        found = {}
    return found if found.get("key") == key else {"key": key, "item": False, "mail": False}


def _reason(number: int, expires: int | None, ask: bool, environ: Mapping[str, str]) -> str:
    now = time.time() * 1000
    if expires is not None and expires - now <= WARN_MS:
        at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(expires / 1000))
        return f"expires at {at}" if expires > now else f"expired at {at}"
    if ask and login.refused(number, environ):
        return "no longer refreshes"
    return ""


def _item(text: str, key: str, environ: Mapping[str, str]) -> bool:
    from scripts.swarm_v2 import front_door, slave_seats
    from scripts.swarm_v2.masters_channel import SWARM

    swarm = environ["AGENTIHOOKS_SWARM"]
    identity = repr((socket.gethostname(), key))
    try:
        store.connect(environ).send(
            SWARM,
            slave_seats.slave_seat_address(swarm, front_door.seat(swarm)),
            text,
            item_id="login-warning-" + hashlib.sha256(identity.encode()).hexdigest(),
        )
    except store.DuplicateItem:
        return True
    except (OSError, RedisError, store.InboxError) as exc:
        print(f"[agenti] master login warning not delivered: {exc}", file=sys.stderr)
        return False
    return True


def _mail(text: str, key: str, environ: Mapping[str, str]) -> bool:
    from scripts.swarm import operator_email

    subject = "A stored master login needs a new sign in"
    refused = operator_email.send(subject, text, dict(environ), str(Path.cwd()))  # pyright: ignore[reportUnknownMemberType]
    if refused:
        print(f"[agenti] master login warning not mailed: {refused}", file=sys.stderr)
    return not refused


def _warn(number: int, account: str, refresh: bool, environ: Mapping[str, str]) -> None:
    expires = login.refresh_expires(number)
    key = f"{account}:{expires or _generation(number)}"
    path = login.root(number) / WARNING
    record = _record(path, key)
    if record["item"] and record["mail"]:
        return
    superseded = login.superseded(number, environ)
    if superseded:
        return
    ask = superseded is False and (refresh or login.failed(number))
    reason = _reason(number, expires, ask, environ)
    if not reason:
        return
    others = [f"slot {found}" for found in login.logins() if found != number and not login.failed(found)]
    text = (
        f"Master login slot {number} ({account}) on {socket.gethostname()} {reason}. It then needs a new sign in "
        f"before a master can start on it: agentihooks claude login --master --slot {number}, while no master holds "
        f"the slot. Other stored logins: {', '.join(others) or 'none'}."
    )
    for name, send in (("item", _item), ("mail", _mail)):
        if not record[name]:
            record[name] = send(text, key, environ)
            path.write_text(json.dumps(record))


def warn_ahead(refresh: bool) -> None:
    """Warn the slave seat and the operator once of each stored master login that ends within WARN_MS or that the
    provider refuses; refresh asks the provider about every free slot, else only about one that failed before."""
    with (Path(hooks_config.AGENTIHOOKS_HOME) / "login-warning.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for number, account in login.logins().items():
            _warn(number, account, refresh, os.environ)
