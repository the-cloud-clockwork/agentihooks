"""Venv selection for the lab worker: the baked image venv when its lockfile matches, else one venv per lockfile,
built by uv from the head's tracked test requirements lock inside the lab sandbox with only its whitelisted
environment. A test unit attempt and a static unit each run on their own writable view of the venv, made of links to
its entries."""

import fcntl
import os
import re
import shutil
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from scripts.ci_lab.sandbox import CannotRun, PortAllocator, Sandbox
from scripts.ci_lab.uv_cache import lent_for
from scripts.ci_mutation.stats_cache import EXCLUDES, LOCKFILE

__all__ = [
    "BAKED",
    "BASE_ONLY",
    "BUILDS",
    "EXCLUDES",
    "LOCKFILE",
    "MARKER",
    "VIEWED",
    "Build",
    "grade",
    "graded",
    "lend_base",
    "venv_for",
    "view",
]

BAKED = Path("/opt/agentihooks-venv")
MARKER = "lockfile.sha256"
BUILDS = "builds"
VIEWED = ("bin", "lib/python*/site-packages")
PROJECT = ("hooks", "scripts", "profiles")
FINDER = "_ci_lab_graded_project"
FINDER_SOURCE = """import os
import sys
from importlib.machinery import PathFinder


class GradedProject:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        parts = fullname.split(".")
        if parts[0] in {names!r} and len(parts) < 3:
            return PathFinder.find_spec(fullname, [os.path.join({tree!r}, *parts[:-1])])
        return None


sys.meta_path.append(GradedProject)
"""
BASE_ONLY = Path("/opt/ci-lab/base-only-deps.sh")
LENT = "base-packages"
LENDER = "_ci_lab_base_packages"
LENDER_SOURCE = """import site
from pathlib import Path

if Path.cwd().is_relative_to({base!r}):
    site.addsitedir({packages!r})
"""
MISS = re.compile(
    r"(\S+) was not found in the cache|(\S+) needs to be downloaded from a registry|there is no version of ([^\s,]+)"
    r"|wasn't found in the cache for: `([^`]+)`"
)


import hashlib

BRAIN_LOCK = Path("scripts/packaging/brain.lock")
BRAIN_CACHE = Path("/opt/ci-lab/brain-cache")


from scripts.ci_lab.uv_cache import cache_for


@dataclass(frozen=True)
class Build:
    """The sandbox a venv build runs in: its port ranges, the whitelisted environment, the time limit, and the node's
    read only uv cache when the build must run offline from it."""

    ports: PortAllocator
    whitelist: Mapping[str, str]
    timeout: float
    node_cache: Path | None = None


def _marked(venv: Path, digest: str) -> bool:
    marker = venv / MARKER
    return marker.is_file() and marker.read_text().strip() == digest


def _misses(log: Path) -> list[str]:
    """The packages and files a failed offline uv step says its cache lacks, each once, in the log's order."""
    text = " ".join(log.read_text(errors="replace").split())
    found = [next(name for name in match.groups() if name) for match in MISS.finditer(text)]
    return list(dict.fromkeys(found))


@contextmanager
def _offline(root: Path, build: Build, digest: str) -> Generator[dict[str, str], None, None]:
    """Yield the variables that keep uv offline on the worker's copy of the node cache, the one loaded for the lock of
    this digest when there is one; none without a node cache."""
    if build.node_cache is None:
        yield {}
        return
    with lent_for(build.node_cache, digest, root) as cache:
        yield {
            "UV_CACHE_DIR": str(cache),
            "UV_OFFLINE": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_LINK_MODE": "copy",
        }


def _uv() -> str:
    uv = shutil.which("uv")
    if uv is None:
        raise CannotRun("uv is not installed, so a venv cannot be built")
    return uv


def _install(steps: Mapping[str, list[str]], tree: Path, root: Path, build: Build, digest: str) -> None:
    """Run each uv step from tree in the sandbox with the whitelist and PATH, removing its run folder. A build with a
    node cache runs offline without network on a copy of it, any other runs with network.

    Raises CannotRun when the node cache cannot serve a step, or when a step ends with a nonzero code or its time
    limit, keeping its log; the error names the packages the cache lacks as its missing.
    """
    runs = root / BUILDS
    runs.mkdir(parents=True, exist_ok=True)
    networked = build.node_cache is None
    with _offline(root, build, digest) as offline:
        whitelist = {"PATH": os.defpath, **build.whitelist, **offline}
        for step, argv in steps.items():
            outcome = Sandbox(runs, tree, build.ports, whitelist).run(argv, build.timeout, net=networked)
            if outcome.code != 0:
                misses = [] if networked or outcome.code is None else _misses(outcome.log)
                if misses:
                    miss = CannotRun(f"uv cache miss for {tree}: {', '.join(misses)}; its log is {outcome.log}")
                    miss.missing = tuple(misses)
                    raise miss
                raise CannotRun(f"uv {step} for {tree} ended with code {outcome.code}; its log is {outcome.log}")
            shutil.rmtree(outcome.log.parent)


def _sync(tree: Path, venv: Path, root: Path, build: Build, digest: str) -> None:
    """Build venv from tree: uv venv on the worker's Python, then uv pip install of the project's dev and all extras
    constrained by tree's tracked test lock, less its excluded packages. Raises CannotRun when uv is not installed or
    a step fails."""
    uv = _uv()
    constraints = ["--constraint", str(tree / LOCKFILE), "--excludes", str(tree / EXCLUDES)]
    project = ["-r", str(tree / "pyproject.toml"), "--extra", "dev", "--extra", "all"]
    steps = {
        "venv": [uv, "venv", "--clear", "--python", sys.executable, str(venv)],
        "pip install": [uv, "pip", "install", "--python", str(venv / "bin" / "python"), *constraints, *project],
    }
    brain = tree / BRAIN_LOCK
    if brain.is_file():
        cache = cache_for(BRAIN_CACHE, root / "brain")
        steps["brain install"] = [
            uv,
            "pip",
            "install",
            "--python",
            str(venv / "bin" / "python"),
            "--offline",
            "--cache-dir",
            str(cache),
            "--no-deps",
            "--require-hashes",
            "-r",
            str(brain),
        ]
    _install(steps, tree, root, build, digest)


def environment_key(digest: str, tree: Path) -> str:
    brain = tree / BRAIN_LOCK
    return f"{digest}-{hashlib.sha256(brain.read_bytes()).hexdigest()}" if brain.is_file() else digest


def venv_for(lockfile_digest: str, tree: Path, root: Path, build: Build, baked: Path = BAKED) -> tuple[Path, bool]:
    key = environment_key(lockfile_digest, tree)
    if key != lockfile_digest and not _marked(BRAIN_CACHE, key.removeprefix(f"{lockfile_digest}-")):
        raise CannotRun(f"the brain lock of {tree} is not held by this worker image")
    if _marked(baked, lockfile_digest):
        return baked, False
    venv = root / key
    root.mkdir(parents=True, exist_ok=True)
    with (root / f"{key}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        built = not _marked(venv, lockfile_digest)
        if built:
            _sync(tree, venv, root, build, lockfile_digest)
            (venv / MARKER).write_text(f"{lockfile_digest}\n")
    return venv, built


def _mirror(source: Path, target: Path, kept: frozenset[Path]) -> None:
    """Make target a real folder holding a link to each entry of source that keeps a link's own text, mirroring again
    each real folder in kept or on the way to one."""
    target.mkdir()
    for entry in source.iterdir():
        if not entry.is_symlink() and any(entry == path or entry in path.parents for path in kept):
            _mirror(entry, target / entry.name, kept)
        else:
            (target / entry.name).symlink_to(entry.readlink() if entry.is_symlink() else entry)


def view(venv: Path, folder: Path) -> Path:
    """Return a writable view of venv at folder/venv: real folders only on the way to bin and every site packages
    folder, every other entry a link, so the view's python runs with the view as its prefix and a new file written
    directly into its bin or site packages folder never reaches venv."""
    kept = frozenset(path for name in VIEWED for path in venv.glob(name) if path.is_dir() and not path.is_symlink())
    target = folder / "venv"
    _mirror(venv, target, kept)
    return target


def grade(viewed: Path, venv: Path, tree: Path) -> None:
    """Make every process of a view's python find the project's packages in tree, after any copy its own import path
    holds, as an editable install does, and take the copies venv was built with out of the view. A console script
    that names venv's python becomes a file of the view that names the view's."""
    for purelib in viewed.glob(VIEWED[1]):
        for name in PROJECT:
            (purelib / name).unlink(missing_ok=True)
        (purelib / f"{FINDER}.py").write_text(FINDER_SOURCE.format(names=PROJECT, tree=str(tree)))
        (purelib / f"{FINDER}.pth").write_text(f"import {FINDER}\n")
    shebang = os.fsencode(f"#!{venv / 'bin'}{os.sep}")
    for script in filter(Path.is_file, tuple((viewed / "bin").iterdir())):
        with script.open("rb") as handle:
            if handle.read(len(shebang)) != shebang:
                continue
            text = os.fsencode(f"#!{viewed / 'bin'}{os.sep}") + handle.read()
        mode = script.stat().st_mode
        script.unlink()
        script.write_bytes(text)
        script.chmod(mode)


def lend_base(viewed: Path, base: Path, head: Path, digest: str, root: Path, build: Build) -> None:
    """Install the packages the base's lock names and the head's lock dropped into a folder of a unit's view that only
    a process started inside the base tree imports from, after every other package. BASE_ONLY picks them, the script
    the GitHub jobs run; digest names the base's lock, whose loaded node cache serves them. Equal locks run nothing.

    Raises CannotRun as a venv build does, naming the packages the cache lacks.
    """
    locks = [tree / LOCKFILE for tree in (base, head)]
    if locks[0].read_bytes() == locks[1].read_bytes():
        return
    packages = viewed / LENT
    install = [_uv(), "pip", "install", "--python", sys.executable, "--target", str(packages)]
    _install({"pip install": ["bash", str(BASE_ONLY), *map(str, locks), *install]}, base, root, build, digest)
    if not packages.is_dir():
        return
    for purelib in viewed.glob(VIEWED[1]):
        (purelib / f"{LENDER}.py").write_text(LENDER_SOURCE.format(base=str(base.resolve()), packages=str(packages)))
        (purelib / f"{LENDER}.pth").write_text(f"import {LENDER}\n")


@contextmanager
def graded(venv: Path, tree: Path, folder: Path) -> Generator[Path, None, None]:
    """Yield a view of venv in folder whose python finds the project's packages in tree, removed on exit."""
    viewed = view(venv, folder)
    try:
        grade(viewed, venv, tree)
        yield viewed
    finally:
        shutil.rmtree(viewed)
