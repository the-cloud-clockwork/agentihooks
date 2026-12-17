"""The mail of sessions this host saw end: the sweep withdraws their pending inbox items, since only this host's
session registry holds the evidence that they are gone."""

import os


def sweep_mail(act: bool) -> dict[str, object]:
    """The pending items of ended sessions, withdrawn when acting; skipped while the swarm Redis is unreachable."""
    from scripts.inbox import addresses
    from scripts.inbox.store import InboxError, connect
    from scripts.swarm.store import store_errors

    try:
        items = addresses.settle_ended(connect(dict(os.environ)), act)
    except (InboxError, *store_errors()) as error:
        return {"skipped": str(error)}
    return {"withdrawn" if act else "pending": items}
