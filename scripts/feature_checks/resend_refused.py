"""Live check that the installed resend step of a hive sends the typed time of a later master when the store refuses an
earlier one, and asks a store that does not answer once, played over two masters kept in a temporary home."""

import io
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SLUG, AT = "probe", 1_000_000
REFUSED, LATER = "master@abcdef-0001", "master@abcdef-0002"


def goes_on() -> bool:
    """Whether a refused master is logged with its reason and fails the step once the later one is sent, and a silent
    store is asked once."""
    from scripts.storage.errors import StoreRefused, StoreSilent
    from scripts.swarm.store import IdentityConflict

    asked, raised, logged = _pass(IdentityConflict("stale identity"))
    told = REFUSED in logged and "stale identity" in logged and isinstance(raised, StoreRefused)
    silent = StoreSilent("no answer")
    return told and asked == [REFUSED, LATER] and _pass(silent)[:2] == ([REFUSED], silent)


def _pass(error: Exception) -> tuple[list[str], Exception | None, str]:
    """The masters one pass asked the store for while it answers the first with ``error``, how it failed and its log."""
    from hooks import config
    from scripts.storage.errors import StoreError
    from scripts.swarm import idle, typed_time
    from scripts.swarm.store import SwarmError

    asked: list[str] = []
    raised: Exception | None = None

    def prompted(_redis: object, _slug: str, name: str, _at: int) -> None:
        asked.append(name)
        if name == REFUSED:
            raise error

    log = io.StringIO()
    with (
        TemporaryDirectory() as home,
        patch.object(config, "AGENTIHOOKS_HOME", Path(home)),
        patch.object(idle, "prompted", prompted),
        redirect_stderr(log),
    ):
        for name in (REFUSED, LATER):
            typed_time.keep(SLUG, name, AT)
        try:
            typed_time.resend(None)
        except (StoreError, SwarmError) as failure:
            raised = failure
    return asked, raised, log.getvalue()
