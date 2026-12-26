"""The clock of the stored claude ai logins: it starts the renewal of one that ends within seven days or was refused.

The hourly check only reads files and starts this module as a process of its own, which signs one slot in again.
"""

import fcntl
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from scripts import master_claude_login as login
from scripts import master_login_browser, openbao_kv, operator_env
from scripts import master_login_renewal as renewal

RENEW_MS = 7 * 24 * 3600 * 1000
GAP_S = 6 * 3600
LOCK = "login-clock.lock"
ROOT = Path(__file__).resolve().parents[2]
UNCHANGED = "[agenti] master login slot {number} is unchanged: {reason}"
LACKS = "[agenti] {at} master login slot {number} is due and its browser cannot start here, missing: {lacks}"


def due(now: float) -> list[int]:
    """The slots to sign in again at ``now``: a refused login first, then the one that ends first. A slot tried within
    the last six hours waits."""
    waiting: list[tuple[bool, int, int]] = []
    for number in login.logins():
        found, ends, refused = renewal.last_try(number), login.refresh_expires(number), login.refused(number)
        near = ends is not None and ends - now * 1000 <= RENEW_MS
        if (near or refused) and (found is None or now - found["at"] >= GAP_S):
            waiting.append((not refused, ends or 0, number))
    return [number for *_, number in sorted(waiting)]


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


def start() -> bool:
    """Start the renewal of a due slot whose browser is on this machine, and wait for nothing."""
    waiting = due(time.time())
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


def shown(number: int) -> dict[str, object]:
    """What the page shows of slot ``number``: its end, its last try and the result, each only where it is known."""
    ends, found = login.refresh_expires(number), renewal.last_try(number)
    tried = {"tried": int(found["at"] * 1000), "result": found["result"]} if found else {}
    return {**({"ends": ends} if ends else {}), **tried}


def _settled(environ: Mapping[str, str]) -> int | None:
    """The slot to sign in again once this machine took every login another one stored for a due slot."""
    for _ in login.numbers():
        number = _chosen(environ)
        if number is None or login.sync(environ, number) != login.TAKE:
            return number
    return None


def main() -> int:
    """Sign one due slot in again, unless a process of the clock already does."""
    with (Path(login.hooks_config.AGENTIHOOKS_HOME) / LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        number = _settled(os.environ)
        if number is None:
            return 0
        try:
            print(renewal.renew(number, os.environ, renewal.by_browser))
        except (login.LoginRefused, openbao_kv.OpenBaoError) as exc:
            print(UNCHANGED.format(number=number, reason=exc), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
