"""Read only: what the live masters look up of the sessions on this hive looked like in one span of time.

python3 read_hive_state.py SESSION SINCE UNTIL     times as 2026-12-28T17:35, UTC

Opens, for reading: ~/.agentihooks/hook-state/live-masters/*.json, ~/.agentihooks/hook-state/quota-order/*.json,
~/.agentihooks/logs/hooks.log and hooks.log.1 to .3, and ~/.claude/projects/*/SESSION.jsonl. Writes nothing.
Prints times, tool names, states, quota orders and error kinds; never a prompt, an answer, a tool input or output.
"""

import collections
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".agentihooks" / "hook-state"
LOGS = [HOME / ".agentihooks" / "logs" / name for name in ("hooks.log", "hooks.log.1", "hooks.log.2", "hooks.log.3")]
TOOL = re.compile(r'"message": "(Pre|Post) tool use: ([A-Za-z0-9_-]+)"')
STAMP = re.compile(r'^\{"@timestamp": "(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)')
ORDER = re.compile(r"7-day quota ([\d.]+)% used \(limit ([\d.]+)%\)")
KINDS = {
    "host-hold-15s": "did not answer a hook less than 15 s ago",
    "store-timeout": "nats did not answer",
    "login-refused": "nats refused this session's login",
    "login-unreadable": "NATS login cannot be read",
}


def clock(seconds: float) -> str:
    return datetime.datetime.fromtimestamp(seconds, datetime.UTC).strftime("%d %H:%M:%S")


def kind_of(line: str) -> str:
    if '"message": "Pre tool' in line or '"message": "Post tool' in line or '"message": "User prompt' in line:
        return ""
    return next((kind for kind, words in KINDS.items() if words in line), "")


def states(session: str, since: float) -> None:
    own = hashlib.sha256(session.encode()).hexdigest()
    for path in sorted((STATE / "live-masters").glob("*.json"), key=lambda path: path.stat().st_mtime):
        written = path.stat().st_mtime
        if written < since and path.stem != own:
            continue
        kept = json.loads(path.read_text(encoding="utf-8"))
        silent = kept.get("silent_since")
        span = f"silent since {clock(silent)}, {written - silent:.0f} s to the last write" if silent else "answered"
        mark = "  <- SESSION" if path.stem == own else ""
        print("masters", path.stem[:8], clock(written), kept.get("accounts"), span + mark)
    for path in sorted((STATE / "quota-order").glob("*.json"), key=lambda path: path.stat().st_mtime):
        if path.stat().st_mtime >= since or path.stem == own:
            kept = json.loads(path.read_text(encoding="utf-8"))
            print("order", path.stem[:8], clock(path.stat().st_mtime), kept.get("key"), "told", kept.get("told"))


def logs(session: str, since: str, until: str) -> list[tuple[str, str]]:
    minutes: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    own = []
    for path in LOGS:
        if not path.exists():
            continue
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                stamp = STAMP.match(line)
                if not stamp or not since <= stamp[1][:16] <= until:
                    continue
                tool, kind = TOOL.search(line), kind_of(line)
                what = f"hook {tool[1]} {tool[2]}" if tool else kind
                if what:
                    minutes[stamp[1][11:16]]["tool" if tool else kind] += 1
                    if session in line:
                        own.append((stamp[1][11:], what))
    for minute in sorted(minutes):
        print("minute", minute, dict(minutes[minute]))
    return own


def transcript(session: str, since: str, until: str) -> list[tuple[str, str]]:
    own = []
    for path in (HOME / ".claude" / "projects").glob(f"*/{session}.jsonl"):
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                stamp = str(entry.get("timestamp", ""))
                if not since <= stamp[:16] <= until:
                    continue
                message = entry.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                for part in content if isinstance(content, list) else []:
                    if part.get("type") == "tool_use":
                        own.append((stamp[11:19], f"call {part.get('name')}"))
                    elif part.get("type") == "tool_result":
                        own.append((stamp[11:19], "result"))
                if entry.get("type") == "attachment" and (order := ORDER.search(line)):
                    own.append((stamp[11:19], f"QUOTA ORDER {order[1]}% used, limit {order[2]}%"))
    return own


def main() -> None:
    session, since, until = sys.argv[1:4]
    start = datetime.datetime.fromisoformat(since).replace(tzinfo=datetime.UTC).timestamp()
    states(session, start)
    for at, what in sorted(logs(session, since, until) + transcript(session, since, until)):
        print("session", at, what)


main()
