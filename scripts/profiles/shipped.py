"""Which profiles the installed sources ship, and which a bundle once shipped and no source ships now."""

import subprocess
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from hooks.context import profile_chain


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


def tracked(root: Path) -> set[str] | None:
    """Return the profile folders the bundle at root tracks in git, or None when root is no checkout top."""
    prefix = _git(root, "rev-parse", "--show-prefix")
    if prefix.returncode != 0 or prefix.stdout.strip():
        return None
    listed = _git(root, "ls-files", "-z", "--", profile_chain.BUNDLE_PROFILES)
    if listed.returncode != 0:
        return None
    return {parts[1] for path in listed.stdout.split("\0") if len(parts := Path(path).parts) > 2}


def _supplied(name: str, listed: list[tuple[Path, set[str] | None]], linked: Mapping[str, Path]) -> bool:
    role = name.removeprefix(profile_chain.PACKAGE_PREFIX)
    if name in linked or (profile_chain.PACKAGE_ROLES / role).is_dir():
        return True
    if name == role and (profile_chain.BUILT_IN_PROFILES / name).is_dir():
        return True
    return any(
        name in names if names is not None else (root / profile_chain.BUNDLE_PROFILES / name).is_dir()
        for root, names in listed
    )


def _held(root: Path, name: str) -> bool:
    logged = _git(root, "log", "-1", "--format=%H", "--", f"{profile_chain.BUNDLE_PROFILES}/{name}")
    return logged.returncode == 0 and bool(logged.stdout.strip())


def retired(roots: Iterable[Path | None], linked: Mapping[str, Path]) -> Callable[[str], bool]:
    """Return a check that is true for a profile some git bundle once held and no source ships now."""
    listed = [(root, tracked(root)) for root in roots if root is not None]

    def gone(name: str) -> bool:
        return not _supplied(name, listed, linked) and any(
            names is not None and _held(root, name) for root, names in listed
        )

    return gone
