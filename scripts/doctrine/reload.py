from __future__ import annotations

import argparse
import shutil
from types import ModuleType

CATALOG = "mcp-catalog"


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

    _i: ModuleType = claude_target.installer()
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
