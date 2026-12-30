from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from hooks.context import profile_chain

PACKAGE_FEATURES_DIR = profile_chain.BUILT_IN_PROFILES / "package"
FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|$)", re.S | re.M)


@dataclass(frozen=True)
class Layer:
    name: str
    root: Path


def roots(bundle: Path | None, dirs: Sequence[tuple[str, Path]]) -> list[Layer]:
    return [
        Layer("package", PACKAGE_FEATURES_DIR),
        *([Layer("bundle", bundle)] if bundle else []),
        *(Layer(name, root) for name, root in dirs),
    ]


def manifesto_roles(path: Path) -> tuple[str, ...]:
    match = FRONT.match(path.read_text())
    data: object = yaml.safe_load(match.group(1)) if match else None
    roles: object = cast(dict[str, object], data).get("roles", list[str]()) if isinstance(data, dict) else list[str]()
    if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in cast(list[object], roles)):
        raise ValueError(f"{path}: roles must be a list of names")
    return tuple(dict.fromkeys(cast(list[str], roles)))
