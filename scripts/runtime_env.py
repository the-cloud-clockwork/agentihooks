import re
from collections.abc import Callable, Mapping
from pathlib import Path
from shlex import quote

KEY = "LANGFUSE_MCP_URL"
START = "# BEGIN agentihooks sampler environment"
END = "# END agentihooks sampler environment"
STORE, REDIS = "AGENTIHOOKS_SWARM_STORE", "AGENTIHOOKS_SWARM_REDIS_URL"
HIVE_REDIS = "AGENTIHOOKS_HIVE_REDIS_URL"
STORE_NAMES = frozenset(
    {
        STORE,
        "AGENTIHOOKS_SWARM_STORE_CREATE",
        REDIS,
        HIVE_REDIS,
        "REDIS_URL",
        "AGENTIHOOKS_STATE_BACKEND",
        "AGENTIHOOKS_BUS",
        "AGENTIHOOKS_BUS_URL",
        "AGENTIHOOKS_BUS_CREDENTIALS",
        "AGENTIHOOKS_BUS_BIND",
        "AGENTIHOOKS_BUS_SCOPED",
        "AGENTIHOOKS_BUS_SWARMS",
        "AGENTIHOOKS_BUS_REPLICAS",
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
    from scripts.events.config import CREDENTIALS_ENV, INLINE_CREDENTIALS
    from scripts.swarm_ledger.ledger_link import local_mode

    held = {name: environ.get(name, "") for name in sorted(names)}
    redis = ("" if local_mode(environ) else held[HIVE_REDIS]) or held[REDIS]
    store = held[STORE] or ("redis" if redis else "records")
    on_nats = held["AGENTIHOOKS_BUS"] == "nats" and held["AGENTIHOOKS_BUS_URL"]
    if not (on_nats if store == "records" else redis):
        needed = "AGENTIHOOKS_BUS=nats and AGENTIHOOKS_BUS_URL" if store == "records" else REDIS
        other = f", or {REDIS} for a proof on its own Redis" if store == "records" else ""
        raise ValueError(
            f"proof swarm {environ['AGENTIHOOKS_SWARM']} names no store of its own, and a proof never opens the live "
            f"one; set {needed}{other}"
        )
    if held[CREDENTIALS_ENV].startswith(INLINE_CREDENTIALS):
        raise ValueError(
            f"{CREDENTIALS_ENV} of proof swarm {environ['AGENTIHOOKS_SWARM']} holds the credentials themselves; "
            "name a file or an OpenBao record"
        )
    return {**held, STORE: store, REDIS: redis, HIVE_REDIS: ""}


def shell_kept(environ: Mapping[str, str]) -> set[str]:
    """The shell values the runtime env files never replace: the launch profile, and the store settings a proof swarm
    launcher exported, so the session it starts opens the proof's store rather than the shared one."""
    return (set(proof_names(environ)) & set(environ)) | ({"AGENTIHOOKS_PROFILE"} & set(environ))
