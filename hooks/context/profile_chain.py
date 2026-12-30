"""Bundle and profile-chain resolution from ``state.json``."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import NoneType
from typing import Any, cast

BUILT_IN_PROFILES = Path(__file__).resolve().parents[2] / "profiles"
PACKAGE_ROLES = BUILT_IN_PROFILES / "package" / "roles"
PACKAGE_PREFIX = "package:"
BUNDLE_PROFILES = "profiles"
BUNDLE_MANIFEST = "bundle.yml"
RENDER_STAMP = ".agentihooks-render.json"
OVERLAY_CAP = 3
CONNECTOR_KEYS = ("every", "max_bytes")
HIVE_CAPABILITIES = "AGENTIHOOKS_HIVE_CAPABILITIES"
USER_BUNDLE_ENV = "AGENTIHOOKS_USER_BUNDLE_PATH"
SHARED_BUNDLE_ENV = "AGENTIHOOKS_SHARED_BUNDLE_PATH"


def state_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "state.json"


def read_state() -> dict:
    try:
        path = state_path()
        if path.exists():
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def bundle_path(state: dict, environ: Mapping[str, str] | None = None) -> Path | None:
    return _slot_path(state, "bundle", "AGENTIHOOKS_BUNDLE_PATH", environ)


def _slot_path(state: dict, key: str, env_name: str, environ: Mapping[str, str] | None) -> Path | None:
    bp = (state.get(key) or {}).get("path")
    if bp and (path := Path(bp).expanduser()).is_dir():
        return path
    raw = (environ or {}).get(env_name, "")
    if raw and (path := Path(raw).expanduser().resolve()).is_dir():
        return path
    return None


def user_bundle_path(state: dict, environ: Mapping[str, str] | None = None) -> Path | None:
    return _slot_path(state, "user_bundle", USER_BUNDLE_ENV, environ)


def shared_bundle_path(state: dict, environ: Mapping[str, str] | None = None) -> Path | None:
    return _slot_path(state, "shared_bundle", SHARED_BUNDLE_ENV, environ)


def registered_user_bundle(state: dict, environ: Mapping[str, str]) -> Path | None:
    raw = (state.get("user_bundle") or {}).get("path") or environ.get(USER_BUNDLE_ENV, "")
    return Path(raw).expanduser() if raw else None


def bundle_roots(state: dict[str, Any], layer: bool = False) -> list[tuple[str, Path]]:
    found = [("root", bundle_path(state)), ("shared", shared_bundle_path(state)), ("user", user_bundle_path(state))]
    return [(kind, layer_root(path) if layer else path) for kind, path in found if path is not None]


def layer_root(root: Path) -> Path:
    import yaml

    manifest = root / BUNDLE_MANIFEST
    loaded: object = yaml.safe_load(manifest.read_text()) if manifest.is_file() else None
    data: dict[str, object] = cast("dict[str, object]", loaded) if isinstance(loaded, dict) else {}
    raw = data.get("layer")
    if raw is None:
        return root
    layer = Path(os.path.normpath(root / str(raw)))
    if not isinstance(raw, str) or not layer.resolve().is_relative_to(root.resolve()):
        print(f"agentihooks: {manifest} layer {raw!r} is not inside the bundle; using the bundle root", file=sys.stderr)
        return root
    return layer


def unlayered(dirs: list[tuple[str, Path]], roots: Iterable[Path | None]) -> list[tuple[str, Path]]:
    """The chain's profile dirs less any one a bundle ships as its layer, whose content already arrives through it."""
    shipped = {layer_root(root).resolve() for root in roots if root is not None}
    return [(name, path) for name, path in dirs if path.resolve() not in shipped]


def doctrine(root: Path) -> Path:
    """A bundle's shared doctrine; a bundle naming a layer keeps its root ``CLAUDE.md`` for its own development."""
    layer = layer_root(root)
    directive = layer / ".claude" / "CLAUDE.md"
    return directive if directive.exists() or layer != root else root / "CLAUDE.md"


def missing_bundle_roots(state: dict) -> list[tuple[str, Path]]:
    found = []
    for kind, key in (("root", "bundle"), ("shared", "shared_bundle"), ("user", "user_bundle")):
        raw = (state.get(key) or {}).get("path")
        if raw and not Path(raw).expanduser().is_dir():
            found.append((kind, Path(raw).expanduser()))
    return found


def profile_holders(bundle: Path | None, user: Path | None, shared: Path | None = None) -> dict[str, list[str]]:
    """Each profile name found in more than one bundle, with the bundles holding it in precedence order."""
    holders: dict[str, list[str]] = {}
    for kind, root in (("root", bundle), ("shared", shared), ("user", user)):
        if root is None:
            continue
        for path in (root / BUNDLE_PROFILES).glob("*"):
            if path.is_dir():
                holders.setdefault(path.name, []).append(kind)
    return {name: kinds for name, kinds in holders.items() if len(kinds) > 1}


def profile_collisions(bundle: Path | None, user: Path | None, shared: Path | None = None) -> list[str]:
    return sorted(profile_holders(bundle, user, shared))


def active_profile(state: dict) -> str | None:
    from hooks.targets import global_record

    return os.environ.get("AGENTIHOOKS_PROFILE") or global_record(state).get("profile") or None


def linked_profiles(state: dict) -> dict[str, Path]:
    linked = {}
    for entry in state.get("linked_profiles", []) or []:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("path"):
            continue
        path = Path(entry["path"]).expanduser()
        if path.is_dir():
            linked[str(entry["name"])] = path
    return linked


def parents(path: Path) -> list[str]:
    import yaml

    manifest = path / "profile.yml"
    data = yaml.safe_load(manifest.read_text()) or {} if manifest.is_file() else {}
    return data.get("extends", [])


def _manifest(path: Path) -> dict[str, Any]:
    import yaml

    manifest = path / "profile.yml"
    return yaml.safe_load(manifest.read_text()) or {} if manifest.is_file() else {}


def manifestos(path: Path) -> dict:
    picks = _manifest(path).get("manifestos") or {}
    return picks if isinstance(picks, dict) else {}


def takes_package_features(dirs: list[tuple[str, Path]]) -> bool:
    """False when a profile in the chain sets `package_features: false`: a single-user assistant that leaves out
    agentihooks' own skills, agents, commands and rules, which serve swarm and fleet development."""
    return all(_manifest(path).get("package_features", True) is not False for _, path in dirs)


def package_layer(dirs: list[tuple[str, Path]], layer: tuple[str, Path]) -> list[tuple[str, Path]]:
    """The package feature layer as a one-item list, or empty when the chain leaves package features out."""
    return [layer] if takes_package_features(dirs) else []


def overlays(path: Path) -> list[str]:
    import yaml

    manifest = path / "profile.yml"
    data = yaml.safe_load(manifest.read_text()) or {} if manifest.is_file() else {}
    return data.get("allowedOverlays", [])


def connectors(profile_dirs: list[tuple[str, Path]] | Path) -> dict[str, dict[str, int] | bool]:
    found: dict[str, dict[str, int] | bool] = {}
    dirs = [(profile_dirs.name, profile_dirs)] if isinstance(profile_dirs, Path) else profile_dirs
    for profile, path in dirs:
        declared: object = _manifest(path).get("connectors")
        if declared is None:
            continue
        if isinstance(declared, list):
            names = cast("list[object]", declared)
            if any(not isinstance(name, str) or not name for name in names):
                raise ValueError(f"profile {profile} connectors must be a list of names")
            declared = dict.fromkeys(cast("list[str]", names))
        if not isinstance(declared, dict):
            raise ValueError(f"profile {profile} connectors must be a list or mapping of names to settings")
        for name, given in cast("dict[str, object]", declared).items():
            if given is False:
                found[name] = False
                continue
            row = cast("dict[str, object]", given) if isinstance(given, dict) else {}
            keys = (*CONNECTOR_KEYS, "max_chars")
            wrong = [key for key, value in row.items() if key not in keys or type(value) is not int or value < 0]
            if wrong or not isinstance(given, (dict, NoneType)):
                raise ValueError(
                    f"profile {profile} connector {name} takes {' and '.join(keys)} as whole numbers, or false"
                )
            previous = found.get(name)
            found[name] = {**(previous if isinstance(previous, dict) else {}), **cast("dict[str, int]", row)}
    return found


def wears(path: Path) -> list[str]:
    import yaml

    manifest = path / "profile.yml"
    data = yaml.safe_load(manifest.read_text()) or {} if manifest.is_file() else {}
    if data.get("kind") != "overlay":
        return []
    roles = data.get("wears") or []
    if not isinstance(roles, list):
        raise ValueError(f"overlay {path.name} wears must be a list of roles")
    return [str(role) for role in roles]


def hive_capabilities(environ: Mapping[str, str]) -> set[str]:
    return {value.strip() for value in environ.get(HIVE_CAPABILITIES, "").split(",") if value.strip()}


def require_capabilities(profile_dirs: list[tuple[str, Path]], available: set[str]) -> None:
    import yaml

    for name, path in profile_dirs:
        manifest = path / "profile.yml"
        data = yaml.safe_load(manifest.read_text()) or {} if manifest.is_file() else {}
        required = data.get("required_capabilities", []) if isinstance(data, dict) else None
        if not isinstance(required, list) or any(not isinstance(item, str) or not item.strip() for item in required):
            raise ValueError(f"profile {name} required_capabilities must be a list of nonempty strings")
        missing = sorted(set(required) - available)
        if missing:
            raise ValueError(f"overlay {name} requires hive capabilities: {', '.join(missing)}")


def card(name: str, path: Path) -> dict:
    """The agent card a profile declares: its description and its capabilities, each capability once."""
    data = _manifest(path)
    if not isinstance(data, dict):
        raise ValueError(f"profile {name} profile.yml must be a mapping")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"profile {name} description must be a string")
    capabilities = data.get("capabilities", [])
    if not isinstance(capabilities, list) or any(
        not isinstance(item, str) or not item.strip() for item in capabilities
    ):
        raise ValueError(f"profile {name} capabilities must be a list of nonempty strings")
    return {"name": name, "description": description, "capabilities": list(dict.fromkeys(capabilities))}


def role(profile_dirs: list[tuple[str, Path]]) -> str | None:
    return next((path.name for _, path in profile_dirs if path.parent == PACKAGE_ROLES), None)


def worn(profile_dirs: list[tuple[str, Path]], chosen: list[str], resolve: Callable[[str], Path | None]) -> list[str]:
    """The chosen overlays once each in sorted order, refusing more than the cap or one not wearing the chain's role."""
    names = list(dict.fromkeys(chosen))
    if len(names) > OVERLAY_CAP:
        raise ValueError(f"an agent wears at most {OVERLAY_CAP} overlays; {len(names)} were chosen: {', '.join(names)}")
    base = role(profile_dirs)
    for name in names:
        path = resolve(name)
        if path is None:
            raise ValueError(f"overlay {name} not found")
        if base not in wears(path):
            refusal = f"does not wear the {base} role" if base else "needs a chain with a package base role"
            raise ValueError(f"overlay {name} {refusal}")
    return sorted(names)


def rendered_overlays(home: Path) -> list[str]:
    try:
        stamp = json.loads((Path(home) / RENDER_STAMP).read_text())
        rendered = stamp["render"] if "render" in stamp else stamp
        return [str(name) for name in rendered["overlays"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def rendered_chain(home: Path) -> list[str]:
    try:
        stamp = json.loads((Path(home) / RENDER_STAMP).read_text())
        rendered = stamp["render"] if "render" in stamp else stamp
        return [str(name) for name in rendered["chain"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def rendered_brain(home: Path) -> dict[str, Any]:
    """The brain binding of the swarm launch the home was rendered for, empty when there was none."""
    try:
        stamp = json.loads((home / RENDER_STAMP).read_text())
        return dict(stamp.get("render", stamp)["swarm_brain"])
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return {}


def inherited(profile_dirs: list[tuple[str, Path]]) -> set[str]:
    return {parent for _, path in profile_dirs for parent in parents(path)}


def expand_profiles(names: list[str], resolve: Callable[[str], Path | None]) -> list[str]:
    out = []
    seen = set()
    visiting = []

    def visit(name):
        if name in visiting:
            raise ValueError(f"Profile inheritance cycle: {' -> '.join(visiting + [name])}")
        if name in seen:
            return
        path = resolve(name)
        if path is None:
            raise ValueError(f"Profile '{name}' not found in inheritance chain: {' -> '.join(visiting + [name])}")
        visiting.append(name)
        for parent in parents(path):
            visit(parent)
        visiting.pop()
        seen.add(name)
        out.append(name)

    for name in names:
        visit(name)
    return out


def profile_candidates(
    bundle: Path | None,
    profile_csv: str | None,
    linked: dict[str, Path],
    user: Path | None = None,
    shared: Path | None = None,
) -> list[tuple[str, list[Path]]]:
    """Each chained profile name with its candidate dirs, highest priority first."""

    def candidates(name):
        if name.startswith(PACKAGE_PREFIX):
            return [PACKAGE_ROLES / name.removeprefix(PACKAGE_PREFIX)]
        paths = [BUILT_IN_PROFILES / name]
        if bundle is not None:
            paths.append(bundle / BUNDLE_PROFILES / name)
        if shared is not None:
            paths.append(shared / BUNDLE_PROFILES / name)
        if user is not None:
            paths.append(user / BUNDLE_PROFILES / name)
        if name in linked:
            paths.append(linked[name])
        paths.append(PACKAGE_ROLES / name)
        return paths

    def resolve(name):
        return next((path for path in candidates(name) if path.is_dir()), None)

    names = [part.strip() for part in (profile_csv or "").split(",") if part.strip()]
    found = [name for name in names if resolve(name) is not None]
    expanded = expand_profiles(found, resolve)
    return [(name, candidates(name)) for name in expanded + [name for name in names if name not in found]]


def profile_dirs(
    bundle: Path | None,
    profile_csv: str | None,
    linked: dict[str, Path],
    user: Path | None = None,
    shared: Path | None = None,
) -> list[tuple[str, Path]]:
    """The chain's resolved profile dirs: the first existing candidate per name."""
    out = []
    for name, candidates in profile_candidates(bundle, profile_csv, linked, user, shared):
        found = next((path for path in candidates if path.is_dir()), None)
        if found is not None:
            out.append((name, found))
    return out


def rendered_dirs(
    bundle: Path | None,
    profile_csv: str,
    linked: dict[str, Path],
    user: Path | None = None,
    shared: Path | None = None,
) -> list[tuple[str, Path]]:
    """The chain a profile home renders: the profile's dirs plus every overlay the chain declares."""
    dirs = profile_dirs(bundle, profile_csv, linked, user, shared)
    declared = [overlay for _, path in dirs for overlay in overlays(path)]
    return profile_dirs(bundle, ",".join([profile_csv, *declared]), linked, user, shared) if declared else dirs
