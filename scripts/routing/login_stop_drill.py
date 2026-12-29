"""The live test that a restart of the hive service keeps a login that renews: it waits for the next renewal of one slot,
restarts the service in the middle of it and reads the login afterwards, by dates alone.

It refuses a slot a master or a slave of this machine runs on, and the slot the masters use now. It starts no renewal.
"""

import argparse
import subprocess
import sys
import time
from collections.abc import Callable

from scripts import master_claude_login as login
from scripts import terminate_agent

SERVICE = ["systemctl", "--user", "restart", "agentihooks-hive.service"]
HELD = "slot {number} is refused: {names} runs on it"
CURRENT = "slot {number} is refused: the masters use it now"
EMPTY = "slot {number} holds no login that can be renewed here"
QUIET = "slot {number} did not renew within {seconds:.0f} seconds; nothing was restarted"
LOST = "slot {number} was not renewed after the restart: {found}"
SETTLE_S = 180.0


def names(number: int) -> set[str]:
    """The masters and slaves of this machine that hold slot ``number`` or whose session reads its login."""
    store = (str(login.home(number)),)
    reading = {
        found.name
        for found in terminate_agent.sessions()
        if terminate_agent.agent_environ(found.process.pid, login.SELECTORS[1:]) == store
    }
    held = reading | set(login.holders(login.root(number)))
    return {name for name in held if name.partition("@")[0] in login.SEATS}


def refusal(number: int) -> str:
    """Why slot ``number`` takes no live test; empty when it may."""
    if held := names(number):
        return HELD.format(number=number, names=", ".join(sorted(held)))
    if number == login.current(login.logins(), login.kept()):
        return CURRENT.format(number=number)
    return "" if login.slot_grant(number).get("accessToken") else EMPTY.format(number=number)


def drill(number: int, wait_s: float, restart: Callable[[], object]) -> str:
    """Restart the service in the next renewal of slot ``number``; empty when the login came out of it renewed."""
    if why := refusal(number):
        return why
    lock, before = login.keeper_folder(number) / login.REFRESH_LOCK, login.order(login.slot_grant(number))[1]
    ends = time.monotonic() + wait_s
    while not lock.exists():
        if time.monotonic() >= ends:
            return QUIET.format(number=number, seconds=wait_s)
        time.sleep(0.02)
    if why := refusal(number):
        return why
    restart()
    ends = time.monotonic() + SETTLE_S
    while not _renewed(number, before):
        if time.monotonic() >= ends:
            return LOST.format(number=number, found=login.mark(login.slot_grant(number)))
        time.sleep(0.5)
    return ""


def _renewed(number: int, before: int) -> bool:
    grant = login.slot_grant(number)
    return bool(grant.get("accessToken")) and login.order(grant)[1] > before


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", type=int, required=True, choices=list(login.numbers()))
    parser.add_argument("--wait", type=float, default=600.0, help="seconds to wait for the renewal")
    args = parser.parse_args(argv)
    why = drill(args.slot, args.wait, lambda: subprocess.run(SERVICE, check=True, timeout=120))
    print(why or f"slot {args.slot} kept its login: {login.mark(login.slot_grant(args.slot))}")
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
