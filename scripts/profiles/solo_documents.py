from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import tomlkit

from scripts.profiles.solo_types import Profile, SoloError, place, write

Tree = dict[str, Any]
Row = dict[str, Any]

SERVERS = ".mcp.json"
SETTINGS = ".claude/settings.local.json"
CODEX = ".codex/config.toml"
DOCUMENTS = {SERVERS: "claude", SETTINGS: "claude", CODEX: "codex"}
WHOLE = (["mcpServers"], ["mcp_servers"])
APPROVED = "enabledMcpjsonServers"


@dataclass(frozen=True)
class Document:
    made: bool = False
    added: dict[str, list[Row]] = field(default_factory=dict[str, list[Row]])
    before: str = ""


@dataclass(frozen=True)
class Change:
    at: str
    after: Document
    text: str | None
    changed: bool
    kept: tuple[str, ...] = ()


def _parse(path: Path, text: str) -> Tree:
    try:
        found: Any = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text or "{}")
    except ValueError as error:
        raise SoloError(f"{path} cannot be read: {error}") from error
    if not isinstance(found, dict):
        raise SoloError(f"{path} must hold one mapping")
    return cast(Tree, found)


def _layer(profile: Profile, folder: str, name: str) -> Tree:
    for path in (profile.folder / folder / name, profile.folder / name):
        if path.is_file():
            return _parse(path, path.read_text())
    return {}


def ships(profile: Profile) -> bool:
    names = {
        "claude": [(".claude", "settings.overrides.json"), (".claude", ".mcp.json")],
        "codex": [(".codex", "config.overrides.toml"), (".codex", "mcp.overrides.toml"), (".claude", ".mcp.json")],
    }
    return any(_layer(profile, folder, name) for target in profile.targets for folder, name in names[target])


def _installer() -> Any:
    from scripts import install

    return install


def _claude_servers(profile: Profile) -> Tree:
    servers: Tree = _layer(profile, ".claude", ".mcp.json").get("mcpServers") or {}
    if not servers:
        return {}
    _installer()
    from scripts.targets._common import drop_if_credentialed, sanitize_env_and_headers

    clean = {
        name: sanitize_env_and_headers(name, spec, SERVERS)
        for name, spec in servers.items()
        if not drop_if_credentialed(name, spec, SERVERS)
    }
    return {"mcpServers": clean} if clean else {}


def _claude_settings(profile: Profile) -> Tree:
    layer = _layer(profile, ".claude", "settings.overrides.json")
    if not layer:
        return {}
    install = _installer()
    from scripts.targets.claude_target import settings_document

    return settings_document(install._resolve_profile_hook_paths(layer, profile.folder))


def _codex_config(profile: Profile) -> Tree:
    layer = _layer(profile, ".codex", "config.overrides.toml")
    layer.pop("_agentihooks", None)
    native = _layer(profile, ".codex", "mcp.overrides.toml") or _layer(profile, ".claude", ".mcp.json")
    servers: Tree = native.get("mcpServers") or {}
    if not servers:
        return layer
    _installer()
    from scripts.targets.codex_target import codex_mcp_entry

    entries = {name: codex_mcp_entry(name, dict(spec))[0] for name, spec in servers.items()}
    mine = {name: entry for name, entry in entries.items() if entry is not None}
    return {**layer, "mcp_servers": {**(layer.get("mcp_servers") or {}), **mine}} if mine else layer


LAYERS: dict[str, Callable[[Profile], Tree]] = {
    SERVERS: _claude_servers,
    SETTINGS: _claude_settings,
    CODEX: _codex_config,
}


def _add(doc: Tree, layer: Tree, path: list[str], rows: list[Row], kept: list[str]) -> None:
    for key, value in layer.items():
        at = [*path, key]
        if isinstance(value, dict) and value and path not in WHOLE:
            if key not in doc:
                doc[key] = {}
            if isinstance(doc[key], dict):
                _add(doc[key], cast(Tree, value), at, rows, kept)
            else:
                kept.append(".".join(at))
        elif isinstance(value, list) and isinstance(doc.get(key, []), list):
            fresh = [item for item in cast(list[Any], value) if item not in doc.get(key, [])]
            if fresh:
                doc[key] = [*doc.get(key, []), *fresh]
                rows.append({"at": at, "items": fresh})
        elif key not in doc:
            doc[key] = value
            rows.append({"at": at, "value": value})
        elif doc[key] != value:
            kept.append(".".join(at))


def _strip(doc: Tree, rows: Iterable[Row]) -> None:
    for row in rows:
        *path, key = cast(list[str], row["at"])
        chain = [doc]
        for name in path:
            below = chain[-1].get(name)
            if not isinstance(below, dict):
                break
            chain.append(cast(Tree, below))
        if len(chain) <= len(path) or key not in chain[-1]:
            continue
        current = chain[-1][key]
        if "items" in row and isinstance(current, list):
            left = [item for item in cast(list[Any], current) if item not in row["items"]]
            chain[-1][key] = left
            if not left:
                del chain[-1][key]
        elif "value" in row and current == row["value"]:
            del chain[-1][key]
        for depth in range(len(path), 0, -1):
            if not chain[depth]:
                del chain[depth - 1][path[depth - 1]]


def _dump(at: str, doc: Tree, old: str) -> str:
    if at.endswith(".toml"):
        return tomlkit.dumps(doc)
    indent = re.search(r"^([ \t]+)\S", old, re.MULTILINE)
    return json.dumps(doc, indent=indent.group(1) if indent else 2, ensure_ascii=False) + "\n"


def _file(into: Path, name: str) -> tuple[str, Path, str]:
    folder, _, last = name.rpartition("/")
    at = place(into, folder or ".", last)
    path = into / at
    if path.is_symlink():
        raise SoloError(f"{path} is a link; a solo link writes only into the folder's own file")
    return at, path, path.read_text() if path.is_file() else ""


def _change(into: Path, name: str, old: Document, keep: Mapping[str, list[Row]], layers: Mapping[str, Tree]) -> Change:
    at, path, text = _file(into, name)
    before = _parse(path, text)
    doc: Tree = tomlkit.parse(text) if at.endswith(".toml") else _parse(path, text)
    for profile, rows in old.added.items():
        if profile not in keep:
            _strip(doc, reversed(rows))
    added = dict(keep)
    kept: list[str] = []
    for profile, layer in layers.items():
        rows: list[Row] = []
        _add(doc, layer, [], rows, kept)
        if rows:
            added[profile] = rows
    made = bool(added) and (old.made or not path.exists())
    own = old.before if old.added else text
    new = own if own and _parse(path, own) == doc else _dump(at, doc, text)
    changed = _parse(path, new) != before
    after = Document(made, added, "" if made else own)
    if old.made and not doc:
        return Change(at, after, None, path.exists(), tuple(kept))
    return Change(at, after, new, changed, tuple(kept))


def _approved(change: Change) -> dict[str, list[str]]:
    return {profile: [row["at"][1] for row in rows] for profile, rows in change.after.added.items()}


def plan(into: Path, profiles: Iterable[Profile], record: Mapping[str, Document]) -> dict[str, Change]:
    listed = list(profiles)
    changes: dict[str, Change] = {}
    for name, target in DOCUMENTS.items():
        layers = {p.name: LAYERS[name](p) for p in listed if target in p.targets}
        if name == SETTINGS:
            for profile, servers in _approved(changes[SERVERS]).items() if SERVERS in changes else ():
                layers[profile] = {**layers[profile], APPROVED: [*layers[profile].get(APPROVED, []), *servers]}
        if any(layers.values()) or name in record:
            changes[name] = _change(into, name, record.get(name, Document()), {}, layers)
    return changes


def without(into: Path, record: Mapping[str, Document], profile: str) -> dict[str, Change]:
    return {
        name: _change(into, name, old, {who: rows for who, rows in old.added.items() if who != profile}, {})
        for name, old in record.items()
    }


def apply(into: Path, changes: Mapping[str, Change]) -> dict[str, Document]:
    for change in changes.values():
        if change.changed and change.text is not None:
            write(into / change.at, change.text.encode())
        elif change.changed:
            (into / change.at).unlink(missing_ok=True)
    return {name: change.after for name, change in changes.items() if change.after.added}
