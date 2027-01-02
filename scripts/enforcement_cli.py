"""The agentihooks enforcement command: set, list and clear enforcements, each with a time to live."""

from __future__ import annotations

import argparse
import shutil
import sys
import textwrap
from pathlib import Path
from typing import Any, NoReturn

EPILOG = """\
delivery:
  Each enforcement is told once at session start and once after each compaction.
  A --matcher enforcement is told on its first matching tool call and once more on
  its first matching call after each compaction. Nothing repeats on a tool call count.

cadence:
  Kept for compatibility and ignored: set still accepts it and stored entries keep it.

time to live:
  Every enforcement ends seven days after it is set. Only the operator sets a longer --ttl, at most 90
  days, or --never: that one enforcement never expires.

examples:
  agentihooks enforcement set "patches forbidden — code only"
  agentihooks enforcement set "use Monitor not CronCreate" 10      # cadence accepted and ignored
  agentihooks enforcement set --local "project-only reminder" 10   # current Git project
  agentihooks enforcement set "reads only against the cluster" 1 --matcher bash.kubectl   # only on kubectl calls
  agentihooks enforcement set --type rule --path rules/deploy.md     # inject the complete current file
  agentihooks enforcement set --type section --section CI-MANIFESTO#2.1   # tell its digest and read command
  agentihooks enforcement set "release freeze" --ttl 2d              # ends after two days
  agentihooks enforcement set "code is the source" --ttl 90d         # the longest time, operator only
  agentihooks enforcement set "no patches" --never                   # never expires, operator only
  agentihooks enforcement list
  agentihooks enforcement list --local
  agentihooks enforcement list --local-only                         # runtime entries a hive never loads; exit 1
  agentihooks enforcement clear                                     # remove ALL
  agentihooks enforcement clear --id abc12345                       # remove one
  agentihooks enforcement clear --local                             # remove project-local entries
"""


def add_parser(sub: Any) -> None:
    """Register the enforcement command and its options on the subcommand set *sub*."""
    parser = sub.add_parser(
        "enforcement",
        help="Manage enforcement reminders (told once at session start and once after each compaction)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument("action", choices=["set", "list", "clear"], help="Enforcement action")
    parser.add_argument(
        "enf_args",
        nargs="*",
        default=None,
        help="set: <message> [cadence], or [cadence] with --type rule --path <file> or --type section --section <id>",
    )
    parser.add_argument("--tag", default="", help="Optional grouping tag")
    parser.add_argument("--id", dest="enf_id", default="", help="Clear by enforcement id")
    parser.add_argument("--type", dest="enforcement_type", choices=["message", "rule", "section"], default="message")
    parser.add_argument("--path", default="", help="Rule file path for --type rule")
    parser.add_argument("--section", default="", help="Doctrine id for --type section, told as its digest and link")
    parser.add_argument(
        "--matcher",
        default="",
        help="Deliver only on matching tool calls: bash, bash.git, edit+write, mcp, mcp__<server>",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Use <git-root>/.agentihooks/enforcements.json instead of the global runtime store",
    )
    parser.add_argument(
        "--ttl", default="", help="Time to live, e.g. 2d or 12h; above 7d only for the operator, at most 90d"
    )
    parser.add_argument("--never", action="store_true", help="This enforcement never expires; only for the operator")
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="List runtime enforcements a hive never loads; exit 1 if any",
    )


def print_enforcements(entries: list[dict[str, Any]]) -> None:
    """Print each enforcement with its source, id, cadence, type, tag, dates and message or rule path."""
    width = max(40, min(shutil.get_terminal_size(fallback=(100, 24)).columns, 120))
    message_width = max(20, width - 4)
    print(f"Active enforcements: {len(entries)}")
    for index, entry in enumerate(entries, start=1):
        print(f"\n[{index}/{len(entries)}] {str(entry.get('source', 'runtime')).upper()}")
        print(f"  ID: {entry.get('id', '?')}")
        print(f"  Cadence: {entry.get('cadence', '?')} (kept for compatibility, ignored)")
        print(f"  Type: {entry.get('type', 'message')}")
        if entry.get("matcher"):
            print(f"  Matcher: {entry['matcher']}")
        print(f"  Tag: {entry.get('tag', '') or '-'}")
        if entry.get("created_at"):
            print(f"  Created: {entry['created_at']}")
        if entry.get("never_expires") is True:
            print("  Ends: never")
        elif entry.get("ends_at"):
            print(f"  Ends: {entry['ends_at']}")
        if entry.get("type", "message") == "rule":
            print(f"  Path: {entry.get('path', '')}")
            continue
        if entry.get("type") == "section":
            print(f"  Section: {entry.get('section', '')}")
            continue
        print("  Message:")
        lines = textwrap.wrap(
            str(entry.get("message", "")), width=message_width, break_long_words=False, break_on_hyphens=False
        )
        for line in lines or [""]:
            print(f"    {line}")


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def run(args: argparse.Namespace) -> None:
    """Handle the enforcement command."""
    action = str(getattr(args, "action", ""))
    local = bool(getattr(args, "local", False))
    cwd = Path.cwd() if local else None
    if local:
        from hooks.context.project_resources import ProjectResourceError, require_project_root

        try:
            require_project_root(cwd)
        except ProjectResourceError as e:
            _fail(str(e))
    handlers = {"list": _list, "clear": _clear, "set": _set}
    if action not in handlers:
        _fail("unknown enforcement action.")
    handlers[action](args, local, cwd)


def _list(args: argparse.Namespace, local: bool, cwd: Path | None) -> None:
    from hooks.context.enforcement import list_enforcements, runtime_enforcements

    if getattr(args, "local_only", False):
        sys.exit(report_local_only(runtime_enforcements()))
    entries = list_enforcements(local=local, cwd=cwd)
    if not entries:
        print("No active local enforcements." if local else "No active enforcements.")
        return
    print_enforcements(entries)


def report_local_only(entries: list[dict[str, Any]]) -> int:
    """Print the runtime enforcements a hive never loads and return the exit code: 1 when there is any, else 0."""
    if not entries:
        print("No local only enforcements: every active enforcement is in a bundle or profile in git.")
        return 0
    print(f"Local only enforcements: {len(entries)} (hives load enforcements only from the bundle and profiles in git)")
    for entry in entries:
        print(f"  {entry.get('id', '?'):<10} {entry.get('store', '')}")
    return 1


def _clear(args: argparse.Namespace, local: bool, cwd: Path | None) -> None:
    from hooks.context.enforcement import clear_enforcement

    enf_id = getattr(args, "enf_id", "") or ""
    tag = getattr(args, "tag", "") or ""
    if enf_id:
        count = clear_enforcement(enforcement_id=enf_id, local=local, cwd=cwd)
        print(f"Cleared {count} enforcement(s) matching id={enf_id}.")
    elif tag:
        count = clear_enforcement(tag=tag, local=local, cwd=cwd)
        print(f"Cleared {count} enforcement(s) matching tag={tag}.")
    else:
        count = clear_enforcement(local=local, cwd=cwd)
        print(f"Cleared all {count} enforcement(s).")


def _cadence_word(words: list[str], takes: str) -> int:
    if len(words) == 1 and words[0].isdigit() and int(words[0]) >= 1:
        return int(words[0])
    if words:
        _fail(f"{takes} and an optional cadence, not a message.")
    return 5


def _rule_words(args: argparse.Namespace, words: list[str]) -> tuple[str, int, Path]:
    from hooks.context.enforcement import resolve_rule_path

    cadence = _cadence_word(words, "type=rule takes --path")
    path_arg = getattr(args, "path", "") or ""
    if not path_arg:
        _fail("--path is required for type=rule.")
    try:
        return "", cadence, resolve_rule_path(path_arg, Path.cwd())
    except ValueError as e:
        _fail(str(e))


def _section_words(args: argparse.Namespace, words: list[str]) -> tuple[str, int, str]:
    from hooks.context.doctrine_triggers import section_message

    cadence = _cadence_word(words, "type=section takes --section")
    section = getattr(args, "section", "") or ""
    if not section:
        _fail("--section is required for type=section.")
    try:
        section_message(section)
    except ValueError as e:
        _fail(str(e))
    return "", cadence, section


def _message_words(args: argparse.Namespace, words: list[str]) -> tuple[str, int, None]:
    if getattr(args, "path", ""):
        _fail("--path requires --type rule.")
    if getattr(args, "section", ""):
        _fail("--section requires --type section.")
    if not words:
        _fail('enforcement set requires a message. Example: agentihooks enforcement set "patches forbidden"')
    cadence = 5
    if len(words) >= 2 and words[-1].isdigit() and int(words[-1]) >= 1:
        cadence, words = int(words[-1]), words[:-1]
    message = " ".join(words).strip()
    if not message:
        _fail("message is required.")
    return message, cadence, None


def _ttl_ms(args: argparse.Namespace) -> int | None:
    from scripts import ttl

    text = getattr(args, "ttl", "") or ""
    if not text:
        return None
    try:
        ttl_ms = ttl.within_max(ttl.parse_ttl(text))
        ttl.ends_at(0, ttl_ms, operator=ttl_ms <= ttl.DEFAULT_TTL_MS or ttl.is_operator())
    except ttl.TtlError as e:
        _fail(str(e))
    return ttl_ms


def _never(args: argparse.Namespace, ttl_ms: int | None) -> bool:
    """Whether the call sets the enforcement to never expire; it fails beside a --ttl and for anyone but the operator."""
    from scripts import ttl

    if not getattr(args, "never", False):
        return False
    if ttl_ms is not None:
        _fail(f"{ttl.ONE_SETTING}.")
    if not ttl.is_operator():
        _fail(ttl.NEVER_REFUSAL)
    return True


def _set(args: argparse.Namespace, local: bool, cwd: Path | None) -> None:
    from hooks.context.enforcement import EnforcementError, add_enforcement, set_never, set_ttl
    from hooks.context.tool_matcher import parse as parse_matcher

    words: list[str] = list(getattr(args, "enf_args", None) or [])
    enforcement_type = getattr(args, "enforcement_type", "message")
    readers = {"rule": _rule_words, "section": _section_words}
    message, cadence, named = readers.get(enforcement_type, _message_words)(args, words)
    ttl_ms = _ttl_ms(args)
    never = _never(args, ttl_ms)
    matcher = getattr(args, "matcher", "") or None
    if matcher:
        try:
            parse_matcher(matcher)
        except ValueError as e:
            _fail(str(e))
    enf_id: str | None = None
    try:
        enf_id = add_enforcement(
            message=message,
            cadence=cadence,
            tag=getattr(args, "tag", "") or None,
            local=local,
            cwd=cwd,
            matcher=matcher,
            enforcement_type=enforcement_type,
            path=named,
        )
        if enf_id and ttl_ms is not None:
            set_ttl(enf_id, ttl_ms, operator=True, local=local, cwd=cwd)
        if enf_id and never:
            set_never(enf_id, operator=True, local=local, cwd=cwd)
    except EnforcementError as e:
        _fail(str(e))
    if not enf_id:
        _fail("failed to create enforcement.")
    scope = "local, " if local else ""
    when = f"on the first {matcher} call" if matcher else "at session start"
    rule = f", {enforcement_type}={named}" if named else ""
    print(f"Enforcement created: {enf_id} ({scope}told once {when} and once after each compaction{rule})")
