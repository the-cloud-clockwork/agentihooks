"""The local swarm stack's settings: one generated .env kept across runs and the client settings derived from it."""

import os
import secrets
import shlex
import socket
from pathlib import Path

BIND = "127.0.0.1"
STACK_NATS = "nats:4222"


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


def settings(env_file: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    values = read_env(env_file)
    selected = {
        key: environ[key]
        for key in ("AGENTIHOOKS_SWARM_DATABASE_URL", "AGENTIHOOKS_SWARM_REDIS_URL")
        if environ and environ.get(key) and values.get(key) != environ[key]
    }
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
    if missing or selected:
        values.update(missing)
        write_private(env_file, "".join(f"{key}={value}\n" for key, value in values.items()))
    env_file.chmod(0o600)
    return values


def nats_url(values: dict[str, str], address: str) -> str:
    """The stack's NATS at address, with the login its published port asks for."""
    return f"nats://swarm:{values['SWARM_NATS_PASSWORD']}@{address}"


def client_env(values: dict[str, str]) -> str:
    """What a shell of this host needs to use the stack: the Redis the settings name, else the stack's own NATS."""
    text = f"AGENTIHOOKS_DEPLOYMENT=compose\nLEDGER_URL=http://{BIND}:{values['SWARM_PORT']}\n"
    if redis_url := values.get("AGENTIHOOKS_SWARM_REDIS_URL"):
        text += f"AGENTIHOOKS_SWARM_REDIS_URL={shlex.quote(redis_url)}\n"
    else:
        url = values["SWARM_BUS_URL"]
        if url == nats_url(values, STACK_NATS):
            url = nats_url(values, f"{BIND}:{values['SWARM_NATS_PORT']}")
        text += f"AGENTIHOOKS_SWARM_STORE=records\nAGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={shlex.quote(url)}\n"
    if database := values.get("AGENTIHOOKS_SWARM_DATABASE_URL"):
        text += f"AGENTIHOOKS_SWARM_DATABASE_URL={shlex.quote(database)}\n"
    return text
