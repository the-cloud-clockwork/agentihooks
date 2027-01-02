"""Live check that an environment the lab prepares gets the brain package of the lock of its tree, offline and checked by
hash, and that a lock the image does not hold is refused, with a stand in for the installer."""

import hashlib
import importlib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import loaded_modules

DIGEST = "0" * 64
LOCK = "agentibrain @ https://example.invalid/brain.tar.gz --hash=sha256:"


def _holds(venvs: Any, root: Path) -> bool:
    tree, cache = root / "tree", root / "image"
    lock = tree / venvs.BRAIN_LOCK
    lock.parent.mkdir(parents=True)
    cache.mkdir()
    build = venvs.Build(venvs.PortAllocator(1, 10, 10), {}, 30.0)
    installs: list[list[str]] = []

    def install(steps: dict[str, list[str]], *_: object) -> None:
        Path(steps["venv"][-1]).mkdir(parents=True)
        installs.append(steps.get("brain install", []))

    def prepared(version: str, *, held: bool) -> Path | None:
        lock.write_text(f"{LOCK}{version * 64}\n")
        if held:
            (cache / venvs.MARKER).write_text(hashlib.sha256(lock.read_bytes()).hexdigest())
            (cache / "warmed-lock").write_text(version)
        try:
            return venvs.venv_for(DIGEST, tree, root / "venvs", build, root / "baked")[0]
        except venvs.CannotRun:
            return None

    with (
        patch.object(venvs, "BRAIN_CACHE", cache),
        patch.object(venvs, "_uv", return_value="uv"),
        patch.object(venvs, "_install", install),
    ):
        first, again = prepared("1", held=True), prepared("1", held=True)
        refused = prepared("2", held=False)
        second = prepared("2", held=True)
    wanted = {"--offline", "--no-deps", "--require-hashes", str(venvs.BRAIN_LOCK)}
    return (
        first is not None
        and first == again
        and refused is None
        and second not in (None, first)
        and len(installs) == 2
        and all(wanted <= set(command) for command in installs)
    )


def carried() -> bool:
    with TemporaryDirectory() as made, loaded_modules.lent(loaded_modules.absent()):
        return _holds(importlib.import_module("scripts.ci_lab.venvs"), Path(made).resolve())
