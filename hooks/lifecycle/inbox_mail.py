"""The mail of sessions this host saw end: the sweep withdraws their pending inbox items, since only this host's
session registry holds the evidence that they are gone."""

import os


def sweep_mail(act: bool) -> dict[str, object]:
    """The pending items of ended sessions past the retry window, withdrawn when acting. Any failure is reported
    as skipped, so the mail never stops the rest of the sweep."""
    from scripts.inbox import addresses, wake
    from scripts.inbox.store import connect, now_ms

    try:
        window: int = wake.window_ms(os.environ)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        items = addresses.settle_ended(connect(dict(os.environ)), act, now_ms(), window)
    except Exception as error:
        return {"skipped": str(error)}
    return {"withdrawn" if act else "pending": items}
