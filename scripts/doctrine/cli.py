"""agentihooks doctrine: check, list, read, search and reload the doctrine of a profile home, a bundle or a profile."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import cast

from scripts.doctrine import canary
from scripts.profiles import doctrine, doctrine_check, measure
from scripts.profiles.sidecar import DoctrineError

REPO = Path(__file__).resolve().parents[2]
CATALOG = "mcp-catalog"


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


def _drop_catalog() -> None:
    from hooks import config

    catalog = config.AGENTIHOOKS_HOME / CATALOG
    if catalog.is_symlink():
        catalog.unlink()
    elif catalog.is_dir():
        shutil.rmtree(catalog)
        print(f"  Removed {catalog}")


def reload(args: argparse.Namespace) -> int:
    """Render every profile home again and mark each one with what changed for its running sessions."""
    from hooks.context import rules_refresh
    from scripts.claude_config import claude_home
    from scripts.targets import claude_target
    from scripts.targets._common import _install_module

    _i = cast("ModuleType", _install_module())
    home = claude_home()
    profile = args.profile or rules_refresh.home_profile(home) or _i._detect_active_profile()
    ok = f"{_i._GREEN}[OK]{_i._RESET}"
    if args.clear:
        waited = rules_refresh.clear_marker(profile)
        if waited is None:
            print(f"No pending marker for profile '{profile}'.")
        else:
            print(f"{ok} Cleared pending marker for profile '{profile}' (was targeting {waited} sessions).")
        return 0

    rules, persona, local = home / "rules", home / "CLAUDE.md", home / "CLAUDE.local.md"
    if not any(path.exists() for path in (rules, persona, local)):
        print(f"[ERROR] No rules found at {rules} / {persona} / {local}. Is agentihooks installed?")
        return 1
    known = [] if args.dry_run else rules_refresh.kept_indexes(home)
    try:
        payload = claude_target.refresh_rules(rules, persona, local, args.dry_run)
    except ValueError as exc:
        print(f"[ERROR] {exc}")
        return 1
    if args.dry_run:
        digest, pending = rules_refresh.preview(payload)
        print("=== DRY RUN — no marker written ===")
        print(f"Profile:        {profile}")
        print(f"Content hash:   {digest}")
        print(f"Payload size:   {len(payload):,} chars")
        print(f"Alive sessions: {len(pending)}")
        for session in pending:
            print(f"  - {session}")
        print("=====================================")
        return 0

    _drop_catalog()
    latest = rules_refresh.current_home(home)
    marker = rules_refresh.write_change_marker(profile, known, latest) or rules_refresh.write_refresh_marker(
        profile, payload
    )
    print(f"{ok} Refresh marker written for profile '{profile}'.")
    print(f"  Marker:         {marker['marker_path']}")
    print(f"  Content hash:   {marker['content_hash']}")
    print(f"  Alive sessions: {marker['pending_count']}")
    if marker["pending_count"] == 0:
        print("  No running sessions to notify — marker will GC in 24h.")
    else:
        print("  Each session will consume the refresh on its next UserPromptSubmit.")
    claude_target.refresh_every_home(profile)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "reload":
            return reload(args)
        if args.command == "check":
            return _check(args)
        if args.command == "canary":
            return canary.main(args)
        if args.command == "lookup":
            return doctrine_check.lookup(_home(args), " ".join(args.words), args.limit)
        text = (
            doctrine.read(_home(args), args.id, args.depth) if args.command == "read" else doctrine.index(_home(args))
        )
    except (ValueError, OSError, measure.MeasureError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
