"""The Semgrep registry packs of the CI lab: python -m scripts.ci_lab.rule_packs GIT_CACHE.

The node cache warmer, which has network, keeps the packs the baseline scan names in a folder beside the git mirror,
which every lab worker mounts read only. Each pack is a file named after its sha256, and a file named after the pack
holds that sum, so a scan reads one whole pack while a newer one arrives. The rules' licence allows no copy in a public
image. A pack is fetched again an hour after its last fetch, and one that cannot be fetched stays as it was.
"""

import hashlib
import sys
import time
import urllib.request
from collections.abc import Callable, Sequence
from http.client import HTTPException
from pathlib import Path
from typing import cast

import yaml

__all__ = ["PACKS", "VARIABLE", "beside", "main", "refresh"]

PACKS = ("ci", "secrets", "python")
VARIABLE = "CI_LAB_RULE_PACKS"
FOLDER = "semgrep"
URL = "https://semgrep.dev/c/p/"
RENEW_S = 3600.0
KEPT_S = 86400.0
CALL_TIMEOUT_S = 30.0


def beside(mirror: Path) -> Path:
    """The folder of the packs beside the node's git mirror."""
    return mirror.parent / FOLDER


def _fetch(name: str) -> bytes:
    with urllib.request.urlopen(f"{URL}{name}", timeout=CALL_TIMEOUT_S) as reply:
        return reply.read()


def _write(path: Path, data: bytes) -> None:
    partial = path.with_name(f"{path.name}.partial")
    partial.write_bytes(data)
    partial.replace(path)


def _keep(folder: Path, name: str, data: bytes) -> str:
    """Store a pack under its sha256 and point its name at it, refusing data that holds no rules; the pack it replaces
    counts its last day from now."""
    try:
        held = yaml.safe_load(data)
    except yaml.YAMLError as error:
        raise ValueError("the answer is no YAML") from error
    if not (isinstance(held, dict) and cast("dict[str, object]", held).get("rules")):
        raise ValueError("the answer holds no rules")
    digest = hashlib.sha256(data).hexdigest()
    pointer = folder / name
    replaced = folder / f"{pointer.read_text().strip()}.yml" if pointer.is_file() else None
    if replaced and replaced.is_file():
        replaced.touch()
    _write(folder / f"{digest}.yml", data)
    _write(pointer, f"{digest}\n".encode())
    return digest


def _drop(folder: Path, now: float) -> None:
    """Remove each pack file no name points at once it is a day old, so a scan that read the name still finds it."""
    named = {(folder / name).read_text().strip() for name in PACKS if (folder / name).is_file()}
    for path in folder.glob("*.yml"):
        if path.stem not in named and now - path.stat().st_mtime > KEPT_S:
            path.unlink()


def refresh(folder: Path, fetch: Callable[[str], bytes], now: float) -> list[str]:
    """Fetch each pack whose last fetch is an hour old or missing and return the names that failed, saying why."""
    folder.mkdir(exist_ok=True)
    failed: list[str] = []
    for name in PACKS:
        pointer = folder / name
        if pointer.is_file() and now - pointer.stat().st_mtime < RENEW_S:
            continue
        try:
            print(f"rule pack {name}: {_keep(folder, name, fetch(name))}")
        except (OSError, HTTPException, ValueError) as error:
            print(f"rule pack {name} was not renewed: {error}", file=sys.stderr)
            failed.append(name)
    _drop(folder, now)
    return failed


def main(argv: Sequence[str]) -> int:
    """Run one pass over the packs in the git cache argv names; return 1 when a pack could not be fetched."""
    return 1 if refresh(Path(argv[0]) / FOLDER, _fetch, time.time()) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
