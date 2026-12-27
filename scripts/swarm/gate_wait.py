"""The one wait of a process that starts on the swarm's records.

After a power loss the record streams can stand without a leader until the stream keeper has repaired them and opened
their gate again. A process that ends meanwhile is started again after a pause that grows to five minutes, and stays
away that long after the records are back. One that waits here goes on within PAUSE_CAP_S of the open gate.
"""

import sys
import time
from collections.abc import Callable

from scripts.inbox.old_volume import OldKeys
from scripts.storage.errors import LoginRefused, NoSettings, StoreGone, StoreSilent

PAUSE_S, PAUSE_CAP_S = 1.0, 5.0
STAYS = (LoginRefused, OldKeys, NoSettings)


def away(error: BaseException) -> bool:
    """Whether the records did not answer or their gate is not open, as the error or its cause says. A refused login,
    an empty store beside its old volume and missing settings stay as they are however long a process waits."""
    cause = error if isinstance(error, (StoreGone, StoreSilent)) else error.__cause__
    return isinstance(cause, (StoreGone, StoreSilent)) and not isinstance(cause, STAYS)


def reached[T](
    opens: Callable[[], T],
    who: str,
    sleep: Callable[[float], None] | None = None,
    away: Callable[[BaseException], bool] = away,
) -> T:
    """What `opens` returns, asked again for as long as what it needs is away; any other error ends the start."""
    pause, since = PAUSE_S, time.monotonic()
    while True:
        try:
            found = opens()
        except Exception as exc:
            if not away(exc):
                raise
            print(f"{who}: waiting for as long as it takes, next try after {pause:.0f}s: {exc}", file=sys.stderr)
            sys.stderr.flush()
            (sleep or time.sleep)(pause)
            pause = min(pause * 2, PAUSE_CAP_S)
            continue
        if pause > PAUSE_S:
            waited = time.monotonic() - since
            print(f"{who}: what it waited for answers after {waited:.0f}s", file=sys.stderr)
        return found
