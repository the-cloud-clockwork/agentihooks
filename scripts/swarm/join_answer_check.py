"""The fresh session check that a hive joining a stack on its own NATS, with no signer, is given its store and bus."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

STACK = {
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": "nats://probe:4222",
    "AGENTIHOOKS_BUS_CREDENTIALS": "openbao:probe",
}
LOGIN = {**STACK, "AGENTIHOOKS_BUS_URL": "nats://probe:probe@probe:4222"}
SAVED = {**STACK, "AGENTIHOOKS_BUS_BIND": "1"}


def _saved(settings: dict[str, str]) -> dict[str, str | None]:
    """The store and bus lines a member saves from the answer of an endpoint with these settings."""
    from dotenv import dotenv_values

    from scripts.hive import auth, cli, server

    with patch.dict(os.environ, settings), patch.object(auth, "refresh", return_value={"id": "probe", "name": ""}):
        grant = server._grant(cast(Any, None), "probe", None)
    with TemporaryDirectory() as folder, patch.object(cli, "_post", return_value=grant):
        cli.refresh_env(
            {
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_HIVE_URL": "https://probe",
                "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "probe",
            }
        )
        saved = dotenv_values(Path(folder) / auth.ENV_FILE, interpolate=False)
    return {name: value for name, value in saved.items() if name in SAVED}


def sends_own_bus() -> bool:
    """Whether the member saves the stack's own settings, and none of them once the address holds a login."""
    return _saved(STACK) == SAVED and _saved(LOGIN) == {}
