from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

TARGETS = ("claude", "codex")
FOLDER = ".agentihooks"


class SoloError(Exception):
    pass


@dataclass(frozen=True)
class Profile:
    name: str
    folder: Path
    targets: tuple[str, ...]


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
