"""Live check that every master login slot on this machine holds the one login of its OpenBao record, read from the
machine's own slot folders and the record. It prints digests and times, never a key, and changes nothing."""

import os
import sys
import time
from collections.abc import Mapping

from scripts import master_claude_login as login
from scripts import openbao_kv

SECOND_RENEWER = "holds the renewal key though the record names another renewer"
EMPTIED = "holds a login file without an access key while the record holds a login"
ENDED = "holds a login whose access ended while the record holds a newer one"
LOST = "holds a login whose access ended under a live session"
IDLE = "no session on it"
NONE = "no stored master login on this machine, or no OpenBao address and token"


def fault(record: Mapping[str, str], local: Mapping[str, object], now: float, used: bool = False) -> str:
    """Why a slot breaks the one login rule against its record, or holds an ended login while a session here reads
    it; empty when it holds."""
    kept = login.stored_grant(record)
    ended = bool(local.get("accessToken")) and login.order(local)[1] <= now * 1000
    if kept and local.get(login.RENEWAL) and (record.get("renewer") or login.machine()) != login.machine():
        return SECOND_RENEWER
    if kept and not local.get("accessToken"):
        return EMPTIED
    if kept and ended and login.after(kept, local):
        return ENDED
    return LOST if ended and used else ""


def main(environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    bao = openbao_kv.from_env(environ)
    slots = sorted(login.logins()) if bao is not None else []
    if bao is None or not slots:
        print(NONE)
        return 0
    failed, now = 0, time.time()
    for number in slots:
        record = login.stored(bao, number)
        here, kept = login.marks(bao, number)
        local = login.slot_grant(number)
        found = fault(record, local, now, login.in_use(number))
        failed += bool(found)
        idle = IDLE if not found and local.get("accessToken") and login.order(local)[1] <= now * 1000 else ""
        state, note = "FAIL" if found else "ended" if idle else "ok", found or idle
        print(f"{state}: slot {number}: here {here}; stored {kept}{': ' + note if note else ''}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
