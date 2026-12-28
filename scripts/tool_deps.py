"""Declared dependencies of the checkout the agentihooks command runs from, kept installed in its tool environment.

The tool install is editable on the main checkout, so a dev pull brings new code but never the dependencies
that code newly declares; a pull through `pull` installs them.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from hooks.context import profile_chain
from scripts import dependency_environment

SOURCE = Path(__file__).resolve().parents[1]
CONNECTORS = "agentihooks.connectors"
SERVER_PACKAGES = "scripts/packaging/hooks-env-excludes.txt"
TIMEOUT_SECONDS = 600
_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_COMMIT = re.compile(r"\+g([0-9a-f]{7,40})")
_PYTHON = re.compile(r"^version(?:_info)?\s*=\s*((\d+\.\d+)\.\d+)", re.MULTILINE)


def command_python() -> Path | None:
    """The Python of the installed agentihooks command, None when no command is linked.

    MCP servers run from it: a pull and an install keep its packages at the declared versions, while the environment
    the hooks run from may be shared with programs that need an older MCP.
    """
    link = Path.home() / ".local" / "bin" / "agentihooks"
    python = link.resolve().parent / "python"
    return python if link.is_symlink() and python.exists() else None


def _command_site() -> Path | None:
    python = command_python()
    return next(python.parents[1].glob("lib/python*/site-packages"), None) if python else None


def command_packages() -> dict[str, str]:
    """Name and version of each package beside the installed command, less our own, whose version moves with every
    commit."""
    site = _command_site()
    found = (path.stem.partition("-") for path in site.glob("*.dist-info")) if site else ()
    return {name: version for name, _, version in found if name != "agentihooks"}


def updated(before: dict[str, str]) -> list[str]:
    """One line for each package beside the command that has another version than *before*."""
    return [
        f"  [OK] Updated {name.replace('_', '-')} {before[name]} -> {version}"
        for name, version in sorted(command_packages().items())
        if before.get(name, version) != version
    ]


def _holds(found: dict[str, importlib.metadata.Distribution], specs: list[str], python: dict[str, str]) -> bool:
    """Whether *found* satisfies the requirements and, one after the other, those of each package they name, on the
    Python whose versions *python* holds."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    waiting = [(Requirement(spec), "") for spec in specs]
    seen: set[tuple[str, str]] = set()
    while waiting:
        need, extra = waiting.pop()
        if need.marker and not need.marker.evaluate({**python, "extra": extra}):
            continue
        name = canonicalize_name(need.name)
        package = found.get(name)
        if package is None or not need.specifier.contains(package.version, prereleases=True):
            return False
        fresh = {(name, wanted) for wanted in ("", *need.extras)} - seen
        seen |= fresh
        waiting += [(Requirement(spec), wanted) for _, wanted in fresh for spec in package.requires or []]
    return True


def _editable(package: importlib.metadata.Distribution) -> str | None:
    origin = json.loads(package.read_text("direct_url.json") or "{}")
    return origin.get("url") if origin.get("dir_info", {}).get("editable") else None


def _offered(project: dict[str, Any]) -> set[tuple[str, str, str]]:
    groups = {"console_scripts": project.get("scripts", {}), **project.get("entry-points", {})}
    return {(group, name, target) for group, entries in groups.items() for name, target in entries.items()}


def _unchanged(site: Path, checkout: Path) -> bool:
    from packaging.utils import canonicalize_name

    packages = importlib.metadata.distributions(path=[str(site)])
    found: dict[str, importlib.metadata.Distribution] = {
        canonicalize_name(name): package for package in packages if (name := package.name)
    }
    installed = {url: package for package in found.values() if (url := _editable(package))}
    folders = {folder.absolute().as_uri(): folder for folder in (checkout, *map(Path, connector_packages()[1::2]))}
    own = installed.get(checkout.absolute().as_uri())
    commit = _COMMIT.search(own.version) if own else None
    if commit is None or installed.keys() != folders.keys():
        return False
    projects = {
        url: tomllib.loads((folder / "pyproject.toml").read_text())["project"] for url, folder in folders.items()
    }
    if any(
        _offered(project) != {(entry.group, entry.name, entry.value) for entry in installed[url].entry_points}
        for url, project in projects.items()
    ):
        return False
    specs = [spec for project in projects.values() for spec in project.get("dependencies", [])]
    specs += projects[checkout.absolute().as_uri()].get("optional-dependencies", {}).get("nats", [])
    runs = _PYTHON.search((site.parents[2] / "pyvenv.cfg").read_text())
    if runs is None:
        return False
    python = {"python_version": runs[2], "python_full_version": runs[1]}
    head = call(["git", "-C", str(checkout), "rev-parse", "HEAD"])
    return head.startswith(commit[1]) and _holds(found, specs, python)


def command_is_current(checkout: Path) -> bool:
    """Whether a reinstall of the command from *checkout* would change nothing; False when that cannot be read.

    Our own version names the commit it was installed from, and the hub reads that version, so another commit counts
    as a change; so does a release, whose version names none. Markers are judged by the command's own Python, since
    init often runs on another one.
    """
    site = _command_site()
    if site is None:
        return False
    try:
        return _unchanged(site, checkout)
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
        return False


def servers_run_elsewhere() -> bool:
    """Whether the installed command has an environment of its own, so this one must not take the server packages."""
    python = command_python()
    return python is not None and python.parents[1].resolve() != Path(sys.prefix).resolve()


def declared(text: str) -> list[str]:
    return list(tomllib.loads(text).get("project", {}).get("dependencies", []))


def _offers_connector(checkout: Path) -> bool:
    try:
        project = tomllib.loads((checkout / "pyproject.toml").read_text()).get("project", {})
        return CONNECTORS in project.get("entry-points", {})
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def connector_packages() -> list[str]:
    """The uv options that keep the package of each linked profile that offers a connector beside the command.

    A `uv tool install` drops every package it does not name, and the shared server loads connectors from there.
    """
    found: dict[str, None] = {}
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    linked = cast(Callable[[dict[str, Any]], dict[str, Path]], profile_chain.linked_profiles)(state)
    for profile in linked.values():
        checkout = next((folder for folder in profile.parents if (folder / "pyproject.toml").is_file()), None)
        if checkout and _offers_connector(checkout):
            found[str(checkout)] = None
    return [word for checkout in found for word in ("--with-editable", checkout)]


def missing(specs: list[str], found: Callable = importlib.metadata.distribution) -> list[str]:
    absent = []
    for spec in specs:
        try:
            found(_NAME.match(spec).group(1))
        except importlib.metadata.PackageNotFoundError:
            absent.append(spec)
    return absent


def missing_here() -> list[str]:
    path = SOURCE / "pyproject.toml"
    if not path.is_file():
        return []
    specs = declared(path.read_text())
    if servers_run_elsewhere():
        servers = (SOURCE / SERVER_PACKAGES).read_text().split()
        specs = [spec for spec in specs if (name := _NAME.match(spec)) and name[1] not in servers]
    return missing(specs)


def call(argv: list[str]) -> str:
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            env=dependency_environment.install_environment(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{' '.join(argv)} timed out after {exc.timeout} seconds") from exc
    if done.returncode:
        raise RuntimeError(f"{' '.join(argv)} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout.strip()


def install(specs: list[str], run: Callable, python: str) -> list[str]:
    if specs:
        run(["uv", "pip", "install", "--python", python, *specs])
    return specs


def _head(repo: str, run: Callable) -> list[str]:
    return declared(run(["git", "-C", repo, "show", "HEAD:pyproject.toml"]))


def pull(repo: str, run: Callable, python: str, source: Path = SOURCE) -> list[str]:
    tracked = Path(repo).resolve() == Path(source).resolve()
    before = _head(repo, run) if tracked else []
    run(["git", "-C", repo, "fetch", "origin", "dev"])
    run(["git", "-C", repo, "merge", "--ff-only", "origin/dev"])
    if not tracked:
        return []
    after = _head(repo, run)
    changed = [spec for spec in after if spec not in before]
    return install(changed + [spec for spec in missing(after) if spec not in changed], run, python)
