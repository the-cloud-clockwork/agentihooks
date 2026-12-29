"""The class of an agent: one value its profile declares under ``otel.agent_class``, by which running agents are counted
and set. A ``profile.yml`` declares it for a profile, a ``command.yml`` for an agent package."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, TypeGuard, cast

from hooks.context import profile_chain

KEY = "agent_class"
UNCLASSIFIED = "unclassified"
MANIFEST = "profile.yml"
PACKAGE = "command.yml"
SEATS = frozenset({"master", "slave"})
CLASS = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _read(manifest: Path) -> dict[str, object]:
    import yaml

    try:
        loaded: object = yaml.safe_load(manifest.read_text())
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return loaded if _mapping(loaded) else {}


def _value(data: Mapping[str, object]) -> object:
    otel = data.get("otel")
    return otel.get(KEY) if _mapping(otel) else None


def _fault(data: Mapping[str, object]) -> str:
    value = _value(data)
    if data.get("kind") == "overlay":
        return "" if value is None else f"an overlay is no agent and declares no otel.{KEY}"
    if value is None:
        return f"declares no otel.{KEY}"
    if value == UNCLASSIFIED:
        return f"otel.{KEY} {value!r} names an agent without a class"
    if not isinstance(value, str) or not CLASS.fullmatch(value):
        return f"otel.{KEY} {value!r} is not lowercase words joined by dashes"
    return ""


def problem(manifest: Path) -> str:
    """Why a manifest breaks the rule that every agent has a class, empty when it does not."""
    return _fault(_read(manifest))


def declared(manifest: Path) -> str:
    """The class a manifest declares, empty when it declares none or a malformed one."""
    data = _read(manifest)
    value = _value(data)
    return value if isinstance(value, str) and not _fault(data) else ""


def _installed() -> str:
    """The profile chain this machine installed, empty when it has none."""
    chain = cast("Any", profile_chain)
    return str(chain.active_profile(chain.read_state()) or "")


def _profiles(names: str) -> Iterator[Path]:
    """The manifest of each profile the comma separated chain names, without the profiles those extend; none when the
    chain is empty or cannot be resolved or read."""
    if not names:
        return
    import yaml

    chain = cast("Any", profile_chain)
    state = chain.read_state()
    roots = chain.user_bundle_path(state), chain.shared_bundle_path(state)
    try:
        found = chain.profile_dirs(chain.bundle_path(state), names, chain.linked_profiles(state), *roots)
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return
    dirs = dict(cast("list[tuple[str, Path]]", found))
    for name in (part.strip() for part in names.split(",")):
        if name in dirs:
            yield dirs[name] / MANIFEST


def _package(cwd: str) -> str:
    """The class of the agent package that holds the folder, empty outside one."""
    folder = Path(cwd)
    for place in (folder, *folder.parents) if cwd else ():
        for manifest in (place / PACKAGE, place / "package" / PACKAGE):
            if manifest.is_file():
                return declared(manifest)
    return ""


def of_agent(lane: str, profile: str) -> str:
    """The class of an agent on a swarm lane with a profile, either of them empty when it has none.

    A master or slave seat is its seat, whatever profile it wears. Otherwise the first profile of the comma separated
    chain that declares a class gives it, then the name of the lane."""
    from scripts.swarm.naming import TYPES

    seat = TYPES.get(lane, "")
    if seat in SEATS:
        return seat
    for manifest in _profiles(profile):
        if name := declared(manifest):
            return name
    return seat or UNCLASSIFIED


def of_session(environ: Mapping[str, str], cwd: str) -> str:
    """The class of the session these variables started in this folder. In a swarm its lane and the profile it was given
    name it; outside one the agent package that holds the folder does, then its profile, then the installed one."""
    lane, profile = environ.get("AGENTIHOOKS_SWARM_LANE", ""), environ.get("AGENTIHOOKS_PROFILE", "")
    if lane:
        return of_agent(lane, profile)
    return _package(cwd) or of_agent("", profile or _installed())
