import os
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from scripts import openbao_kv
from scripts.hive import auth, own_bus, pod_identity, registry, server
from scripts.swarm_ledger import ledger_ca

SETTINGS = (
    "AGENTIHOOKS_BUS",
    "AGENTIHOOKS_BUS_URL",
    "AGENTIHOOKS_SWARM_URL",
    "AGENTIHOOKS_DEPLOYMENT",
    openbao_kv.URL_ENV,
    openbao_kv.TOKEN_ENV,
)
REQUIRED = ("AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL")
SCOPED = "AGENTIHOOKS_BUS_SCOPED"


def persist_deployment(home: Path) -> bool:
    from scripts.swarm.probe import ROOT

    path = home / auth.ENV_FILE
    if not path.is_file():
        return False
    text = path.read_text()
    saved = dotenv_values(stream=StringIO(text), interpolate=False)
    member = saved.get("AGENTIHOOKS_HIVE_ID")
    if not member or member == ROOT or "AGENTIHOOKS_DEPLOYMENT" in saved:
        return False
    with path.open("r+") as stream:
        stream.seek(0, 2)
        if not text.endswith("\n"):
            stream.write("\n")
        stream.write("AGENTIHOOKS_DEPLOYMENT=distributed\n")
    return True


def save(home: Path, url: str, grant: dict, settings: Mapping[str, str]) -> Path:
    from scripts.hive import master_services

    left_out = master_services.INPUTS if master_services.masterless(os.environ) else ()
    path = auth.write_env(home, url, grant)
    with path.open("a") as stream:
        for name in SETTINGS:
            if settings.get(name) and name not in left_out:
                stream.write(f"{name}={settings[name]}\n")
        if ledger_url := settings.get("AGENTIHOOKS_SWARM_URL"):
            stream.write(f"SWARM_URL={ledger_url}\n")
    return path


def enroll(path: Path, environ: Mapping[str, str]) -> str:
    from scripts.hive import cli

    try:
        with path.open() as stream:
            values = dotenv_values(stream=stream, interpolate=False)
    except OSError as exc:
        raise auth.HiveError(f"the invite file could not be read ({exc.strerror})") from exc
    if any(not values.get(name) for name in REQUIRED):
        raise auth.HiveError("the invite needs a hive id, endpoint and ledger credential")
    selected = {name: values[name] for name in (*REQUIRED, *SETTINGS) if values.get(name)}
    selected.setdefault("AGENTIHOOKS_DEPLOYMENT", "distributed")
    if any("\n" in value or "\r" in value for value in selected.values()):
        raise auth.HiveError("invite settings must each fit on one line")
    url = selected["AGENTIHOOKS_HIVE_URL"]
    credential = selected["AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"]
    body = {"ledger_credential": credential, **pod_identity.own(environ)}
    grant: dict[str, Any] = cli._post(url, server.REFRESH_PATH, body, "join", environ)
    if grant["id"] != selected["AGENTIHOOKS_HIVE_ID"]:
        raise auth.HiveError("the hive answered for a different invited member")
    home = registry.home(environ)
    unsigned = grant if grant.get("swarm_store") else {}
    bus = grant if grant.get("nats_credentials") else auth.kept_bus(home, grant["id"]) or unsigned
    if values.get(SCOPED) == "1" and bus and not bus.get("bus_scoped"):
        raise auth.HiveError("the hive offered an unscoped bus credential; ask its hub to list this member's swarms")
    grant = own_bus.kept(grant, selected, environ, cli._saved_env(environ))
    save(home, url, {**grant, "ledger_credential": credential}, selected)
    ledger_ca.place(home, grant.get("ledger_ca"), environ)
    return grant["id"]
