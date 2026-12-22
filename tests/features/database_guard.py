"""Keep every test run off the shared ledger: a Postgres database that is not on this machine and the ledger servers.

Installed by the root and the feature suite conftests. A connection to another host is refused and recorded,
and the root conftest fails the test that asked for it even when the code under test swallowed the refusal.
"""

import ipaddress
import os
from typing import Any

import psycopg2
from psycopg2 import extensions

REFUSAL = "a test reached for a database that is not on this machine"
LEDGER_SERVERS = ("AGENTIHOOKS_HOSTED_LEDGER_URL", "LEDGER_URL", "SWARM_URL")
driver: Any = psycopg2
refused: list[str] = []
_connect = driver._connect


class RemoteDatabase(RuntimeError):
    pass


def _local(host: str) -> bool:
    if host == "localhost" or host.startswith("/"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def remote(address: str) -> bool:
    found = extensions.parse_dsn(address)
    named = f"{found.get('host') or os.environ.get('PGHOST', '')},{found.get('hostaddr', '')}"
    return any(not _local(host) for host in named.split(",") if host)


def _guarded(address: str, *args: Any, **settings: Any) -> Any:
    if remote(address):
        refused.append(REFUSAL)
        raise RemoteDatabase(REFUSAL)
    return _connect(address, *args, **settings)


def drop_session_settings() -> None:
    """Drop the settings of the agent session a run starts from, after swarm_v2_isolation read the live roots there.

    Collection imports hooks.config, which fills every unset name from ~/.agentihooks/*.env and leaves an empty one
    alone, so the database address stays as an empty value.
    """
    for name in [name for name in os.environ if name.startswith("AGENTIHOOKS_")]:
        del os.environ[name]
    os.environ["AGENTIHOOKS_SWARM_DATABASE_URL"] = ""


def install() -> None:
    """Refuse a database elsewhere and forget every ledger server, with empty values for the same reason."""
    driver._connect = _guarded
    os.environ.update(dict.fromkeys(LEDGER_SERVERS, ""))
