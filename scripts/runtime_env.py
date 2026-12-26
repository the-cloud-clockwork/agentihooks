import re
from collections.abc import Callable, Mapping
from pathlib import Path
from shlex import quote
from typing import Any, cast

from scripts.events import config

KEY = "LANGFUSE_MCP_URL"
START = "# BEGIN agentihooks sampler environment"
END = "# END agentihooks sampler environment"
_, REDIS, HIVE_REDIS = config.REDIS_ENVS
STORE_NAMES = frozenset(
    {
        config.STORE_ENV,
        config.CREATE_ENV,
        *config.REDIS_ENVS,
        config.BACKEND_ENV,
        config.URL_ENV,
        config.CREDENTIALS_ENV,
        config.BIND_ENV,
        config.SCOPED_ENV,
        config.SWARMS_ENV,
        config.REPLICAS_ENV,
        "AGENTIHOOKS_STATE_BACKEND",
        "AGENTIHOOKS_STATE_BUS_BUCKETS",
    }
)


def seed(seeder: Callable[[], list[str]], destination: Path, settings: dict) -> list[str]:
    added = seeder()
    environment = settings.get("env", {})
    endpoint = environment.get(KEY, settings.get("_agentihooks", {}).get("env", {}).get(KEY, ""))
    original = destination.read_text() if destination.exists() else ""
    body = original
    block = re.search(rf"(?ms)^{re.escape(START)}\n.*?^{re.escape(END)}(?:\n|$)", body)
    if block:
        body = body[: block.start()].rstrip() + "\n" + body[block.end() :].lstrip("\n")
    active = {
        line.strip().removeprefix("export ").partition("=")[0].strip()
        for line in body.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    if endpoint and KEY not in active:
        body = f"{body.rstrip()}\n\n{START}\n{KEY}={quote(endpoint)}\n{END}\n"
    if body != original:
        destination.write_text(body)
        destination.chmod(0o600)
    return added


def proof_names(environ: Mapping[str, str]) -> frozenset[str]:
    """The settings that say which store a proof swarm's process opens, which no env file may give it; none for a
    process of any other swarm."""
    from scripts.swarm.naming import PROOF_RE

    swarm = environ.get("AGENTIHOOKS_SWARM")
    return STORE_NAMES if swarm and PROOF_RE.fullmatch(swarm) else frozenset[str]()


def proof_store(environ: Mapping[str, str]) -> dict[str, str]:
    """Every store setting of a proof swarm's session, empty where the proof names none, so nothing fills it later;
    a proof that names no store of its own is refused. Nothing for any other swarm."""
    names = proof_names(environ)
    if not names:
        return {}
    from scripts.swarm_ledger import ledger_link

    swarm = environ["AGENTIHOOKS_SWARM"]
    held = {name: environ.get(name, "") for name in sorted(names)}
    redis = ("" if cast(Any, ledger_link).local_mode(environ) else held[HIVE_REDIS]) or held[REDIS]
    store = held[config.STORE_ENV] or ("redis" if redis else "records")
    on_nats = held[config.BACKEND_ENV] == "nats" and held[config.URL_ENV]
    if not (on_nats if store == "records" else redis):
        nats = f"{config.BACKEND_ENV}=nats and {config.URL_ENV}, or {REDIS} for a proof on its own Redis"
        raise ValueError(
            f"proof swarm {swarm} names no store of its own, and a proof never opens the live one; set "
            f"{nats if store == 'records' else REDIS}"
        )
    if held[config.CREDENTIALS_ENV].startswith(config.INLINE_CREDENTIALS):
        raise ValueError(
            f"{config.CREDENTIALS_ENV} of proof swarm {swarm} holds the credentials themselves; name a file or an "
            "OpenBao record"
        )
    return {**held, config.STORE_ENV: store, REDIS: redis, HIVE_REDIS: ""}


def shell_kept(environ: Mapping[str, str]) -> set[str]:
    """The shell values the runtime env files never replace: the launch profile, and the store settings a proof swarm
    launcher exported, so the session it starts opens the proof's store rather than the shared one."""
    return (set(proof_names(environ)) & set(environ)) | ({"AGENTIHOOKS_PROFILE"} & set(environ))
