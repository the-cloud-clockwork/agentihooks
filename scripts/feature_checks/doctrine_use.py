from __future__ import annotations

import contextlib
import io
import json
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from scripts.doctrine import cli


def _run(root: Path) -> tuple[int, dict[str, Any]]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = cli.main(["use", "--since", "2027-01-02T00:00:00Z", "--root", str(root)])
    return status, json.loads(output.getvalue())


def check(root: Path) -> bool:
    folder = root / "projects" / "planted"
    folder.mkdir(parents=True, exist_ok=True)
    base = {"type": "user", "timestamp": "2027-01-02T01:00:00Z", "sessionId": uuid4().hex}
    calls = [
        ("read_mcp_resource", {"server": "agentihooks", "uri": "doctrine://ci/3.1"}),
        ("list_mcp_resource_templates", {"server": "agentihooks"}),
        ("mcp__agentihooks__get_prompt", {"name": "doctrine"}),
    ]
    rows = [
        base,
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": name, "input": args} for name, args in calls]},
        },
    ]
    path = folder / "session.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    try:
        status, clean = _run(root)
        if status != 0 or clean["totals"] != {"old": 0, "resources": 1, "templates": 1, "prompts": 1}:
            return False
        with path.open("a") as stream:
            stream.write("unread planted row\n")
        status, unread = _run(root)
        return clean["sessions"] == 1 and clean["unread"] == 0 and status == 1 and unread["unread"] == 1
    except (ValueError, KeyError, OSError):
        return False


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="doctrine-use-", dir=Path.cwd()) as folder:
        passed = check(Path(folder))
    print("PASS: saved disclosure call counter" if passed else "FAIL: saved disclosure call counter")
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
