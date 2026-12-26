"""The fresh session checks that a hive joining a stack on its own NATS, with no signer, is given its store and bus."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

STACK = {
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": "nats://probe:4222",
}
REFERENCE = {"AGENTIHOOKS_BUS_CREDENTIALS": "openbao:probe"}
LOGIN = {**STACK, "AGENTIHOOKS_BUS_URL": "nats://probe:probe@probe:4222"}
BOUND = {"AGENTIHOOKS_BUS_BIND": "1"}
NAMES = {**STACK, **REFERENCE, **BOUND}.keys()


def _saved(settings: dict[str, str]) -> dict[str, str | None]:
    from dotenv import dotenv_values

    from scripts.hive import auth, cli, server

    endpoint: Any = server
    with patch.dict(os.environ, settings), patch.object(auth, "refresh", return_value={"id": "probe", "name": ""}):
        grant = endpoint._grant(None, "probe", None)
    with TemporaryDirectory() as folder, patch.object(cli, "_post", return_value=grant):
        cli.refresh_env(
            {
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_HIVE_URL": "https://probe",
                "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "probe",
            }
        )
        saved = dotenv_values(Path(folder) / auth.ENV_FILE, interpolate=False)
    return {name: value for name, value in saved.items() if name in NAMES}


def sends_own_bus() -> bool:
    """Whether the member saves the stack's own settings, and none of them once the address holds a login."""
    plain = {**STACK, "AGENTIHOOKS_BUS_CREDENTIALS": ""}
    signed = {**STACK, **REFERENCE}
    return _saved(plain) == {**STACK, **BOUND} and _saved(signed) == {**signed, **BOUND} and _saved(LOGIN) == {}


def names_password() -> bool:
    """Whether the shipped stack hands its processes a login by reference, and a reader signs in with the password."""
    from scripts import openbao_kv
    from scripts.events.config import BusConfig
    from scripts.swarm import stack_init

    overlay = stack_init.BUNDLED / stack_init.BUS_LOGIN
    handed = overlay.is_file() and "AGENTIHOOKS_BUS_CREDENTIALS: ${SWARM_BUS_CREDENTIALS:?" in overlay.read_text()
    environ = {**STACK, **REFERENCE, openbao_kv.URL_ENV: "https://probe", openbao_kv.TOKEN_ENV: "probe"}
    with patch.object(openbao_kv, "read", return_value=({"credentials": "probe:probe"}, 1)):
        found = BusConfig.from_environ(environ)
    return handed and (found.url, found.credentials) == (LOGIN["AGENTIHOOKS_BUS_URL"], None)
