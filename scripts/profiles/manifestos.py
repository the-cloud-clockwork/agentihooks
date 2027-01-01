"""Which package and bundle manifestos a profile chain receives, and the layer and role by manifesto matrix."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.context import profile_chain

ENABLED = "CI_MANIFESTO_ENABLED"


def _env(root: Path) -> dict[str, Any]:
    from scripts.install import _NATIVE_SETTINGS_NAME, _load_native_layer, _native_layer_path

    path = _native_layer_path(root, "claude", _NATIVE_SETTINGS_NAME)
    return (cast(Callable[[Path], dict[str, Any]], _load_native_layer)(path).get("env") or {}) if path else {}


def enabled(
    bundle: Path | None, dirs: list[tuple[str, Path]], user: Path | None = None, shared: Path | None = None
) -> bool:
    value = "true"
    layers = [profile_chain.layer_root(r) for r in (bundle, shared, user) if r is not None]
    for root in layers + [path for _, path in dirs]:
        value = str(_env(root).get(ENABLED, value))
    return value.lower() in ("true", "1", "yes")


def _names(value: Any) -> list[str]:
    return [str(name) for name in (cast(list[Any], value) if isinstance(value, list) else [value] if value else [])]


def choice(dirs: list[tuple[str, Path]], *, disclosed: bool = False) -> dict[str, bool]:
    chosen: dict[str, bool] = {}
    for _, path in dirs:
        picks = cast(Callable[[Path], dict[str, Any]], profile_chain.manifestos)(path)
        for name in _names(picks.get("include")):
            chosen[config.manifesto_name(name)] = True
        for name in _names(picks.get("exclude")):
            chosen[config.manifesto_name(name)] = False
    return {name: taken for name, taken in chosen.items() if taken or not disclosed}


def paths(
    bundle: Path | None,
    dirs: list[tuple[str, Path]],
    user: Path | None = None,
    shared: Path | None = None,
    *,
    disclosed: bool = False,
) -> list[Path]:
    if not enabled(bundle, dirs, user, shared):
        return []
    found = config._resolve_manifesto_paths(
        bundle, profile_chain.role(dirs), choice(dirs, disclosed=disclosed), user, shared
    )
    return [Path(path) for path in found]


def roles() -> list[str]:
    return sorted(path.name for path in profile_chain.PACKAGE_ROLES.iterdir() if path.is_dir() and path.name[0] != "_")


def layers(bundle: Path | None, shared: Path | None = None, user: Path | None = None) -> dict[Path, str]:
    """The manifesto folder of each layer, package first; a folder not named here is the bundle layer."""
    known = {config.PACKAGE_MANIFESTOS.resolve(): "package"}
    for name, root in (("bundle", bundle), ("shared", shared), ("user", user)):
        if root is not None:
            known[(profile_chain.layer_root(Path(root).expanduser()) / "manifestos").resolve()] = name
    return known


def matrix(found: list[Path], known: Mapping[Path, str]) -> str:
    columns = roles()
    width = max(len("manifesto"), *(len(path.name) for path in found))
    named = [known.get(path.parent.resolve(), "bundle") for path in found]
    span = max(len("layer"), *(len(name) for name in named))
    lines = ["  ".join(["manifesto".ljust(width), "layer".ljust(span), *columns])]
    for path, name in zip(found, named):
        allowed = config.manifesto_roles(path)
        cells = [("x" if allowed is None or role.casefold() in allowed else "-").ljust(len(role)) for role in columns]
        lines.append("  ".join([path.name.ljust(width), name.ljust(span), *cells]).rstrip())
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks manifestos")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="Print the layer and the package roles of each manifesto")
    listing.add_argument("--bundle", type=Path, help="Bundle to read (default: the linked bundle)")
    args = parser.parse_args(argv)
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    bundle = args.bundle or cast(Callable[[dict[str, Any]], "Path | None"], profile_chain.bundle_path)(state)
    user = (
        None if args.bundle else cast(Callable[[dict[str, Any]], "Path | None"], profile_chain.user_bundle_path)(state)
    )
    shared = (
        None
        if args.bundle
        else cast(Callable[[dict[str, Any]], "Path | None"], profile_chain.shared_bundle_path)(state)
    )
    found = [Path(path) for path in config._resolve_manifesto_paths(bundle, user_root=user, shared_root=shared)]
    if not found:
        folder = (
            profile_chain.layer_root(Path(bundle)) / "manifestos"
            if bundle is not None
            else "the default manifesto folder"
        )
        print(f"No manifestos in {folder}", file=sys.stderr)
        return 1
    sys.stdout.write(matrix(found, layers(bundle, shared, user)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
