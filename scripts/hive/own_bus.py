"""The store and bus settings a stack on its own NATS, with no NATS signer, gives the hives that join it."""

from collections.abc import Mapping
from typing import Any

from scripts.events.config import (
    BACKEND_ENV,
    CREDENTIALS_ENV,
    OPENBAO_SCHEME,
    SCOPED_ENV,
    URL_ENV,
    on_records,
)

FIELDS = frozenset({"swarm_store", "bus_url", "bus_bind", "bus_scoped", "bus_credentials"})


def _on_own_nats(environ: Mapping[str, str]) -> bool:
    return environ.get(BACKEND_ENV) == "nats" and bool(environ.get(URL_ENV)) and on_records(environ)


def withheld(environ: Mapping[str, str]) -> str:
    """The name of the setting whose login keeps this stack's settings out of the answer, empty when none does."""
    if not _on_own_nats(environ):
        return ""
    if "@" in environ[URL_ENV]:
        return URL_ENV
    login = environ.get(CREDENTIALS_ENV)
    return CREDENTIALS_ENV if login and not login.startswith(OPENBAO_SCHEME) else ""


def answer(environ: Mapping[str, str]) -> dict[str, Any]:
    """What the process's own settings say of the stack; a login only as its OpenBao reference."""
    if not _on_own_nats(environ) or withheld(environ):
        return {}
    found: dict[str, Any] = {"swarm_store": "records", "bus_url": environ[URL_ENV], "bus_bind": True}
    if environ.get(SCOPED_ENV) == "1":
        found["bus_scoped"] = True
    if environ.get(CREDENTIALS_ENV):
        found["bus_credentials"] = environ[CREDENTIALS_ENV]
    return found


def kept(
    grant: dict[str, Any], settings: Mapping[str, str], environ: Mapping[str, str], saved: Mapping[str, str]
) -> dict[str, Any]:
    """The answer beside what the member already names: the address of its invite or hive.env replaces the sent one, and
    an address its host sets elsewhere leaves none of the sent settings."""
    if "swarm_store" not in grant:
        return grant
    if named := settings.get(URL_ENV):
        return {**grant, "bus_url": named}
    if environ.get(URL_ENV) in (None, "", saved.get(URL_ENV)):
        return grant
    return {field: value for field, value in grant.items() if field not in FIELDS}
