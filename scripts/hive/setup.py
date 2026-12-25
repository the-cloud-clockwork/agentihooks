"""agentihooks hive setup: the workstation agent settings and the bundle origin into the hive settings record."""

import ipaddress
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from scripts import openbao_kv
from scripts.hive import auth, bundle_origin, linked_profiles, registry
from scripts.hive.config import TOKEN_PREFIXES

NOT_SETTINGS = (auth.ENV_FILE, "hive-container.env")
TICK_ONLY = frozenset({"SWARM_SECRET", "AGENTIHOOKS_LEDGER_AGENT_TOKEN"})
HOST_ONLY_BY_REASON = {
    "workstation ssh target": ("ANTON_HOST", "ANTON_USER"),
    "local test opt in": ("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN",),
    "local desktop audio": ("VOICE_ENABLED", "VOICE_API_KEY", "VOICE_SERVICE_URL"),
    "state admins of the workstation's hive join service": ("AGENTIHOOKS_HIVE_STATE_ADMIN_MEMBERS",),
    "only the workstation sends the slot smoke notice": ("AGENTIHOOKS_SLOT_SMOKE_NOTIFY",),
    "only the workstation sends the operator mail": ("SMTP_PASS", "SMTP_USER"),
    "the anton command of the workstation": ("AUTH_BROKER_API_KEY", "AUTH_BROKER_URL"),
    "Grafana scripts run by hand on the workstation": ("GRAFANA_API_KEY", "GRAFANA_URL"),
    "archived agenticore, no reader": (
        "AGENTICORE_HOOKS_S3",
        "AGENT_API_ENDPOINT",
        "AGENT_API_KEY",
        "AGENT_KEYS",
        "MEMORY_MIRROR_ENABLED",
        "MEMORY_MIRROR_REMOTE",
        "MEMORY_MIRROR_ROLE",
        "REST_KEYS",
        "STORAGE_SYNC",
    ),
    "archived agentibridge, no reader": ("MCP_AGENTIBRIDGE_API_KEY",),
    "removed autonomy check, no reader": ("AUTONOMY_BLOCK_MAX", "AUTONOMY_ENFORCER_ENABLED", "AUTONOMY_LOOKBACK"),
    "removed file read cache setting, no reader": ("FILE_READ_CACHE_BACKEND",),
    "no reader, a hive sets its git identity when it starts": ("GIT_USER_EMAIL", "GIT_USER_NAME"),
    "no reader, a hive signs in with the GITHUB_APP names": ("GITHUB_INSTALLATION_ID", "GITHUB_SECRET_ID"),
    "client no agent code calls": (
        "POSTGRES_HOST",
        "POSTGRES_NAME",
        "POSTGRES_PASSWORD",
        "POSTGRES_PORT",
        "POSTGRES_USERNAME",
        "STORAGE_URL",
    ),
    "other services, not read by agents": ("DATABASE_URL", "MEDIAGEN_API_KEY", "MEDIAGEN_URL"),
    "vector store service, not read by agents": (
        "BEDROCK_RETRIES",
        "EMBEDDING_HOST",
        "EMBED_MODEL_ID",
        "LOG_QUERY",
        "LOG_RAG",
        "RERANK_MODEL_ID",
        "SEARCH_RERANK_TOP_N",
        "SEARCH_TOP_K",
        "VECTOR_BUCKET_NAME",
        "VECTOR_INDEX_NAME",
    ),
}
HOST_ONLY = {name: reason for reason, names in HOST_ONLY_BY_REASON.items() for name in names}


def names(home: Path) -> list[str]:
    from hooks.context.credential_guard import dotenv_keys

    files = sorted(home.glob("*.env")) if home.is_dir() else []
    return sorted({name for path in files if path.name not in NOT_SETTINGS for name in dotenv_keys(path)})


def _local(value: str) -> bool:
    try:
        host = urlsplit(value if "://" in value else f"//{value}").hostname
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or address.is_link_local


def _reason(name: str, value: str) -> str:
    if name.startswith(TOKEN_PREFIXES):
        return "account"
    if name in TICK_ONLY:
        return "tick only"
    if value.startswith(("/", "~")):
        return "host path"
    return "host local address" if _local(value) else ""


def host_only(name: str, value: str) -> str:
    return _reason(name, value) or HOST_ONLY.get(name, "")


def entries(environ: Mapping[str, str], home: Path) -> tuple[dict[str, str], dict[str, str]]:
    kept, left_out = {}, {}
    for name in names(home):
        value = environ.get(name)
        if value is None:
            continue
        reason = _reason(name, value)
        if reason:
            left_out[name] = reason
        else:
            kept[name] = value
    for name in ("AGENTIHOOKS_MCP_URLS", "AGENTIHOOKS_MCP_BEARER_ENV"):
        if name in environ:
            kept[name] = environ[name]
    return kept | bundle_origin.origin(home, environ) | {
        linked_profiles.ENV_KEY: linked_profiles.sources(home)
    }, left_out


def publish(environ: Mapping[str, str], path: str, dry_run: bool, opener: Callable | None = None) -> str:
    kept, left_out = entries(environ, registry.home(environ))
    skipped = ", ".join(f"{name} ({reason})" for name, reason in sorted(left_out.items())) or "nothing"
    linked = "a bundle is linked" if kept[bundle_origin.URL_KEY] else "no bundle is linked"
    if dry_run:
        written = f"would write {', '.join(sorted(kept))}"
        return f"dry run, nothing written to OpenBao {openbao_kv.MOUNT}/{path}: {written}; left out {skipped}; {linked}"
    total = bundle_origin.write(environ, path, kept, opener)
    return f"{openbao_kv.summary(path, kept, total)}; left out {skipped}; {linked}"
