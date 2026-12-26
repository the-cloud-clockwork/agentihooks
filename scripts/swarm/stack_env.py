"""The local swarm stack's settings: one generated .env kept across runs and the client settings derived from it."""

import hashlib
import os
import secrets
import shlex
import socket
from collections.abc import Mapping
from pathlib import Path

BIND = "127.0.0.1"
DATABASE_URL = "AGENTIHOOKS_SWARM_DATABASE_URL"
COPIED_DATABASE = "SWARM_SESSION_DATABASE_SHA256"
STACK_NATS = "nats:4222"
BUS_CREDENTIALS = "SWARM_BUS_CREDENTIALS"


def free_port(preferred: int) -> int:
    with socket.socket() as probe:
        try:
            probe.bind((BIND, preferred))
        except OSError:
            probe.bind((BIND, 0))
        return probe.getsockname()[1]


def write_private(path: Path, text: str) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(text)


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    lines = (line.partition("=") for line in path.read_text().splitlines() if not line.startswith("#"))
    return {key.strip(): value.strip() for key, sep, value in lines if sep}


def _digest(address: str) -> str:
    return hashlib.sha256(address.encode()).hexdigest()


def own_database(values: Mapping[str, str]) -> str:
    """The database the stack brings itself; empty when it names none or only holds the copy of a session's."""
    named = values.get(DATABASE_URL, "")
    return "" if _digest(named) == values.get(COPIED_DATABASE) else named


def session_database(values: Mapping[str, str], environ: Mapping[str, str]) -> dict[str, str]:
    """The settings that put the session's database in a stack that brings none; empty when the stack keeps its own."""
    general = environ.get(DATABASE_URL)
    if not general or own_database(values):
        return {}
    return {DATABASE_URL: general, COPIED_DATABASE: _digest(general)}


def settings(env_file: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    values = read_env(env_file)
    selected = session_database(values, environ or {})
    changed = selected.items() - values.items()
    values.update(selected)
    defaults = {
        "SWARM_DEPLOYMENT": lambda: "compose",
        "SWARM_BIND": lambda: BIND,
        "SWARM_HIVE_ID": lambda: "compose-controller",
        "SWARM_IMAGE_TAG": lambda: "release",
        "SWARM_NATS_PASSWORD": lambda: f"swarm-{secrets.token_urlsafe()}",
        "SWARM_PORT": lambda: str(free_port(8765)),
        "SWARM_NATS_PORT": lambda: str(free_port(4222)),
    }
    missing = {key: make() for key, make in defaults.items() if not values.get(key)}
    if not values.get("SWARM_BUS_URL"):
        missing["SWARM_BUS_URL"] = nats_url({**values, **missing}, STACK_NATS)
    if missing or changed:
        values.update(missing)
        write_private(env_file, "".join(f"{key}={value}\n" for key, value in values.items()))
    env_file.chmod(0o600)
    return values


def nats_url(values: dict[str, str], address: str) -> str:
    """The stack's NATS at address, with the login its published port asks for."""
    return f"nats://swarm:{values['SWARM_NATS_PASSWORD']}@{address}"


def client_env(values: dict[str, str]) -> str:
    """What a shell of this host needs to use the stack."""
    text = f"AGENTIHOOKS_DEPLOYMENT=compose\nLEDGER_URL=http://{BIND}:{values['SWARM_PORT']}\n"
    url = values["SWARM_BUS_URL"]
    if url == nats_url(values, STACK_NATS):
        url = nats_url(values, f"{BIND}:{values['SWARM_NATS_PORT']}")
    text += f"AGENTIHOOKS_SWARM_STORE=records\nAGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={shlex.quote(url)}\n"
    if login := values.get(BUS_CREDENTIALS):
        text += f"AGENTIHOOKS_BUS_CREDENTIALS={shlex.quote(login)}\n"
    if database := values.get(DATABASE_URL):
        text += f"{DATABASE_URL}={shlex.quote(database)}\n"
    return text
