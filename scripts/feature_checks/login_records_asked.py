"""Live check that the installed record reader never asks the server for a bucket its own login may not read, and asks as
before with a login that may, over a stand in connection."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

BUCKET = "swarm-login-records"
ASKED = f"$JS.API.STREAM.INFO.KV_{BUCKET}"


def _asks(allowed: list[str] | None) -> tuple[list[str], bool]:
    """What one read of the clock asks with a login of these rights, none for no login, and whether it was refused."""
    from scripts.events import nkey
    from scripts.events.bus import StateRefused
    from scripts.inbox.records import Records

    asked: list[str] = []

    async def request(subject: str, *_args: Any, **_options: Any) -> SimpleNamespace:
        asked.append(subject)
        return SimpleNamespace(data=json.dumps({"ts": "2027-01-01T00:00:00+00:00"}).encode())

    credentials = None
    if allowed is not None:
        account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
        rights = {"type": "user", "version": 2, "pub": {"allow": allowed}}
        credentials = nkey.creds(nkey.encode_jwt(account, user.public, "reader", rights), user.seed)
    bus = SimpleNamespace(_config=SimpleNamespace(credentials=credentials), _nc=SimpleNamespace(request=request))
    try:
        Records(bus, BUCKET, asyncio.run).now_ms()
    except StateRefused:
        return asked, True
    return asked, False


def never_asked() -> bool:
    """Whether only the login that may not read the bucket is refused, and without a request."""
    refused = _asks(["$JS.API.STREAM.INFO.KV_swarm-records"])
    return refused == ([], True) and all(_asks(rights) == ([ASKED], False) for rights in ([ASKED], None))
