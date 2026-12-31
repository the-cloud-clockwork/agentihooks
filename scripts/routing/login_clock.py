"""The clock of the stored claude ai logins: it starts the renewal of one that ends within seven days or was refused.

The hourly check only reads files and starts this module as a process of its own, which signs one slot in again.
"""

import fcntl
import hashlib
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from itertools import count
from pathlib import Path
from typing import cast

from scripts import master_claude_login as login
from scripts import master_login_browser, master_login_history, openbao_kv, operator_env
from scripts import master_login_renewal as renewal
from scripts.routing import login_clock_holders as holders
from scripts.routing import login_clock_state as state
from scripts.routing import login_expiry, login_notices
from scripts.swarm import typed_time

RENEW_MS = 7 * 24 * 3600 * 1000
IN_USE_MS = 9 * 12 * 3600 * 1000
ANY_HOUR_MS = 7 * 12 * 3600 * 1000
QUIET_HOURS = range(2, 5)
TYPING_MS = 300_000
GAP_S = 6 * 3600
MINUTE = 21
WAITS = "login-waits.json"
LOCK = "login-clock.lock"
ROOT = Path(__file__).resolve().parents[2]
UNCHANGED = "[agenti] master login slot {number} is unchanged: {reason}"
LACKS = "[agenti] {at} master login slot {number} is due and its browser cannot start here, missing: {lacks}"
HELD = (
    "[agenti] {at} master login slot {number} is due, but sessions on this machine read it: its renewal waits until "
    "{until} at the latest, an hour more each time the operator has just typed"
)


def _ripe(now: float) -> list[int]:
    """The slots whose date or refusal asks for a new sign in at ``now``: a refused login first, then the one that ends
    first. A slot tried within the last six hours waits."""
    waiting: list[tuple[bool, int, int]] = []
    for number in login.logins():
        found, ends, refused = renewal.last_try(number), login.refresh_expires(number), login.refused(number)
        near = ends is not None and ends - now * 1000 <= RENEW_MS
        if (near or refused) and (found is None or now - found["at"] >= GAP_S):
            waiting.append((not refused, ends or 0, number))
    return [number for *_, number in sorted(waiting)]


def _open(ends: int, at: float, proven: bool) -> bool:
    """Whether the hour ``at`` may renew a login in use that ends at ``ends``: a quiet hour once a sign in has succeeded
    or the end is near, and any hour close to the end."""
    left = ends - at * 1000
    return left <= ANY_HOUR_MS or (proven or left <= IN_USE_MS) and time.gmtime(at).tm_hour in QUIET_HOURS


def held_back(now: float, observed: holders.Snapshot | None = None) -> dict[int, float]:
    observed = holders.snapshot() if observed is None else observed
    proven, typed = state.proven(), typed_time.last_any()
    typing = typed is not None and now * 1000 - typed < TYPING_MS
    found: dict[int, float] = {}
    for number in _ripe(now):
        if number in observed.protected or state.blocked(number):
            continue
        ends = login.refresh_expires(number)
        used = number in observed.readers or login.in_use(number)
        if not used:
            continue
        if ends is None:
            if typing:
                found[number] = now + 3600 - (now - MINUTE * 60) % 3600
            continue
        allowed = login.dead(number) or _open(ends, now, proven or number == 1)
        if allowed and not typing:
            continue
        following = now + 3600 - (now - MINUTE * 60) % 3600
        found[number] = next(
            at for at in count(following, 3600) if login.dead(number) or _open(ends, at, proven or number == 1)
        )
    return found


def due(now: float) -> list[int]:
    observed = holders.snapshot()
    held = held_back(now, observed)
    protected = observed.protected
    return [
        number for number in _ripe(now) if number not in held and number not in protected and not state.blocked(number)
    ]


def _chosen(environ: Mapping[str, str]) -> int | None:
    named = login.logins()
    return next((number for number in due(time.time()) if master_login_browser.held(named[number], environ)), None)


def _say_what_lacks(waiting: list[int], environ: Mapping[str, str]) -> None:
    """One line, names only, for each due slot whose browser a table of this machine names and that cannot start."""
    named = login.logins()
    at = time.strftime(renewal.DATE, time.gmtime(time.time()))
    for number in waiting:
        if lacks := master_login_browser.missing(named[number], environ):
            print(LACKS.format(at=at, number=number, lacks=", ".join(lacks)), file=sys.stderr)


def _say_what_waits(now: float) -> None:
    """One line for each login that waits, the first time it does."""
    path, named = Path(login.hooks_config.AGENTIHOOKS_HOME) / WAITS, login.logins()
    read = cast("Callable[[Path], dict[str, str]]", login._read)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    write = cast("Callable[[Path, dict[str, str]], None]", login._write)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    for number, by in held_back(now).items():
        told, key = read(path), f"{named[number]}:{login.refresh_expires(number)}"
        if told.get(str(number)) == key:
            continue
        at, until = (time.strftime(renewal.DATE, time.gmtime(moment)) for moment in (now, by))
        print(HELD.format(at=at, number=number, until=until), file=sys.stderr)
        write(path, {**told, str(number): key})


def _move_notices(now: float) -> None:
    observed = holders.snapshot()
    named = login.logins()
    for number, reason in observed.protected.items():
        ends = login.refresh_expires(number)
        if ends is None or ends - now * 1000 > RENEW_MS:
            continue
        for slug in observed.slugs:
            key = f"move:{slug}:{named[number]}:{ends}"
            if state.told(key):
                continue
            text = (
                f"Login slot {number} is protected by {reason} and expires {login_expiry.date(ends)}. "
                "Move the masters and slaves to another login before it ends; the clock will leave this slot alone."
            )
            item = "login-clock-move-" + hashlib.sha256(key.encode()).hexdigest()
            if login_expiry._deliver(slug, item, key, text, "move warning"):  # pyright: ignore[reportPrivateUsage]
                state.tell(key)


def start() -> bool:
    """Start the renewal of a due slot whose browser is on this machine, and wait for nothing."""
    now = time.time()
    _move_notices(now)
    _say_what_waits(now)
    waiting = due(now)
    if not waiting:
        return False
    environ = dict(os.environ)
    operator_env.fill(environ)
    named = login.logins()
    master_login_browser.fill([named[number] for number in waiting], environ)
    _say_what_lacks(waiting, environ)
    if _chosen(environ) is None:
        return False
    subprocess.Popen(
        [sys.executable, "-m", "scripts.routing.login_clock"],
        cwd=ROOT,
        env=environ,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


def shown(number: int, read: Mapping[int, int], observed: holders.Snapshot | None = None) -> dict[str, object]:
    ends, found = login.refresh_expires(number), renewal.last_try(number)
    tried = {"tried": int(found["at"] * 1000), "result": found["result"]} if found else {}
    used = {"sessions": read[number]} if number in read else {}
    observed = holders.snapshot() if observed is None else observed
    protected = {"protected": observed.protected[number]} if number in observed.protected else {}
    until = held_back(time.time(), observed).get(number) if used and not protected else None
    waits = {"waits": int(until * 1000)} if until else {}
    stopped = {"stopped": True} if state.blocked(number) else {}
    return {**({"ends": ends} if ends else {}), **tried, **used, **waits, **protected, **stopped}


def _settled(environ: Mapping[str, str]) -> int | None:
    """The slot to sign in again once this machine took every login another one stored for a due slot."""
    for _ in login.numbers():
        number = _chosen(environ)
        if number is None or login.sync(environ, number) != login.TAKE:
            return number
    return None


def _sign_in() -> int:
    number = _settled(os.environ)
    if number is None:
        return 0
    observed = holders.snapshot()
    if number in observed.protected or state.blocked(number) or number in held_back(time.time(), observed):
        return 0
    state.begin(number, observed.readers.get(number, ()), time.time())
    try:
        print(renewal.renew(number, os.environ, renewal.by_browser))
        state.completed(number, time.time())
    except (login.LoginRefused, openbao_kv.OpenBaoError) as exc:
        why = "automatic renewal refused" if isinstance(exc, login.LoginRefused) else "automatic renewal store failure"
        master_login_history.record(login.root(number), "renewal-failed", why)
        print(UNCHANGED.format(number=number, reason=exc), file=sys.stderr)
        if renewal.needs_person(number):
            login_notices.check()
        return 1
    except Exception:
        master_login_history.record(login.root(number), "renewal-failed", "automatic renewal interrupted")
        raise
    return 0


def main() -> int:
    """Sign one due slot in again, unless a process of the clock or another machine already does."""
    with (Path(login.hooks_config.AGENTIHOOKS_HOME) / LOCK).open("a") as lock, ExitStack() as shared:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        try:
            shared.enter_context(state.alone())
        except login.LoginRefused as exc:
            print(f"[agenti] the login clock signs nothing in: {exc}", file=sys.stderr)
            return 0
        return _sign_in()


def command(args: list[str]) -> int:
    if not args:
        return main()
    if len(args) != 2 or args[0] != "--clear-stopped" or not args[1].isdigit():
        print("use --clear-stopped SLOT from a master session", file=sys.stderr)
        return 2
    number = int(args[1])
    actor = os.environ.get("AGENTIHOOKS_AGENT_NAME", "")
    if number not in login.numbers() or actor == "master":
        return 2
    try:
        state.clear(number, actor)
    except PermissionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(command(sys.argv[1:]))
