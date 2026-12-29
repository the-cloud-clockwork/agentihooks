from unittest.mock import Mock


def skipped() -> bool:
    """Whether a hive step skips and names an inbox contention, needs no reconnect for it and raises any other error."""
    from scripts.hive.daemon_failures import WriteFailures
    from scripts.inbox.receipts import DispatchError, InboxContention

    writes = WriteFailures()
    try:
        kept = not writes.step("probe", Mock(side_effect=InboxContention("probe")))
    except InboxContention:
        return False
    if not kept or writes.transport is not None or writes.active["probe"]["count"] != 1:
        return False
    try:
        writes.step("probe", Mock(side_effect=DispatchError("probe")))
    except DispatchError:
        return writes.step("probe", lambda: None) and not writes.active
    return False


check = skipped
