from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.compat import real_home

if TYPE_CHECKING:
    from types import ModuleType

from hooks.context import profile_chain, quarantine
from hooks.doctrine.layers import Layer
from hooks.mcp._library import OWN_HOME
from hooks.mcp._session import header
from scripts import codex_status_line, compaction_limit, local_secret
from scripts.claude_config import claude_home, claude_json
from scripts.doctrine.compile import Compiled
from scripts.instruction_register import operator_rules
from scripts.profiles import (
    binding,
    brain_server,
    browser,
    bundle_copy,
    compiled,
    connectors,
    doctrine,
    homes,
    manifestos,
    named_skills,
    native,
    plugins,
    shipped,
    skills_cache,
    sources,
)
from scripts.swarm import brain_binding
from scripts.targets._common import MCP_SERVER_NAME, _atomic_write, _install_module, agents_skills_home, build_persona
from scripts.targets.claude_target import settings_document
from scripts.targets.codex_hook_trust import rebase_state, trusted_state
from scripts.targets.codex_target import codex_home

SHARED_DIRS = ("projects", "sessions", "todos")
SHARED = (*SHARED_DIRS, "plugins", "keybindings.json")
LOGIN_CREDENTIALS = ".credentials.json"
CODEX_STATE = ("auth.json", "sessions", "history.jsonl", "session_index.jsonl", "hooks.json")
CODEX_INHERITED = ("model", "model_reasoning_effort", "service_tier", "notify", "projects")
COPILOT_STATE = ("config.json", "settings.json", "agentihooks-hook.sh", "hooks", "session-state", "logs")
STAMP = ".agentihooks-render.json"
PLUGINS = ".agentihooks-plugins.json"
KEY_SEPARATOR = "+"
LAYERS = (".claude/", ".codex/", ".copilot/", "manifestos/", "profiles/")
CEILING = 150_000
START_CEILING = 16_000
CHANNELS, BRAIN = "AGENTIHOOKS_BASE_CHANNELS", "brain"
HEADER = "<!-- agentihooks rendered profile -->"
FOOTER = "<!-- end agentihooks rendered profile -->"
SEED_KEYS = ("hasCompletedOnboarding", "lastOnboardingVersion", "hasTrustDialogAccepted", "oauthAccount", "userID")
PROJECT_SEED_KEYS = ("hasTrustDialogAccepted", "hasClaudeMdExternalIncludesApproved")


def _is_doc(path: Path) -> bool:
    return path.suffix == ".md" and path.name != "README.md"


FEATURES = (("agents", _is_doc), ("commands", _is_doc))
SKILL_DIGESTS = "skill_digests"


def rendered_root() -> Path:
    return cast("ModuleType", _install_module()).AGENTIHOOKS_STATE_DIR / "profiles"


def live_root() -> Path:
    return real_home() / ".agentihooks" / "profiles"


def _refuse_live_render_from_another_checkout(name: str) -> None:
    _i = cast("ModuleType", _install_module())
    running, installed = _i.AGENTIHOOKS_ROOT.resolve(), _i.install_root().resolve()
    if running == installed or not rendered_root().resolve().is_relative_to(live_root().resolve()):
        return
    raise ValueError(
        f"this run comes from {running}, not the installed agentihooks at {installed}, so it renders only "
        f"into a scratch home: agentihooks profile render {name} --out <dir>"
    )


def _global_env() -> dict[str, str]:
    # A session running in a rendered home renders too; shared data must still resolve to the operator's home.
    return {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}


def _resolve(name: str) -> Path | None:
    _i = cast("ModuleType", _install_module())
    copy = bundle_copy.current()
    if copy is None or name.startswith(profile_chain.PACKAGE_PREFIX):
        return _i._resolve_profile_dir(name)
    local = _i.PROFILES_DIR / name
    if local.is_dir():
        return local
    for pinned in (copy, bundle_copy.current_shared(), bundle_copy.current_user()):
        if pinned is not None and (pinned / "profiles" / name).is_dir():
            return pinned / "profiles" / name
    return _i._resolve_linked_profile_dir(name) or _i._package_role_dir(name)


def _resolve_chain(names: list[str]) -> list[tuple[str, Path]]:
    if bundle_copy.current() is None:
        return cast("ModuleType", _install_module())._resolve_profile_chain(",".join(names))
    return [(name, cast(Path, _resolve(name))) for name in profile_chain.expand_profiles(names, _resolve)]


def declared(name: str) -> list[str]:
    found = [o for _, path in _resolve_chain([name]) for o in profile_chain.overlays(path)]
    return [o for o in dict.fromkeys(found) if _resolve(o) is not None]


def _managed() -> bool:
    return cast(Callable[[Mapping[str, str]], dict[str, object] | None], brain_binding.current)(os.environ) is not None


def _seat(key: str) -> str:
    """The seat this process renders a home for: a swarm launch keeps its homes beside the plain ones."""
    return key + homes.MANAGED if _managed() else key


@contextmanager
def _as_seated(seat: str) -> Generator[None, None, None]:
    """Render as the launch of this seat did: with the brain its home was made with, or with none for a plain seat."""
    home = homes.current(rendered_root(), seat) if seat.endswith(homes.MANAGED) else None
    bound = homes.bound(home) if home is not None else None
    if bound == {}:
        raise ValueError("the brain it was rendered with cannot be read")
    own = os.environ.pop(brain_binding.VARIABLE, None)
    try:
        if bound is not None:
            os.environ[brain_binding.VARIABLE] = json.dumps(bound, sort_keys=True)
        yield
    finally:
        os.environ.pop(brain_binding.VARIABLE, None)
        if own is not None:
            os.environ[brain_binding.VARIABLE] = own


def _chain(name: str, overlays: Sequence[str] = ()) -> list[tuple[str, Path]]:
    if _resolve(name) is None:
        raise ValueError(f"Profile '{name}' not found")
    managed = _managed()
    always = [name, *(o for o in declared(name) if managed or o != brain_binding.OVERLAY)]
    worn = profile_chain.worn(_resolve_chain(always), list(overlays), _resolve)
    dirs = [d for d in _resolve_chain([*always, *worn]) if managed or d[0] != brain_binding.OVERLAY]
    gone = _retired()
    if retired := [n for n, _ in dirs if gone(n)]:
        raise ValueError(f"Profile '{retired[0]}' is no longer shipped by its bundle")
    profile_chain.require_capabilities(dirs, profile_chain.hive_capabilities(os.environ))
    return dirs


def _bundle() -> Path | None:
    _i = cast("ModuleType", _install_module())
    bundle = bundle_copy.current() or _i._get_bundle_path()
    linked: Any = cast(dict[str, Any], _i._load_state().get("bundle") or {}).get("path")
    if bundle is None and linked:
        raise ValueError(
            f"linked bundle {linked} is missing; relink it with agentihooks bundle link <path> before rendering"
        )
    return bundle


def _user() -> Path | None:
    if bundle_copy.is_pinned():
        return bundle_copy.current_user()
    _i = cast("ModuleType", _install_module())
    user = _i._get_user_bundle_path()
    linked: Any = cast(dict[str, Any], _i._load_state().get("user_bundle") or {}).get("path")
    if user is None and linked:
        raise ValueError(
            f"linked user bundle {linked} is missing; relink it with agentihooks bundle link --user <path> before rendering"
        )
    return user


def _shared() -> Path | None:
    if bundle_copy.is_pinned():
        return bundle_copy.current_shared()
    _i = cast("ModuleType", _install_module())
    shared = _i._get_shared_bundle_path()
    linked: Any = cast(dict[str, Any], _i._load_state().get("shared_bundle") or {}).get("path")
    if shared is None and linked:
        raise ValueError(
            f"linked shared bundle {linked} is missing; relink it with agentihooks bundle link --shared <path> "
            "before rendering"
        )
    return shared


def _base_digest() -> str:
    """What every home is built from beneath its chain: the native base settings and the code that renders."""
    _i = cast("ModuleType", _install_module())
    digest = hashlib.sha256()
    for name in sorted(_i._NATIVE_BASE_NAME.values()):
        digest.update((_i.PROFILES_DIR / "_base" / name).read_bytes())
    here = Path(__file__).parent
    for path in sorted([*here.glob("*.py"), *(here.parent / "doctrine").glob("*.py")]):
        digest.update(f"{path.parent.name}/{path.name}\0".encode() + path.read_bytes())
    return digest.hexdigest()


def _documents_only(root: Path | None, old: object, new: object) -> bool:
    from hooks.lifecycle.reinstall import non_runtime

    if root is None or not (isinstance(old, str) and isinstance(new, str) and old and new):
        return False
    listed = subprocess.run(["git", "-C", str(root), "diff", "--name-only", old, new], capture_output=True, text=True)
    paths = listed.stdout.splitlines()
    return listed.returncode == 0 and bool(paths) and all(map(non_runtime, paths))


def _same_inputs(kept: dict[str, Any] | None, stamp: dict[str, Any]) -> bool:
    """Whether a home was built from what a render would use now: an equal stamp, or one whose bundles moved since
    by documents alone. A render pinned to a recorded bundle commit takes only the equal stamp."""
    if kept == stamp:
        return True
    if kept is None or bundle_copy.is_pinned() or kept.keys() != stamp.keys():
        return False
    roots = {"bundle_commit": _bundle, "shared_bundle_commit": _shared, "user_bundle_commit": _user}
    moved = [key for key in kept if kept[key] != stamp[key]]
    return all(key in roots and _documents_only(roots[key](), kept[key], stamp[key]) for key in moved)


def _overlays(dirs: list[tuple[str, Path]]) -> list[str]:
    declared_names = {o for _, path in dirs for o in profile_chain.overlays(path)}
    return [n for n, path in dirs if n in declared_names or profile_chain.wears(path)]


def _origins(bundle: Path | None, dirs: list[tuple[str, Path]]) -> list[compiled.Origin]:
    roots = [cast("ModuleType", _install_module()).PACKAGE_FEATURES_DIR, *_roots(bundle, dirs)]
    excluded = [name for name, taken in manifestos.choice(dirs, disclosed=True).items() if not taken]
    layers = [Layer(str(root), root) for root in roots]
    return compiled.origins(layers, _features("rules", _is_doc, bundle, dirs), excluded)


def _disclosed(dirs: list[tuple[str, Path]], on: bool = False) -> doctrine.Disclosure | None:
    """The chain's disclosure with the skills its overlays ship among the front door ones: a profile that named one
    would be refused whenever the overlay is not worn. A home with the switch *on* always has one. Without a package
    role, a front door its own doctrine file names stands there in place of the ``disclosure`` list."""
    found = doctrine.declared(dirs, on)
    if found is None:
        return None
    origins = _origins(_bundle(), dirs) if on else []
    doors = compiled.front_skills(origins, dirs) if on else []
    worn = _overlays(dirs)
    own = [(name, path) for name, path in dirs if name not in worn]
    listed = () if compiled.without_role(dirs) and compiled.has_own_door(origins, own) else found.skills
    folders = [path / ".claude" / "skills" for name, path in dirs if name in worn]
    shipped = [manifest.parent.name for folder in folders for manifest in sorted(folder.glob("*/SKILL.md"))]
    named = [*listed, *doors, *shipped]
    return replace(found, skills=tuple(dict.fromkeys(named)))


def _profiles_digest(dirs: list[tuple[str, Path]]) -> str:
    digest = hashlib.sha256()
    for root in [cast("ModuleType", _install_module()).PACKAGE_FEATURES_DIR, *(d for _, d in dirs)]:
        for path in sorted(p for p in root.rglob("*") if "__pycache__" not in p.parts):
            if "skills" in path.parts and path.is_symlink():
                digest.update(f"{bundle_copy.identity(path)}\0link:{path.readlink()}\0".encode())
                continue
            if not path.is_file():
                continue
            digest.update(f"{bundle_copy.identity(path)}\0".encode())
            if "skills" in path.parts:
                digest.update(bytes([path.stat().st_mode & 0o111]))
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _commit(root: Path | None) -> str:
    if root is None:
        return ""
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    return head.stdout.strip()


def _stamp(bundle: Path | None, dirs: list[tuple[str, Path]]) -> dict[str, Any]:
    from hooks.connectors.settings import selected

    commit = _commit(bundle)
    user = _user()
    shared = _shared()
    chain = [n for n, _ in dirs]
    switched = native.switched(dirs)
    disclosure = _disclosed(dirs, switched)
    return {
        "bundle_commit": commit,
        **({doctrine.KEY: list(disclosure.skills)} if disclosure is not None else {}),
        **({"shared_bundle_commit": _commit(shared)} if shared is not None else {}),
        **({"user_bundle_commit": _commit(user)} if user is not None else {}),
        "base": _base_digest(),
        "profiles": _profiles_digest(dirs),
        "chain": chain,
        "connectors": sorted(selected(profile_chain.connectors(dirs), os.environ)),
        "overlays": _overlays(dirs),
        **({compiled.KEY: True} if switched else {}),
        "mcp_urls": json.loads(os.environ.get("AGENTIHOOKS_MCP_URLS", "{}")),
        "mcp_bearer_env": json.loads(os.environ.get("AGENTIHOOKS_MCP_BEARER_ENV", "{}")),
        "hosted_ledger": os.environ.get("AGENTIHOOKS_HOSTED_LEDGER_URL", ""),
        "swarm_brain": cast(Callable[[Mapping[str, str]], dict[str, object] | None], brain_binding.current)(os.environ),
        "enabled_plugins": _plugins(chain, _settings("claude", bundle, dirs).get("enabledPlugins") or {}),
        **({"browser": cast(dict[str, object], browser.spec())} if browser.proxy_enabled(chain) else {}),
        "corrections": quarantine.digest(),
        **local_secret.stamp(),
        **({"ended_rules": list(ended)} if (ended := operator_rules.lapsed(bundle).ids) else {}),
        **({brain_server.KEY: tools} if (tools := _proxied_brain(bundle, dirs)) else {}),
    }


def stamp(name: str) -> dict[str, Any]:
    return _stamp(_bundle(), _chain(name))


def _roots(bundle: Path | None, dirs: list[tuple[str, Path]]) -> list[Path]:
    roots = [root for root in (bundle, _shared(), _user()) if root is not None]
    return [profile_chain.layer_root(root) for root in roots] + [d for _, d in profile_chain.unlayered(dirs, roots)]


def _features(
    subdir: str, keep: Callable[[Path], bool], bundle: Path | None, dirs: list[tuple[str, Path]]
) -> dict[str, Path]:
    sources = [cast("ModuleType", _install_module()).PACKAGE_FEATURES_DIR / subdir] + [
        r / ".claude" / subdir for r in _roots(bundle, dirs)
    ]
    found: dict[str, Path] = {}
    for src in sources:
        if src.is_dir():
            found.update({item.name: item for item in sorted(src.iterdir()) if keep(item)})
    return found


def _settings(target: str, bundle: Path | None, dirs: list[tuple[str, Path]]) -> dict[str, Any]:
    _i = cast("ModuleType", _install_module())
    base = _i._load_native_layer(_i.PROFILES_DIR / "_base" / _i._NATIVE_BASE_NAME[target])
    doc = _i.substitute_paths(base, dst=str(_i.install_root()))
    doc = _i.substitute_paths(doc, "__PYTHON__", str(_i._detect_venv() or sys.executable))
    for root in _roots(bundle, dirs):
        path = _i._native_layer_path(root, target, _i._NATIVE_SETTINGS_NAME)
        if path:
            layer = _i._load_native_layer(path)
            if target == "claude":
                layer = _i._resolve_profile_hook_paths(layer, root)
            doc = _i._deep_merge(doc, layer)
    return compaction_limit.apply(codex_status_line.apply(doc, base, target), target)


def claude_environment(doc: dict[str, Any], dirs: list[tuple[str, Path]]) -> dict[str, Any]:
    from scripts.profile_telemetry import apply_collector_env, apply_langfuse_env

    env = doc["env"]
    if hosted := os.environ.get("AGENTIHOOKS_HOSTED_LEDGER_URL"):
        env["AGENTIHOOKS_HOSTED_LEDGER_URL"] = hosted
    subscribed = _channels(env.get(CHANNELS, ""), dirs)
    if subscribed:
        env[CHANNELS] = subscribed
    apply_langfuse_env(doc, dirs, None)
    apply_collector_env(doc)
    return doc


def _claude_settings(bundle: Path | None, dirs: list[tuple[str, Path]], kept: Sequence[str] = ()) -> dict[str, Any]:
    _i = cast("ModuleType", _install_module())
    doc = claude_environment(_settings("claude", bundle, dirs), dirs)
    default_home = claude_home(_global_env())
    global_settings = default_home / "settings.json"
    personal: dict[str, Any] = _i.load_json(global_settings) if global_settings.exists() else {}
    # Claude reads the default home as an ancestor project folder when the working folder sits under it.
    excludes = [str(default_home / "CLAUDE.md"), str(default_home / "rules" / "**")]
    settings = cast(dict[str, Any], settings_document(doc))
    chain = [n for n, _ in dirs]
    enabled_plugins = _plugins(chain, settings.get("enabledPlugins") or {}, kept)
    if browser.enabled(chain):
        enabled_plugins.pop(plugins.PLAYWRIGHT, None)
    return {
        **{k: personal[k] for k in _i.PERSONAL_KEYS if k in personal},
        **settings,
        "enabledPlugins": enabled_plugins,
        "claudeMdExcludes": excludes,
    }


def _plugins(chain: list[str], layered: dict[str, Any], kept: Sequence[str] = ()) -> dict[str, bool]:
    operator = _read_json(claude_home(_global_env()) / "settings.json") or {}
    return plugins.allowed(plugins.carried(chain, operator.get("enabledPlugins") or {}), layered, kept)


def _home_plugins(prior: Path | None, computed: dict[str, bool]) -> list[str]:
    if prior is None:
        return []
    home: dict[str, bool] = cast(
        dict[str, bool], (_read_json(prior / "claude" / "settings.json") or {}).get("enabledPlugins") or {}
    )
    written = _read_json(prior / "claude" / PLUGINS)
    return plugins.kept(home, cast(dict[str, bool], computed if written is None else written))


def _channels(channels: str, dirs: list[tuple[str, Path]]) -> str:
    names = [name.strip() for name in channels.split(",") if name.strip()]
    if BRAIN in _overlays(dirs) and BRAIN not in names:
        names.append(BRAIN)
    return ",".join(names)


def channels(name: str) -> str:
    dirs = _chain(name)
    return _channels(_settings("claude", _bundle(), dirs)["env"].get(CHANNELS, ""), dirs)


def _mcp_servers(target: str, bundle: Path | None, dirs: list[tuple[str, Path]]) -> dict[str, Any]:
    _i = cast("ModuleType", _install_module())
    documentation = profile_chain.role(dirs) == "documentation"
    servers = {
        name: server
        for name, server in _i._build_mcp_config(target)["mcpServers"].items()
        if not documentation or name == "agentihooks"
    }
    roots = [root for _, root in dirs] if documentation else _roots(bundle, dirs)
    for root in roots:
        path = _i._native_layer_path(root, target, _i._NATIVE_MCP_NAME) or _i._native_layer_path(
            root, "claude", _i._NATIVE_MCP_NAME
        )
        if path:
            servers.update(_i._load_native_layer(path).get("mcpServers") or {})
    urls = json.loads(os.environ.get("AGENTIHOOKS_MCP_URLS", "{}"))
    servers = {
        name: {**server, "url": urls[name]} if name in urls and "url" in server else server
        for name, server in servers.items()
    }
    bearer_env = json.loads(os.environ.get("AGENTIHOOKS_MCP_BEARER_ENV", "{}"))
    servers = {
        name: {
            **server,
            "headers": {**server.get("headers", {}), "Authorization": "Bearer ${" + bearer_env[name] + "}"},
        }
        if name in bearer_env and "url" in server
        else server
        for name, server in servers.items()
    }
    from scripts.targets.mcp_platform import servers_for_host

    return cast(Callable[[dict[str, Any], Mapping[str, str]], dict[str, Any]], brain_binding.apply)(
        browser.configure(servers_for_host(servers), [name for name, _ in dirs]), os.environ
    )


def _proxied_brain(bundle: Path | None, dirs: list[tuple[str, Path]]) -> list[str]:
    """The brain tools the shared server serves a home of this chain in place of the direct brain server."""
    if not isinstance(profile_chain.connectors(dirs).get(brain_server.NAME), dict):
        return []
    return brain_server.proxied(_mcp_servers("claude", bundle, dirs), os.environ, rendered_root().parent)


def _seed(src: Path) -> dict[str, Any]:
    operator = _read_json(src) or {}
    doc = {key: operator[key] for key in SEED_KEYS if key in operator}
    doc["hasCompletedOnboarding"] = True
    if isinstance(operator.get("projects"), dict):
        doc["projects"] = {
            path: {key: project[key] for key in PROJECT_SEED_KEYS if key in project}
            for path, project in operator["projects"].items()
        }
    return doc


def _claude_json(out: Path, servers: dict[str, Any]) -> None:
    _i = cast("ModuleType", _install_module())
    dst = out / ".claude.json"
    doc = _i.load_json(dst) if dst.exists() else _seed(claude_json(_global_env()))
    doc.setdefault("hasCompletedOnboarding", True)
    doc["mcpServers"] = servers
    _i.save_json(dst, doc)


def _relink(dst: Path, items: dict[str, Path]) -> None:
    if dst.is_dir():
        for old in dst.iterdir():
            if old.is_symlink():
                old.unlink()
    dst.mkdir(exist_ok=True)
    for name, src in items.items():
        (dst / name).symlink_to(src)


def _skill_folders(dst: Path, skills: Mapping[str, Path]) -> None:
    dst.mkdir(exist_ok=True)
    for name, source in skills.items():
        skills_cache.copy(source, dst / name)


def _deferred_folders(dst: Path, deferred: Mapping[str, Path], listed: bool = False) -> None:
    """A folder per deferred skill that holds all its files: a path through the home's skills folder still resolves.
    Unless *listed*, it goes without SKILL.md, and the harness, which lists a skill by that file, lists nothing."""
    for name, source in deferred.items():
        skills_cache.copy(source, dst / name, listed=listed)


def _unlisted(claude: Path) -> set[str]:
    """The skills outside the front door of a Claude home: no other harness lists them, whatever that home does."""
    kept = claude / doctrine.DIR / "skills"
    return {path.name for path in kept.iterdir()} if kept.is_dir() else set()


def _link_commands(skills: Path, commands: Path, real: Collection[str] = ()) -> None:
    """A skill folder per command, with the command's file as its SKILL.md; the real skills are left as they are."""
    for old in skills.iterdir():
        made = old.name not in real and old.is_dir() and not old.is_symlink()
        if made and [p.name for p in old.iterdir()] == ["SKILL.md"]:
            (old / "SKILL.md").unlink()
            old.rmdir()
    if not commands.is_dir():
        return
    for command in sorted(commands.iterdir()):
        skill = skills / command.stem
        # Codex skips a symlinked SKILL.md and one without frontmatter; a hardlink keeps it the Claude file.
        deferred = skills.parent / doctrine.DIR / "skills" / command.stem
        if not doctrine.codex_alias(command, skill.exists() or deferred.is_dir()):
            continue
        skill.mkdir()
        try:
            (skill / "SKILL.md").hardlink_to(command.resolve())
        except OSError as refused:
            if refused.errno != errno.EXDEV:
                raise
            shutil.copyfile(command, skill / "SKILL.md")


def _commands_fresh(skills: Path, commands: Path, real: Collection[str] = ()) -> bool:
    return all(
        skill.read_bytes() == command.read_bytes()
        for command in commands.glob("*")
        if command.is_file() and command.stem not in real and (skill := skills / command.stem / "SKILL.md").is_file()
    )


def _skills(bundle: Path | None, dirs: list[tuple[str, Path]]) -> dict[str, Path]:
    return _features("skills", lambda path: (path / "SKILL.md").is_file(), bundle, dirs)


def _disclosure_skills(bundle: Path | None, dirs: list[tuple[str, Path]], stamp: dict[str, Any]) -> dict[str, Path]:
    """The skills a disclosed chain catalogues. Of the enabled plugins' skills only those the front door names:
    every harness lists the rest itself, Claude through its plugin loader and the others through their skills folder."""
    below, above = _codex_skills(bundle, dirs, stamp)
    front = stamp.get(doctrine.KEY, ())
    return {**{name: path for name, path in below.items() if name in front}, **_skills(bundle, dirs), **above}


def _absent(
    name: str, bundle: Path | None, dirs: list[tuple[str, Path]], stamp: dict[str, Any], strict: bool
) -> dict[str, str]:
    """The front door skills nobody ships: a strict render refuses them, a live one warns and goes on without them."""
    if doctrine.KEY not in stamp:
        return {}
    missing = doctrine.absent(stamp[doctrine.KEY], _disclosure_skills(bundle, dirs, stamp))
    if strict:
        doctrine.refuse(missing)
    for skill, near in missing.items():
        _warn(f"profile {name}: {doctrine.unknown_skill(skill, near)}; the home goes without it")
    return missing


def _plan(
    disclosure: doctrine.Disclosure,
    bundle: Path | None,
    dirs: list[tuple[str, Path]],
    skills: dict[str, Path],
    home: Path,
) -> doctrine.Plan:
    user, shared = _user(), _shared()
    layers = doctrine.Layers(
        {"bundle": bundle, "shared bundle": shared, "user bundle": user},
        dirs,
        {
            name: (path, quarantine.annotate(path.read_bytes().decode(), sources.source(path)))
            for name, path in _features("rules", _is_doc, bundle, dirs).items()
        },
        manifestos.paths(bundle, dirs, user, shared, disclosed=True),
        skills,
        list(_features("commands", _is_doc, bundle, dirs).values()),
        [cast("ModuleType", _install_module()).PACKAGE_FEATURES_DIR, *_roots(bundle, dirs)],
    )
    return doctrine.plan(disclosure, layers, home)


def native_plan(dirs: list[tuple[str, Path]], home: Path, *, on: bool = False) -> doctrine.Plan | None:
    """What a chain compiles to for a harness's own home, None when it declares no disclosure. A front door skill
    nobody ships is warned of and left out, as in a live render."""
    disclosure = _disclosed(dirs, on)
    if disclosure is None:
        return None
    bundle = _bundle()
    chain = [name for name, _ in dirs]
    enabled = _plugins(chain, _settings("claude", bundle, dirs).get("enabledPlugins") or {})
    current = {doctrine.KEY: list(disclosure.skills), "enabled_plugins": enabled}
    missing = _absent(",".join(chain), bundle, dirs, current, strict=False)
    front = tuple(skill for skill in disclosure.skills if skill not in missing)
    compiled = _plan(replace(disclosure, skills=front), bundle, dirs, _disclosure_skills(bundle, dirs, current), home)
    return _live(compiled, operator_rules.lapsed(bundle))


def _live(plan: doctrine.Plan, lapsed: operator_rules.Lapsed) -> doctrine.Plan:
    """The plan without the words of ended rules in what a session starts with; a document read on demand stays whole."""
    docs = [doc if plan.placed[doc.id] == "demand" else replace(doc, text=lapsed.drop(doc.text)) for doc in plan.docs]
    return replace(plan, docs=docs)


def native_start(dirs: list[tuple[str, Path]]) -> Compiled | None:
    if not native.switched(dirs):
        return None
    return compiled.build(_origins(_bundle(), dirs), dirs)


def native_persona(compiled: doctrine.Plan | Compiled, dirs: list[tuple[str, Path]], markers: tuple[str, str]) -> str:
    """The start persona of a compiled chain for a harness's own home, between that harness's markers."""
    bundle = _bundle()
    text = build_persona(dirs, [name for name, _ in dirs], bundle, compiled, markers)
    return operator_rules.lapsed(bundle).drop(quarantine.passages(text))


def _persona(
    root: Path,
    target: str,
    bundle: Path | None,
    dirs: list[tuple[str, Path]],
    skills: dict[str, Path] | None,
    preview_home: Path | None = None,
) -> str:
    chain = [name for name, _ in dirs]
    items = _features("rules", _is_doc, bundle, dirs)
    user, shared = _user(), _shared()
    origins = _origins(bundle, dirs) if native.switched(dirs) else []
    start = compiled.build(origins, dirs) if origins else None
    found_rows = sources.rows(bundle, dirs, items, user, shared, compiled.rows(origins))
    sources.write(sources.path(root.name, target, root.parent), found_rows)
    later = {"shared bundle": shared, "user bundle": user}
    rules: list[tuple[str, str, str]] | doctrine.Plan
    lapsed = operator_rules.lapsed(bundle)
    disclosure = _disclosed(dirs, start is not None)
    if disclosure is None:
        from hooks.connectors import metadata
        from hooks.connectors.settings import selected

        rules = [("rule", n, quarantine.annotate(p.read_text(), sources.source(p))) for n, p in items.items()]
        if preview_home is None:
            metadata.write(root / target, list(selected(profile_chain.connectors(dirs), os.environ)))
    else:
        if skills is not None:
            disclosure = replace(disclosure, skills=tuple(skill for skill in disclosure.skills if skill in skills))
        found = skills if skills is not None else _disclosure_skills(bundle, dirs, _stamp(bundle, dirs))
        rules = _plan(disclosure, bundle, dirs, found, preview_home or root / target)
        if preview_home is None:
            doctrine.write(root / target, _live(rules if start is None else compiled.record(rules, start), lapsed))
            if start is not None:
                compiled.write(root / target, start, lapsed.drop)
            elif name := doctrine.unswitched(dirs):
                _warn(f"profile {name}: a list of start and skills does not compile the home; write disclosure: on")
    markers = (HEADER, FOOTER)
    whole = compiled.start_text(start, markers) if start else build_persona(dirs, chain, bundle, rules, markers, later)
    return finished(root.parent.name, whole, lapsed, start is not None)


def finished(name: str, whole: str, lapsed: operator_rules.Lapsed, switched: bool) -> str:
    """The start text as a home holds it, from the *whole* one between the markers; one above its limit raises."""
    text = lapsed.drop(quarantine.passages(whole))
    ending = f"\n\n{FOOTER}\n"
    text = binding.persona(text.removesuffix(ending)) + ending
    _hold(name, text, switched)
    return text


def _hold(name: str, text: str, switched: bool) -> None:
    """Refuse a start text above its limit."""
    ceiling = START_CEILING if switched else CEILING
    if len(text) > ceiling:
        raise ValueError(
            f"Profile {name} compiled to {len(text)} characters; "
            f"{'the limit of a compiled start text' if switched else 'Claude Code limit'} is {ceiling}"
        )


def persona(name: str, scratch: Path, overlays: Sequence[str] = ()) -> str:
    """The Claude persona the profile compiles to with the linked bundle and its overlays, then the marker of each
    profile whose text a compiled start holds in its kernel. Only the persona's source record is written, under the
    scratch folder; no profile home is rendered."""
    bundle, dirs = _bundle(), _chain(name, overlays)
    root = scratch / home_key(name, overlays) / "persona"
    root.mkdir(parents=True, exist_ok=True)
    home = profile_dir(name, overlays) or rendered_root() / home_key(name, overlays)
    text = _persona(root, "claude", bundle, dirs, None, home / "claude")
    held = compiled.unmarked(_origins(bundle, dirs), dirs) if native.switched(dirs) else []
    return text + "".join(f"<!-- profile: {profile} -->\n" for profile in held)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _file_digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def home_key(name: str, overlays: Sequence[str] = ()) -> str:
    names = [name, *sorted(set(overlays))]
    if any(KEY_SEPARATOR in part for part in names):
        raise ValueError(f"a profile or overlay name cannot hold {KEY_SEPARATOR}: {', '.join(names)}")
    return KEY_SEPARATOR.join(names)


def split_key(key: str) -> tuple[str, list[str]]:
    name, *overlays = key.split(KEY_SEPARATOR)
    return name, overlays


def profile_dir(name: str, overlays: Sequence[str] = ()) -> Path | None:
    return homes.current(rendered_root(), _seat(home_key(name, overlays)))


def owner(home: Path) -> str | None:
    return homes.owner(rendered_root(), home)


def has_codex_rollout(name: str, overlays: Sequence[str], conversation_id: str) -> bool:
    return homes.has_codex_rollout(rendered_root(), home_key(name, overlays), conversation_id)


def _is_master(dirs: list[tuple[str, Path]]) -> bool:
    return any(n.removeprefix("package:") == "master" for n, _ in dirs)


def _drop_login_links(key: str) -> None:
    """Remove the login credentials link from every Claude home rendered under this key."""
    root = rendered_root()
    found = [root / key] + sorted((root / homes.HOMES / key).glob("*"))
    for home in found:
        link = home / "claude" / LOGIN_CREDENTIALS
        if link.is_symlink():
            link.unlink(missing_ok=True)


def _skill_digests(out: Path, skills: Collection[str]) -> dict[str, str]:
    return {name: skills_cache.digest(out / "skills" / name) for name in sorted(skills)}


def _rendered_skills(out: Path, kept: dict[str, Any] | None) -> set[str]:
    """The skills a home was rendered with, and those its doctrine holds: a home that kept links in the folders of the
    latter recorded no digest for them, so it is rendered anew."""
    deferred = out / doctrine.DIR / "skills"
    held = {path.name for path in deferred.iterdir()} if deferred.is_dir() else set[str]()
    return held.union(cast(dict[str, str], (kept or {}).get(SKILL_DIGESTS) or {}))


def _home_stamp(out: Path, stamp: dict[str, Any], skills: Collection[str]) -> dict[str, Any]:
    kept = {**stamp, SKILL_DIGESTS: _skill_digests(out, skills)}
    if doctrine.KEY not in stamp:
        return kept
    kept["doctrine_digest"] = skills_cache.digest(out / doctrine.DIR)
    if compiled.KEY not in stamp:
        return kept
    rules, triggers = skills_cache.digest(out / compiled.RULES), _file_digest(out / compiled.TRIGGERS)
    return {**kept, "rules_digest": rules, "triggers_digest": triggers}


def _target_doctrine_fresh(out: Path, stamp: dict[str, Any]) -> bool:
    link = out / doctrine.DIR
    if doctrine.KEY not in stamp:
        return not link.is_symlink() and not link.exists()
    return link.is_symlink() and link.readlink() == out.parent / "claude" / doctrine.DIR


def _claude_fresh(root: Path, stamp: dict[str, Any], required: set[str], master: bool) -> bool:
    out = root / "claude"
    mounts = connectors.path(root.name, "claude", root.parent)
    claude_json = _read_json(out / ".claude.json") or {}
    kept = _read_json(out / STAMP)
    return (
        not (out / doctrine.DIR).is_symlink()
        and (out / doctrine.DIR / doctrine.INDEX).is_file() == (doctrine.KEY in stamp)
        and _same_inputs(kept, _home_stamp(out, stamp, _rendered_skills(out, kept)))
        and all((out / item).is_symlink() for item in SHARED)
        and (out / LOGIN_CREDENTIALS).is_symlink() is master
        and (out / compiled.RULES).exists() is (compiled.KEY in stamp)
        and (out / compiled.TRIGGERS).is_file() is (compiled.KEY in stamp)
        and sources.path(root.name, "claude", root.parent).is_file()
        and (out / binding.FILE).is_file()
        and mounts.is_file()
        and all((_read_json(mounts) or {}).get(server, {}).get("mounted") for server in required)
        and required <= claude_json.get("mcpServers", {}).keys()
        and "hasCompletedOnboarding" in claude_json
    )


def render_claude(name: str, force: bool = False, overlays: Sequence[str] = (), strict: bool = True) -> Path | None:
    """Render the Claude home. A strict render refuses a front door skill nobody ships; a live launch passes
    ``strict=False`` and gets a home without it."""
    _refuse_live_render_from_another_checkout(name)
    _i = cast("ModuleType", _install_module())
    _i._load_claude_runtime_env()
    bundle, dirs = _bundle(), _chain(name, overlays)
    key = home_key(name, overlays)
    current = _stamp(bundle, dirs)
    missing = _absent(name, bundle, dirs, current, strict)
    declared = brain_server.without_direct(_mcp_servers("claude", bundle, dirs), current.get(brain_server.KEY, ()))
    connectors.require_environment(declared)
    required = {server for server, spec in declared.items() if spec.get("enabled_tools") is not None}
    prior = profile_dir(name, overlays)
    master = _is_master(dirs)
    if not force and prior is not None and _claude_fresh(prior, current, required, master) and bundle_copy.reuse(prior):
        return None
    kept = _home_plugins(prior, current["enabled_plugins"])
    root = homes.fresh(rendered_root(), key, current)
    bundle_copy.attach(root)
    bundle, dirs = _bundle(), _chain(name, overlays)
    out = root / "claude"
    out.mkdir()
    if prior is not None:
        with suppress(FileNotFoundError):
            shutil.copy2(prior / "claude" / ".claude.json", out / ".claude.json")
    servers, deny, mounts = connectors.claude(declared, str(out / ".claude.json"))
    connectors.write(connectors.path(root.name, "claude", root.parent), mounts, name, "claude")
    settings = _claude_settings(bundle, dirs, kept)
    if deny:
        permissions = settings["permissions"]
        permissions["deny"] = [*permissions.get("deny", []), *deny]
    skills = _disclosure_skills(bundle, dirs, current) if doctrine.KEY in current else None
    front = {name: path for name, path in (skills or {}).items() if name in current.get(doctrine.KEY, ())}
    deferred = {name: path for name, path in (skills or {}).items() if name not in front}
    by_name = compiled.KEY in current and compiled.without_role(dirs)
    if by_name:
        settings[named_skills.SETTING] = named_skills.merged(settings.get(named_skills.SETTING) or {}, deferred)
    _i.save_json(out / "settings.json", settings)
    _i.save_json(out / PLUGINS, current["enabled_plugins"])
    for subdir, keep in FEATURES:
        _relink(out / subdir, _features(subdir, keep, bundle, dirs))
    _skill_folders(out / "skills", _skills(bundle, dirs) if skills is None else front)
    _atomic_write(out / "CLAUDE.md", _persona(root, "claude", bundle, dirs, skills))
    if skills is not None:
        _deferred_folders(out / "skills", deferred, by_name)
    held = [path.name for path in (out / "skills").iterdir()]
    _claude_json(out, servers)
    shared = claude_home(_global_env())
    for item in SHARED_DIRS:
        (shared / item).mkdir(parents=True, exist_ok=True)
    for item in (*SHARED, LOGIN_CREDENTIALS) if master else SHARED:
        (out / item).symlink_to(shared / item)
    # Claude Code refuses plan file writes that resolve through a symlink.
    (out / "plans").mkdir()
    if all(mounts[server]["mounted"] for server in required):
        _i.save_json(out / STAMP, _home_stamp(out, current, held))
    bound = current[doctrine.KEY] if doctrine.KEY in current else _skills(bundle, dirs)
    binding.write(out, name, "claude", tuple(skill for skill in bound if skill not in missing), missing)
    homes.promote(rendered_root(), _seat(key), root)
    if not master:
        _drop_login_links(key)
    return out


def _codex_stamp(path: Path) -> dict[str, Any] | None:
    try:
        return tomllib.loads(path.read_text()).get("agentihooks", {}).get("render")
    except (OSError, ValueError):
        return None


def operator_codex_home() -> Path:
    home = codex_home()
    # A session running in a rendered Codex home renders too; links must still reach the operator's home.
    return Path.home() / ".codex" if home.resolve().is_relative_to(rendered_root().resolve()) else home


def _link(link: Path, target: Path) -> None:
    if link.is_symlink():
        link.unlink()
    elif link.exists():
        shutil.move(link, link.with_name(f"{link.name}.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}"))
    link.symlink_to(target)


def _codex_config(installed: dict[str, Any], operator: Path, out: Path, settings: dict[str, Any]) -> dict[str, Any]:
    doc: dict[str, Any] = {k: v for k, v in settings.items() if k != "mcp_servers"}
    doc |= {key: installed[key] for key in CODEX_INHERITED if key in installed and key not in doc}
    doc["sqlite_home"] = str(operator)
    doc["features"]["hooks"] = True
    state: dict[str, Any] = cast(dict[str, Any], cast(dict[str, Any], installed.get("hooks") or {}).get("state") or {})
    trusted = rebase_state(state, operator / "hooks.json", out / "hooks.json")
    for key, value in trusted_state(operator / "hooks.json", out / "hooks.json").items():
        trusted[key] = {**trusted.get(key, {}), **value}
    if trusted:
        doc["hooks"] = {"state": trusted}
    return doc


def _codex_skills(
    bundle: Path | None, dirs: list[tuple[str, Path]], stamp: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    enabled: list[str] = [plugin for plugin, on in stamp["enabled_plugins"].items() if on]
    below = plugins.plugin_skills(enabled, claude_home(_global_env()) / "plugins")
    return below, plugins.layer_skills(_roots(bundle, dirs))


def _link_codex_state(out: Path, operator: Path, login: bool, rollouts: Path | None) -> None:
    for item in CODEX_STATE:
        if rollouts is not None and item not in ("auth.json", "hooks.json"):
            continue
        if item != "auth.json" or login:
            _link(out / item, operator / item)
    for item in homes.CODEX_ROLLOUTS if rollouts is not None else ():
        (cast(Path, rollouts) / item).mkdir(parents=True, exist_ok=True)
        _link(out / item, cast(Path, rollouts) / item)


def codex_agent_doc(src: Path) -> dict[str, object] | None:
    """A Claude agent file with a string description and a body as a Codex custom agent document, else None."""
    import yaml

    parts = re.split(r"^---[ \t\r]*$", src.read_text(), maxsplit=2, flags=re.M)
    if len(parts) != 3 or parts[0]:
        return None
    try:
        front: dict[str, object] | None = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return None
    meta: dict[str, object] = front if isinstance(front, dict) else {}
    name, description, body = meta.get("name"), meta.get("description"), parts[2].strip()
    if not (isinstance(description, str) and description.strip() and body):
        return None
    named = name.strip() if isinstance(name, str) and name.strip() else src.stem
    return {"name": named, "description": description, "developer_instructions": body}


def _codex_agents(claude_agents: Path, out: Path) -> None:
    """Write each Claude home agent with a string description and a body as a Codex custom agent file in ``out``."""
    import tomlkit

    out.mkdir()
    for src in sorted(p for p in claude_agents.iterdir() if p.is_file()):
        if doc := codex_agent_doc(src):
            _atomic_write(out / f"{src.stem}.toml", tomlkit.dumps(doc))


def _codex_persona(out: Path, claude: Path, master: bool, push: bool, switched: bool) -> None:
    from hooks.connectors.metadata import FILE

    if (claude / FILE).is_file():
        _link(out / FILE, claude / FILE)
    if master:
        _atomic_write(out / "AGENTS.md", codex_master_start((claude / "CLAUDE.md").read_text(), push, switched))
    else:
        _link(out / "AGENTS.md", claude / "CLAUDE.md")


def codex_master_start(text: str, push: bool, switched: bool) -> str:
    """The start text of a Codex master from its Claude one; a switched one above its limit raises."""
    from scripts.profiles import codex_master

    text = codex_master.persona(text, push)
    if switched:
        _hold("master", text, switched)
    return text


def _real_skills(
    claude: Path, below: dict[str, Path], above: dict[str, Path], stamp: dict[str, Any]
) -> dict[str, Path]:
    """What a Codex home copies its skills from: the plugins' ones, those of the Claude home and the layers' own."""
    held = {path.name: path for path in sorted((claude / "skills").iterdir()) if path.is_dir()}
    return {**below, **held} if doctrine.KEY in stamp else {**below, **held, **above}


def _target_skills(out: Path, claude: Path, real: dict[str, Path], stamp: dict[str, Any]) -> None:
    if doctrine.KEY in stamp:
        _link(out / doctrine.DIR, claude / doctrine.DIR)
    unlisted = _unlisted(claude)
    _skill_folders(out / "skills", {name: path for name, path in real.items() if name not in unlisted})
    _deferred_folders(out / "skills", {name: path for name, path in real.items() if name in unlisted})
    _link_commands(out / "skills", claude / "commands", real)


def _codex_sources(below: dict[str, Path], above: dict[str, Path]) -> dict[str, list[str]]:
    return {skill: [str(path), skills_cache.digest(path.resolve())] for skill, path in {**below, **above}.items()}


def render_codex(
    name: str,
    force: bool = False,
    overlays: Sequence[str] = (),
    isolate: bool = False,
    push: bool = False,
    strict: bool = True,
) -> Path | None:
    import tomlkit

    _i = cast("ModuleType", _install_module())
    # render_claude binds the recorded bundle copy inside the home; resolve the chain only after it.
    claude_fresh = render_claude(name, force=force, overlays=overlays, strict=strict) is None
    bundle, dirs = _bundle(), _chain(name, overlays)
    master = any(n.removeprefix("package:") == "master" for n, _ in dirs)
    operator = operator_codex_home()
    config = operator / "config.toml"
    text = config.read_text() if config.exists() else ""
    installed = tomllib.loads(text)
    stamp = _stamp(bundle, dirs)
    below, above = _codex_skills(bundle, dirs, stamp)
    current: dict[str, Any] = {
        "render": stamp,
        "operator": hashlib.sha256(text.encode()).hexdigest(),
        "hooks": _file_digest(operator / "hooks.json"),
        "login": (operator / "auth.json").is_file(),
        "isolate": isolate,
        **({"push": True} if push else {}),
        "skills": _codex_sources(below, above),
    }
    root = cast(Path, profile_dir(name, overlays))
    out = root / "codex"
    kept = _read_json(out / STAMP) or {}
    copies = cast(dict[str, str], kept.pop(SKILL_DIGESTS, {}))
    if (
        not force
        and claude_fresh
        and sources.path(root.name, "codex", root.parent).is_file()
        and (out / binding.FILE).is_file()
        and connectors.path(root.name, "codex", root.parent).is_file()
        and {**kept, "render": stamp} == current
        and _same_inputs(kept.get("render"), stamp)
        and _target_doctrine_fresh(out, stamp)
        and (out / compiled.TRIGGERS).is_file() is (compiled.KEY in stamp)
        and _skill_digests(out, copies) == copies
        and _commands_fresh(out / "skills", root / "claude" / "commands", copies)
        and all((out / item).is_symlink() for item in (homes.CODEX_ROLLOUTS if isolate else ()))
        and (not master or ((out / "AGENTS.md").is_file() and not (out / "AGENTS.md").is_symlink()))
    ):
        return None
    if out.exists():
        root = cast(Path, render_claude(name, force=True, overlays=overlays, strict=strict)).parent
        out = root / "codex"
        bundle, dirs = _bundle(), _chain(name, overlays)
        below, above = _codex_skills(bundle, dirs, stamp)
        current["skills"] = _codex_sources(below, above)
    manifest = sources.path(root.name, "codex", root.parent)
    claude = root / "claude"
    out.mkdir()
    _codex_persona(out, claude, master, push, compiled.KEY in stamp)
    real = _real_skills(claude, below, above, stamp)
    _target_skills(out, claude, real, stamp)
    current[SKILL_DIGESTS] = _skill_digests(out, real)
    if compiled.KEY in stamp:
        _link(out / compiled.TRIGGERS, claude / compiled.TRIGGERS)
    _codex_agents(claude / "agents", out / "agents")
    _link_codex_state(
        out, operator, current["login"], homes.rollouts(rendered_root(), home_key(name, overlays)) if isolate else None
    )
    _link(manifest, sources.path(root.name, "claude", root.parent))
    doc = _codex_config(installed, operator, out, _settings("codex", bundle, dirs))
    if isolate:
        doc["sqlite_home"] = str(out)
    persona_path = out / "AGENTS.md" if doctrine.KEY in stamp else claude / "CLAUDE.md"
    size = persona_path.stat().st_size
    if compiled.KEY not in stamp and (doctrine.KEY not in stamp or size > 32_768):
        doc["project_doc_max_bytes"] = max(65536, int(size * 1.25))
    declared = brain_server.without_direct(_mcp_servers("codex", bundle, dirs), stamp.get(brain_server.KEY, ()))
    servers, mounts = connectors.codex(declared)
    connectors.write(connectors.path(root.name, "codex", root.parent), mounts, name, "codex")
    if servers:
        doc["mcp_servers"] = servers
    root = agents_skills_home()
    hidden_skills = [p for p in sorted(root.iterdir()) if p.is_dir()] if root.is_dir() else []
    if hidden_skills:
        doc["skills"] = {"config": [{"path": str(p / "SKILL.md"), "enabled": False} for p in hidden_skills]}
    _atomic_write(out / "config.toml", tomlkit.dumps(doc))
    _i.save_json(out / STAMP, current)
    rendered = _read_json(claude / binding.FILE) or {}
    front = rendered.get("skills", stamp.get(doctrine.KEY, ()))
    bound = front if doctrine.KEY in stamp else {**below, **_skills(bundle, dirs), **above}
    binding.write(out, name, "codex", tuple(bound), rendered.get("missing_skills"))
    legacy = operator / f"{name}.config.toml"
    if _codex_stamp(legacy):
        legacy.unlink()
    return out


def _copilot_config(
    bundle: Path | None, dirs: list[tuple[str, Path]], out: Path, current: dict[str, Any]
) -> dict[str, Any]:
    from scripts.targets.copilot_target import CopilotAdapter

    declared = _mcp_servers("copilot", bundle, dirs)
    if shared := declared.get(MCP_SERVER_NAME):
        declared[MCP_SERVER_NAME] = {
            **shared,
            "headers": {**shared.get("headers", {}), header(OWN_HOME["copilot"]): str(out)},
        }
    direct = declared.get(brain_binding.SERVER, {})
    if direct.keys().isdisjoint(("tools", "excludeTools")) and declared.get(MCP_SERVER_NAME, {}).keys().isdisjoint(
        ("tools", "excludeTools")
    ):
        declared = brain_server.without_direct(declared, current.get(brain_server.KEY, ()))
    return {"mcpServers": cast(Callable[[dict[str, Any]], dict[str, Any]], CopilotAdapter().mcp_entries)(declared)}


def render_copilot(name: str, force: bool = False, overlays: Sequence[str] = (), strict: bool = True) -> Path | None:
    from scripts.targets.copilot_target import copilot_home

    claude_fresh = render_claude(name, force=force, overlays=overlays, strict=strict) is None
    bundle, dirs = _bundle(), _chain(name, overlays)
    current = _stamp(bundle, dirs)
    below = _codex_skills(bundle, dirs, current)[0] if doctrine.KEY in current else {}
    if below:
        current["skills"] = {skill: str(path) for skill, path in below.items()}
    root = cast(Path, profile_dir(name, overlays))
    out = root / "copilot"
    config = _copilot_config(bundle, dirs, out, current)
    if (
        not force
        and claude_fresh
        and _read_json(out / "mcp-config.json") == config
        and _same_inputs(_read_json(out / STAMP), current)
        and _target_doctrine_fresh(out, current)
    ):
        return None
    if out.exists():
        root = cast(Path, render_claude(name, force=True, overlays=overlays, strict=strict)).parent
        out = root / "copilot"
        bundle, dirs = _bundle(), _chain(name, overlays)
        config = _copilot_config(bundle, dirs, out, current)
    out.mkdir()
    _link(out / "copilot-instructions.md", root / "claude" / "CLAUDE.md")
    if doctrine.KEY in current:
        _link(out / doctrine.DIR, root / "claude" / doctrine.DIR)
        linked = {path.name: path for path in sorted((root / "claude" / "skills").iterdir())}
        named = {name: linked.pop(name) for name in _unlisted(root / "claude") if (linked[name] / "SKILL.md").is_file()}
        _relink(out / "skills", {**below, **linked})
        _deferred_folders(out / "skills", named)
    operator = copilot_home()
    for item in COPILOT_STATE:
        _link(out / item, operator / item)
    # Copilot sends header values literally, so this file holds the resolved gateway credential.
    with os.fdopen(os.open(out / "mcp-config.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(json.dumps(config, indent=2) + "\n")
    cast("ModuleType", _install_module()).save_json(out / STAMP, current)
    return out


def _warn(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr)


def _shared_pin(shared: Path | None, revision: str | None, root_revision: str) -> tuple[Path | None, str]:
    if revision == bundle_copy.UNPINNED:
        _warn("the launch recorded no commit for the shared bundle; rendering without it")
        return None, ""
    if shared is None:
        if revision:
            _warn(
                f"the launch recorded shared bundle commit {revision}, but no shared bundle is linked on this host; "
                "rendering without it"
            )
        return None, ""
    if revision is None:
        current = _commit(shared)
        if not current:
            _warn(f"the launch recorded no shared bundle commit and the shared bundle at {shared} has no commit")
            return None, ""
        _warn(
            f"the launch recorded no shared bundle commit, but the shared bundle at {shared} is linked; "
            f"rendering with its current commit {current}"
        )
        return shared, current
    if not revision:
        raise ValueError(
            f"the launch recorded bundle commit {root_revision} and an empty shared bundle commit, but the "
            f"shared bundle at {shared} is linked; launch again to record it"
        )
    return shared, revision


def render(
    target: str,
    name: str,
    force: bool = False,
    overlays: Sequence[str] = (),
    bundle_revision: str = "",
    isolate: bool = False,
    push: bool = False,
) -> Path | None:
    renderers = {"claude": render_claude, "codex": render_codex, "copilot": render_copilot}
    if target not in renderers:
        raise ValueError(f"{target} per-run profiles are not supported")
    options = {"strict": False, **({"isolate": isolate, "push": push} if target == "codex" else {})}
    if bundle_revision:
        root_revision, shared_revision, user_revision = bundle_copy.split_revision(bundle_revision)
        shared, shared_revision = _shared_pin(_shared(), shared_revision, root_revision)
        user = _user()
        if user is not None and not user_revision:
            raise ValueError(
                f"the launch recorded bundle commit {root_revision} and no user bundle commit, but the user bundle "
                f"at {user} is linked; launch again to record both"
            )
        with bundle_copy.recorded(
            _bundle(),
            root_revision,
            rendered_root(),
            user,
            user_revision,
            shared=shared,
            shared_revision=shared_revision,
        ):
            return renderers[target](name, force=force, overlays=overlays, **options)
    return renderers[target](name, force=force, overlays=overlays, **options)


def _rendered_keys(record: str) -> set[str]:
    root = rendered_root()
    swarm = root.glob(f"{homes.HOMES}/*/{homes.CURRENT}{homes.MANAGED}/{record}")
    return {path.parents[1].name for path in root.glob(f"*/{record}")} | {path.parents[2].name for path in swarm}


def rendered_profiles(target: str) -> list[str]:
    if target == "claude":
        return sorted(home.parent.name for home in rendered_root().glob("*/claude"))
    if target == "codex":
        legacy = operator_codex_home().glob("*.config.toml")
        named = {p.name.removesuffix(".config.toml") for p in legacy if _codex_stamp(p)}
        return sorted(_rendered_keys("codex/config.toml") | named)
    return sorted(_rendered_keys(f"{target}/mcp-config.json"))


def _retired() -> Callable[[str], bool]:
    _i = cast("ModuleType", _install_module())
    try:
        roots = (_bundle(), _shared(), _user())
    except ValueError:
        return lambda name: False
    linked = {entry["name"]: Path(entry["path"]) for entry in _i._get_linked_profiles() if entry.get("path")}
    return shipped.retired(roots, linked)


def _uncommitted(root: Path | None) -> bool:
    """Whether a bundle checkout holds a change no commit names that a home could be built from: a changed tracked
    file that is no document, or a new file in a layer folder. A folder git cannot read counts as one."""
    from hooks.lifecycle.reinstall import non_runtime

    if root is None:
        return False
    listed = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True
    )
    return bool(listed.returncode) or any(
        line[3:].startswith(LAYERS) if line.startswith("??") else not non_runtime(line[3:])
        for line in listed.stdout.splitlines()
    )


def _held_seats(target: str, key: str) -> list[str]:
    root = rendered_root()
    held = [(seat, homes.current(root, seat)) for seat in homes.seats(root, key)]
    return [seat for seat, home in held if home is not None and (home / target).is_dir()] or [key]


def _codex_options(seat: str) -> tuple[bool, bool]:
    """Whether the launch of a Codex home isolated it and pushed to it, read from the home, so a renewal keeps both."""
    home = homes.current(rendered_root(), seat)
    kept = (_read_json(home / "codex" / STAMP) if home is not None else None) or {}
    return bool(kept.get("isolate")), bool(kept.get("push"))


def rerender(target: str, skip: Sequence[str] = ()) -> list[str]:
    """Build again every rendered home whose inputs changed and name the seats built, each home as the launch of its
    seat made it; with an uncommitted bundle change every home is built, since no stamp names it."""
    _i = cast("ModuleType", _install_module())
    done: list[str] = []
    gone = _retired()
    try:
        force = any(map(_uncommitted, (_bundle(), _shared(), _user())))
    except ValueError:
        force = True
    with brain_server.install_answers():
        for key in rendered_profiles(target):
            name, overlays = split_key(key)
            if key not in skip and any(map(gone, (name, *overlays))):
                if homes.retire(rendered_root(), key):
                    print(
                        f"{_i._GREEN}[OK]{_i._RESET} Retired the {key} profile home: its profile is no longer shipped"
                    )
                else:
                    print(f"{_i._DIM}[--] Profile home {key} kept as it was: in use or not compiled{_i._RESET}")
                continue
            for seat in _held_seats(target, key):
                if seat in skip:
                    continue
                isolate, push = _codex_options(seat)
                try:
                    with _as_seated(seat):
                        built = render(target, name, force=force, overlays=overlays, isolate=isolate, push=push)
                except ValueError as exc:
                    print(f"{_i._DIM}[--] Profile home {seat} kept as it was: {exc}{_i._RESET}")
                    continue
                if built is None:
                    continue
                print(f"{_i._GREEN}[OK]{_i._RESET} Re-rendered the {seat} profile home")
                done.append(seat)
    return done


def _seed_linked_profiles(out: Path) -> None:
    _i = cast("ModuleType", _install_module())
    state_file = out / "state.json"
    state: dict[str, Any] = _i.load_json(state_file) if state_file.exists() else {}
    state["linked_profiles"] = _i._get_linked_profiles()
    _i.save_json(state_file, state)


def _render_scratch(args: argparse.Namespace) -> int:
    bundle = args.bundle or _bundle()
    _seed_linked_profiles(args.out)
    user = args.user_bundle or _user()
    shared = getattr(args, "shared_bundle", None) or _shared()
    env = {**os.environ, "AGENTIHOOKS_HOME": str(args.out.resolve())}
    if bundle is not None:
        env["AGENTIHOOKS_BUNDLE_PATH"] = str(bundle.resolve())
    if shared is not None:
        env["AGENTIHOOKS_SHARED_BUNDLE_PATH"] = str(shared.resolve())
    if user is not None:
        env["AGENTIHOOKS_USER_BUNDLE_PATH"] = str(user.resolve())
    argv = [sys.executable, "-m", "scripts.profiles.render", "render", args.name, "--target", args.target]
    # The child resolves the agentihooks home, bundle and corrections store at import, so only a fresh process sees them.
    cwd = Path(__file__).resolve().parents[2]
    argv += [f"--overlay={overlay}" for overlay in args.overlay]
    return subprocess.run([*argv, *(["--force"] if args.force else [])], env=env, cwd=cwd).returncode


def _print_persona(args: argparse.Namespace) -> int:
    try:
        sys.stdout.write(persona(args.name, args.scratch, args.overlay))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


def _validate(args: argparse.Namespace) -> int:
    return binding.main(args.canary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks profile")
    commands = parser.add_subparsers(dest="command", required=True)
    render_cmd = commands.add_parser("render", help="Render a profile into its own home for one harness")
    render_cmd.add_argument("name")
    render_cmd.add_argument("--target", choices=("claude", "codex", "copilot"), default="claude")
    render_cmd.add_argument("--force", action="store_true")
    render_cmd.add_argument("--overlay", action="append", default=[], help="Wear this overlay; repeat for up to three")
    render_cmd.add_argument("--out", type=Path, help="Render into this scratch agentihooks home, not the live one")
    render_cmd.add_argument("--bundle", type=Path, help="Bundle for --out (default: the linked bundle)")
    render_cmd.add_argument("--user-bundle", type=Path, help="User bundle for --out (default: the linked user bundle)")
    render_cmd.add_argument(
        "--shared-bundle", type=Path, help="Shared bundle for --out (default: the linked shared bundle)"
    )
    from scripts.profiles import agent_classes, certify, injections, loaded, measure

    measure.add_arguments(commands.add_parser("measure", help="Print a profile's first turn input tokens"))
    classes = commands.add_parser("classes", help="List the agent class of every profile, failing on none")
    agent_classes.add_arguments(classes)
    classes.set_defaults(run=agent_classes.main)
    told = commands.add_parser("injections", help="Measure what hooks added to a session, from its transcript")
    injections.add_arguments(told)
    told.set_defaults(run=injections.main)
    loads = commands.add_parser("loaded", help="Summarize a session's loaded instructions by reason and characters")
    loads.add_argument("session")
    loads.set_defaults(run=loaded.main)
    floors = commands.add_parser("certify", help="Prove a rendered home holds every floor and serves its doctrine")
    certify.add_arguments(floors)
    floors.set_defaults(run=certify.main)
    validate = commands.add_parser("validate", help="Validate the mounted profile through its live harness")
    validate.add_argument("--canary", required=True)
    show = commands.add_parser("binding", help="Print a profile home's binding record, never an environment value")
    show.add_argument("--home", type=Path, help="Profile home to read (default: this session's)")
    text = commands.add_parser("persona", help="Print the Claude persona a profile compiles to, rendering no home")
    text.add_argument("name")
    text.add_argument("--overlay", action="append", default=[], help="Wear this overlay; repeat for up to three")
    text.add_argument("--scratch", type=Path, required=True, help="Folder that takes the persona's source record")
    text.set_defaults(run=_print_persona)
    validate.set_defaults(run=_validate)
    args = parser.parse_args(argv)
    if "run" in vars(args):
        run: Callable[[argparse.Namespace], int] = args.run
        return run(args)
    if args.command == "binding":
        try:
            print(json.dumps(cast(Callable[[Path | None], dict[str, Any]], binding.record)(args.home)))
        except (OSError, ValueError, KeyError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "measure":
        return measure.main(args)
    if args.out is None:
        for flag, value in (
            ("--bundle", args.bundle),
            ("--shared-bundle", args.shared_bundle),
            ("--user-bundle", args.user_bundle),
        ):
            if value is not None:
                render_cmd.error(f"{flag} needs --out")
    try:
        if args.out is not None:
            return _render_scratch(args)
        out = render(args.target, args.name, force=args.force, overlays=args.overlay)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if out is None:
        print(f"{args.name} ({args.target}) is up to date")
    else:
        print(f"Rendered {args.name} ({args.target}) → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
