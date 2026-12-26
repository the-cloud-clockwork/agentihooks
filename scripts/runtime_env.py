import json
import re
from collections.abc import Callable, Mapping
from io import StringIO
from pathlib import Path
from shlex import quote

from scripts.events import config

RETIRED_SETTINGS = Path(__file__).resolve().parents[1] / "profiles" / "_base" / "env.retired.json"
KEY = "LANGFUSE_MCP_URL"
START = "# BEGIN agentihooks sampler environment"
END = "# END agentihooks sampler environment"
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
        config.COPIED_STORES_ENV,
        "AGENTIHOOKS_STATE_BACKEND",
        "AGENTIHOOKS_STATE_BUS_BUCKETS",
    }
)


def retired() -> frozenset[str]:
    """The settings no code reads any more, which an install and hive setup take out."""
    return frozenset(json.loads(RETIRED_SETTINGS.read_text(encoding="utf-8")))


def without(body: str, names: frozenset[str]) -> tuple[str, list[str]]:
    """The env file text without the statements that set these names, and the names it held."""
    from dotenv.parser import parse_stream

    kept: list[str] = []
    dropped: set[str] = set()
    for statement in parse_stream(StringIO(body)):
        text = statement.original.string
        if statement.key in names:
            dropped.add(statement.key)
            text = text[: text.rfind("\n", 0, len(text) - len(text.lstrip())) + 1]
        kept.append(text)
    return "".join(kept), sorted(dropped)


def drop_retired(path: Path) -> str:
    """Take the retired settings out of the env file, name them without a value, and return the text it holds now."""
    from scripts.aicode_tokens import atomic_write

    if not path.exists():
        return ""
    body, dropped = without(path.read_text(encoding="utf-8"), retired())
    if dropped:
        atomic_write(path.resolve(), body.encode("utf-8"), 0o600)
        print(f"  [OK] Removed retired settings from {path}: {', '.join(dropped)}")
    return body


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
    swarm = environ["AGENTIHOOKS_SWARM"]
    held = {name: environ.get(name, "") for name in sorted(names)}
    if not config.on_records(held):
        raise ValueError(f"proof swarm {swarm} cannot start: {config.ON_REDIS}")
    if held[config.BACKEND_ENV] != "nats" or not held[config.URL_ENV]:
        raise ValueError(
            f"proof swarm {swarm} names no store of its own, and a proof never opens the live one; set "
            f"{config.BACKEND_ENV}=nats and {config.URL_ENV}"
        )
    if held[config.CREDENTIALS_ENV].startswith(config.INLINE_CREDENTIALS):
        raise ValueError(
            f"{config.CREDENTIALS_ENV} of proof swarm {swarm} holds the credentials themselves; name a file or an "
            "OpenBao record"
        )
    return {**held, config.STORE_ENV: "records", **dict.fromkeys(config.REDIS_ENVS, "")}


def shell_kept(environ: Mapping[str, str]) -> set[str]:
    """The shell values the runtime env files never replace: the launch profile, and the store settings a proof swarm
    launcher exported, so the session it starts opens the proof's store rather than the shared one."""
    return (set(proof_names(environ)) & set(environ)) | ({"AGENTIHOOKS_PROFILE"} & set(environ))
