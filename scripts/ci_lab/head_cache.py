"""The node cache warmer's loads for refused heads: python -m scripts.ci_lab.head_cache UV_CACHE.

It asks the scheduler which loads its node has not answered and fills one uv cache folder per lock, beside dev's own
files and marker, which stay as they are. What it takes from a head is text: pinned names, excluded names and dependency
lists, each checked here. uv then installs wheels alone, with no configuration file, no source table and no build, so
nothing of the branch runs.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from scripts.ci_lab import contract
from scripts.ci_lab.loads import PATH
from scripts.ci_lab.uv_cache import HEADS, MARKER, UNFINISHED

__all__ = ["main", "refresh"]

PIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._, -]*\])?==[A-Za-z0-9.!+_-]+( *; *[^\\#@/]+)?")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REQUIREMENT = re.compile(r"[A-Za-z0-9][^@/\\\n]*")
LOAD_TIMEOUT_S = 240.0
CALL_TIMEOUT_S = 30.0
SHOWN = 2000


def _checked(kind: str, form: re.Pattern[str], lines: Iterable[str]) -> list[str]:
    """Return the lines without comments and blanks, refusing one that does not have the form."""
    kept = [text for line in lines if (text := re.sub(r"(^|\s)#.*", "", line).strip())]
    for text in kept:
        if not form.fullmatch(text):
            raise ValueError(f"{kind} line {text[:80]!r} is not loaded")
    return kept


def _pyproject(project: str) -> str:
    """Return a pyproject that holds a head's dependency lists alone, so uv reads no other table and builds nothing."""
    lists = json.loads(project)
    [name] = _checked("project name", NAME, [lists["name"]])
    extras = {
        _checked("extra", NAME, [extra])[0]: _checked("dependency", REQUIREMENT, listed)
        for extra, listed in lists["extras"].items()
    }
    lines = ["[project]", f"name = {json.dumps(name)}", 'version = "0"']
    lines.append(f"dependencies = {json.dumps(_checked('dependency', REQUIREMENT, lists['dependencies']))}")
    lines.append("[project.optional-dependencies]")
    lines.extend(f"{json.dumps(extra)} = {json.dumps(listed)}" for extra, listed in extras.items())
    return "\n".join(lines) + "\n"


def _seed(cache: Path, folder: Path) -> None:
    """Fill a new folder with hard links to dev's files; uv replaces a cache file and never writes into one."""

    def skipped(parent: str, names: list[str]) -> list[str]:
        top = {HEADS, MARKER} if Path(parent) == cache else set[str]()
        return [name for name in names if name in top or name.startswith(UNFINISHED)]

    shutil.copytree(cache, folder, symlinks=True, ignore=skipped, copy_function=os.link)


def _remove(folder: Path) -> None:
    """Remove a folder, its marker first, so no worker takes it for finished meanwhile."""
    (folder / MARKER).unlink(missing_ok=True)
    shutil.rmtree(folder, ignore_errors=True)


def _load(cache: Path, wanted: Mapping[str, str], environ: Mapping[str, str]) -> None:
    """Load what a head's units install into its lock's folder and mark it finished last; a folder that was never
    finished is made anew."""
    lock, excludes, digest = wanted["lock"], wanted["excludes"], wanted["digest"]
    if hashlib.sha256((lock + excludes).encode()).hexdigest() != digest:
        raise ValueError("its lock does not have the digest it is asked under")
    files = {
        "requirements.lock": "\n".join(_checked("lock", PIN, lock.splitlines())),
        "excludes.txt": "\n".join(_checked("excludes", NAME, excludes.splitlines())),
        "pyproject.toml": _pyproject(wanted["project"]),
    }
    folder = cache / HEADS / digest
    if not (folder / MARKER).is_file():
        _remove(folder)
        folder.parent.mkdir(exist_ok=True)
        _seed(cache, folder)
    with tempfile.TemporaryDirectory() as scratch:
        for name, text in files.items():
            (Path(scratch) / name).write_text(text)
        settings = {"UV_CACHE_DIR": str(folder), "UV_LINK_MODE": "copy", "UV_PYTHON_DOWNLOADS": "never"}
        env = {**{name: value for name, value in environ.items() if not name.startswith("UV_")}, **settings}
        limits = ["--constraint", "requirements.lock", "--excludes", "excludes.txt", "--only-binary", ":all:"]
        project = ["-r", "pyproject.toml", "--extra", "dev", "--extra", "all"]
        steps = (
            ["uv", "venv", "--quiet", "--no-config", "--python", sys.executable, "venv"],
            ["uv", "pip", "install", "--quiet", "--no-config", "--no-sources", "--python", "venv", *limits, *project],
        )
        for argv in steps:
            subprocess.run(
                argv, cwd=scratch, env=env, check=True, capture_output=True, text=True, timeout=LOAD_TIMEOUT_S
            )
    partial = folder / f"{MARKER}{UNFINISHED}"
    partial.write_text(f"{digest} {wanted['load']}\n")
    partial.replace(folder / MARKER)


def _loaded(cache: Path, wanted: Mapping[str, str], environ: Mapping[str, str]) -> bool:
    """Load one head's packages and return whether they are there, saying why not and leaving no unfinished folder."""
    try:
        _load(cache, wanted, environ)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as error:
        said = error.stderr if isinstance(error, subprocess.CalledProcessError) else str(error)
        print(f"load {wanted['load']} failed: {' '.join(str(said).split())[-SHOWN:]}", file=sys.stderr)
        if re.fullmatch("[0-9a-f]{64}", wanted["digest"]) and not (cache / HEADS / wanted["digest"] / MARKER).is_file():
            _remove(cache / HEADS / wanted["digest"])
        return False
    print(f"load {wanted['load']} done: uv/{HEADS}/{wanted['digest']}")
    return True


def _drop(cache: Path, keep: Collection[str]) -> None:
    """Remove the folder of every lock no load keeps."""
    folders = cache / HEADS
    for folder in list(folders.iterdir()) if folders.is_dir() else []:
        if folder.name not in keep:
            _remove(folder)


def _call(url: str, body: Mapping[str, object] | None = None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=CALL_TIMEOUT_S) as reply:
        return json.loads(reply.read())


def refresh(cache: Path, scheduler: str, node: str, environ: Mapping[str, str]) -> None:
    """Drop the caches no load keeps, then load and answer each one this node has not answered. A node whose dev cache
    is not warm yet asks for nothing."""
    if not (cache / MARKER).is_file():
        return
    asked = _call(f"{scheduler}{PATH}?{urlencode({'node': node})}")
    _drop(cache, asked["keep"])
    for wanted in asked["wanted"]:
        loaded = _loaded(cache, wanted, environ)
        answer = {"node": node, "load": wanted["load"], "digest": wanted["digest"], "loaded": loaded}
        _call(f"{scheduler}{PATH}", answer)


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run one pass over the uv cache argv names; return 1 when the scheduler gave no answer."""
    try:
        refresh(Path(argv[0]), environ[contract.SCHEDULER_URL], environ[contract.NODE_NAME], environ)
    except OSError as error:
        print(f"the loads of refused heads were not read: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
