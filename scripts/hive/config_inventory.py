import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hooks.context import profile_chain
from scripts.profiles import shipped

GLOBAL_TARGETS = ("claude", "codex")
STATED_RULE = re.compile(r"<!-- (?:doctrine|rule): (rule/\S+) -->")


@dataclass(frozen=True)
class Sources:
    bundle: Path | None
    shared: Path | None
    user: Path | None
    linked: dict[str, Path]
    registered: tuple[str, ...]


def _root(installed: Mapping[str, Any], name: str) -> Path | None:
    root = installed.get(name, {}).get("path")
    return Path(root) if root else None


def _sources(installed: Mapping[str, Any]) -> Sources:
    linked = installed.get("linked_profiles", [])
    return Sources(
        _root(installed, "bundle"),
        _root(installed, "shared_bundle"),
        _root(installed, "user_bundle"),
        {entry["name"]: Path(entry["path"]) for entry in linked if entry.get("path")},
        tuple(entry["name"] for entry in linked),
    )


def _missing_profiles(sources: Sources, chain: str) -> list[str]:
    resolved = {
        name
        for name, path in profile_chain.profile_dirs(
            sources.bundle, chain, sources.linked, sources.user, sources.shared
        )
        if _profile(path)
    }
    return sorted(name for name in chain.split(",") if name and name not in resolved)


def _source_errors(sources: Sources) -> list[str]:
    errors = [
        f"global source {name} unavailable"
        for name, path in (("bundle", sources.bundle), ("shared_bundle", sources.shared), ("user_bundle", sources.user))
        if path is not None and not path.is_dir()
    ]
    errors.extend(
        f"global source linked profile {name} unavailable"
        for name in sources.registered
        if name not in sources.linked or not _profile(sources.linked[name])
    )
    return errors


def _features(sources: Sources, chain: str, kind: str, target: str = "claude") -> set[str]:
    from scripts import install

    dirs = profile_chain.profile_dirs(sources.bundle, chain, sources.linked, sources.user, sources.shared)
    bundles = [root for root in (sources.bundle, sources.shared, sources.user) if root is not None]
    roots = [profile_chain.layer_root(root) for root in bundles]
    roots.extend(path for _, path in profile_chain.unlayered(dirs, bundles))
    layers = [path for _, path in profile_chain.package_layer(dirs, (kind, install.PACKAGE_FEATURES_DIR / kind))]
    layers.extend(root / ".claude" / kind for root in roots)
    if target == "codex" and kind == "skills":
        layers.extend(root / ".codex" / kind for root in roots)
    found: set[str] = set()
    for layer in layers:
        if layer.is_dir():
            for path in layer.iterdir():
                if kind == "skills" and (path / "SKILL.md").is_file():
                    found.add(path.name)
                elif kind == "rules" and path.is_file() and path.suffix == ".md" and path.name != "README.md":
                    found.add(path.name)
    return found


def _names(folder: Path) -> set[str]:
    return (
        {path.name for path in folder.iterdir() if path.exists() and not path.name.startswith(".")}
        if folder.is_dir()
        else set()
    )


def _present(folder: Path, kind: str) -> set[str]:
    return {
        name
        for name in _names(folder)
        if ((folder / name / "SKILL.md").is_file() if kind == "skills" else (folder / name).is_file())
    }


def _on_demand(home: Path, kind: str) -> set[str]:
    from scripts.profiles import doctrine

    if kind == "skills":
        return _present(home / doctrine.DIR / "skills", kind)
    try:
        doctrine.texts(home)
        places = {row["id"]: row["place"] for row in doctrine.record(home)["docs"]}
        stated = set(STATED_RULE.findall((home / "CLAUDE.md").read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    held = {doc_id for doc_id, place in places.items() if place == "demand" or doc_id in stated}
    return {f"{doc_id.removeprefix('rule/')}.md" for doc_id in held if doc_id.startswith("rule/")}


def _profile(path: Path) -> bool:
    if not path.is_dir():
        return False
    return (
        (path / "CLAUDE.md").is_file()
        or (path / "profile.yml").is_file()
        or any(file.is_file() for target in (".claude", ".codex", ".copilot") for file in (path / target).rglob("*"))
    )


def _profiles(sources: Sources) -> tuple[list[str], list[str]]:
    managed = set(sources.registered)
    unmanaged: set[str] = set()
    for root in (sources.bundle, sources.shared, sources.user):
        if root is None or not (root / "profiles").is_dir():
            continue
        names = shipped.tracked(root)
        for path in (root / "profiles").iterdir():
            if path.name.startswith("_") or (names is not None and path.name not in names):
                continue
            if _profile(path):
                managed.add(path.name)
            elif path.is_dir():
                unmanaged.add(f"profiles {path.name}")
    return sorted(managed), sorted(unmanaged)


def _role(path: Path) -> str:
    resolved = path.resolve()
    roles = profile_chain.PACKAGE_ROLES.resolve()
    return resolved.relative_to(roles).parts[0] if resolved.is_relative_to(roles) else ""


def _roles(state: Path, sources: Sources) -> tuple[list[str], list[str], set[str]]:
    from scripts.hive import config_roles
    from scripts.profiles import binding, render

    found: list[str] = []
    errors: list[str] = []
    represented: set[str] = set()
    gone = shipped.retired((sources.bundle, sources.shared, sources.user), sources.linked)
    for home in sorted((state / "profiles").glob("*/*")):
        if home.name not in {"claude", "codex", "copilot"} or not home.is_dir():
            continue
        if any(map(gone, home.parent.name.split(render.KEY_SEPARATOR))):
            continue
        chain = profile_chain.rendered_chain(home)
        label = f"{home.name} {','.join(chain) or home.parent.name}"
        if not chain:
            errors.append(f"role {label} profile unknown")
            continue
        represented.update(name.removeprefix("package:") for name in chain)
        manifest = home.parent / f"{home.name}.sources.json"
        persona = binding.PERSONAS.get(home.name)
        notes: list[str] = []
        if manifest.exists() or (home / binding.FILE).exists() or (persona is not None and (home / persona).is_file()):
            roots = tuple(
                root
                for root in (sources.bundle, sources.shared, sources.user, *sources.linked.values())
                if root is not None
            )
            missing, stale = config_roles.grade(home, label, roots, notes)
            status = "incomplete" if missing else "stale" if stale else "complete"
        else:
            missing = [f"role {label} profile missing {name}" for name in _missing_profiles(sources, ",".join(chain))]
            for kind in ("rules", "skills") if home.name == "claude" else ("skills",):
                expected = _features(sources, ",".join(chain), kind, home.name)
                missing.extend(
                    f"role {label} {kind} missing {name}" for name in sorted(expected - _present(home / kind, kind))
                )
            status = "incomplete" if missing else "complete"
        errors.extend(missing)
        found.append(f"{label} {status}" + (f" ({'; '.join(notes)})" if notes else ""))
    return found, errors, represented


def _global_chain(installed: Mapping[str, Any], target: str = "claude") -> str:
    global_state = installed.get("targets", {}).get("global", {})
    record = (
        global_state
        if target == "claude" and isinstance(global_state.get("profile"), str)
        else global_state.get(target, {})
    )
    profile = record.get("profile")
    return profile if isinstance(profile, str) else ""


def reported_profiles(snapshot: Mapping[str, Any]) -> dict[str, str]:
    profiles = snapshot.get("global_profiles", {})
    return {
        target: profile for target in GLOBAL_TARGETS if isinstance(profile := profiles.get(target), str) and profile
    }


def collect(home: Path, state: Path, installed: Mapping[str, Any]) -> dict[str, list[str] | dict[str, str]]:
    sources = _sources(installed)
    profiles, unmanaged = _profiles(sources)
    role_installs, errors, represented = _roles(state, sources)
    errors.extend(_source_errors(sources))
    chain = _global_chain(installed)
    if not chain:
        errors.append("global profile unknown")
    errors.extend(f"global profile missing {name}" for name in _missing_profiles(sources, chain))
    found = {"profiles": profiles}
    for kind in ("rules", "skills"):
        expected = _features(sources, chain, kind) if chain else set[str]()
        actual = _names(home / ".claude" / kind)
        present = _present(home / ".claude" / kind, kind) | _on_demand(home / ".claude", kind)
        found[kind] = sorted(present & expected)
        errors.extend(f"global {kind} missing {name}" for name in sorted(expected - present))
        for name in sorted(actual - expected):
            role = _role(home / ".claude" / kind / name)
            if not role:
                unmanaged.append(f"{kind} {name}")
            elif role not in represented:
                role_installs.append(f"global {role} {kind} {name} complete")
    return found | {
        "unmanaged": sorted(unmanaged),
        "role_installs": sorted(role_installs),
        "artifact_errors": sorted(errors),
        "global_profiles": {target: _global_chain(installed, target) or "uninstalled" for target in GLOBAL_TARGETS},
    }


def mcp(home: Path, installed: Mapping[str, Any]) -> list[str]:
    import json

    sources = _sources(installed)
    chain = _global_chain(installed)
    dirs = (
        profile_chain.profile_dirs(sources.bundle, chain, sources.linked, sources.user, sources.shared) if chain else []
    )
    roots = [root for root in (sources.bundle, sources.shared, sources.user) if root is not None]
    roots.extend(path for _, path in dirs)
    declared: set[str] = set()
    for root in roots:
        path = root / ".claude" / ".mcp.json"
        if not path.is_file():
            path = root / ".mcp.json"
        try:
            declared.update(json.loads(path.read_text()).get("mcpServers") or {})
        except (OSError, ValueError):
            continue
    present: set[str] = set()
    for path in (home / ".claude.json", home / ".claude" / ".mcp.json"):
        try:
            present.update(json.loads(path.read_text()).get("mcpServers", {}))
        except (OSError, ValueError):
            continue
    return sorted(set(installed.get("managed_mcp_servers", [])) | (declared & present))


def errors(snapshot: Mapping[str, Any], sections: tuple[str, ...]) -> list[str]:
    return [
        entry
        for entry in snapshot.get("artifact_errors", [])
        if any(f" {section} " in entry for section in sections)
        or (
            (" profile " in entry or " source " in entry)
            and bool({"profiles", "rules", "skills", "mcp", "conditions"}.intersection(sections))
        )
    ]
