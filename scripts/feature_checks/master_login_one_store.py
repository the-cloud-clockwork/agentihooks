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
NONE = "no stored master login on this machine, or no OpenBao address and token"


def fault(record: Mapping[str, str], local: Mapping[str, object], now: float) -> str:
    """Why a slot breaks the one login rule against its record, empty when it holds."""
    kept = login.stored_grant(record)
    if not kept:
        return ""
    if local.get(login.RENEWAL) and (record.get("renewer") or login.machine()) != login.machine():
        return SECOND_RENEWER
    if not local.get("accessToken"):
        return EMPTIED
    if login.order(local) < login.order(kept) and login.order(local)[1] <= now * 1000:
        return ENDED
    return ""


def main(environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    bao = openbao_kv.from_env(environ)
    slots = sorted(login.logins()) if bao is not None else []
    if bao is None or not slots:
        print(NONE)
        return 0
    failed = 0
    for number in slots:
        record = login.stored(bao, number)
        here, kept = login.marks(bao, number)
        found = fault(record, login.slot_grant(number), time.time())
        failed += bool(found)
        print(f"{'FAIL' if found else 'ok'}: slot {number}: here {here}; stored {kept}{': ' + found if found else ''}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
