"""agentihooks doctrine: check, list, read, search and reload the doctrine of a profile home, a bundle or a profile."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from hooks.doctrine import slicer
from hooks.mcp._library import LIBRARY, read
from scripts.doctrine import canary, use
from scripts.doctrine.reload import reload
from scripts.mcp_serving import doctrine as serving
from scripts.profiles import doctrine, doctrine_check, measure
from scripts.profiles.sidecar import DoctrineError

REPO = Path(__file__).resolve().parents[2]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentihooks doctrine")
    commands = parser.add_subparsers(dest="command", required=True)
    reading = commands.add_parser("read", help="Print one doc, a group or a cited manifesto section whole")
    reading.add_argument("id")
    reading.add_argument("--depth", type=int, help="Print a numbered section with its children this many levels down")
    listing = commands.add_parser("index", help="List the doctrine this home keeps on demand")
    checking = commands.add_parser("check", help="Exit 1 on a size over budget or on doctrine its sources do not hold")
    checking.add_argument(
        "--bundle", nargs="?", const="", metavar="PATH", help="Check the linked bundle, or the one at PATH, not a home"
    )
    checking.add_argument("--profile", metavar="NAME", help="Render this profile apart and check it")
    checking.add_argument("--json", action="store_true", help="Print the sizes and the findings as JSON")
    looking = commands.add_parser("lookup", help="Rank this home's documents for words")
    looking.add_argument("words", nargs="+")
    looking.add_argument("--limit", type=int, default=5)
    canary.add_arguments(commands.add_parser("canary", help="Play live sessions in rendered homes and judge each"))
    use.add_arguments(commands.add_parser("use", help="Count what sessions read on demand, by MCP component"))
    reloading = commands.add_parser(
        "reload", help="Render every profile home again and tell running sessions what changed"
    )
    reloading.add_argument("--profile", help="Profile name (default: the one of this home)")
    reloading.add_argument("--dry-run", action="store_true", help="Print what would be told and change nothing")
    reloading.add_argument("--clear", action="store_true", help="Take a pending notice of the profile back")
    for command in (reading, listing, checking, looking):
        command.add_argument("--home", type=Path, help="Profile home to read (default: this session's)")
    return parser


def _check_bundle_at(path: str, args: argparse.Namespace) -> int:
    """Check again in a process whose only bundle is the one at *path*, with an install state of its own."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise DoctrineError(f"no bundle folder at {root}")
    named = ["--profile", args.profile] if args.profile else ["--bundle"]
    command = [sys.executable, "-m", "scripts.doctrine.cli", "check", *named, *(["--json"] if args.json else [])]
    with tempfile.TemporaryDirectory() as state:
        imports = os.pathsep.join(filter(None, (str(REPO), os.environ.get("PYTHONPATH"))))
        own = {"AGENTIHOOKS_HOME": state, "AGENTIHOOKS_BUNDLE_PATH": str(root), "PYTHONPATH": imports}
        return subprocess.run(command, cwd=REPO, env={**os.environ, **own}).returncode


def _check(args: argparse.Namespace) -> int:
    if args.home and (args.profile or args.bundle is not None):
        raise DoctrineError("--home names a rendered home; pass it without --bundle and --profile")
    if args.bundle:
        return _check_bundle_at(args.bundle, args)
    if args.profile:
        with tempfile.TemporaryDirectory() as scratch:
            home = measure.render_scratch(args.profile, "claude", Path(scratch))
            return doctrine_check.check(home, doctrine_check.chain_layers(args.profile), args.json)
    if args.bundle is not None:
        return doctrine_check.check(None, as_json=args.json)
    return doctrine_check.check(_home(args), as_json=args.json)


def _home(args: argparse.Namespace) -> Path:
    home: Path | None = args.home or doctrine.session_home(os.environ) or doctrine.installed_home()
    if home is None:
        raise DoctrineError(f"no profile home with doctrine; pass --home or set one of {', '.join(doctrine.HOMES)}")
    return home


def _read(home: Path, identifier: str, depth: int | None) -> str:
    row = serving.resolve(LIBRARY.home(home), identifier)
    group, _, number = row.source.partition("#")
    section = row.section or number
    if depth is not None and not doctrine.SECTION_NUMBER.fullmatch(section):
        raise DoctrineError(f"{identifier} is no numbered section, so it has no depth")
    if depth is not None or section != number:
        return slicer.slice(read(home, group), section, depth or 0)
    return read(home, row.source)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "reload":
            return reload(args)
        if args.command == "check":
            return _check(args)
        if args.command == "canary":
            return canary.main(args)
        if args.command == "use":
            return use.main(args)
        if args.command == "lookup":
            return doctrine_check.lookup(_home(args), " ".join(args.words), args.limit)
        text = _read(_home(args), args.id, args.depth) if args.command == "read" else doctrine.index(_home(args))
    except (ValueError, OSError, measure.MeasureError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
