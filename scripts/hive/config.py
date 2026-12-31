"""A hive's configuration named without values or host paths, so any two hives compare."""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from scripts.hive import config_probes, registry

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

TOKEN_PREFIXES = ("AH_CC_TOKEN_", "AH_CX_TOKEN_")
HIVE_ENV = "hive.env"
PROBED = ("herdr", "gws", "openbao", "conditions", "crons")
SECTIONS = ("accounts", "settings", "bundle", "profiles", "rules", "skills", "mcp", "deps", "repos", *PROBED)
TTL_SECONDS = 900
REFRESH_SECONDS = 60
PER_HIVE_SETTINGS = frozenset(
    {
        "AGENTIHOOKS_HIVE_ID",
        "AGENTIHOOKS_HIVE_NAME",
        "AGENTIHOOKS_HIVE_PART_OF",
        "AGENTIHOOKS_HIVE_URL",
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL",
        "AGENTIHOOKS_BUS_SCOPED",
        "SWARM_SECRET",
        "AGENTIHOOKS_LEDGER_AGENT_TOKEN",
        "HIVE_NAME",
        "HIVE_READY_FILE",
        "HIVE_MASTER_SERVICES",
        "AGENTIHOOKS_HIVE_REDIS_URL",
        "REDIS_URL",
        "AGENTIHOOKS_SWARM_REDIS_URL",
        "AGENTIHOOKS_BUS_CREDENTIALS",
        "AGENTIHOOKS_BUS_BIND",
        "AGENTIHOOKS_BUS",
        "AGENTIHOOKS_BUS_URL",
        "AGENTIHOOKS_BUS_SWARMS",
        "AGENTIHOOKS_SWARM_STORE",
        "AGENTIHOOKS_SWARM_URL",
        "AGENTIHOOKS_DEPLOYMENT",
    }
)
HIVE_ONLY_BY_REASON = {
    "one hive renews the Codex tokens": ("AGENTIHOOKS_AICODE_TOKEN_REFRESH",),
    "CI lab login and notice of the hives": (
        "AGENTIHOOKS_CI_LAB_NOTICE_ACTOR",
        "AGENTIHOOKS_CI_LAB_NOTICE_SECRET",
        "AGENTIHOOKS_CI_LAB_NOTICE_URL",
        "CI_LAB_CONTROL_TOKEN",
    ),
    "classifier key made for the hives": ("AGENTIHOOKS_CLASSIFIER_LITELLM_KEY",),
    "sessions one account runs on a hive": ("AGENTIHOOKS_HIVE_SESSION_CEILING",),
    "instruction register route set for the hives": (
        "AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION",
        "AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_MODEL",
        "AGENTIHOOKS_INSTRUCTION_REGISTER_JUDGE_MODEL",
        "AGENTIHOOKS_INSTRUCTION_REGISTER_RERANK_MODEL",
        "AGENTIHOOKS_INSTRUCTION_REGISTER_URL",
    ),
    "the workstation reads it from OpenBao at launch": (
        "AGENTIHOOKS_INSTRUCTION_REGISTER_KEY",
        "SWARM_ACCESS_CLIENT_ID",
        "SWARM_ACCESS_CLIENT_SECRET",
    ),
    "brain, tool server and ledger routes of the hives": (
        "AGENTIHOOKS_MCP_BEARER_ENV",
        "AGENTIHOOKS_MCP_URLS",
        "BRAIN_URL",
        "KB_ROUTER_TOKEN",
        "MCP_PROTOCOL_NEGOTIATION",
        "SWARM_URL",
    ),
    "metrics reader login of the hives": ("AGENTIHOOKS_METRICS_READ_PASSWORD", "AGENTIHOOKS_METRICS_READ_USER"),
    "what a hive installs when it starts": (
        "AGENTIHOOKS_PROFILE",
        "HIVE_BUNDLE_REF",
        "HIVE_BUNDLE_URL",
        "HIVE_LINKED_PROFILES",
    ),
    "a hive signs in to GitHub as the App": (
        "GITHUB_APP_ID",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "HIVE_GITHUB_AUTH_MODE",
    ),
}
HIVE_ONLY = {name: reason for reason, names in HIVE_ONLY_BY_REASON.items() for name in names}
SIGNED_IN = {"login=per master": "login=ok"}
NOT_NEEDED = "not needed"
SHIPPED_DEFAULTS = Path(__file__).resolve().parents[2] / "profiles" / "_base" / "env.defaults.json"


def snapshot(
    environ: Mapping[str, str], home: Path, state: Path, repos: list[str], shared: frozenset[str] = frozenset()
) -> dict[str, list[str] | dict[str, str]]:
    from scripts.hive import config_inventory, repositories
    from scripts.hive.daemon import origin

    no_remote = repositories.without_remote([Path(repo) for repo in repos if repo.startswith("/")])
    installed = _installed(state / "state.json")
    bundle = installed.get("bundle", {}).get("path")
    identity = origin(Path(bundle)) if bundle else ""
    return {
        "accounts": sorted(name for name, value in environ.items() if name.startswith(TOKEN_PREFIXES) and value),
        "settings": _settings(environ, home, state, shared),
        "bundle": [identity] if identity else [],
        **config_inventory.collect(home, state, installed),
        "mcp": config_inventory.mcp(home, installed),
        "deps": _deps(),
        "repos": sorted(repo for repo in repos if not repo.startswith("/")),
        **({"no_remote": no_remote} if no_remote else {}),
        **config_probes.sections(environ),
        "required": required(environ, (state / HIVE_ENV).is_file() or bool(environ.get("AGENTIHOOKS_HIVE_ID"))),
    }


def required_names(member: bool = True) -> tuple[str, ...]:
    """The controller hive never joins itself, so only a member hive requires the join keys."""
    from scripts import openbao_kv
    from scripts.hive import join

    openbao = (openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV)
    return (*openbao, *join.REQUIRED) if member else openbao


def required(environ: Mapping[str, str], member: bool) -> dict[str, str]:
    from scripts.hive import master_services

    unset = dict.fromkeys(master_services.INPUTS, NOT_NEEDED) if master_services.masterless(environ) else {}
    return {name: "set" if environ.get(name) else unset.get(name, "missing") for name in required_names(member)}


def missing(report: Mapping[str, object], member: bool) -> list[str]:
    """Every required name a report leaves out is missing, so a partial report never reads complete."""
    unreported = [name for name in required_names(member) if name not in report]
    return unreported + [name for name, state in report.items() if state not in ("set", NOT_NEEDED)]


def _installed(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _file_names(path: Path) -> list[str]:
    """The names an env file sets. One it sets to nothing is left out; one the parser cannot read still counts."""
    from dotenv import dotenv_values

    from hooks.context.credential_guard import dotenv_keys

    held = dotenv_values(path, interpolate=False)
    return [name for name in cast(list[str], dotenv_keys(path)) if held.get(name) != ""]


def _settings(environ: Mapping[str, str], home: Path, state: Path, shared: frozenset[str] = frozenset()) -> list[str]:
    from scripts import openbao_kv
    from scripts.hive import setup
    from scripts.hive.bundle_origin import SETTINGS_PATH

    files = [home / ".env", *sorted(state.glob("*.env"))]
    names = {key for path in files if path.name != "hive-container.env" for key in _file_names(path)}
    bao = openbao_kv.from_env(environ)
    if bao:
        catalog, version = openbao_kv.read(bao, SETTINGS_PATH)
        if not version:
            raise registry.HiveError("the shared settings catalog is missing")
        names.update(key for key in catalog if environ.get(key))
    names.update(name for name in shared if bool(environ.get(name)))
    profile = _profile_env(home)
    values = {**environ, **profile}
    defaults = _json_object(SHIPPED_DEFAULTS)
    gaps = {
        name
        for name in names | profile.keys()
        if not setup.host_only(name, values.get(name, "")) and not _shipped(name, values, defaults)
    }
    return sorted(gaps - PER_HIVE_SETTINGS)


def _profile_env(home: Path) -> dict[str, str]:
    env = _json_object(home / ".claude" / "settings.json").get("env")
    return {str(name): str(value) for name, value in env.items()} if isinstance(env, dict) else {}


def _shipped(name: str, values: Mapping[str, str], defaults: Mapping[str, Any]) -> bool:
    return name in defaults and values.get(name) == str(defaults[name])


def _json_object(path: Path) -> dict[str, Any]:
    found = _installed(path)
    return found if isinstance(found, dict) else {}


def _deps() -> list[str]:
    from scripts import deps_preflight

    try:
        return sorted(dep.id for dep in deps_preflight.checked())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _graded(found: Mapping[str, Any], section: str, masterless: bool) -> set[str]:
    """The names of a section to compare; where one of the two hives serves no masters, neither OpenBao name counts."""
    from scripts.hive import master_services, setup

    names = {str(name) for name in found.get(section, [])}
    if masterless and section == "openbao":
        return set()
    if section == "settings":
        return names - setup.HOST_ONLY.keys() - set(master_services.INPUTS if masterless else ())
    if section == "gws":
        return {SIGNED_IN.get(name, name) for name in names}
    return names


def differences(
    base: dict[str, Any],
    other: dict[str, Any],
    sections: tuple[str, ...] = SECTIONS,
    workstation: Literal["base", "other", "neither"] = "neither",
) -> list[str]:
    """A section a hive on an older release never published reads as empty. A name only hives carry is accepted on a
    hive the workstation is compared with, and stays a difference when the workstation lists it and the hive does not."""
    from scripts.hive import config_inventory

    lines = []
    masterless = config_probes.NO_MASTERS in [*base.get("openbao", []), *other.get("openbao", [])]
    for section in sections:
        mine, theirs = _graded(base, section, masterless), _graded(other, section, masterless)
        if section == "settings" and workstation == "base":
            theirs -= HIVE_ONLY.keys() - mine
        elif section == "settings" and workstation == "other":
            mine -= HIVE_ONLY.keys() - theirs
        lines += [f"{section} missing {name}" for name in sorted(mine - theirs)]
        lines += [f"{section} extra {name}" for name in sorted(theirs - mine)]
    if "profiles" in sections:
        mine_profiles = config_inventory.reported_profiles(base)
        their_profiles = config_inventory.reported_profiles(other)
        for target in config_inventory.GLOBAL_TARGETS:
            mine_profile = mine_profiles.get(target, "unavailable")
            their_profile = their_profiles.get(target, "unavailable")
            if mine_profile != their_profile:
                lines += [
                    f"profiles global {target} missing {mine_profile}",
                    f"profiles global {target} extra {their_profile}",
                ]
    return lines


def failures(found: Mapping[str, Any], sections: tuple[str, ...]) -> list[str]:
    from scripts.hive import config_inventory

    errors = config_inventory.errors(found, sections)
    errors.extend(
        f"{name} probe {message}" for name, message in found.get("probe_errors", {}).items() if name in sections
    )
    if "profiles" in sections:
        profiles = config_inventory.reported_profiles(found)
        errors.extend(
            f"profiles global {target} unavailable"
            for target in config_inventory.GLOBAL_TARGETS
            if target not in profiles
        )
    if "crons" in sections and config_probes.UNKNOWN in found.get("crons", []):
        errors.append("crons scheduler capability unknown")
    return errors


def summary(found: dict[str, Any], sections: tuple[str, ...] = SECTIONS) -> str:
    return " ".join(f"{section}={len(found.get(section, []))}" for section in sections)


def unhealthy(found: Mapping[str, Any]) -> bool:
    failed = {"unknown", "server=silent", "lookup=unreachable", "lookup=refused", "login=signed out"}
    return bool(found.get("probe_errors")) or any(failed.intersection(found.get(name, [])) for name in PROBED)


def _key(hive_id: str) -> str:
    return f"{registry.key(hive_id)}:config"


def _repositories(redis: "StoreClient", repos: list[str]) -> list[str]:
    """The names compare grades, and each folder path, from which the snapshot keeps the name of one with no remote."""
    from scripts.hive import repositories
    from scripts.hive.daemon import origin
    from scripts.swarm import readable_swarms
    from scripts.swarm.store import RedisStore

    named = {
        record.repo_origin or (origin(Path(record.repo)) if Path(record.repo).is_absolute() else record.repo)
        for record in readable_swarms.configs(RedisStore(redis)).values()
    }
    named.update(repo for hive in registry.hives(redis) for repo in hive.get("registered_repos", []))
    named.update(repository.origin for repository in repositories.listed() if not repository.gone)
    return sorted(repo for repo in set(repos) if repo in named or repo.startswith("/"))


def publish(redis: "StoreClient", local_id: str, repos: list[str]) -> None:
    remaining = redis.ttl(_key(local_id))
    if remaining > REFRESH_SECONDS and (remaining <= REFRESH_SECONDS * 2 or not unhealthy(read(redis, local_id) or {})):
        return
    found = snapshot(
        os.environ, Path.home(), registry.home(), _repositories(redis, repos), _base_settings(redis, local_id)
    )
    expiry = REFRESH_SECONDS * 2 if unhealthy(found) else TTL_SECONDS
    redis.set(_key(local_id), json.dumps(found), ex=expiry)


def _base_settings(redis: "StoreClient", local_id: str) -> frozenset[str]:
    from scripts.storage.errors import StoreError
    from scripts.swarm.probe import ROOT as BASE_HIVE

    if local_id == BASE_HIVE:
        return frozenset()
    try:
        found = cast("dict[str, object] | None", read(redis, BASE_HIVE))
    except (StoreError, ValueError):
        return frozenset()
    settings = found.get("settings") if isinstance(found, dict) else None
    if not isinstance(settings, list):
        return frozenset()
    names = cast(list[object], settings)
    return frozenset(cast(list[str], names)) if all(isinstance(name, str) for name in names) else frozenset()


def read(redis: "StoreClient", hive_id: str) -> dict | None:
    raw = redis.get(_key(hive_id))
    return json.loads(raw) if raw else None


def read_all(redis: "StoreClient", hive_ids: list[str]) -> dict[str, dict[str, Any] | None]:
    """The configuration snapshot of each named hive, asked for in one request; None for a hive that has none."""
    raws = redis.mget([_key(hive_id) for hive_id in hive_ids]) if hive_ids else []
    return {hive_id: json.loads(raw) if raw else None for hive_id, raw in zip(hive_ids, raws, strict=True)}
