from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from importlib import import_module
from typing import cast

__all__ = ["Grade", "Priority", "Unit", "priority_of"]


class Priority(IntEnum):
    HOTFIX = 0
    PULL_REQUEST = 1
    QUEUE = 2
    PROMOTION = 3
    BACKFILL = 4


@dataclass(frozen=True, init=False)
class Unit:
    kind: str
    key: str
    members: tuple[str, ...]
    _manifest: str | bytes = field(default="", compare=False, repr=False)
    manifest_digest: str = field(default="", compare=False)

    def __init__(
        self,
        kind: str,
        key: str,
        members: tuple[str, ...],
        manifest: str | None = None,
        manifest_digest: str = "",
        *,
        _manifest: str | bytes = "",
    ) -> None:
        value = _manifest if manifest is None else manifest
        if isinstance(value, str) and len(value) >= 64 * 1024:
            packed = cast(bytes, getattr(import_module("lz4.frame"), "compress")(value.encode()))
            value = packed if len(packed) < len(value) else value
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "members", members)
        object.__setattr__(self, "_manifest", value)
        object.__setattr__(self, "manifest_digest", manifest_digest)

    @property
    def manifest(self) -> str:
        return (
            cast(bytes, getattr(import_module("lz4.frame"), "decompress")(self._manifest)).decode()
            if isinstance(self._manifest, bytes)
            else self._manifest
        )


@dataclass(frozen=True)
class Grade:
    repo: str
    head: str
    base: str
    units: tuple[Unit, ...]
    priority: Priority


def priority_of(event: Mapping[str, object]) -> Priority:
    if event.get("hotfix") is True:
        return Priority.HOTFIX
    name = str(event["event_name"])
    classes = {
        "pull_request": Priority.PULL_REQUEST,
        "merge_group": Priority.QUEUE,
        "push": Priority.PROMOTION,
        "backfill": Priority.BACKFILL,
    }
    if name not in classes:
        raise ValueError(f"Unknown lab event: {name}")
    return classes[name]
