from __future__ import annotations

import os
import shutil
import threading
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

TARGETS = ("claude", "codex")
FOLDER = ".agentihooks"
LOADING = threading.Lock()


class SoloError(Exception):
    pass


@dataclass(frozen=True)
class Profile:
    name: str
    folder: Path
    targets: tuple[str, ...]


def installer() -> Any:
    with LOADING:
        import_module("scripts.profiles.render")
        return import_module("scripts.install")


def entries(root: Path) -> list[Path]:
    return sorted(p for p in root.iterdir() if not p.name.startswith(".")) if root.is_dir() else []


def pages(root: Path) -> list[Path]:
    return [p for p in entries(root) if p.suffix == ".md" and p.name != "README.md" and p.is_file()]


def place(into: Path, folder: str, name: str) -> str:
    real = (into / folder).resolve()
    if not real.is_relative_to(into):
        raise SoloError(f"{into / folder} leads to {real}, outside {into}; a solo link stays in its own folder")
    return (real / name).relative_to(into).as_posix()


def write(path: Path, data: bytes, mode: int = 0o644) -> None:
    fresh = path.with_name(f".{path.name}.solo")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fresh.touch(mode=0o600)
        fresh.write_bytes(data)
        if path.is_file():
            shutil.copymode(path, fresh)
        else:
            fresh.chmod(mode)
        os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)
