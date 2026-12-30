import fcntl
import hashlib
import json
import os
import socket
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from hooks import config as hooks_config
from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.inbox import store
from scripts.storage.errors import StoreError

WARN_MS = 3 * 24 * 3600 * 1000
WARNING = "expiry-warning.json"
CHECK = "login-check.json"
DATE = "%Y-%m-%d %H:%M UTC"
PERSON = "This needs a person: run that command on a terminal of this computer."
REFUSAL = (
    "Master login slot {number} ({account}), login {marked}: the service refused its renewal key, so nothing renews "
    "it any more and it ends with its access. Sign it in again with agentihooks claude login --master --renew --slot "
    "{number}."
)
LEFT = (
    "Master login slot {number} ({account}): the keeper found a login with a renewal key it could not place in the "
    "record and kept it in {path}. The slot goes on with the login of its record. When that login fails, the kept "
    "one may be the good one; removing the slot removes the file."
)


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
            f"Master login slot {number} on {host} reads expired. Sign it in again: no front door starts on it until then.",
            fyi=False,
            task=environ.get("AGENTIHOOKS_SWARM_TASK", ""),
            item_id=item,
        )
    except store.DuplicateItem:
        pass
    except (OSError, StoreError, store.InboxError):
        print("[agenti] master login expiry alert could not be delivered", file=sys.stderr)


def _told(path: Path, key: str) -> list[str]:
    try:
        found: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    record = cast("dict[str, object]", found) if isinstance(found, dict) else {}
    told = record.get("told")
    return [str(slug) for slug in cast("list[object]", told)] if record.get("key") == key and told else []


def _deliver(slug: str, item: str, ref: str, text: str, what: str, sender: str = "", fyi: bool = False) -> bool:
    from scripts.swarm_v2 import front_door
    from scripts.swarm_v2.masters_channel import SWARM

    seat = front_door.seat(slug)
    try:
        inbox = store.connect(os.environ)
        if fyi:
            inbox.send(sender or SWARM, seat, text, ref=ref, fyi=True, item_id=item)
        else:
            inbox.send(sender or SWARM, seat, text, ref=ref, item_id=item)
    except store.DuplicateItem:
        return True
    except (OSError, StoreError, store.InboxError) as exc:
        print(f"[agenti] master login {what} not delivered to {slug}: {exc}", file=sys.stderr)
        return False
    return True


def _send(text: str, key: str, slug: str) -> bool:
    host = socket.gethostname()
    item = "login-warning-" + hashlib.sha256(repr((host, slug, key)).encode()).hexdigest()
    return _deliver(slug, item, f"inbox-escalation:login-warning:{host}:{key}", text, "warning")


def warn_refused(slug: str, number: int, account: str, marked: str) -> bool:
    """Leave one item at the front door seat of ``slug`` for the login ``marked`` of slot ``number`` whose renewal
    key the service refused. Its id is fixed by swarm, slot and login, so every machine and pass sends the same one."""
    item = "login-refused-" + hashlib.sha256(repr((slug, number, marked)).encode()).hexdigest()
    text = REFUSAL.format(number=number, account=account, marked=marked)
    return _deliver(slug, item, f"inbox-escalation:login-refused:{number}:{marked}", text, "refusal")


def warn_unplaced(slug: str, number: int, account: str, path: Path) -> bool:
    """Leave one item at the front door seat of ``slug`` for the login kept in ``path``. Its id is fixed by swarm,
    machine and file, so every pass sends the same one."""
    host = socket.gethostname()
    item = "login-unplaced-" + hashlib.sha256(repr((host, slug, str(path))).encode()).hexdigest()
    text = LEFT.format(number=number, account=account, path=path)
    return _deliver(slug, item, f"inbox-escalation:login-unplaced:{host}:{number}:{path.name}", text, "file")


def screen_item(slug: str, name: str, since: float) -> str:
    """The id of the one item an episode of a session that shows Login expired leaves, the same on every beat."""
    return "login-screen-" + hashlib.sha256(repr((slug, name, int(since))).encode()).hexdigest()


def shown(slug: str, name: str, since: float, text: str) -> bool:
    """Leave ``text`` at the front door seat of ``slug`` for the session ``name`` that shows Login expired since
    ``since``, under the session's own name, which the inbox relay takes from the machine that runs it."""
    ref = f"inbox-escalation:login-screen:{name}"
    return _deliver(slug, screen_item(slug, name, since), ref, text, "screen", name)


def moved(slug: str, name: str, number: int, account: str, text: str) -> bool:
    """Leave ``text`` as one information line at the front door seat of ``slug`` for the session ``name`` whose login
    on slot ``number`` was replaced under it by one of ``account``, under the session's own name. Its id is fixed by
    session, slot and account, so a record written again tells nobody twice."""
    item = "login-moved-" + hashlib.sha256(repr((slug, name, number, account)).encode()).hexdigest()
    return _deliver(slug, item, f"inbox-escalation:login-moved:{name}", text, "move", name, fyi=True)


def date(expires: int | None) -> str:
    return "unknown" if expires is None else time.strftime(DATE, time.gmtime(expires / 1000))


def _warn(number: int, account: str, slugs: Sequence[str]) -> None:
    expires, now = login.refresh_expires(number), time.time() * 1000
    if expires is None or expires - now > WARN_MS:
        return
    ends = "ends" if expires > now else "ended"
    key = f"{number}:{account}:{expires}:{ends}"
    path = login.root(number) / WARNING
    told = _told(path, key)
    others = [f"slot {found}" for found in login.logins() if found != number and not login.failed(found)]
    person = f" {PERSON}" if renewal.needs_person(number) else ""
    text = (
        f"Master login slot {number} ({account}) on {socket.gethostname()} {ends} at {date(expires)}. Using the login "
        f"does not move that date: a master can start on it afterwards only after a new sign in with agentihooks "
        f"claude login --master --slot {number} --renew, also while a master holds the slot. On this computer: "
        f"{renewal.tried(number)}.{person} Other stored logins: {', '.join(others) or 'none'}."
    )
    for slug in slugs:
        if slug not in told and _send(text, key, slug):
            told.append(slug)
            path.write_text(json.dumps({"key": key, "told": told}))


def warn_ahead(slugs: Sequence[str] | None = None) -> None:
    """Warn the front door master seat of each named swarm, else of this session's, of each stored master login whose
    stored end date is within WARN_MS and again once it has ended, and record the dates read. It only reads the logins:
    it never calls Claude and takes no slot's lock."""
    home = Path(hooks_config.AGENTIHOOKS_HOME)
    named = [os.environ["AGENTIHOOKS_SWARM"]] if slugs is None else slugs
    with (home / "login-warning.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = login.logins()
        rows = [
            {"slot": number, "account": account, "ends": date(login.refresh_expires(number))}
            for number, account in found.items()
        ]
        at = time.strftime(DATE, time.gmtime(time.time()))
        (home / CHECK).write_text(json.dumps({"at": at, "logins": rows}) + "\n")
        for number, account in found.items():
            _warn(number, account, named)
