"""Stand-in for the claude program in the real pane proof: it sends the real hooks the events Claude Code sends and runs
each command written for its session as one Bash tool call. It stays open until it is ended, as Claude does."""

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

STATE = Path.home() / "claude-sessions"


def _hook(event: str, session: str, **fields: object) -> dict[str, object]:
    payload = {"hook_event_name": event, "session_id": session, "cwd": os.getcwd(), "transcript_path": "", **fields}
    done = subprocess.run([sys.executable, "-m", "hooks"], input=json.dumps(payload), capture_output=True, text=True)
    return {"event": event, "code": done.returncode, "error": done.stderr[-2000:]}


def _turn(session: str, command: str) -> dict[str, object]:
    tool = {"tool_name": "Bash", "tool_input": {"command": command}}
    before = _hook("PreToolUse", session, **tool)
    if before["code"]:
        return {"code": None, "hook": before}
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
    response = {"stdout": done.stdout, "stderr": done.stderr, "interrupted": False, "isImage": False}
    after = _hook("PostToolUse", session, **tool, tool_response=response)
    return {"code": done.returncode, "out": done.stdout, "error": done.stderr[-4000:], "hook": after}


def _write(path: Path, content: dict[str, object]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(content))
    temporary.replace(path)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--version"]:
        print("2.1.0 (Claude Code)")
        return 0
    session = argv[argv.index("--session-id") + 1] if "--session-id" in argv else str(uuid.uuid4())
    prompt = argv[argv.index("--") + 1] if "--" in argv else ""
    os.environ.update({"CLAUDE_CODE_SESSION_ID": session, "CLAUDECODE": "1"})
    print(f"stand-in for claude, session {session}", flush=True)
    hooks = [_hook("SessionStart", session, source="startup"), _hook("UserPromptSubmit", session, prompt=prompt)]
    STATE.mkdir(exist_ok=True)
    pane = os.environ.get("HERDR_PANE_ID", "")
    _write(STATE / f"{session}.json", {"pid": os.getpid(), "pane": pane, "prompt": prompt, "hooks": hooks})
    order = STATE / f"{session}.order"
    while True:
        time.sleep(0.2)
        if order.exists():
            command = order.read_text()
            order.unlink()
            _write(STATE / f"{session}.result", _turn(session, command))
            _hook("Stop", session, stop_hook_active=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
