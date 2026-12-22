"""One computer with herdr, no network, no Redis, no cron table and no registered account: start a quick swarm in real
panes, hand off the master and an engineer, and report what each successor came up with. Runs inside the container that
real_panes.py starts."""

import json
import os
import subprocess
import sys
import time
import traceback
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.quick import paths, registry

HOME = Path.home()
SESSIONS = HOME / "claude-sessions"
PROJECT = HOME / "project"
SEATS = ("master", "eng-1")
HANDOFF = """# Handoff v2
## Intent
Prove the handoff of {seat}: {mark}
## Done
None
## Stopped at
The handoff itself.
## Decisions and promises
None
## Next
Nothing.
## Read first
- seat:{seat} what this seat already holds
<!-- handoff complete -->
"""


def _run(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, f"{command}: {done.returncode} {done.stdout} {done.stderr}"
    return done.stdout


def _wait(what: str, seconds: float, found: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = found()
        if value:
            return value
        time.sleep(0.25)
    raise AssertionError(f"not within {seconds:g} s: {what}")


def _read(session: str, kind: str) -> dict[str, Any]:
    path = SESSIONS / f"{session}.{kind}"
    return json.loads(path.read_text()) if session and path.exists() else {}


def _ask(session: str, command: str, seconds: float) -> dict[str, Any]:
    """What the command answered as a tool call of the session."""
    (SESSIONS / f"{session}.result").unlink(missing_ok=True)
    order = SESSIONS / f"{session}.order"
    order.with_suffix(".written").write_text(command)
    order.with_suffix(".written").replace(order)
    answer = _wait(f"the end of {command}", seconds, lambda: _read(session, "result"))
    assert answer["code"] == 0, f"{command}: {answer}"
    return answer


def _install_claude() -> None:
    program = HOME / "bin" / "claude"
    program.parent.mkdir()
    program.write_text(f"#!{sys.executable}\n{Path(__file__).with_name('claude.py').read_text()}")
    program.chmod(0o755)
    (HOME / ".bash_profile").write_text(f"export PATH={os.environ['PATH']}\n")


def _first_pane() -> str:
    PROJECT.mkdir()
    _run("git", "init", "--quiet", str(PROJECT))
    subprocess.Popen(["herdr", "server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    ready = ["herdr", "workspace", "list"]
    _wait("a herdr server", 20, lambda: subprocess.run(ready, capture_output=True).returncode == 0)
    created = json.loads(_run("herdr", "workspace", "create", "--label", "project", "--cwd", str(PROJECT)))
    return created["result"]["root_pane"]["pane_id"]


def _seat(folder: Path, name: str) -> registry.Seat:
    swarm = registry.load(folder)
    seat = swarm.seat(name) if swarm else None
    assert seat is not None
    return seat


def _successor(folder: Path, before: registry.Seat) -> dict[str, Any]:
    def ready() -> registry.Seat | None:
        seat = _seat(folder, before.seat)
        return seat if seat.state == registry.READY and seat.session_id != before.session_id else None

    now = _wait(f"a ready successor of {before.seat}", 120, ready)
    old, new = _read(before.session_id, "json"), _wait("its session", 10, lambda: _read(now.session_id, "json"))
    old_ended = not Path(f"/proc/{old['pid']}").exists()
    new_runs = Path(f"/proc/{new['pid']}").exists()
    return {
        "old_session_ended": old_ended,
        "new_session_runs": new_runs,
        "panes": [before.pane_id, now.pane_id, new["pane"]],
        "handoff_in_opening": f"{before.seat}-mark" in new["prompt"],
    }


def prove(report: dict[str, Any]) -> None:
    report["routes"] = Path("/proc/net/route").read_text().splitlines()[1:]
    _install_claude()
    pane = _first_pane()
    first = str(uuid.uuid4())
    _run("herdr", "pane", "run", pane, f"claude --session-id {first}")
    _wait("the first master", 60, lambda: _read(first, "json"))
    up = report["up"] = _ask(first, f"agentihooks quick up --agents 2 --dir {PROJECT}", 180)
    folder = Path(next(json.loads(line)["folder"] for line in up["out"].splitlines() if line.startswith('{"quick_id"')))
    before = [_seat(folder, name) for name in SEATS]
    report["handoffs"] = {}
    for seat in before:
        paths.handoff(folder, seat.seat).write_text(HANDOFF.format(seat=seat.seat, mark=f"{seat.seat}-mark"))
        _ask(seat.session_id, "agentihooks seat brief", 60)
        report["handoffs"][seat.seat] = _ask(seat.session_id, "agentihooks quick handoff", 90)["out"]
    report["successors"] = {seat.seat: _successor(folder, seat) for seat in before}


def _evidence() -> dict[str, str]:
    logs = [*HOME.glob(".agentihooks/logs/*"), *HOME.glob("scratchpad/*/*/seats.json"), *SESSIONS.glob("*")]
    found = {str(path): path.read_text(errors="replace")[-4000:] for path in logs if path.is_file()}
    listed = json.loads(_run("herdr", "pane", "list"))["result"]["panes"]
    for pane in (entry["pane_id"] for entry in listed):
        found[f"pane {pane}"] = _run("herdr", "pane", "read", pane, "--source", "visible")
    return found


def main() -> int:
    started = time.monotonic()
    report: dict[str, Any] = {}
    try:
        prove(report)
    except Exception:
        report["failure"] = traceback.format_exc()
        for name, text in _evidence().items():
            print(f"===== {name}\n{text}", flush=True)
    report["seconds"] = round(time.monotonic() - started, 1)
    print(json.dumps(report), flush=True)
    return 1 if "failure" in report else 0


if __name__ == "__main__":
    sys.exit(main())
